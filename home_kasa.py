"""Kasa (TP-Link) devices over the local network, via python-kasa.

Everything runs on one asyncio loop in a background thread. Newer Kasa
firmware (KLAP) needs the Kasa account email + password once; we keep only
the per-device credentials hash python-kasa derives from them, never the
password itself.
"""

from __future__ import annotations

import asyncio
import dataclasses
import threading

import home_core as core

KASA_FILE = core.CONFIG_DIR / "kasa.json"
DISCOVERY_TIMEOUT = 3


def available():
    try:
        import kasa  # noqa: F401
        return True
    except ImportError:
        return False


class LoginNeeded(Exception):
    pass


class Kasa:
    """`on_update(device_dict)` and `on_login_needed(hosts)` are called from
    the worker thread."""

    def __init__(self, on_update, on_login_needed):
        self.on_update = on_update
        self.on_login_needed = on_login_needed
        self.saved = core._read_json(KASA_FILE, {}).get("devices", {})  # mac -> config dict
        self.devices = {}        # id -> kasa Device
        self.pending = {}        # host -> DeviceConfig needing a login
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True,
                         name="kasa").start()

    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    # ------------------------------------------------------------ public

    def refresh(self):
        return self.submit(self._refresh())

    def poll(self):
        return self.submit(self._poll())

    def login(self, email, password):
        return self.submit(self._login(email, password))

    def set_many(self, dev_id, values):
        return self.submit(self._set(dev_id, values)).result(15)

    # ------------------------------------------------------------ internals

    def _save(self):
        core._write_json(KASA_FILE, {"devices": self.saved}, private=True)

    def _remember(self, dev):
        cfg = dev.config.to_dict_control_credentials(
            credentials_hash=dev.credentials_hash or "")
        self.saved[dev.mac] = {"config": cfg, "alias": dev.alias or dev.model}
        self._save()

    async def _adopt(self, dev):
        """Track an updated device and report it."""
        key = "kasa:" + dev.mac
        old = self.devices.get(key)
        if old is not None and old is not dev:
            try:
                await old.disconnect()
            except Exception:
                pass
        self.devices[key] = dev
        self.pending.pop(dev.host, None)
        if dev.mac not in self.saved or self.saved[dev.mac]["config"].get("host") != dev.host:
            self._remember(dev)
        self.on_update(describe(dev))

    async def _connect(self, config):
        from kasa import Device
        dev = await Device.connect(config=config)
        await dev.update()
        return dev

    async def _refresh(self):
        from kasa import AuthenticationError, Discover, DeviceConfig
        try:
            found = await Discover.discover(discovery_timeout=DISCOVERY_TIMEOUT)
        except Exception:
            found = {}
        by_host = {s["config"].get("host"): mac for mac, s in self.saved.items()}
        seen = set()
        for host, dev in found.items():
            mac = by_host.get(host)
            saved = self.saved.get(mac) if mac else None
            try:
                if saved and saved["config"].get("credentials_hash"):
                    dev = await self._connect(dataclasses.replace(
                        dev.config, credentials_hash=saved["config"]["credentials_hash"]))
                else:
                    await dev.update()
                seen.add(dev.mac)
                await self._adopt(dev)
            except AuthenticationError:
                self.pending[host] = dev.config
                if mac:
                    seen.add(mac)
            except Exception:
                pass
        # Saved devices discovery didn't answer for: try them directly.
        for mac, s in list(self.saved.items()):
            if mac in seen:
                continue
            try:
                dev = await asyncio.wait_for(
                    self._connect(DeviceConfig.from_dict(s["config"])), 8)
                await self._adopt(dev)
            except Exception:
                self.on_update(offline(mac, s.get("alias", "Kasa device")))
        if self.pending:
            self.on_login_needed(sorted(self.pending))

    async def _poll(self):
        for key, dev in list(self.devices.items()):
            try:
                await dev.update()
                self.on_update(describe(dev))
            except Exception:
                self.on_update(offline(dev.mac, dev.alias or dev.model))

    async def _login(self, email, password):
        from kasa import AuthenticationError, Credentials
        creds = Credentials(email.strip(), password)
        targets = dict(self.pending)
        if not targets:
            raise RuntimeError("No Kasa device is waiting for a login.")
        ok = 0
        for host, config in targets.items():
            try:
                dev = await self._connect(dataclasses.replace(
                    config, credentials=creds, credentials_hash=None))
            except AuthenticationError:
                raise LoginNeeded("Kasa didn't accept that email and password.")
            self._remember(dev)
            await self._adopt(dev)
            ok += 1
        return ok

    async def _set(self, dev_id, values):
        dev = self.devices.get(dev_id)
        if dev is None:
            raise RuntimeError("not connected")
        children = {"child:" + c.device_id: c for c in dev.children}
        for code, value in values.items():
            if code == "on":
                await dev.set_state(bool(value))
            elif code in children:
                await children[code].set_state(bool(value))
            elif code == "brightness" and "brightness" in dev.features:
                await dev.features["brightness"].set_value(int(value))
        await dev.update()
        self.on_update(describe(dev))


def describe(dev):
    from kasa import DeviceType
    dtype = dev.device_type
    kind = {DeviceType.Plug: "plug", DeviceType.Strip: "plug",
            DeviceType.WallSwitch: "switch", DeviceType.Dimmer: "switch",
            DeviceType.Bulb: "light", DeviceType.LightStrip: "light"}.get(dtype, "plug")
    if dev.children:
        controls = [{"code": "child:" + c.device_id, "label": c.alias or f"Outlet {i + 1}"}
                    for i, c in enumerate(dev.children)]
        status = {"child:" + c.device_id: bool(c.is_on) for c in dev.children}
    else:
        controls = [{"code": "on", "label": ""}]
        status = {"on": bool(dev.is_on)}
    bright = None
    if "brightness" in dev.features and not dev.children:
        f = dev.features["brightness"]
        bright = {"code": "brightness", "min": int(f.minimum_value or 0),
                  "max": int(f.maximum_value or 100)}
        status["brightness"] = f.value
    return {
        "id": "kasa:" + dev.mac,
        "source": "kasa",
        "name": dev.alias or dev.model,
        "category": "kasa",
        "kind": kind,
        "icon": core.ICONS[kind],
        "online": True,
        "room": None,
        "home": None,
        "controls": controls,
        "bright": bright,
        "curtain": None,
        "remote": [],
        "actions": [],
        "scales": {},
        "status": status,
    }


def offline(mac, alias):
    return {
        "id": "kasa:" + mac, "source": "kasa", "name": alias, "category": "kasa",
        "kind": "plug", "icon": core.ICONS["plug"], "online": False, "room": None,
        "home": None, "controls": [{"code": "on", "label": ""}], "bright": None,
        "curtain": None, "remote": [], "actions": [], "scales": {}, "status": {},
    }
