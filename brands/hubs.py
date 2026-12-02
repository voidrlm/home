"""Hubs and bridges: each one brings many devices along."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import socket
import threading
import time
from urllib.parse import parse_qs, quote, urlparse

from brands import Brand, Field, LinkError, base_url, friendly, http, mdns

DEVICETYPE = "home#" + (socket.gethostname()[:19] or "linux")


def _wait_for_button(attempt, seconds=60, every=2):
    """Call attempt() until it returns something or time runs out."""
    end = time.monotonic() + seconds
    while True:
        got = attempt()
        if got:
            return got
        if time.monotonic() > end:
            return None
        time.sleep(every)


# ---------------------------------------------------------------- Philips Hue


class Hue(Brand):
    id = "hue"
    name = "Philips Hue"
    kind = "light"
    group = "hubs"
    blurb = "Lights and plugs on a Hue Bridge, on your network"
    help = ("Home finds the bridge on your network. Leave the address empty unless "
            "it can't. After you press Link, press the round button on top of the bridge.")
    fields = (Field("host", "Bridge address", optional=True),)
    press_hint = "Press the button on top of the Hue Bridge now…"
    poll = 10
    mdns_type = "_hue._tcp.local."
    what = "the Hue Bridge"

    @classmethod
    def find(cls, host):
        if host:
            return [host.strip()]
        found = [s["host"] for s in mdns([cls.mdns_type])]
        if not found and cls.id == "hue":
            try:
                found = [b["internalipaddress"]
                         for b in http("GET", "https://discovery.meethue.com/", timeout=6)]
            except Exception:
                pass
        if not found:
            raise LinkError(f"Couldn't find {cls.what} — enter its address")
        return found

    @classmethod
    def link(cls, values):
        candidates = cls.find(values.get("host"))

        def attempt():
            for host in candidates:
                try:
                    r = http("POST", f"{base_url(host)}/api", json={"devicetype": DEVICETYPE},
                             timeout=4)
                except LinkError:
                    raise
                except Exception:
                    continue
                for item in r if isinstance(r, list) else []:
                    if "success" in item:
                        return {"host": host, "username": item["success"]["username"]}
            return None

        cfg = _wait_for_button(attempt)
        if not cfg:
            raise LinkError("The button wasn't pressed in time — try again")
        return cfg

    @property
    def api(self):
        return f"{base_url(self.config['host'])}/api/{self.config['username']}"

    def _get(self, path):
        r = http("GET", f"{self.api}/{path}")
        if isinstance(r, list) and r and "error" in r[0]:
            raise LinkError(r[0]["error"].get("description", "Bridge refused"))
        return r or {}

    def load(self):
        lights = self._get("lights")
        rooms = {}
        try:
            for g in self._get("groups").values():
                if g.get("type") in ("Room", "Zone") or self.id != "hue":
                    for lid in g.get("lights", []):
                        rooms.setdefault(lid, g.get("name"))
        except Exception:
            pass
        out = []
        for lid, l in lights.items():
            st = l.get("state", {})
            plug = "plug" in (l.get("type", "") + l.get("config", {}).get("archetype", "")).lower()
            dimmable = "bri" in st and not plug
            out.append(self.dev(
                lid, l.get("name"), kind="plug" if plug else "light",
                on=st.get("on", False), online=st.get("reachable", True),
                room=rooms.get(lid), brightness=st.get("bri") if dimmable else None,
                bright_range=(1, 254)))
        return out

    def set(self, raw_id, values):
        body = {}
        if "on" in values:
            body["on"] = bool(values["on"])
        if "brightness" in values:
            body["bri"] = max(1, min(254, int(values["brightness"])))
            body["on"] = True
        r = http("PUT", f"{self.api}/lights/{raw_id}/state", json=body)
        if isinstance(r, list) and r and "error" in r[0]:
            raise LinkError(r[0]["error"].get("description", "Bridge refused"))


class Deconz(Hue):
    """deCONZ (Phoscon / ConBee / RaspBee) speaks the same API as Hue."""

    id = "deconz"
    name = "deCONZ / Phoscon"
    kind = "hub"
    blurb = "Zigbee lights and plugs on a ConBee or RaspBee gateway"
    help = ("Enter the gateway's address (add :port if it isn't 80). In the Phoscon app, "
            "open Gateway → Advanced → Authenticate app, then press Link here.")
    fields = (Field("host", "Gateway address"),)
    press_hint = "Waiting for “Authenticate app” in Phoscon…"
    mdns_type = "_deconz._tcp.local."
    what = "the deCONZ gateway"


# ---------------------------------------------------------------- Zigbee2MQTT


class Zigbee2MQTT(Brand):
    id = "z2m"
    name = "Zigbee2MQTT"
    kind = "hub"
    group = "hubs"
    blurb = "Zigbee devices through your MQTT broker"
    help = "Enter the MQTT broker Zigbee2MQTT publishes to."
    fields = (Field("host", "Broker address"),
              Field("port", "Port", default="1883"),
              Field("username", "Username", optional=True),
              Field("password", "Password", "password", optional=True),
              Field("topic", "Base topic", default="zigbee2mqtt"))
    poll = 60
    needs = ("paho.mqtt.client",)

    def __init__(self, config, on_update=None):
        super().__init__(config, on_update)
        self.topic = (config.get("topic") or "zigbee2mqtt").strip("/")
        self.devices = {}      # friendly_name -> definition info
        self.state = {}        # friendly_name -> last state dict
        self.avail = {}
        self.got_list = threading.Event()
        self.client = None
        self.error = None

    def _connect(self):
        if self.client is not None:
            return
        import paho.mqtt.client as mqtt
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if self.config.get("username"):
            c.username_pw_set(self.config["username"], self.config.get("password") or None)
        connected = threading.Event()

        def on_connect(cl, _u, _f, rc, _p=None):
            if rc.is_failure:
                self.error = "The broker refused the login" if rc.value in (4, 5, 134, 135) \
                    else f"Broker said: {rc}"
            else:
                cl.subscribe(f"{self.topic}/#")
            connected.set()

        c.on_connect = on_connect
        c.on_message = self._message
        try:
            c.connect(self.config["host"].strip(), int(self.config.get("port") or 1883), 30)
        except Exception as e:
            raise LinkError(friendly(e, "the MQTT broker"))
        c.loop_start()
        if not connected.wait(8) or self.error:
            c.loop_stop()
            raise LinkError(self.error or "The MQTT broker didn't answer")
        self.client = c

    def _message(self, _c, _u, msg):
        t = msg.topic[len(self.topic) + 1:]
        try:
            data = json.loads(msg.payload or b"null")
        except ValueError:
            data = msg.payload.decode(errors="replace")
        if t == "bridge/devices":
            devs = {}
            for d in data or []:
                if d.get("type") == "Coordinator" or not d.get("definition"):
                    continue
                switches = []
                for e in d["definition"].get("exposes", []):
                    feats = e.get("features", []) if e.get("type") in ("switch", "light") else [e]
                    for f in feats:
                        p = f.get("property", "")
                        if p.startswith("state") and f.get("type") == "binary":
                            switches.append((p, e.get("type"), e.get("endpoint")))
                        elif p == "brightness":
                            devs.setdefault(d["friendly_name"], {})["bmax"] = f.get("value_max", 254)
                if switches:
                    devs.setdefault(d["friendly_name"], {}).update(
                        switches=switches, name=d["friendly_name"],
                        light=any(t == "light" for _, t, _ in switches))
            self.devices = devs
            self.got_list.set()
            for name in devs:
                if name not in self.state:
                    self.client.publish(f"{self.topic}/{name}/get", json.dumps({"state": ""}))
        elif t.endswith("/availability"):
            name = t[: -len("/availability")]
            v = data.get("state") if isinstance(data, dict) else data
            self.avail[name] = v == "online"
            self._push(name)
        elif t in self.devices and isinstance(data, dict):
            self.state.setdefault(t, {}).update(data)
            self._push(t)

    def _describe(self, name):
        info = self.devices[name]
        st = self.state.get(name, {})
        sw = info["switches"]
        online = self.avail.get(name, True)
        if len(sw) > 1:
            chans = [(p, (ep or p.replace("state_", "")).upper(), st.get(p) == "ON")
                     for p, _, ep in sw]
            return self.dev(name, info["name"], kind="switch", channels=chans, online=online)
        p = sw[0][0]
        return self.dev(name, info["name"], kind="light" if info.get("light") else "plug",
                        on=st.get(p) == "ON", online=online,
                        brightness=st.get("brightness") if "bmax" in info else None,
                        bright_range=(1, info.get("bmax", 254)))

    def _push(self, name):
        if name in self.devices:
            self.on_update(self._describe(name))

    def load(self):
        self._connect()
        if not self.got_list.wait(6):
            raise LinkError("No device list from Zigbee2MQTT — check the base topic")
        return [self._describe(n) for n in self.devices]

    def set(self, raw_id, values):
        self._connect()
        info = self.devices.get(raw_id, {})
        body = {}
        for code, v in values.items():
            if code == "on":
                body[info.get("switches", [("state",)])[0][0]] = "ON" if v else "OFF"
            elif code == "brightness":
                body["brightness"] = int(v)
            else:
                body[code] = "ON" if v else "OFF"
        self.client.publish(f"{self.topic}/{raw_id}/set", json.dumps(body))

    def close(self):
        if self.client:
            self.client.loop_stop()
            self.client.disconnect()
            self.client = None


# ---------------------------------------------------------------- IKEA DIRIGERA


class Dirigera(Brand):
    id = "dirigera"
    name = "IKEA DIRIGERA"
    kind = "hub"
    group = "hubs"
    blurb = "IKEA lights, plugs and blinds on a DIRIGERA hub"
    help = ("Home finds the hub on your network. After you press Link, press the "
            "action button on the bottom of the hub.")
    fields = (Field("host", "Hub address", optional=True),)
    press_hint = "Press the action button on the bottom of the hub now…"
    poll = 15

    @classmethod
    def link(cls, values):
        host = (values.get("host") or "").strip()
        if not host:
            found = mdns(["_ihsp._tcp.local."])
            if not found:
                raise LinkError("Couldn't find the DIRIGERA hub — enter its address")
            host = found[0]["host"]
        verifier = secrets.token_urlsafe(96)[:128]
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        url = f"https://{host}:8443/v1/oauth"
        r = http("GET", f"{url}/authorize", verify=False, params={
            "audience": "homesmart.local", "response_type": "code",
            "code_challenge": challenge, "code_challenge_method": "S256"})
        code = r["code"]

        def attempt():
            import requests
            t = requests.post(f"{url}/token", verify=False, timeout=6, data={
                "code": code, "name": socket.gethostname() or "home",
                "grant_type": "authorization_code", "code_verifier": verifier})
            return t.json().get("access_token") if t.ok else None

        token = _wait_for_button(attempt)
        if not token:
            raise LinkError("The button wasn't pressed in time — try again")
        return {"host": host, "token": token}

    def _req(self, method, path, **kw):
        return http(method, f"https://{self.config['host']}:8443/v1/{path}", verify=False,
                    headers={"Authorization": f"Bearer {self.config['token']}"}, **kw)

    def load(self):
        import urllib3
        urllib3.disable_warnings()
        out = []
        for d in self._req("GET", "devices"):
            a = d.get("attributes", {})
            if "isOn" not in a:
                continue
            t = d.get("deviceType") or d.get("type")
            kind = {"light": "light", "outlet": "plug", "airPurifier": "fan"}.get(t, "switch")
            out.append(self.dev(
                d["id"], a.get("customName") or a.get("model"), kind=kind, on=a["isOn"],
                online=d.get("isReachable", True), room=(d.get("room") or {}).get("name"),
                brightness=a.get("lightLevel") if "lightLevel" in a else None,
                bright_range=(1, 100)))
        return out

    def set(self, raw_id, values):
        attrs = {}
        if "on" in values:
            attrs["isOn"] = bool(values["on"])
        if "brightness" in values:
            attrs["lightLevel"] = max(1, min(100, int(values["brightness"])))
        for k, v in attrs.items():
            self._req("PATCH", f"devices/{raw_id}", json=[{"attributes": {k: v}}])


# ---------------------------------------------------------------- Home Assistant


class HomeAssistant(Brand):
    id = "homeassistant"
    name = "Home Assistant"
    kind = "hub"
    group = "hubs"
    blurb = "Everything your Home Assistant can switch"
    help = ("In Home Assistant, open your profile → Security → Long-lived access tokens "
            "→ Create token, and paste it here.")
    fields = (Field("url", "Address", default="http://homeassistant.local:8123"),
              Field("token", "Access token", "password"))
    poll = 10
    DOMAINS = {"light": "light", "switch": "switch", "fan": "fan", "input_boolean": "switch",
               "media_player": "tv", "humidifier": "climate", "climate": "climate"}

    @property
    def url(self):
        return base_url(self.config["url"], 8123)

    def _req(self, method, path, **kw):
        return http(method, f"{self.url}/api/{path}", auth_error="Home Assistant didn't "
                    "accept that token", headers={"Authorization": f"Bearer {self.config['token']}"},
                    **kw)

    @classmethod
    def link(cls, values):
        b = cls(values)
        try:
            b._req("GET", "")
        except LinkError:
            raise
        except Exception as e:
            raise LinkError(friendly(e, "Home Assistant"))
        return {"url": b.url, "token": values["token"].strip()}

    def _areas(self, ids):
        tpl = "{% for e in ids %}{{ e }}\t{{ area_name(e) or '' }}\n{% endfor %}"
        try:
            text = self._req("POST", "template", json={"template": tpl,
                                                       "variables": {"ids": ids}})
            return dict(line.split("\t", 1) for line in text.splitlines() if "\t" in line)
        except Exception:
            return {}

    def load(self):
        states = [s for s in self._req("GET", "states")
                  if s["entity_id"].split(".")[0] in self.DOMAINS]
        areas = self._areas([s["entity_id"] for s in states])
        out = []
        for s in states:
            eid, a = s["entity_id"], s.get("attributes", {})
            domain = eid.split(".")[0]
            kind = self.DOMAINS[domain]
            if domain == "switch" and a.get("device_class") == "outlet":
                kind = "plug"
            dimmable = domain == "light" and any(
                m != "onoff" for m in a.get("supported_color_modes", []) or [])
            bri = a.get("brightness")
            out.append(self.dev(
                eid, a.get("friendly_name") or eid, kind=kind,
                on=s["state"] not in ("off", "unavailable", "unknown", "standby", "idle"),
                online=s["state"] != "unavailable", room=areas.get(eid) or None,
                brightness=(bri or 0) if dimmable else None, bright_range=(1, 255)))
        return out

    def set(self, raw_id, values):
        domain = raw_id.split(".")[0]
        data = {"entity_id": raw_id}
        service = "turn_on" if values.get("on", True) else "turn_off"
        if "brightness" in values and domain == "light":
            data["brightness"] = int(values["brightness"])
            service = "turn_on"
        self._req("POST", f"services/{domain}/{service}", json=data)


# ---------------------------------------------------------------- Hubitat


class Hubitat(Brand):
    id = "hubitat"
    name = "Hubitat"
    kind = "hub"
    group = "hubs"
    blurb = "Devices shared through Hubitat's Maker API"
    help = ("In Hubitat, add the Maker API app, pick the devices to share, and copy "
            "the “Get All Devices” link (the local one). Paste it here.")
    fields = (Field("url", "“Get All Devices” link"),)
    poll = 15

    @classmethod
    def link(cls, values):
        u = urlparse(values.get("url", "").strip())
        token = parse_qs(u.query).get("access_token", [""])[0]
        parts = u.path.strip("/").split("/")
        if not (u.scheme and u.netloc and token and "api" in parts):
            raise LinkError("That doesn't look like a Maker API link")
        app = parts[parts.index("api") + 1]
        cfg = {"base": f"{u.scheme}://{u.netloc}/apps/api/{app}", "token": token}
        cls(cfg).load()
        return cfg

    def _get(self, path):
        sep = "&" if "?" in path else "?"
        try:
            return http("GET", f"{self.config['base']}/{path}{sep}access_token="
                        f"{self.config['token']}", auth_error="Hubitat refused the token")
        except LinkError:
            raise
        except Exception as e:
            raise LinkError(friendly(e, "the Hubitat hub"))

    def load(self):
        out = []
        for d in self._get("devices/all"):
            attrs = d.get("attributes", {})
            if isinstance(attrs, list):
                attrs = {a.get("name"): a.get("currentValue") for a in attrs}
            if "switch" not in attrs:
                continue
            caps = " ".join(c if isinstance(c, str) else str(c)
                            for c in d.get("capabilities", [])).lower()
            kind = ("light" if "light" in caps or "bulb" in caps or "colorcontrol" in caps
                    else "plug" if "outlet" in caps else "fan" if "fancontrol" in caps
                    else "switch")
            level = attrs.get("level")
            out.append(self.dev(
                d["id"], d.get("label") or d.get("name"), kind=kind,
                on=attrs.get("switch") == "on", room=d.get("room") or None,
                brightness=int(level) if level not in (None, "") else None,
                bright_range=(0, 100)))
        return out

    def set(self, raw_id, values):
        if "brightness" in values:
            self._get(f"devices/{raw_id}/setLevel/{int(values['brightness'])}")
        elif "on" in values:
            self._get(f"devices/{raw_id}/{'on' if values['on'] else 'off'}")


# ---------------------------------------------------------------- openHAB


class OpenHAB(Brand):
    id = "openhab"
    name = "openHAB"
    kind = "hub"
    group = "hubs"
    blurb = "Switch and Dimmer items from openHAB"
    help = ("Create an API token in openHAB under your profile (bottom left) → "
            "API Tokens, and paste it here.")
    fields = (Field("url", "Address", default="http://openhab.local:8080"),
              Field("token", "API token", "password", optional=True))
    poll = 10

    def _req(self, method, path, **kw):
        headers = kw.pop("headers", {})
        if self.config.get("token"):
            headers["Authorization"] = f"Bearer {self.config['token'].strip()}"
        try:
            return http(method, f"{base_url(self.config['url'], 8080)}/rest/{path}",
                        headers=headers, auth_error="openHAB didn't accept that token", **kw)
        except LinkError:
            raise
        except Exception as e:
            raise LinkError(friendly(e, "openHAB"))

    def load(self):
        out = []
        for it in self._req("GET", "items", params={"recursive": "false"}):
            t = it.get("type", "")
            if t not in ("Switch", "Dimmer", "Color"):
                continue
            state = it.get("state", "")
            online = state not in ("NULL", "UNDEF")
            bri = None
            if t in ("Dimmer", "Color"):
                try:
                    bri = int(float(state.split(",")[-1]))
                except ValueError:
                    bri = 0
                on = bool(bri)
            else:
                on = state == "ON"
            cat = (it.get("category") or "").lower()
            kind = ("light" if t != "Switch" or "light" in cat or "Lightbulb" in it.get("tags", [])
                    else "plug" if "poweroutlet" in cat else "fan" if "fan" in cat else "switch")
            out.append(self.dev(it["name"], it.get("label") or it["name"], kind=kind, on=on,
                                online=online, brightness=bri, bright_range=(0, 100)))
        return out

    def set(self, raw_id, values):
        if "brightness" in values:
            cmd = str(int(values["brightness"]))
        else:
            cmd = "ON" if values.get("on") else "OFF"
        self._req("POST", f"items/{quote(raw_id)}", data=cmd,
                  headers={"Content-Type": "text/plain"})


# ---------------------------------------------------------------- Domoticz


class Domoticz(Brand):
    id = "domoticz"
    name = "Domoticz"
    kind = "hub"
    group = "hubs"
    blurb = "Lights and switches from Domoticz"
    help = "Enter Domoticz's address, and its username and password if it has one."
    fields = (Field("url", "Address", default="http://domoticz.local:8080"),
              Field("username", "Username", optional=True),
              Field("password", "Password", "password", optional=True))
    poll = 10

    def _cmd(self, **params):
        auth = ((self.config["username"], self.config.get("password", ""))
                if self.config.get("username") else None)
        try:
            r = http("GET", f"{base_url(self.config['url'], 8080)}/json.htm", params=params,
                     auth=auth, auth_error="Domoticz didn't accept that login")
        except LinkError:
            raise
        except Exception as e:
            raise LinkError(friendly(e, "Domoticz"))
        if isinstance(r, dict) and r.get("status") not in (None, "OK"):
            raise LinkError(r.get("message") or r.get("status"))
        return r

    def load(self):
        try:
            r = self._cmd(type="command", param="getdevices", filter="light", used="true")
        except LinkError:
            r = self._cmd(type="devices", filter="light", used="true")
        out = []
        for d in r.get("result", []):
            st = d.get("Status", "")
            dimmer = d.get("SwitchType") == "Dimmer" or d.get("HaveDimmer") and \
                d.get("SwitchType") not in ("On/Off",)
            level = d.get("Level") if dimmer else None
            if dimmer and d.get("MaxDimLevel"):
                level = round(100 * (level or 0) / d["MaxDimLevel"])
            name = d.get("Name", "")
            kind = "light" if dimmer or "light" in name.lower() or "lamp" in name.lower() \
                else "switch"
            out.append(self.dev(d["idx"], name, kind=kind,
                                on=st not in ("Off", "Closed") and not st.startswith("Off"),
                                online=not d.get("HaveTimeout"), brightness=level,
                                bright_range=(0, 100)))
        return out

    def set(self, raw_id, values):
        if "brightness" in values:
            self._cmd(type="command", param="switchlight", idx=raw_id,
                      switchcmd="Set Level", level=int(values["brightness"]))
        elif "on" in values:
            self._cmd(type="command", param="switchlight", idx=raw_id,
                      switchcmd="On" if values["on"] else "Off")


BRANDS = [Hue, HomeAssistant, Dirigera, Zigbee2MQTT, Deconz, Hubitat, OpenHAB, Domoticz]
