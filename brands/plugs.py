"""Plugs, switches and other things that turn on and off."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import uuid

from brands import AsyncLoop, Brand, Field, LinkError, friendly, hosts, http, mdns


# ---------------------------------------------------------------- Shelly


class Shelly(Brand):
    id = "shelly"
    name = "Shelly"
    kind = "switch"
    group = "plugs"
    blurb = "Shelly relays, plugs and dimmers, on your network"
    help = ("Home finds Shelly devices by itself. Add addresses only for ones it misses, "
            "and the password if you turned on device protection.")
    fields = (Field("hosts", "Extra addresses (comma separated)", optional=True),
              Field("password", "Device password", "password", optional=True))
    poll = 10

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.known = {}         # host -> gen (1 or 2+)
        for h in hosts(config.get("hosts")) + hosts(config.get("found")):
            self.known.setdefault(h, None)

    @classmethod
    def link(cls, values):
        b = cls(values)
        devs = b.load()
        if not devs:
            raise LinkError("No Shelly devices found — add their addresses")
        if not any(d["online"] for d in devs):
            raise LinkError("Found Shelly devices but couldn't talk to them — "
                            "check the password")
        return {**values, "found": ", ".join(b.known)}

    def _auth(self, gen):
        import requests
        pw = self.config.get("password")
        if not pw:
            return None
        return (requests.auth.HTTPDigestAuth("admin", pw) if gen and gen >= 2
                else ("admin", pw))

    def _get(self, host, path, gen, **params):
        return http("GET", f"http://{host}/{path}", params=params, auth=self._auth(gen),
                    timeout=4, auth_error="The Shelly password is wrong")

    def _discover(self):
        try:
            for s in mdns(["_shelly._tcp.local.", "_http._tcp.local."], 2.5):
                if s["type"].startswith("_shelly") or s["name"].lower().startswith("shelly"):
                    self.known.setdefault(s["host"], None)
        except Exception:
            pass

    def load(self):
        self._discover()
        out = []
        for host in list(self.known):
            try:
                out.extend(self._load_one(host))
            except Exception:
                out.append(self.dev(host, f"Shelly {host}", kind="switch", on=False,
                                    online=False))
        return out

    def _load_one(self, host):
        info = http("GET", f"http://{host}/shelly", timeout=4)
        gen = info.get("gen", 1)
        self.known[host] = gen
        if gen >= 2:
            st = self._get(host, "rpc/Shelly.GetStatus", gen)
            cfg = self._get(host, "rpc/Shelly.GetConfig", gen)
            base = (cfg.get("sys", {}).get("device", {}).get("name")
                    or info.get("name") or info.get("app") or "Shelly")
            out = []
            for key, s in st.items():
                comp, _, idx = key.partition(":")
                if comp not in ("switch", "light") or "output" not in s:
                    continue
                name = (cfg.get(key) or {}).get("name") or base
                if name == base and sum(k.startswith(comp + ":") for k in st) > 1:
                    name = f"{base} {int(idx) + 1}"
                out.append(self.dev(
                    f"{host}|{key}", name, kind="light" if comp == "light" else
                    "plug" if "plug" in (info.get("app", "") + info.get("model", "")).lower()
                    else "switch", on=s["output"],
                    brightness=s.get("brightness") if comp == "light" else None,
                    bright_range=(1, 100)))
            return out
        st = self._get(host, "status", 1)
        cfg = self._get(host, "settings", 1)
        base = cfg.get("name") or cfg.get("device", {}).get("type") or "Shelly"
        out = []
        for comp in ("relays", "lights"):
            for i, s in enumerate(st.get(comp, [])):
                named = (cfg.get(comp, [{}] * (i + 1))[i] or {}).get("name")
                name = named or (f"{base} {i + 1}" if len(st[comp]) > 1 else base)
                out.append(self.dev(
                    f"{host}|{comp[:-1]}:{i}", name,
                    kind="light" if comp == "lights" else "switch", on=s.get("ison"),
                    brightness=s.get("brightness") if comp == "lights" else None,
                    bright_range=(1, 100)))
        return out

    def set(self, raw_id, values):
        host, key = raw_id.split("|")
        comp, idx = key.split(":")
        gen = self.known.get(host) or 1
        on = values.get("on", True)
        if gen >= 2:
            method = "Light.Set" if comp == "light" else "Switch.Set"
            params = {"id": idx, "on": "true" if on else "false"}
            if "brightness" in values:
                params.update(on="true", brightness=int(values["brightness"]))
            self._get(host, f"rpc/{method}", gen, **params)
        else:
            params = {"turn": "on" if on else "off"}
            if "brightness" in values:
                params.update(turn="on", brightness=int(values["brightness"]))
            self._get(host, f"{comp}/{idx}", gen, **params)


# ---------------------------------------------------------------- Tasmota


class Tasmota(Brand):
    id = "tasmota"
    name = "Tasmota"
    kind = "switch"
    group = "plugs"
    blurb = "Plugs and switches running Tasmota firmware"
    help = "Enter the addresses of your Tasmota devices, separated by commas."
    fields = (Field("hosts", "Addresses (comma separated)"),
              Field("username", "Web username", optional=True, default=""),
              Field("password", "Web password", "password", optional=True))
    poll = 10

    def _cmd(self, host, cmnd):
        params = {"cmnd": cmnd}
        if self.config.get("password"):
            params.update(user=self.config.get("username") or "admin",
                          password=self.config["password"])
        r = http("GET", f"http://{host}/cm", params=params, timeout=4)
        if isinstance(r, dict) and r.get("WARNING"):
            raise LinkError("Tasmota needs the web password")
        return r

    @classmethod
    def link(cls, values):
        if not hosts(values.get("hosts")):
            raise LinkError("Enter at least one address")
        b = cls(values)
        if not any(d["online"] for d in b.load()):
            raise LinkError("None of those addresses answered like Tasmota")
        return values

    def load(self):
        out = []
        for host in hosts(self.config.get("hosts")):
            try:
                r = self._cmd(host, "Status 0")
                st, sts = r.get("Status", {}), r.get("StatusSTS", {})
                names = st.get("FriendlyName") or [st.get("DeviceName") or host]
                powers = sorted(k for k in sts if k.startswith("POWER"))
                dimmer = sts.get("Dimmer")
                if len(powers) > 1:
                    chans = [(k, names[i] if i < len(names) else k, sts[k] == "ON")
                             for i, k in enumerate(powers)]
                    out.append(self.dev(host, st.get("DeviceName") or names[0],
                                        kind="switch", channels=chans))
                else:
                    out.append(self.dev(host, st.get("DeviceName") or names[0],
                                        kind="light" if dimmer is not None else "plug",
                                        on=sts.get(powers[0] if powers else "POWER") == "ON",
                                        brightness=dimmer, bright_range=(1, 100)))
            except LinkError:
                raise
            except Exception:
                out.append(self.dev(host, f"Tasmota {host}", on=False, online=False))
        return out

    def set(self, raw_id, values):
        for code, v in values.items():
            if code == "brightness":
                self._cmd(raw_id, f"Dimmer {int(v)}")
            elif code == "on":
                self._cmd(raw_id, f"Power {'On' if v else 'Off'}")
            else:
                self._cmd(raw_id, f"{code.capitalize()} {'On' if v else 'Off'}")


# ---------------------------------------------------------------- SwitchBot


class SwitchBot(Brand):
    id = "switchbot"
    name = "SwitchBot"
    kind = "switch"
    group = "plugs"
    blurb = "SwitchBot plugs, bulbs, Bots and Hub IR remotes, through SwitchBot's cloud"
    help = ("In the SwitchBot app, open Profile → Preferences → About and tap App Version "
            "ten times. Developer Options appears with your token and secret key.")
    fields = (Field("token", "Token", "password"), Field("secret", "Secret key", "password"))
    poll = 120          # SwitchBot allows 10,000 requests a day
    API = "https://api.switch-bot.com/v1.1"
    KINDS = {"Plug": "plug", "Plug Mini (US)": "plug", "Plug Mini (JP)": "plug",
             "Plug Mini (EU)": "plug", "Color Bulb": "light", "Strip Light": "light",
             "Ceiling Light": "light", "Ceiling Light Pro": "light", "Floor Lamp": "light",
             "Bot": "switch", "Relay Switch 1": "switch", "Relay Switch 1PM": "switch",
             "Humidifier": "climate", "Evaporative Humidifier": "climate",
             "Battery Circulator Fan": "fan", "Circulator Fan": "fan", "Air Purifier": "fan"}

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.ir = set()

    def _req(self, method, path, **kw):
        t = str(int(time.time() * 1000))
        nonce = uuid.uuid4().hex
        token, secret = self.config["token"].strip(), self.config["secret"].strip()
        sign = base64.b64encode(hmac.new(secret.encode(), f"{token}{t}{nonce}".encode(),
                                         hashlib.sha256).digest()).decode()
        try:
            r = http(method, f"{self.API}/{path}", auth_error="SwitchBot didn't accept the "
                     "token and secret", headers={"Authorization": token, "sign": sign,
                                                  "t": t, "nonce": nonce}, **kw)
        except LinkError:
            raise
        except Exception as e:
            raise LinkError(friendly(e, "SwitchBot"))
        if r.get("statusCode") != 100:
            raise LinkError(r.get("message") or f"SwitchBot error {r.get('statusCode')}")
        return r.get("body") or {}

    def load(self):
        body = self._req("GET", "devices")
        out = []
        for d in body.get("deviceList", []):
            kind = self.KINDS.get(d.get("deviceType"))
            if not kind:
                continue
            st = {}
            try:
                st = self._req("GET", f"devices/{d['deviceId']}/status")
            except LinkError:
                pass
            dim = kind == "light" and "brightness" in st
            out.append(self.dev(d["deviceId"], d.get("deviceName"), kind=kind,
                                on=st.get("power") == "on",
                                brightness=st.get("brightness") if dim else None,
                                bright_range=(1, 100)))
        for d in body.get("infraredRemoteList", []):
            self.ir.add(d["deviceId"])
            rtype = (d.get("remoteType") or "").replace("DIY ", "").lower()
            kind = {"tv": "tv", "iptv": "tv", "set top box": "tv", "fan": "fan",
                    "light": "light", "air conditioner": "climate",
                    "speaker": "speaker"}.get(rtype, "remote")
            out.append(self.dev(d["deviceId"], d.get("deviceName"), kind=kind,
                                remote=["PowerOn", "PowerOff"]))
        return out

    def _command(self, raw_id, command, parameter="default"):
        self._req("POST", f"devices/{raw_id}/commands", json={
            "command": command, "parameter": parameter, "commandType": "command"})

    def set(self, raw_id, values):
        if "brightness" in values:
            self._command(raw_id, "setBrightness", int(values["brightness"]))
        elif "on" in values:
            self._command(raw_id, "turnOn" if values["on"] else "turnOff")

    def press(self, raw_id, key):
        self._command(raw_id, {"PowerOn": "turnOn", "PowerOff": "turnOff"}.get(key, key))


# ---------------------------------------------------------------- Meross


class Meross(Brand):
    id = "meross"
    name = "Meross"
    kind = "plug"
    group = "plugs"
    blurb = "Meross plugs, switches and bulbs, through your Meross account"
    help = "Sign in with your Meross account."
    fields = (Field("email", "Email"), Field("password", "Password", "password"),
              Field("mfa", "Two-step code (if you use one)", optional=True))
    poll = 30
    needs = ("meross_iot",)

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.loop = AsyncLoop("meross")
        self.manager = None
        self.devs = {}

    @classmethod
    def link(cls, values):
        loop = AsyncLoop("meross-link")
        try:
            from meross_iot.http_api import MerossHttpClient

            async def login():
                c = await MerossHttpClient.async_from_user_password(
                    api_base_url="https://iotx-us.meross.com",
                    email=values["email"].strip(), password=values["password"],
                    mfa_code=(values.get("mfa") or "").strip() or None)
                return c.cloud_credentials.to_json()
            try:
                creds = loop.run(login(), 30)
            except Exception as e:
                from meross_iot.model.http.exception import (BadLoginException, MissingMFA,
                                                              WrongMFA)
                msg = str(e).upper()
                if isinstance(e, MissingMFA):
                    raise LinkError("Meross wants your two-step code")
                if isinstance(e, WrongMFA):
                    raise LinkError("That two-step code didn't work")
                if isinstance(e, BadLoginException) or "WRONG_EMAIL" in msg \
                        or "WRONG_PASSWORD" in msg or "UNREGISTERED" in msg:
                    raise LinkError("Meross didn't accept that email and password")
                raise LinkError(friendly(e, "Meross"))
        finally:
            loop.stop()
        return {"creds": creds}

    async def _start(self):
        from meross_iot.http_api import MerossHttpClient
        from meross_iot.manager import MerossManager
        from meross_iot.model.credentials import MerossCloudCreds
        client = await MerossHttpClient.async_from_cloud_creds(
            MerossCloudCreds.from_json(self.config["creds"]))
        m = MerossManager(http_client=client)
        await m.async_init()
        self.manager = m

    async def _load(self):
        from meross_iot.controller.mixins.light import LightMixin
        from meross_iot.controller.mixins.toggle import ToggleMixin, ToggleXMixin
        from meross_iot.model.enums import OnlineStatus
        if self.manager is None:
            await self._start()
        await self.manager.async_device_discovery()
        out = []
        for d in self.manager.find_devices():
            if not isinstance(d, (ToggleMixin, ToggleXMixin, LightMixin)):
                continue
            self.devs[d.uuid] = d
            online = d.online_status == OnlineStatus.ONLINE
            if online:
                try:
                    await d.async_update()
                except Exception:
                    online = False
            light = isinstance(d, LightMixin)
            chans = [c for c in d.channels if not c.is_master_channel] if not light else []
            if len(chans) > 1:
                out.append(self.dev(d.uuid, d.name, kind="plug", online=online, channels=[
                    (f"ch:{c.index}", c.name or f"Outlet {c.index}", d.is_on(channel=c.index))
                    for c in chans]))
                continue
            if light:
                on = d.is_on() if isinstance(d, (ToggleMixin, ToggleXMixin)) \
                    else d.get_light_is_on()
                lum = d.get_luminance() if d.get_supports_luminance() else None
                out.append(self.dev(d.uuid, d.name, kind="light", on=on, online=online,
                                    brightness=lum, bright_range=(1, 100)))
            else:
                out.append(self.dev(d.uuid, d.name, kind="plug", on=d.is_on(), online=online))
        return out

    def load(self):
        try:
            return self.loop.run(self._load(), 45)
        except LinkError:
            raise
        except Exception as e:
            raise LinkError(friendly(e, "Meross"))

    async def _set(self, raw_id, values):
        from meross_iot.controller.mixins.light import LightMixin
        d = self.devs[raw_id]
        for code, v in values.items():
            ch = int(code.split(":")[1]) if code.startswith("ch:") else 0
            if code == "brightness" and isinstance(d, LightMixin):
                await d.async_set_light_color(luminance=int(v), onoff=True)
            elif v:
                await d.async_turn_on(channel=ch)
            else:
                await d.async_turn_off(channel=ch)

    def set(self, raw_id, values):
        self.loop.run(self._set(raw_id, values), 20)

    def close(self):
        if self.manager:
            try:
                self.manager.close()
            except Exception:
                pass
        self.loop.stop()


# ---------------------------------------------------------------- VeSync


class VeSync(Brand):
    id = "vesync"
    name = "VeSync (Etekcity, Levoit)"
    kind = "plug"
    group = "plugs"
    blurb = "Etekcity plugs and switches, Levoit purifiers and humidifiers"
    help = "Sign in with your VeSync account."
    fields = (Field("email", "Email"), Field("password", "Password", "password"))
    poll = 60
    needs = ("pyvesync",)

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.loop = AsyncLoop("vesync")
        self.manager = None
        self.devs = {}

    async def _load(self):
        from pyvesync import VeSync as Manager
        if self.manager is None:
            m = Manager(self.config["email"].strip(), self.config["password"])
            await m.__aenter__()
            try:
                if not await m.login():
                    raise LinkError("VeSync didn't accept that email and password")
            except Exception as e:
                await m.__aexit__(None, None, None)
                if isinstance(e, LinkError):
                    raise
                raise LinkError(str(e).split(" - ")[0] or "VeSync sign-in failed")
            self.manager = m
        await self.manager.get_devices()
        await self.manager.update()
        out = []
        c = self.manager.devices
        groups = [(c.outlets, "plug"), (c.switches, "switch"), (c.bulbs, "light"),
                  (c.air_purifiers, "fan"), (c.fans, "fan"), (c.humidifiers, "climate")]
        for devs, kind in groups:
            for d in devs:
                key = d.cid + (f"-{d.sub_device_no}" if d.sub_device_no else "")
                self.devs[key] = d
                bri = None
                if kind == "light" and getattr(d, "supports_brightness", False):
                    bri = d.state.brightness
                elif kind == "switch" and getattr(d, "supports_dimmable", False):
                    bri = d.state.brightness
                online = str(getattr(d.state, "connection_status", "online")).lower() \
                    .endswith("online")
                out.append(self.dev(key, d.device_name, kind=kind, on=d.is_on,
                                    online=online, brightness=bri, bright_range=(1, 100)))
        return out

    def load(self):
        try:
            return self.loop.run(self._load(), 45)
        except LinkError:
            raise
        except Exception as e:
            raise LinkError(friendly(e, "VeSync"))

    async def _set(self, raw_id, values):
        d = self.devs[raw_id]
        if "brightness" in values and hasattr(d, "set_brightness"):
            await d.set_brightness(int(values["brightness"]))
        elif "on" in values:
            await d.toggle_switch(bool(values["on"]))

    def set(self, raw_id, values):
        self.loop.run(self._set(raw_id, values), 20)

    def close(self):
        if self.manager:
            try:
                self.loop.run(self.manager.__aexit__(None, None, None), 5)
            except Exception:
                pass
        self.loop.stop()


# ---------------------------------------------------------------- Wemo


class Wemo(Brand):
    id = "wemo"
    name = "Belkin Wemo"
    kind = "plug"
    group = "plugs"
    blurb = "Wemo plugs, light switches and dimmers, on your network"
    help = "Home finds Wemo devices on your network by itself."
    fields = ()
    poll = 20
    needs = ("pywemo",)

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.devs = {}

    @classmethod
    def link(cls, values):
        b = cls({})
        devs = b.load()
        if not devs:
            raise LinkError("No Wemo devices answered on your network")
        return {"hosts": [d.host for d in b.devs.values()]}

    def load(self):
        import pywemo
        found = {}
        try:
            for d in pywemo.discover_devices():
                found[d.serial_number] = d
        except Exception:
            pass
        for host in self.config.get("hosts", []):
            if any(d.host == host for d in found.values()):
                continue
            try:
                url = pywemo.setup_url_for_address(host)
                d = pywemo.device_from_description(url) if url else None
                if d:
                    found[d.serial_number] = d
            except Exception:
                pass
        self.devs.update(found)
        out = []
        for sn, d in self.devs.items():
            if not hasattr(d, "on"):
                continue
            cls = type(d).__name__
            try:
                on = bool(d.get_state(force_update=True))
                bri = d.get_brightness() if hasattr(d, "get_brightness") else None
                online = True
            except Exception:
                on, bri, online = False, None, False
            kind = "light" if "Dimmer" in cls else "switch" if "LightSwitch" in cls else "plug"
            out.append(self.dev(sn, d.name, kind=kind, on=on, online=online,
                                brightness=bri, bright_range=(1, 100)))
        return out

    def set(self, raw_id, values):
        d = self.devs[raw_id]
        if "brightness" in values and hasattr(d, "set_brightness"):
            d.set_brightness(int(values["brightness"]))
        elif values.get("on"):
            d.on()
        else:
            d.off()


# ---------------------------------------------------------------- ESPHome


class ESPHome(Brand):
    id = "esphome"
    name = "ESPHome"
    kind = "switch"
    group = "plugs"
    blurb = "Switches, lights and fans on ESPHome devices"
    help = ("Home finds ESPHome devices on your network. If they use an API encryption "
            "key (most do), paste it here; devices with a different key show as offline.")
    fields = (Field("key", "API encryption key", "password", optional=True),
              Field("hosts", "Extra addresses (comma separated)", optional=True))
    poll = 30
    needs = ("aioesphomeapi",)

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.loop = AsyncLoop("esphome")
        self.clients = {}       # host -> (client, info, {key: entity}, {key: state})

    @classmethod
    def link(cls, values):
        b = cls(values)
        try:
            devs = b.load()
        finally:
            b.close()
        if not devs:
            raise LinkError("No ESPHome devices found — add their addresses")
        if not any(d["online"] for d in devs):
            raise LinkError("Couldn't connect to the ESPHome devices — check the "
                            "addresses and the encryption key")
        return values

    async def _connect(self, host, port):
        from aioesphomeapi import APIClient, FanInfo, LightInfo, SwitchInfo
        c = APIClient(host, port, None, noise_psk=(self.config.get("key") or "").strip() or None,
                      client_info="Home")
        await asyncio_wait(c.connect(login=True), 8)
        info = await c.device_info()
        ents, _ = await c.list_entities_services()
        ents = {e.key: e for e in ents if isinstance(e, (SwitchInfo, LightInfo, FanInfo))}
        states = {}

        def on_state(s):
            if s.key in ents:
                states[s.key] = s
                self.on_update(self._describe(host, s.key))

        c.subscribe_states(on_state)
        self.clients[host] = (c, info, ents, states)

    def _describe(self, host, key):
        from aioesphomeapi import FanInfo, LightInfo
        c, info, ents, states = self.clients[host]
        e, s = ents[key], states.get(key)
        dev_name = info.friendly_name or info.name
        name = e.name or dev_name
        if len(ents) > 1 and e.name and dev_name and not e.name.startswith(dev_name):
            name = f"{dev_name} {e.name}"
        on = bool(getattr(s, "state", False))
        bri = None
        if isinstance(e, LightInfo) and any(int(m) != 1 for m in e.supported_color_modes):
            bri = round(100 * getattr(s, "brightness", 0.0))
        kind = "light" if isinstance(e, LightInfo) else "fan" if isinstance(e, FanInfo) \
            else "switch"
        return self.dev(f"{host}|{key}", name, kind=kind, on=on,
                        room=getattr(info, "suggested_area", "") or None,
                        brightness=bri, bright_range=(1, 100))

    async def _load(self):
        targets = {h: 6053 for h in hosts(self.config.get("hosts"))}
        try:
            import asyncio
            found = await asyncio.get_running_loop().run_in_executor(
                None, mdns, ["_esphomelib._tcp.local."], 2.5)
            for s in found:
                targets.setdefault(s["host"], s["port"] or 6053)
        except Exception:
            pass
        out = []
        for host, port in targets.items():
            if host not in self.clients:
                try:
                    await self._connect(host, port)
                except Exception:
                    out.append(self.dev(f"{host}|0", f"ESPHome {host}", on=False,
                                        online=False))
                    continue
            _, _, ents, _ = self.clients[host]
            out.extend(self._describe(host, k) for k in ents)
        return out

    def load(self):
        return self.loop.run(self._load(), 60)

    def set(self, raw_id, values):
        from aioesphomeapi import FanInfo, LightInfo
        host, key = raw_id.split("|")
        c, _, ents, _ = self.clients[host]
        e = ents[int(key)]
        on = bool(values.get("on", True))

        def send():
            if isinstance(e, LightInfo):
                if "brightness" in values:
                    c.light_command(e.key, state=True, brightness=values["brightness"] / 100)
                else:
                    c.light_command(e.key, state=on)
            elif isinstance(e, FanInfo):
                c.fan_command(e.key, state=on)
            else:
                c.switch_command(e.key, on)
        self.loop.loop.call_soon_threadsafe(send)

    def close(self):
        for c, *_ in self.clients.values():
            try:
                self.loop.run(c.disconnect(), 5)
            except Exception:
                pass
        self.loop.stop()


async def asyncio_wait(coro, seconds):
    import asyncio
    return await asyncio.wait_for(coro, seconds)


BRANDS = [Shelly, Meross, SwitchBot, VeSync, Wemo, Tasmota, ESPHome]
