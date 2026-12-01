"""Home: turn Tuya / Smart Life devices on and off."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

import home_core as core  # noqa: E402
import home_kasa  # noqa: E402

HERE = os.path.dirname(os.path.realpath(__file__))

CSS = """
.tile { padding: 14px 14px 12px; border-radius: 18px; }
.tile .tile-name { font-weight: 700; }
.tile .tile-state { font-size: 0.9em; opacity: 0.65; }
.tile.on { background-color: @accent_bg_color; color: @accent_fg_color; }
.tile.on.light { background-color: #f6d32d; color: rgba(0, 0, 0, 0.82); }
.tile.on:hover { background-image: image(alpha(currentColor, 0.08)); }
.tile.on .tile-state { opacity: 0.85; }
.tile.offline { opacity: 0.5; }
.tile .tile-icon { opacity: 0.8; }
.tile.on .tile-icon { opacity: 1; }
.room-title { font-weight: 700; font-size: 1.1em; margin: 18px 4px 8px; }
.qr-card { background: white; border-radius: 16px; padding: 18px; }
"""

USER_CODE_HELP = ("In the Smart Life app, go to Me → Settings (gear) → "
                  "Account and Security → User Code.")


def idle(fn, *args):
    GLib.idle_add(lambda: (fn(*args), False)[1])


def remote_label(key):
    import re
    nice = {"Volume+": "Vol +", "Volume-": "Vol −", "Channel+": "Ch +",
            "Channel-": "Ch −", "NegativeIon": "Ion", "PowerOn": "On",
            "PowerOff": "Off", "Previous": "Prev"}
    return nice.get(key) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key)


class Tile(Gtk.Button):
    def __init__(self, win, dev_id, code=None):
        super().__init__(css_classes=["card", "tile"], hexpand=True)
        self.win, self.dev_id, self.code = win, dev_id, code
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.icon = Gtk.Image(pixel_size=26, halign=Gtk.Align.START,
                              css_classes=["tile-icon"], margin_bottom=14)
        self.name = Gtk.Label(xalign=0, css_classes=["tile-name"], wrap=True,
                              lines=2, ellipsize=Pango.EllipsizeMode.END,
                              max_width_chars=14, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.state = Gtk.Label(xalign=0, css_classes=["tile-state"],
                               ellipsize=Pango.EllipsizeMode.END)
        for w in (self.icon, self.name, self.state):
            box.append(w)
        self.set_child(box)
        self.set_size_request(150, 110)
        self.connect("clicked", lambda *_: win.on_tile_clicked(self))
        press = Gtk.GestureClick(button=3)
        press.connect("pressed", lambda *_: win.on_tile_menu(self))
        self.add_controller(press)
        hold = Gtk.GestureLongPress()
        hold.connect("pressed", lambda *_: win.on_tile_menu(self))
        self.add_controller(hold)

    def update(self, d):
        st = d["status"]
        control = next((c for c in d["controls"] if c["code"] == self.code), None)
        on = bool(st.get(self.code)) if self.code else False
        is_light = d["kind"] == "light" or self.code in ("light", "switch_led")
        self.icon.set_from_icon_name(core.ICONS["light"] if is_light else d["icon"])
        self.name.set_label(d["name"])
        sub = control["label"] if control and control["label"] else ""
        if not d["online"]:
            state = "Offline"
        elif self.code:
            state = "On" if on else "Off"
            if self.code == "power_go":
                state = "Cleaning" if on else "Docked"
            if on and d.get("bright") and self.code in ("switch_led", "switch", "on"):
                b = d["bright"]
                v = st.get(b["code"])
                if isinstance(v, (int, float)) and b["max"] > b["min"]:
                    pct = round(100 * (v - b["min"]) / (b["max"] - b["min"]))
                    state = f"{max(1, pct)}%"
        else:
            state = core.reading(d) or ("Remote" if d.get("remote") else
                                        "IR hub" if d["kind"] == "hub" else
                                        "Tap to open" if d.get("curtain") else "")
        self.state.set_label(f"{sub} · {state}" if sub and state else sub or state)
        for cls, want in (("on", on and d["online"]), ("offline", not d["online"]),
                          ("light", is_light)):
            (self.add_css_class if want else self.remove_css_class)(cls)
        self.set_tooltip_text(d["name"] + (f" — {sub}" if sub else ""))


class HomeWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Home", default_width=760,
                         default_height=600)
        self.set_size_request(360, 400)
        self.pool = ThreadPoolExecutor(4)
        self.cloud = None
        self.devices = {}       # id -> dict
        self.scenes = []
        self.tiles = {}         # id -> [Tile]
        self.login = None
        self.poll_id = 0
        self.layout_key = None
        self.kasa = None

        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title="Home")
        header.set_title_widget(self.title)
        self.refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic",
                                      tooltip_text="Refresh (Ctrl+R)",
                                      action_name="win.refresh")
        header.pack_start(self.refresh_btn)
        menu = Gio.Menu()
        menu.append("Sign Out", "win.sign-out")
        menu.append("About Home", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Menu", primary=True))
        view.add_top_bar(header)
        self.banner = Adw.Banner(button_label="Sign In")
        self.banner.connect("button-clicked", lambda *_: self.kasa_login_dialog())
        view.add_top_bar(self.banner)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        view.set_content(self.stack)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        for name, fn in (("refresh", self.refresh), ("sign-out", self.sign_out)):
            a = Gio.SimpleAction(name=name)
            a.connect("activate", lambda *_, f=fn: f())
            self.add_action(a)
        app.set_accels_for_action("win.refresh", ["<Ctrl>r", "F5"])

        self._build_pages()
        self.connect("close-request", self.on_close)
        self.start()

    # ------------------------------------------------------------ pages

    def _page(self, name, child):
        self.stack.add_named(child, name)

    def _build_pages(self):
        # One-time setup of the Tuya library.
        self.setup_btn = Gtk.Button(label="Set Up", halign=Gtk.Align.CENTER,
                                    css_classes=["pill", "suggested-action"])
        self.setup_btn.connect("clicked", lambda *_: self.install_runtime())
        self.setup_page = Adw.StatusPage(
            icon_name="home-light-symbolic", title="One-time setup",
            description="Home needs Tuya's sign-in library (about 15 MB).",
            child=self.setup_btn)
        self._page("setup", self.setup_page)

        # Sign in: user code.
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        lst = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        self.code_row = Adw.EntryRow(title="User Code")
        self.code_row.connect("entry-activated", lambda *_: self.begin_login())
        self.code_row.connect("changed", lambda r: self.continue_btn.set_sensitive(
            bool(r.get_text().strip())))
        lst.append(self.code_row)
        box.append(lst)
        self.continue_btn = Gtk.Button(label="Continue", halign=Gtk.Align.CENTER,
                                       sensitive=False,
                                       css_classes=["pill", "suggested-action"])
        self.continue_btn.connect("clicked", lambda *_: self.begin_login())
        box.append(self.continue_btn)
        clamp = Adw.Clamp(maximum_size=360, child=box)
        self._page("signin", Adw.StatusPage(
            icon_name="home-light-symbolic", title="Connect Smart Life",
            description=USER_CODE_HELP, child=clamp))

        # Sign in: QR code.
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                      halign=Gtk.Align.CENTER)
        self.qr = Gtk.DrawingArea(content_width=220, content_height=220)
        self.qr.set_draw_func(self._draw_qr)
        self.qr_matrix = None
        box.append(Gtk.Frame(child=self.qr, css_classes=["qr-card"],
                             halign=Gtk.Align.CENTER))
        back = Gtk.Button(label="Back", halign=Gtk.Align.CENTER, css_classes=["pill"])
        back.connect("clicked", lambda *_: self.show_signin())
        box.append(back)
        self._page("qr", Adw.StatusPage(
            title="Scan with Smart Life",
            description="In the Smart Life app, tap the scan icon at the top "
                        "right of the Home tab, scan this code and confirm.",
            child=box))

        self._page("loading", Adw.Spinner(halign=Gtk.Align.CENTER,
                                          valign=Gtk.Align.CENTER,
                                          width_request=32, height_request=32))

        retry = Gtk.Button(label="Try Again", halign=Gtk.Align.CENTER, css_classes=["pill"])
        retry.connect("clicked", lambda *_: self.refresh())
        self.error_page = Adw.StatusPage(icon_name="network-offline-symbolic",
                                         title="Couldn't reach Tuya", child=retry)
        self._page("error", self.error_page)

        self.empty_page = Adw.StatusPage(
            icon_name="home-device-symbolic", title="No devices",
            description="Devices you add in the Smart Life app show up here.")
        self._page("empty", self.empty_page)

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                               margin_top=6, margin_bottom=24, margin_start=16,
                               margin_end=16)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                      child=Adw.Clamp(maximum_size=1000,
                                                      child=self.content))
        self._page("devices", scroller)

    def show(self, name):
        self.page = name
        self.stack.set_visible_child_name(name)
        signed_in = name in ("devices", "loading", "error", "empty")
        self.refresh_btn.set_visible(signed_in)
        self.lookup_action("sign-out").set_enabled(self.cloud is not None)
        if name != "qr":
            self._stop_poll()

    # ------------------------------------------------------------ startup

    def start(self):
        if not core.runtime_ready():
            self.show("setup")
            return
        if home_kasa.available():
            self.kasa = home_kasa.Kasa(
                on_update=lambda d: idle(self.on_device_update, d),
                on_login_needed=lambda hosts: idle(self.on_kasa_login_needed, hosts))
            self.kasa.refresh()
            GLib.timeout_add_seconds(15, self._kasa_poll)
        auth = core.load_auth()
        if not auth:
            self.show_signin()
            return
        self.connect_cloud(auth)
        cache = core.load_cache()
        if cache.get("devices"):
            self.set_devices(cache["devices"], cache.get("scenes", []))
        else:
            self.show("loading")
        self.refresh()

    def connect_cloud(self, auth):
        self.cloud = core.Cloud(auth, on_update=lambda d: idle(self.on_device_update, d))

    def install_runtime(self):
        self.setup_btn.set_sensitive(False)
        self.setup_btn.set_child(Adw.Spinner())
        steps = core.runtime_install_argv()

        def run(i=0):
            if i == len(steps):
                # Restart inside the new runtime.
                self.get_application().restart = True
                self.get_application().quit()
                return
            proc = Gio.Subprocess.new(steps[i], Gio.SubprocessFlags.STDERR_PIPE)
            proc.communicate_utf8_async(None, None, done, i)

        def done(proc, res, i):
            try:
                _, _, err = proc.communicate_utf8_finish(res)
            except GLib.Error as e:
                err = e.message
            if proc.get_successful():
                run(i + 1)
            else:
                self.setup_btn.set_child(None)
                self.setup_btn.set_label("Try Again")
                self.setup_btn.set_sensitive(True)
                lines = (err or "").strip().splitlines()
                self.setup_page.set_description(
                    "Setup failed. Check your connection and try again."
                    + ("\n" + lines[-1] if lines else ""))

        run()

    # ------------------------------------------------------------ sign in

    def show_signin(self):
        self.login = None
        self.show("signin")
        self.code_row.grab_focus()

    def begin_login(self):
        code = self.code_row.get_text().strip()
        if not code:
            return
        self.continue_btn.set_sensitive(False)

        def work():
            login = core.QRLogin(code)
            text = login.start()
            return login, core.qr_matrix(text)

        def done(fut):
            self.continue_btn.set_sensitive(True)
            try:
                self.login, self.qr_matrix = fut.result()
            except Exception as e:
                self.toast(str(e) or "Couldn't start sign-in")
                return
            self.qr.queue_draw()
            self.show("qr")
            self._stop_poll()
            self.poll_id = GLib.timeout_add_seconds(2, self._poll_login)

        self.pool.submit(work).add_done_callback(lambda f: idle(done, f))

    def _stop_poll(self):
        if self.poll_id:
            GLib.source_remove(self.poll_id)
            self.poll_id = 0

    def _poll_login(self):
        login = self.login
        if login is None or getattr(self, "_polling", False):
            return bool(login)
        self._polling = True

        def done(fut):
            self._polling = False
            try:
                auth = fut.result()
            except Exception:
                return
            if auth and self.login is login:
                self._stop_poll()
                self.login = None
                core.save_auth(auth)
                self.connect_cloud(auth)
                self.show("loading")
                self.refresh()

        self.pool.submit(login.poll).add_done_callback(lambda f: idle(done, f))
        return True

    def _draw_qr(self, area, cr, w, h):
        m = self.qr_matrix
        if not m:
            return
        n = len(m)
        cell = min(w, h) // n
        ox, oy = (w - cell * n) // 2, (h - cell * n) // 2
        cr.set_source_rgb(0, 0, 0)
        for y, row in enumerate(m):
            for x, v in enumerate(row):
                if v:
                    cr.rectangle(ox + x * cell, oy + y * cell, cell, cell)
        cr.fill()

    def sign_out(self):
        cloud, self.cloud = self.cloud, None
        if cloud:
            self.pool.submit(cloud.sign_out)
        core.clear_auth()
        self.devices, self.tiles, self.layout_key = {}, {}, None
        self.title.set_subtitle("")
        self.code_row.set_text("")
        self.show_signin()

    # ------------------------------------------------------------ devices

    def refresh(self):
        if self.kasa:
            self.kasa.refresh()
        if not self.cloud:
            return
        cloud = self.cloud
        self.refresh_btn.set_sensitive(False)
        if not self.devices:
            self.show("loading")

        def work():
            devices, scenes = cloud.load()
            core.save_cache(devices, scenes)
            try:
                cloud.listen()
            except Exception:
                pass
            return devices, scenes

        def done(fut):
            self.refresh_btn.set_sensitive(True)
            if cloud is not self.cloud:
                return
            try:
                devices, scenes = fut.result()
            except core.SignedOut:
                self.sign_out()
                self.toast("Signed out — please connect again")
                return
            except Exception as e:
                if self.devices:
                    self.toast(f"Couldn't refresh: {e}")
                else:
                    self.error_page.set_description(str(e))
                    self.show("error")
                return
            self.set_devices(devices, scenes)

        self.pool.submit(work).add_done_callback(lambda f: idle(done, f))

    def set_devices(self, devices, scenes):
        kept = {k: d for k, d in self.devices.items() if d.get("source") == "kasa"}
        self.devices = {d["id"]: d for d in devices if d.get("source") != "kasa"}
        self.devices.update(kept)
        self.scenes = scenes
        self.render()

    def _layout_key(self):
        return (tuple((s["id"], s["name"]) for s in self.scenes),
                tuple(sorted((d["id"], d["name"], d["room"], d.get("home"), d["kind"],
                              tuple(c["code"] for c in d["controls"]))
                             for d in self.devices.values())))

    def render(self):
        if getattr(self, "page", None) in ("setup", "signin", "qr"):
            return
        if not self.devices:
            self.show("empty")
            self.update_title()
            return
        key = self._layout_key()
        if key != self.layout_key:
            self.layout_key = key
            self._build_layout()
        for dev_id in self.devices:
            self._update_tiles(dev_id)
        self.show("devices")
        self.update_title()

    def _build_layout(self):
        while (child := self.content.get_first_child()):
            self.content.remove(child)
        self.tiles = {}

        if self.scenes:
            self.content.append(Gtk.Label(label="Scenes", xalign=0,
                                          css_classes=["room-title"]))
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                               column_spacing=8, row_spacing=8,
                               max_children_per_line=20)
            for s in sorted(self.scenes, key=lambda s: s["name"].lower()):
                b = Gtk.Button(label=s["name"], css_classes=["pill"])
                b.connect("clicked", lambda _b, s=s: self.run_scene(s))
                flow.append(b)
            self._unfocus_children(flow)
            self.content.append(flow)

        groups = {}
        for d in self.devices.values():
            room = d["room"] or "Other"
            if d.get("home"):
                room = f"{d['home']} · {room}"
            groups.setdefault(room, []).append(d)
        order = sorted(groups, key=lambda r: (r == "Other",
                                              min(d.get("room_order", 999) for d in groups[r]),
                                              r.lower()))
        show_titles = len(groups) > 1 or self.scenes
        for room in order:
            if show_titles:
                self.content.append(Gtk.Label(label=room if len(groups) > 1 else "Devices",
                                              xalign=0, css_classes=["room-title"]))
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                               column_spacing=12, row_spacing=12,
                               min_children_per_line=2, max_children_per_line=6)
            devs = sorted(groups[room], key=lambda d: (
                not d["online"], not (d["controls"] or d.get("remote")), d["name"].lower()))
            for d in devs:
                for code in [c["code"] for c in d["controls"]] or [None]:
                    t = Tile(self, d["id"], code)
                    self.tiles.setdefault(d["id"], []).append(t)
                    flow.append(t)
            self._unfocus_children(flow)
            self.content.append(flow)

    @staticmethod
    def _unfocus_children(flow):
        child = flow.get_first_child()
        while child:
            child.set_focusable(False)
            child = child.get_next_sibling()

    def _update_tiles(self, dev_id):
        d = self.devices.get(dev_id)
        for t in self.tiles.get(dev_id, []):
            t.update(d)

    def update_title(self):
        on = sum(1 for d in self.devices.values() if d["online"]
                 for c in d["controls"] if d["status"].get(c["code"]))
        self.title.set_subtitle(f"{on} on" if on else ("All off" if self.devices else ""))

    def on_device_update(self, d):
        if d.get("removed"):
            self.devices.pop(d["id"], None)
            self.render()
            return
        old = self.devices.get(d["id"])
        if old:
            d["room_order"] = old.get("room_order", 999)
            d["room"] = d["room"] or old["room"]
        self.devices[d["id"]] = d
        if self._layout_key() != self.layout_key:
            self.render()
        else:
            self._update_tiles(d["id"])
            self.update_title()

    # ------------------------------------------------------------ actions

    def on_tile_clicked(self, tile):
        d = self.devices.get(tile.dev_id)
        if not d:
            return
        if not d["online"]:
            self.toast(f"{d['name']} is offline")
            return
        if tile.code:
            self.send(d, {tile.code: not bool(d["status"].get(tile.code))})
        elif d.get("curtain") or d.get("remote"):
            self.on_tile_menu(tile)

    def send(self, d, values):
        kasa = d.get("source") == "kasa"
        target = self.kasa if kasa else self.cloud
        if not target:
            return
        before = {c: d["status"].get(c) for c in values}
        d["status"].update(values)
        self._update_tiles(d["id"])
        self.update_title()

        def done(fut):
            try:
                fut.result()
            except Exception as e:
                for c, v in before.items():
                    if d["status"].get(c) == values[c]:
                        d["status"][c] = v
                self._update_tiles(d["id"])
                self.update_title()
                if isinstance(e, core.SignedOut):
                    self.sign_out()
                    self.toast("Signed out — please connect again")
                else:
                    self.toast(f"Couldn't change {d['name']}: {e}")

        self.pool.submit(target.set_many, d["id"], values).add_done_callback(
            lambda f: idle(done, f))

    def on_tile_menu(self, tile):
        d = self.devices.get(tile.dev_id)
        if not d or not d["online"]:
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                      margin_top=8, margin_bottom=8, margin_start=8, margin_end=8)
        pop = Gtk.Popover(child=box)
        if d.get("curtain"):
            row = Gtk.Box(spacing=6, css_classes=["linked"])
            rng = d["curtain"]["range"]
            for value, icon, tip in (("open", "go-up-symbolic", "Open"),
                                     ("stop", "media-playback-pause-symbolic", "Stop"),
                                     ("close", "go-down-symbolic", "Close")):
                if value not in rng:
                    continue
                b = Gtk.Button(icon_name=icon, tooltip_text=tip)
                b.connect("clicked", lambda _b, v=value: (
                    self.send(d, {"control": v}), pop.popdown()))
                row.append(b)
            box.append(row)
        elif d.get("remote"):
            grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                               min_children_per_line=3, max_children_per_line=4,
                               column_spacing=6, row_spacing=6)
            for key in d["remote"]:
                b = Gtk.Button(label=remote_label(key))
                b.connect("clicked", lambda _b, k=key: self.press(d, k))
                grid.append(b)
            self._unfocus_children(grid)
            box.append(grid)
        elif d.get("actions") and tile.code == d["controls"][0]["code"]:
            for act in d["actions"]:
                b = Gtk.Button(label=act["label"], css_classes=["flat"])
                b.connect("clicked", lambda _b, a=act: (
                    self.send(d, dict(a["values"])), pop.popdown()))
                box.append(b)
        elif d.get("bright") and tile.code in ("switch_led", "switch", "on"):
            b = d["bright"]
            box.append(Gtk.Label(label="Brightness", xalign=0, css_classes=["heading"]))
            cur = d["status"].get(b["code"], b["max"])
            span = max(1, b["max"] - b["min"])
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 100, 1)
            scale.set_size_request(220, -1)
            scale.set_draw_value(False)
            scale.set_value(max(1, round(100 * (cur - b["min"]) / span)))
            pending = {"id": 0}

            def changed(s):
                if pending["id"]:
                    GLib.source_remove(pending["id"])

                def fire():
                    pending["id"] = 0
                    v = b["min"] + round(span * s.get_value() / 100)
                    self.send(d, {tile.code: True, b["code"]: int(v)})
                    return False
                pending["id"] = GLib.timeout_add(350, fire)

            scale.connect("value-changed", changed)
            box.append(scale)
        else:
            return
        pop.set_parent(tile)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        pop.popup()

    def press(self, d, key):
        """IR remote button: stateless, so no optimistic update."""
        if not self.cloud:
            return
        cloud = self.cloud

        def done(fut):
            try:
                fut.result()
            except Exception as e:
                self.toast(f"Couldn't send {remote_label(key)}: {e}")

        self.pool.submit(cloud.set, d["id"], key, key).add_done_callback(
            lambda f: idle(done, f))

    def run_scene(self, s):
        if not self.cloud:
            return
        cloud = self.cloud

        def done(fut):
            try:
                fut.result()
                self.toast(f"Ran {s['name']}")
            except Exception as e:
                self.toast(f"Couldn't run {s['name']}: {e}")

        self.pool.submit(cloud.run_scene, s["home_id"], s["id"]).add_done_callback(
            lambda f: idle(done, f))

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=3))

    def _kasa_poll(self):
        if self.kasa and self.get_visible() and self.stack.get_visible_child_name() == "devices":
            self.kasa.poll()
        return True

    def on_kasa_login_needed(self, hosts):
        n = len(hosts)
        self.banner.set_title(f"Found {n} Kasa device{'s' if n > 1 else ''} — "
                              "sign in with your Kasa account to control "
                              f"{'them' if n > 1 else 'it'}")
        self.banner.set_revealed(True)

    def kasa_login_dialog(self):
        lst = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        email = Adw.EntryRow(title="Email")
        password = Adw.PasswordEntryRow(title="Password")
        lst.append(email)
        lst.append(password)
        dlg = Adw.AlertDialog(
            heading="Kasa Sign In",
            body="Your Kasa (TP-Link) account. It's only used on your network to "
                 "unlock the plug; Home keeps a key derived from it, not your password.",
            extra_child=lst, default_response="signin", close_response="cancel")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("signin", "Sign In")
        dlg.set_response_appearance("signin", Adw.ResponseAppearance.SUGGESTED)
        password.connect("entry-activated", lambda *_: dlg.response("signin"))

        def on_response(_d, resp):
            if resp != "signin":
                return
            fut = self.kasa.login(email.get_text(), password.get_text())
            self.banner.set_button_label(None)

            def done(f):
                self.banner.set_button_label("Sign In")
                try:
                    n = f.result()
                except Exception as e:
                    self.toast(str(e))
                    return
                self.banner.set_revealed(False)
                self.toast(f"Connected {n} Kasa device{'s' if n > 1 else ''}")

            fut.add_done_callback(lambda f: idle(done, f))

        dlg.connect("response", on_response)
        dlg.present(self)
        email.grab_focus()

    def on_close(self, *_):
        if self.cloud:
            self.cloud.stop()
        return False


class HomeApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=core.APP_ID,
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.restart = False
        self.window = None
        GLib.set_application_name("Home")

    def do_startup(self):
        Adw.Application.do_startup(self)
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(
            os.path.join(HERE, "icons"))
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        about = Gio.SimpleAction(name="about")
        about.connect("activate", lambda *_: Adw.AboutDialog(
            application_name="Home", application_icon=core.APP_ID,
            version=core.VERSION, developer_name="voidrlm",
            comments="Turn your Tuya and Smart Life devices on and off.",
            website="https://github.com/voidrlm/home",
            license_type=Gtk.License.MIT_X11).present(self.window))
        self.add_action(about)
        self.set_accels_for_action("window.close", ["<Ctrl>w", "<Ctrl>q"])

    def do_activate(self):
        if self.window is None or self.window not in self.get_windows():
            self.window = HomeWindow(self)
        self.window.present()


def main():
    app = HomeApp()
    status = app.run(sys.argv)
    if app.restart:
        launcher = os.path.join(HERE, "home")
        os.execv(launcher, [launcher])
    sys.stdout.flush()
    os._exit(status)


if __name__ == "__main__":
    main()
