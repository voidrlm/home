"""Home: Tuya / Smart Life control without GTK.

Sign-in uses Tuya's official device-sharing login (the same one Home
Assistant uses): the user types the "User Code" from the Smart Life app,
scans a QR code with that app, and we get a token for the account. No Tuya
developer account is needed. Control goes through Tuya's cloud, and status
changes arrive over MQTT.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path

APP_ID = os.environ.get("HOMEAPP_APP_ID", "io.github.voidrlm.Home")
VERSION = "2.0"
ICON = "io.github.voidrlm.Home"

_xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
_xdg_data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
CONFIG_DIR = Path(os.environ.get("HOMEAPP_CONFIG_DIR") or _xdg_config / "home")
DATA_DIR = Path(os.environ.get("HOMEAPP_DATA_DIR") or _xdg_data / "home")
RUNTIME = DATA_DIR / "runtime"
RUNTIME_PACKAGES = ["tuya-device-sharing-sdk", "cryptography", "qrcode", "python-kasa",
                    "zeroconf", "meross-iot", "pyvesync", "pywemo", "aioesphomeapi"]

AUTH_FILE = CONFIG_DIR / "auth.json"
CACHE_FILE = CONFIG_DIR / "cache.json"
LAYOUT_FILE = CONFIG_DIR / "layout.json"

# Tuya's client id and schema for the device-sharing QR login.
CLIENT_ID = "HA_3y9q4ak7g4ephrvke"
SCHEMA = "haauthorize"
QR_PREFIX = "tuyaSmart--qrLogin?token="


# ---------------------------------------------------------------- storage

def _write_json(path: Path, data, private=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def _read_json(path: Path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load_layout():
    """Where the user dragged cards: {"order": {room: [card keys]},
    "moved": {card key: room} for cards moved out of their own room,
    "groups": [{"id": "group:…", "name": …}] made by the user}."""
    data = _read_json(LAYOUT_FILE, {})
    return {"order": data.get("order") or {}, "moved": data.get("moved") or {},
            "groups": data.get("groups") or []}


def save_layout(layout):
    if layout is None:
        try:
            LAYOUT_FILE.unlink()
        except FileNotFoundError:
            pass
    else:
        _write_json(LAYOUT_FILE, layout)


def load_auth():
    auth = _read_json(AUTH_FILE, None)
    if not auth or not auth.get("token_info", {}).get("refresh_token"):
        return None
    return auth


def save_auth(auth):
    _write_json(AUTH_FILE, auth, private=True)


def newer_auth(auth):
    """Home can be running in two places, this app and the helper behind Desk's phone page, and each
    renews the Smart Life sign-in when it runs out (which saves it).  This is the sign-in as saved now if the
    other one has renewed it since `auth` was read, else None: carry on with it rather than with one
    that has been replaced."""
    disk = load_auth()
    if disk and auth and disk["token_info"].get("refresh_token") != (auth.get("token_info") or {}).get("refresh_token"):
        return disk
    return None


def clear_auth():
    for p in (AUTH_FILE, CACHE_FILE):
        try:
            p.unlink()
        except FileNotFoundError:
            pass


def load_cache():
    return _read_json(CACHE_FILE, {"devices": [], "scenes": []})


def save_cache(devices, scenes, **extra):
    cache = load_cache()
    cache.update(devices=devices, scenes=scenes, **extra)
    _write_json(CACHE_FILE, cache, private=True)


def runtime_ready():
    try:
        import tuya_sharing  # noqa: F401
        import cryptography  # noqa: F401
        import qrcode  # noqa: F401
        import kasa  # noqa: F401
        import zeroconf  # noqa: F401
        import meross_iot  # noqa: F401
        import pyvesync  # noqa: F401
        import pywemo  # noqa: F401
        import aioesphomeapi  # noqa: F401
        return True
    except ImportError:
        return False


def runtime_install_argv():
    """Commands that create the runtime venv (run one after another)."""
    py = str(RUNTIME / "bin/python")
    return [
        [sys.executable if sys.prefix == sys.base_prefix else "python3",
         "-m", "venv", "--system-site-packages", str(RUNTIME)],
        [py, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-U",
         *RUNTIME_PACKAGES],
    ]


def route_problem(host):
    """If `host` is on a network this computer is directly connected to, but
    traffic to it is routed out of another interface (typically a VPN that
    claims the same address range), return that interface's name."""
    import ipaddress
    import subprocess
    try:
        ip = ipaddress.ip_address(host)

        def ipj(*args):
            return json.loads(subprocess.run(["ip", "-j", *args], capture_output=True,
                                             text=True, timeout=2).stdout or "[]")
        route = ipj("route", "get", host)[0]
        for iface in ipj("-4", "addr"):
            for a in iface.get("addr_info", []):
                net = ipaddress.ip_network(f"{a['local']}/{a['prefixlen']}", strict=False)
                if ip in net and iface["ifname"] != route.get("dev") \
                        and not net.prefixlen == 32:
                    return route.get("dev")
    except Exception:
        pass
    return None


