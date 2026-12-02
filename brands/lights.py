"""Light brands."""

from __future__ import annotations

import json
import socket
import time
import uuid

from brands import Brand, Field, LinkError, friendly, hosts, http, mdns


def _udp_broadcast(payload, port, seconds=2.0, target="255.255.255.255"):
    """Send one datagram and collect replies: [(ip, bytes)]."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.3)
    out = []
    try:
        s.sendto(payload, (target, port))
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                data, (ip, _) = s.recvfrom(4096)
                out.append((ip, data))
            except socket.timeout:
                pass
    finally:
        s.close()
    return out


# ---------------------------------------------------------------- LIFX


class Lifx(Brand):
    id = "lifx"
    name = "LIFX"
    kind = "light"
    group = "lights"
    blurb = "LIFX lights, through your LIFX account"
    help = ("Sign in at cloud.lifx.com, open Settings → Personal access tokens → "
            "Generate new token, and paste it here.")
    fields = (Field("token", "Access token", "password"),)
    poll = 30
    API = "https://api.lifx.com/v1"

    def _req(self, method, path, **kw):
        try:
            return http(method, f"{self.API}/{path}", auth_error="LIFX didn't accept that token",
                        headers={"Authorization": f"Bearer {self.config['token'].strip()}"},
                        **kw)
        except LinkError:
            raise
        except Exception as e:
            raise LinkError(friendly(e, "LIFX"))

    def load(self):
        out = []
        for l in self._req("GET", "lights/all"):
            dim = l.get("product", {}).get("capabilities", {}).get("has_variable_color_temp", True)
            out.append(self.dev(
                l["id"], l.get("label"), kind="light", on=l.get("power") == "on",
                online=l.get("connected", True), room=(l.get("group") or {}).get("name"),
                brightness=round(100 * l.get("brightness", 0)) if dim is not None else None,
                bright_range=(1, 100)))
        return out

    def set(self, raw_id, values):
        body = {"duration": 0.3}
        if "on" in values:
            body["power"] = "on" if values["on"] else "off"
        if "brightness" in values:
            body["brightness"] = max(0.01, min(1.0, values["brightness"] / 100))
            body["power"] = "on"
        self._req("PUT", f"lights/id:{raw_id}/state", json=body, ok=(200, 207))


# ---------------------------------------------------------------- Govee


class Govee(Brand):
    id = "govee"
    name = "Govee"
    kind = "light"
    group = "lights"
    blurb = "Govee lights, plugs and appliances, through Govee's cloud"
    help = ("In the Govee Home app, open Profile → Settings (gear) → Apply for API Key. "
            "Govee emails you the key; paste it here.")
    fields = (Field("key", "API key", "password"),)
    poll = 120          # Govee allows 10,000 requests a day
    API = "https://openapi.api.govee.com/router/api/v1"
    KINDS = {"light": "light", "socket": "plug", "heater": "climate", "humidifier": "climate",
             "dehumidifier": "climate", "air_purifier": "fan", "fan": "fan", "thermometer": "sensor",
             "sensor": "sensor", "kettle": "plug", "ice_maker": "plug", "aroma_diffuser": "plug"}

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.skus = {}

    def _req(self, method, path, **kw):
        try:
            r = http(method, f"{self.API}/{path}", auth_error="Govee didn't accept that key",
                     headers={"Govee-API-Key": self.config["key"].strip()}, **kw)
        except LinkError:
            raise
        except Exception as e:
            raise LinkError(friendly(e, "Govee"))
        if isinstance(r, dict) and r.get("code") not in (None, 200):
            raise LinkError(r.get("msg") or r.get("message") or f"Govee error {r.get('code')}")
        return r

    def load(self):
        out = []
        for d in self._req("GET", "user/devices").get("data", []):
            caps = {c.get("instance"): c for c in d.get("capabilities", [])}
            if "powerSwitch" not in caps:
                continue
            self.skus[d["device"]] = d["sku"]
            state = {}
            try:
                st = self._req("POST", "device/state", json={
                    "requestId": str(uuid.uuid4()),
                    "payload": {"sku": d["sku"], "device": d["device"]}})
                for c in st.get("payload", {}).get("capabilities", []):
                    state[c.get("instance")] = (c.get("state") or {}).get("value")
            except LinkError:
                pass
            rng = ((caps.get("brightness") or {}).get("parameters") or {}).get("range") or {}
            kind = self.KINDS.get(d.get("type", "").rsplit(".", 1)[-1], "plug")
            out.append(self.dev(
                d["device"], d.get("deviceName") or d["sku"], kind=kind,
                on=state.get("powerSwitch") == 1, online=state.get("online", True) is not False,
                brightness=state.get("brightness", 0) if "brightness" in caps else None,
                bright_range=(rng.get("min", 1), rng.get("max", 100))))
        return out

    def _control(self, raw_id, type_, instance, value):
        self._req("POST", "device/control", json={
            "requestId": str(uuid.uuid4()),
            "payload": {"sku": self.skus.get(raw_id, ""), "device": raw_id,
                        "capability": {"type": type_, "instance": instance, "value": value}}})

    def set(self, raw_id, values):
        if raw_id not in self.skus:
            self.load()
        if "brightness" in values:
            self._control(raw_id, "devices.capabilities.range", "brightness",
                          int(values["brightness"]))
        elif "on" in values:
            self._control(raw_id, "devices.capabilities.on_off", "powerSwitch",
                          1 if values["on"] else 0)


# ---------------------------------------------------------------- WiZ


class Wiz(Brand):
    id = "wiz"
    name = "WiZ"
    kind = "light"
    group = "lights"
    blurb = "WiZ (and Philips Smart Wi-Fi) bulbs and plugs, on your network"
    help = ("Home finds WiZ lights on your network by itself. In the WiZ app, make sure "
            "Settings → Security → Allow local communication is on.")
    fields = ()
    poll = 15
    PORT = 38899

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.ips = {}           # mac -> ip

    @classmethod
    def link(cls, values):
        b = cls({})
        if not b.load():
            raise LinkError("No WiZ lights answered on your network")
        return {"macs": list(b.ips)}

    def _send(self, ip, method, params=None, timeout=2):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        try:
            s.sendto(json.dumps({"method": method, "params": params or {}}).encode(),
                     (ip, self.PORT))
            data, _ = s.recvfrom(4096)
            r = json.loads(data)
            if "error" in r:
                raise LinkError(r["error"].get("message", "WiZ error"))
            return r.get("result", {})
        finally:
            s.close()

    def load(self):
        out, seen = [], set()
        replies = _udp_broadcast(b'{"method":"getPilot","params":{}}', self.PORT)
        for ip, data in replies:
            try:
                res = json.loads(data).get("result", {})
            except ValueError:
                continue
            mac = res.get("mac")
            if not mac or mac in seen:
                continue
            seen.add(mac)
            self.ips[mac] = ip
            module = ""
            try:
                module = self._send(ip, "getSystemConfig").get("moduleName", "")
            except Exception:
                pass
            plug = "SOCKET" in module.upper()
            out.append(self.dev(
                mac, f"WiZ {'plug' if plug else 'light'} {mac[-4:].upper()}",
                kind="plug" if plug else "light", on=res.get("state"),
                brightness=None if plug else res.get("dimming", 100), bright_range=(10, 100)))
        for mac in self.config.get("macs", []):
            if mac not in seen:
                out.append(self.dev(mac, f"WiZ light {mac[-4:].upper()}", kind="light",
                                    on=False, online=False))
        return out

    def set(self, raw_id, values):
        ip = self.ips.get(raw_id)
        if not ip:
            raise LinkError("The light isn't on the network")
        params = {}
        if "on" in values:
            params["state"] = bool(values["on"])
        if "brightness" in values:
            params.update(state=True, dimming=max(10, min(100, int(values["brightness"]))))
        self._send(ip, "setPilot", params)


# ---------------------------------------------------------------- Yeelight


class Yeelight(Brand):
    id = "yeelight"
    name = "Yeelight"
    kind = "light"
    group = "lights"
    blurb = "Yeelight bulbs and strips, on your network"
    help = ("Home finds Yeelights by itself. In the Yeelight app, turn on LAN Control "
            "for each light (the light's settings, top right).")
    fields = ()
    poll = 15

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.addrs = {}         # id -> (ip, port)

    @classmethod
    def link(cls, values):
        b = cls({})
        if not b.load():
            raise LinkError("No Yeelights answered — is LAN Control on?")
        return {"ids": list(b.addrs)}

    def load(self):
        msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1982\r\n"
               "MAN: \"ssdp:discover\"\r\nST: wifi_bulb\r\n").encode()
        found = {}
        for _ip, data in _udp_broadcast(msg, 1982, target="239.255.255.250"):
            h = {}
            for line in data.decode(errors="replace").split("\r\n"):
                if ":" in line:
                    k, v = line.split(":", 1)
                    h[k.strip().lower()] = v.strip()
            loc = h.get("location", "")
            if not h.get("id") or not loc.startswith("yeelight://"):
                continue
            host, port = loc[len("yeelight://"):].rsplit(":", 1)
            self.addrs[h["id"]] = (host, int(port))
            found[h["id"]] = h
        out = []
        for i, h in found.items():
            out.append(self.dev(i, h.get("name") or f"Yeelight {h.get('model', '')}".strip(),
                                kind="light", on=h.get("power") == "on",
                                brightness=int(h.get("bright") or 100), bright_range=(1, 100)))
        for i in self.config.get("ids", []):
            if i not in found:
                out.append(self.dev(i, "Yeelight", kind="light", on=False, online=False))
        return out

    def _call(self, raw_id, method, params):
        addr = self.addrs.get(raw_id)
        if not addr:
            raise LinkError("The light isn't on the network")
        with socket.create_connection(addr, timeout=3) as s:
            s.sendall((json.dumps({"id": 1, "method": method, "params": params}) + "\r\n")
                      .encode())
            r = json.loads(s.makefile().readline() or "{}")
        if "error" in r:
            raise LinkError(r["error"].get("message", "Yeelight error"))

    def set(self, raw_id, values):
        if "brightness" in values:
            self._call(raw_id, "set_power", ["on", "smooth", 300])
            self._call(raw_id, "set_bright",
                       [max(1, min(100, int(values["brightness"]))), "smooth", 300])
        elif "on" in values:
            self._call(raw_id, "set_power", ["on" if values["on"] else "off", "smooth", 300])


# ---------------------------------------------------------------- Nanoleaf


class Nanoleaf(Brand):
    id = "nanoleaf"
    name = "Nanoleaf"
    kind = "light"
    group = "lights"
    blurb = "Nanoleaf panels, shapes and lines, on your network"
    help = ("Home finds Nanoleaf controllers on your network. After you press Link, hold "
            "the power button on each controller for 5–7 seconds, until its light flashes.")
    fields = (Field("host", "Controller address", optional=True),)
    press_hint = "Hold the power button on the Nanoleaf controller for 5–7 seconds…"
    poll = 15

    @classmethod
    def link(cls, values):
        if values.get("host"):
            cands = [values["host"].strip()]
        else:
            cands = [s["host"] for s in mdns(["_nanoleafapi._tcp.local."])]
        if not cands:
            raise LinkError("Couldn't find a Nanoleaf controller — enter its address")
        tokens = {}
        end = time.monotonic() + 60
        while time.monotonic() < end and len(tokens) < len(cands):
            for h in cands:
                if h in tokens:
                    continue
                try:
                    import requests
                    r = requests.post(f"http://{h}:16021/api/v1/new", timeout=4)
                    if r.ok:
                        tokens[h] = r.json()["auth_token"]
                except Exception:
                    pass
            if tokens and len(tokens) == len(cands):
                break
            time.sleep(2)
        if not tokens:
            raise LinkError("The power button wasn't held in time — try again")
        return {"devices": [{"host": h, "token": t} for h, t in tokens.items()]}

    def load(self):
        out = []
        for d in self.config.get("devices", []):
            try:
                info = http("GET", f"http://{d['host']}:16021/api/v1/{d['token']}/", timeout=4)
                st = info.get("state", {})
                b = st.get("brightness", {})
                out.append(self.dev(d["host"], info.get("name"), kind="light",
                                    on=st.get("on", {}).get("value"),
                                    brightness=b.get("value"),
                                    bright_range=(b.get("min", 0), b.get("max", 100))))
            except Exception:
                out.append(self.dev(d["host"], "Nanoleaf", kind="light", on=False,
                                    online=False))
        return out

    def set(self, raw_id, values):
        d = next(x for x in self.config["devices"] if x["host"] == raw_id)
        body = {}
        if "on" in values:
            body["on"] = {"value": bool(values["on"])}
        if "brightness" in values:
            body["brightness"] = {"value": int(values["brightness"])}
            body["on"] = {"value": True}
        http("PUT", f"http://{raw_id}:16021/api/v1/{d['token']}/state", json=body)


# ---------------------------------------------------------------- Elgato


class Elgato(Brand):
    id = "elgato"
    name = "Elgato Key Light"
    kind = "light"
    group = "lights"
    blurb = "Key Light, Key Light Air and Ring Light, on your network"
    help = "Home finds Elgato lights by itself. Add addresses only if it can't."
    fields = (Field("hosts", "Light addresses (comma separated)", optional=True),)
    poll = 15

    @classmethod
    def link(cls, values):
        b = cls(values)
        devs = b.load()
        if not devs:
            raise LinkError("No Elgato lights found on your network")
        return {"hosts": ", ".join(b.known)}

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.known = hosts(config.get("hosts"))

    def load(self):
        try:
            for s in mdns(["_elg._tcp.local."], 2):
                if s["host"] not in self.known:
                    self.known.append(s["host"])
        except Exception:
            pass
        out = []
        for h in self.known:
            try:
                info = http("GET", f"http://{h}:9123/elgato/accessory-info", timeout=3)
                st = http("GET", f"http://{h}:9123/elgato/lights", timeout=3)["lights"][0]
                out.append(self.dev(h, info.get("displayName") or info.get("productName"),
                                    kind="light", on=st.get("on"),
                                    brightness=st.get("brightness"), bright_range=(3, 100)))
            except Exception:
                out.append(self.dev(h, "Elgato light", kind="light", on=False, online=False))
        return out

    def set(self, raw_id, values):
        light = {}
        if "on" in values:
            light["on"] = 1 if values["on"] else 0
        if "brightness" in values:
            light.update(on=1, brightness=max(3, min(100, int(values["brightness"]))))
        http("PUT", f"http://{raw_id}:9123/elgato/lights",
             json={"numberOfLights": 1, "lights": [light]})


BRANDS = [Lifx, Govee, Wiz, Yeelight, Nanoleaf, Elgato]
