"""Smart home brands beyond Tuya and Kasa.

Each brand is a `Brand` subclass. Home calls its methods from worker threads:

    cfg = Brand.link(values)      # check what the user typed, return what to keep
    b = Brand(cfg, on_update)     # on_update(device_dict) for live changes
    b.load() -> [device dicts]    # all devices with their current state
    b.set(raw_id, {"on": True, "brightness": 40})
    b.press(raw_id, key)          # stateless remote buttons
    b.close()

What `link` returns is kept in the GNOME keyring, never in a plain file.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import home_core as core

LINKED_FILE = core.CONFIG_DIR / "brands.json"


class LinkError(Exception):
    """Something the user can fix; the message is shown as is."""


class Field:
    def __init__(self, key, label, kind="text", optional=False, default=""):
        self.key, self.label, self.kind = key, label, kind
        self.optional, self.default = optional, default


class Brand:
    id = ""
    name = ""
    kind = "plug"            # icon in Settings
    group = "plugs"          # hubs | lights | plugs
    blurb = ""               # one line under the name in Settings
    help = ""                # how to link, on the link page
    fields: tuple = ()
    press_hint = ""          # shown while link() waits for a button press
    poll = 30                # seconds between refreshes
    needs: tuple = ()        # Python modules from the runtime

    def __init__(self, config, on_update=None):
        self.config = config
        self.on_update = on_update or (lambda d: None)

    @classmethod
    def available(cls):
        try:
            for m in cls.needs:
                __import__(m)
            return True
        except ImportError:
            return False

    @classmethod
    def link(cls, values):
        """Default: try loading devices with what was typed."""
        b = cls(values)
        try:
            b.load()
        finally:
            b.close()
        return values

    def load(self):
        raise NotImplementedError

    def set(self, raw_id, values):
        raise NotImplementedError

    def press(self, raw_id, key):
        raise LinkError("This device has no buttons")

    def close(self):
        pass

    # -- helpers
    def dev(self, raw_id, name, **kw):
        return device(self.id, raw_id, name, **kw)

    def set_many(self, dev_id, values):
        self.set(dev_id.split(":", 1)[1], values)

    def press_key(self, dev_id, key):
        self.press(dev_id.split(":", 1)[1], key)


def device(source, raw_id, name, kind="plug", on=None, online=True, room=None,
           brightness=None, bright_range=(0, 100), channels=None, remote=None,
           reading=None):
    """The device dict the window shows. `channels` = [(code, label, on)] for
    multi-outlet devices; otherwise `on` is the single switch (None = no switch)."""
    controls, status = [], {}
    if channels:
        for code, label, val in channels:
            controls.append({"code": code, "label": label})
            status[code] = bool(val)
    elif on is not None:
        controls.append({"code": "on", "label": ""})
        status["on"] = bool(on)
    bright = None
    if brightness is not None and not channels:
        bright = {"code": "brightness", "min": bright_range[0], "max": bright_range[1]}
        status["brightness"] = brightness
    kind = kind if kind in core.ICONS else "other"
    return {
        "id": f"{source}:{raw_id}", "source": source, "name": name or "Device",
        "category": source, "kind": kind, "icon": core.ICONS[kind],
        "online": bool(online), "room": room or None, "home": None,
        "controls": controls, "bright": bright, "curtain": None,
        "remote": list(remote or []), "actions": [], "scales": {},
        "status": status, "reading": reading,
    }


# ---------------------------------------------------------------- network


def friendly(e, what="the device"):
    import requests
    if isinstance(e, LinkError):
        return str(e)
    if isinstance(e, requests.exceptions.SSLError):
        return f"Secure connection to {what} failed"
    if isinstance(e, (requests.exceptions.ConnectionError, socket.gaierror,
                      ConnectionError, OSError)) and not isinstance(e, TimeoutError):
        return f"Couldn't reach {what}"
    if isinstance(e, (requests.exceptions.Timeout, TimeoutError, asyncio.TimeoutError)):
        return f"{what[0].upper() + what[1:]} didn't answer"
    return str(e) or e.__class__.__name__


def http(method, url, *, timeout=8, auth_error="Wrong token or password",
         ok=(200, 201, 202, 204, 207), **kw):
    """requests wrapper: JSON when the reply is JSON, LinkError on 401/403."""
    import requests
    r = requests.request(method, url, timeout=timeout, **kw)
    if r.status_code in (401, 403):
        raise LinkError(auth_error)
    if r.status_code not in ok:
        detail = ""
        try:
            j = r.json()
            detail = j.get("message") or j.get("error") or j.get("msg") or ""
        except Exception:
            pass
        raise LinkError(f"{r.status_code} {r.reason}" + (f": {detail}" if detail else ""))
    if not r.content:
        return None
    try:
        return r.json()
    except ValueError:
        return r.text


def base_url(text, default_port=None, scheme="http"):
    text = (text or "").strip().rstrip("/")
    if not text:
        raise LinkError("Enter the address")
    if "://" not in text:
        text = f"{scheme}://{text}"
        if default_port and text.count(":") == 1:
            text += f":{default_port}"
    return text


def hosts(text):
    return [h.strip() for h in (text or "").replace(";", ",").replace("\n", ",").split(",")
            if h.strip()]


def mdns(types, seconds=3.0):
    """Browse mDNS service types (e.g. "_hue._tcp.local.") and return
    [{type, name, host, port, props}]."""
    from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
    found = {}
    zc = Zeroconf()

    class Listener(ServiceListener):
        def add_service(self, zc, type_, name):
            info = zc.get_service_info(type_, name, timeout=2000)
            if not info:
                return
            addrs = [a for a in info.parsed_addresses() if ":" not in a]
            if not addrs:
                return
            props = {}
            for k, v in (info.properties or {}).items():
                try:
                    props[k.decode()] = v.decode() if v else ""
                except Exception:
                    pass
            found[name] = {"type": type_, "name": name.split(".")[0], "host": addrs[0],
                           "port": info.port, "props": props}

        update_service = add_service

        def remove_service(self, zc, type_, name):
            pass

    try:
        browsers = [ServiceBrowser(zc, t, Listener()) for t in types]
        time.sleep(seconds)
        for b in browsers:
            b.cancel()
    finally:
        zc.close()
    return list(found.values())


class AsyncLoop:
    """A private asyncio loop for libraries that are async only."""

    def __init__(self, name):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name=name).start()

    def run(self, coro, timeout=60):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)


# ---------------------------------------------------------------- storage


def _schema():
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret
    return Secret, Secret.Schema.new(
        core.APP_ID + ".Account", Secret.SchemaFlags.NONE,
        {"service": Secret.SchemaAttributeType.STRING})


def linked_ids():
    return [i for i in core._read_json(LINKED_FILE, {}).get("linked", []) if i in BY_ID]


def load_config(bid):
    try:
        Secret, schema = _schema()
        raw = Secret.password_lookup_sync(schema, {"service": bid}, None)
        return json.loads(raw) if raw else None
    except Exception:
        return None


def save_config(bid, config):
    Secret, schema = _schema()
    ok = Secret.password_store_sync(schema, {"service": bid}, Secret.COLLECTION_DEFAULT,
                                    f"Home: {BY_ID[bid].name}", json.dumps(config), None)
    if not ok:
        raise LinkError("Couldn't save to the keyring")
    ids = linked_ids()
    if bid not in ids:
        core._write_json(LINKED_FILE, {"linked": ids + [bid]})


def forget(bid):
    try:
        Secret, schema = _schema()
        Secret.password_clear_sync(schema, {"service": bid}, None)
    except Exception:
        pass
    core._write_json(LINKED_FILE, {"linked": [i for i in linked_ids() if i != bid]})


# ---------------------------------------------------------------- registry

from brands import hubs, lights, plugs  # noqa: E402

ALL = [*hubs.BRANDS, *lights.BRANDS, *plugs.BRANDS]
BY_ID = {b.id: b for b in ALL}
GROUPS = [("hubs", "Hubs and bridges"), ("lights", "Lights"),
          ("plugs", "Plugs, switches and more")]
RUNTIME_MODULES = sorted({m for b in ALL for m in b.needs})