def qr_matrix(text):
    import qrcode
    qr = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(text)
    qr.make(fit=True)
    return qr.get_matrix()


# ---------------------------------------------------------------- devices

ICONS = {
    "light": "home-light-symbolic",
    "plug": "home-plug-symbolic",
    "switch": "home-switch-symbolic",
    "fan": "home-fan-symbolic",
    "curtain": "home-curtain-symbolic",
    "climate": "home-thermo-symbolic",
    "sensor": "home-sensor-symbolic",
    "camera": "camera-web-symbolic",
    "tv": "tv-symbolic",
    "speaker": "audio-speakers-symbolic",
    "remote": "home-remote-symbolic",
    "hub": "home-remote-symbolic",
    "vacuum": "home-vacuum-symbolic",
    "other": "home-device-symbolic",
}

CATEGORY_KIND = {
    **dict.fromkeys(["dj", "dd", "dc", "xdd", "fwd", "fwl", "dsd", "tyndj",
                     "gyd", "sxd", "tgq", "tgkg", "ty", "tydd"], "light"),
    **dict.fromkeys(["cz", "pc", "znrb"], "plug"),
    **dict.fromkeys(["kg", "tdq", "dlq", "qjdcz", "zndb", "ckmkzq"], "switch"),
    **dict.fromkeys(["fs", "fsd", "fskg", "kj", "xfj"], "fan"),
    **dict.fromkeys(["cl", "clkg", "mc", "ckmkzq"], "curtain"),
    **dict.fromkeys(["wk", "wkf", "qn", "kt", "ktkzq", "rs", "jsq", "cs", "mjj"], "climate"),
    **dict.fromkeys(["wsdcg", "mcs", "pir", "ywbj", "rqbj", "sj", "co2bj",
                     "hps", "ldcg", "pm2.5", "zd", "sos", "cobj", "jwbj"], "sensor"),
    **dict.fromkeys(["sp", "dghsxj"], "camera"),
    **dict.fromkeys(["infrared_tv", "tv", "hjjcy"], "tv"),
    **dict.fromkeys(["sd", "sdj"], "vacuum"),
    **dict.fromkeys(["wnykq", "wsdykq"], "hub"),
}

# Main power switches first, then gangs, USB ports and extra lights.
_PRIMARY = ["switch_led", "switch", "power", "power_go", "fan_switch", "switch_fan"]

# IR remotes (sub-devices of an IR blaster): kind by category suffix, and
# the order their buttons are shown in.
_IR_KIND = {"fan": "fan", "tv": "tv", "stb": "tv", "box": "tv", "projector": "tv",
            "amplifier": "speaker", "speaker": "speaker", "ac": "climate",
            "light": "light", "heater": "climate", "humidifier": "climate"}
_IR_ORDER = ["Power", "PowerOn", "PowerOff", "Up", "Down", "Left", "Right", "OK",
             "Back", "Home", "Menu", "Volume+", "Volume-", "Mute", "Channel+",
             "Channel-", "Play", "Pause", "Previous", "Next", "Speed", "Swing",
             "Mode", "Timing", "NegativeIon"]
_SWITCH_RE = re.compile(r"^(switch(_\d+|_usb\d*|_led_?\d*|_fan|_night_light|_backlight)?"
                        r"|fan_switch|power|power_go|light|start)$")
_SKIP = {"switch_backlight", "switch_night_light", "start"}


def _label(code):
    m = re.fullmatch(r"switch_(\d+)", code)
    if m:
        return f"Switch {m.group(1)}"
    m = re.fullmatch(r"switch_usb(\d*)", code)
    if m:
        return f"USB {m.group(1)}".strip()
    return {"switch_led": "Light", "light": "Light", "fan_switch": "Fan",
            "switch_fan": "Fan", "switch": "Power", "power": "Power",
            "power_go": "Clean"}.get(code, code)


def _sort_key(code):
    if code in _PRIMARY:
        return (0, _PRIMARY.index(code), 0)
    m = re.search(r"(\d+)$", code)
    return (1 if code.startswith("switch_") and m and "usb" not in code else 2,
            0, int(m.group(1)) if m else 0)


def _values(spec):
    try:
        return json.loads(getattr(spec, "values", "") or "{}")
    except ValueError:
        return {}


def _bool_codes(dev):
    """Boolean on/off codes the device accepts, best first."""
    functions = getattr(dev, "function", {}) or {}
    codes = [c for c, f in functions.items()
             if getattr(f, "type", "") == "Boolean" and _SWITCH_RE.match(c)]
    if len(codes) > 1:
        codes = [c for c in codes if c not in _SKIP] or codes
    return sorted(codes, key=_sort_key)


def describe(dev, room=None, home=None):
    """A plain dict the UI (and the cache) can use."""
    category = getattr(dev, "category", "") or ""
    kind = CATEGORY_KIND.get(category, "other")
    functions = getattr(dev, "function", {}) or {}
    status = dict(getattr(dev, "status", {}) or {})
    switches = _bool_codes(dev)
    if kind == "other" and switches:
        kind = "switch"

    controls = [{"code": c, "label": _label(c) if len(switches) > 1 else ""}
                for c in switches]

    bright = None
    for code in ("bright_value_v2", "bright_value", "bright_value_1"):
        f = functions.get(code)
        if f is not None and getattr(f, "type", "") == "Integer":
            v = _values(f)
            bright = {"code": code, "min": int(v.get("min", 10)),
                      "max": int(v.get("max", 1000))}
            break

    curtain = None
    f = functions.get("control")
    if f is not None and getattr(f, "type", "") == "Enum":
        rng = _values(f).get("range", [])
        if "open" in rng and "close" in rng:
            curtain = {"code": "control", "range": rng}
            kind = "curtain"

    remote = []
    if category.startswith("infrared_"):
        kind = _IR_KIND.get(category[len("infrared_"):], "remote")
        remote = [c for c, f in functions.items()
                  if str(getattr(f, "type", "")).lower() == "string"]
        remote.sort(key=lambda c: (_IR_ORDER.index(c) if c in _IR_ORDER else
                                   200 + int(c) if c.isdigit() else 100, c))

    actions = []
    if kind == "vacuum":
        rng = _values(functions.get("mode")).get("range", []) if "mode" in functions else []
        if "chargego" in rng:
            actions.append({"label": "Return to Dock", "values": {"mode": "chargego"}})

    scales = {code: int(_values(spec).get("scale", 0))
              for code, spec in (getattr(dev, "status_range", {}) or {}).items()}

    return {
        "id": dev.id,
        "name": getattr(dev, "name", "") or "Device",
        "category": category,
        "kind": kind,
        "icon": ICONS[kind],
        "online": bool(getattr(dev, "online", False)),
        "room": room,
        "home": home,
        "controls": controls,
        "bright": bright,
        "curtain": curtain,
        "remote": remote,
        "actions": actions,
        "scales": scales,
        "status": {k: v for k, v in status.items()
                   if isinstance(v, (bool, int, float, str))},
    }


def reading(d):
    """Short read-out for devices without a switch (sensors etc.)."""
    if d.get("reading"):
        return d["reading"]
    st, sc = d["status"], d.get("scales", {})

    def num(code):
        v = st.get(code)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        return v / (10 ** sc.get(code, 0))

    parts = []
    for code in ("va_temperature", "temp_current", "temp_indoor"):
        v = num(code)
        if v is not None:
            parts.append(f"{v:g}°")
            break
    for code in ("va_humidity", "humidity_value", "humidity_indoor"):
        v = num(code)
        if v is not None:
            parts.append(f"{v:g}%")
            break
    if "doorcontact_state" in st:
        parts.append("Open" if st["doorcontact_state"] else "Closed")
    if st.get("pir") == "pir":
        parts.append("Motion")
    for code in ("smoke_sensor_status", "gas_sensor_status", "watersensor_state"):
        if code in st:
            parts.append("Alarm" if st[code] in ("alarm", "1", True) else "OK")
    if "percent_state" in st and d.get("curtain"):
        parts.append(f"{st['percent_state']}% open")
    b = st.get("battery_percentage")
    if isinstance(b, (int, float)) and not isinstance(b, bool) and b <= 20:
        parts.append(f"Battery {b}%")
    return " · ".join(parts)


# ---------------------------------------------------------------- cloud

class SignedOut(Exception):
    pass


class QRLogin:
    """Step 1: get a QR token for the user code. Step 2: poll until scanned."""

    def __init__(self, user_code):
        from tuya_sharing import LoginControl
        self.user_code = user_code.strip()
        self.control = LoginControl()
        self.token = None

    def start(self):
        r = self.control.qr_code(CLIENT_ID, SCHEMA, self.user_code)
        if not r.get("success"):
            raise RuntimeError(r.get("msg") or "That user code wasn't accepted.")
        self.token = r["result"]["qrcode"]
        return QR_PREFIX + self.token

    def poll(self):
        """Returns the auth dict once the QR code was scanned and approved."""
        ok, info = self.control.login_result(self.token, CLIENT_ID, self.user_code)
        if not ok:
            return None
        return {
            "user_code": self.user_code,
            "endpoint": info["endpoint"],
            "terminal_id": info["terminal_id"],
            "username": info.get("username", ""),
            "token_info": {
                "t": info["t"],
                "uid": info["uid"],
                "expire_time": info["expire_time"],
                "access_token": info["access_token"],
                "refresh_token": info["refresh_token"],
            },
        }


class Cloud:
    """Wraps tuya_sharing.Manager. Methods block; call them off the UI thread.

    `on_update(device_dict)` is called from the MQTT thread when a device
    reports a change.
    """

    def __init__(self, auth, on_update=None):
        from tuya_sharing import Manager, SharingTokenListener, SharingDeviceListener

        self.auth = auth
        self.on_update = on_update
        self.rooms = {}
        self.homes = {}
        self.lock = threading.Lock()
        cloud = self

        class TokenListener(SharingTokenListener):
            def update_token(self, token_info):
                cloud.auth["token_info"] = token_info
                save_auth(cloud.auth)

        class DeviceListener(SharingDeviceListener):
            def update_device(self, device, updated=None, dp_timestamps=None):
                cloud._emit(device)

            def add_device(self, device):
                cloud._emit(device)

            def remove_device(self, device_id):
                if cloud.on_update:
                    cloud.on_update({"id": device_id, "removed": True})

        self.manager = Manager(CLIENT_ID, auth["user_code"], auth["terminal_id"],
                               auth["endpoint"], auth["token_info"], TokenListener())
        self.manager.add_device_listener(DeviceListener())

    def _emit(self, device):
        if self.on_update:
            self.on_update(self.describe(device))

    def describe(self, device):
        return describe(device, self.rooms.get(device.id), self.homes.get(device.id))

    def _call(self, fn, *args):
        from tuya_sharing.exceptions import ApiRequestException
        try:
            return fn(*args)
        except ApiRequestException as e:
            msg = f"{e.error_code} {e.error_message}".lower()
            if "token" in msg or str(e.error_code) in ("1010", "1011", "1012", "1013"):
                raise SignedOut(e.error_message) from e
            raise RuntimeError(e.error_message or str(e.error_code)) from e

    def load(self):
        """Fetch homes, devices, rooms and scenes. Returns (devices, scenes)."""
        m = self.manager
        with self.lock:
            self._call(m.update_device_cache)
            # A refresh that failed leaves an empty access token behind.
            if not m.customer_api.token_info.access_token:
                raise SignedOut("Session expired")
            home_names = {h.id: h.name for h in m.user_homes}
            # Rooms: one request per device, done in parallel.
            from concurrent.futures import ThreadPoolExecutor

            def room_of(dev_id):
                try:
                    r = m.query_room_by_device(dev_id)
                    return dev_id, (r.name, r.display_order) if r else None
                except Exception:
                    return dev_id, None

            with ThreadPoolExecutor(8) as pool:
                rooms = dict(pool.map(room_of, list(m.device_map)))
            self.rooms = {k: v[0] for k, v in rooms.items() if v}
            order = {v[0]: v[1] for v in rooms.values() if v}
            if len(home_names) > 1:
                for dev_id, dev in m.device_map.items():
                    self.homes[dev_id] = home_names.get(str(getattr(dev, "owner_id", "")), None)
            devices = [self.describe(d) for d in m.device_map.values()]
            for d in devices:
                d["room_order"] = order.get(d["room"], 999)
            try:
                scenes = [{"id": s.scene_id, "home_id": s.home_id, "name": s.name}
                          for s in self._call(m.query_scenes) if getattr(s, "enabled", True)]
            except Exception:
                scenes = []
        return devices, scenes

    def listen(self):
        """Start (or restart) the MQTT status stream."""
        for dev in self.manager.device_map.values():
            dev.set_up = True
        self.manager.refresh_mq()

    def _command(self, device_id, commands):
        api = self.manager.customer_api
        self._call(api.post, f"/v1.1/m/thing/{device_id}/commands", None,
                   {"commands": commands})
        dev = self.manager.device_map.get(device_id)
        if dev is not None:
            for c in commands:
                dev.status[c["code"]] = c["value"]

    def set(self, device_id, code, value):
        self._command(device_id, [{"code": code, "value": value}])

    def set_many(self, device_id, values):
        self._command(device_id, [{"code": c, "value": v} for c, v in values.items()])

    def run_scene(self, home_id, scene_id):
        self._call(self.manager.trigger_scene, home_id, scene_id)

    def stop(self):
        mq = self.manager.mq
        if mq is not None:
            try:
                mq.stop()
            except Exception:
                pass

    def sign_out(self):
        self.stop()
        try:
            self.manager.unload()
        except Exception:
            pass
