"""Home: turn smart plugs, lights and switches on and off, across brands."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

import home_core as core  # noqa: E402
import brands  # noqa: E402
import home_kasa  # noqa: E402
import home_settings  # noqa: E402

HERE = os.path.dirname(os.path.realpath(__file__))


def is_tuya(d):
    return d.get("source") in (None, "tuya")

CSS = """
.tile { padding: 8px 48px 8px 8px; border-radius: 14px;
        transition: background-color 220ms ease, color 220ms ease, box-shadow 160ms ease; }
.tile .tile-name { font-weight: 700; }
.tile .tile-icon { min-width: 34px; min-height: 34px; border-radius: 10px;
                   background-color: alpha(currentColor, 0.07);
                   transition: background-color 220ms ease; }
.tile.on .tile-icon { background-color: alpha(currentColor, 0.14); }
.tile.on.light { background-image: linear-gradient(160deg, #f9e06b, #f6d32d 55%, #f5c211); }
.tile-wrap.dragging { opacity: 0.3; }
.tile-wrap.drop-here .tile { box-shadow: 0 0 0 2px @accent_color; }
.room-flow { border-radius: 22px; transition: background-color 160ms ease; }
.room-flow.drop-here { background-color: alpha(@accent_bg_color, 0.08); }
.room-head { margin: 12px 4px 6px; }
.room-head.drop-here .room-title { color: @accent_color; }
.room-count { font-size: 0.9em; opacity: 0.55; font-feature-settings: "tnum"; }
.room-off { font-size: 0.9em; padding: 2px 10px; min-height: 26px; }
.room-head .group-icon { opacity: 0.55; }
.group-empty { padding: 14px; border-radius: 14px; opacity: 0.6;
               border: 2px dashed alpha(currentColor, 0.18); }
.group-empty.drop-here { opacity: 1; border-color: @accent_color; color: @accent_color;
                         background-color: alpha(@accent_bg_color, 0.08); }
.tile .tile-state { font-size: 0.85em; opacity: 0.65; }
.tile.on { background-color: @accent_bg_color; color: @accent_fg_color; }
.tile.on.light { background-color: #f6d32d; color: rgba(0, 0, 0, 0.82); }
.tile.on:hover { background-image: image(alpha(currentColor, 0.08)); }
.tile.on.light:hover { background-image: image(alpha(black, 0.04)),
    linear-gradient(160deg, #f9e06b, #f6d32d 55%, #f5c211); }
.tile.on .tile-state { opacity: 0.85; }
.tile-wrap.offline { opacity: 0.5; }
.tile-power { min-width: 30px; min-height: 30px; padding: 0;
              background-color: alpha(currentColor, 0.1); }
.tile-power:hover { background-color: alpha(currentColor, 0.16); }
.tile-power.on { background-color: @accent_fg_color; color: @accent_bg_color; }
.tile-power.on.light { background-color: rgba(0, 0, 0, 0.78); color: #f6d32d; }
.tile-power.on:hover { opacity: 0.9; }
.tile-power:disabled { background-color: alpha(currentColor, 0.06); }
.room-title { font-weight: 700; font-size: 1.1em; }
.qr-card { background: white; border-radius: 16px; padding: 18px; }
"""


def idle(fn, *args):
    GLib.idle_add(lambda: (fn(*args), False)[1])


def remote_label(key):
    import re
    nice = {"Volume+": "Vol +", "Volume-": "Vol −", "Channel+": "Ch +",
            "Channel-": "Ch −", "NegativeIon": "Ion", "PowerOn": "On",
            "PowerOff": "Off", "Previous": "Prev"}
    return nice.get(key) or re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key)


class Tile(Gtk.Overlay):
    """A device card, with a round power button in its top-right corner."""

    def __init__(self, win, dev_id, code=None, room=None):
        super().__init__(css_classes=["tile-wrap"], hexpand=True)
        self.win, self.dev_id, self.code, self.room = win, dev_id, code, room
        self.key = card_key(dev_id, code)
        self.card = Gtk.Button(css_classes=["card", "tile"], hexpand=True)
        # One short row: icon, then name over state; the power button sits on the right.
        box = Gtk.Box(spacing=10)
        self.icon = Gtk.Image(pixel_size=18, valign=Gtk.Align.CENTER, css_classes=["tile-icon"])
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        self.name = Gtk.Label(xalign=0, css_classes=["tile-name"],
                              ellipsize=Pango.EllipsizeMode.END, max_width_chars=14)
        self.state = Gtk.Label(xalign=0, css_classes=["tile-state"],
                               ellipsize=Pango.EllipsizeMode.END)
        text.append(self.name)
        text.append(self.state)
        box.append(self.icon)
        box.append(text)
        self.card.set_child(box)
        self.card.set_size_request(180, -1)
        self.card.connect("clicked", lambda *_: win.on_tile_clicked(self))
        self.set_child(self.card)

        self.power = Gtk.Button(icon_name="system-shutdown-symbolic",
                                css_classes=["circular", "tile-power"],
                                halign=Gtk.Align.END, valign=Gtk.Align.CENTER,
                                margin_end=10, visible=False)
        self.power.connect("clicked", lambda *_: win.on_power_clicked(self))
        self.add_overlay(self.power)

        press = Gtk.GestureClick(button=3)
        press.connect("pressed", lambda *_: win.on_tile_menu(self))
        self.add_controller(press)
        hold = Gtk.GestureLongPress()
        hold.connect("pressed", lambda *_: win.on_tile_menu(self))
        self.add_controller(hold)

        # Drag a card onto another card to take its place, or onto a room.
        drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE,
                              propagation_phase=Gtk.PropagationPhase.CAPTURE)
        drag.connect("prepare", self._drag_prepare)
        drag.connect("drag-begin", lambda *_: self.add_css_class("dragging"))
        drag.connect("drag-end", lambda *_: self.remove_css_class("dragging"))
        self.add_controller(drag)
        win.drop_target(self, lambda key: win.move_card(key, self.room, self.key))

    def _drag_prepare(self, src, x, y):
        # A still image, so the icon doesn't fade with the card being dragged.
        src.set_icon(Gtk.WidgetPaintable(widget=self.card).get_current_image(),
                     int(x), int(y))
        return Gdk.ContentProvider.new_for_value(self.key)

    def update(self, d):
        st = d["status"]
        control = next((c for c in d["controls"] if c["code"] == self.code), None)
        on = bool(st.get(self.code)) if self.code else False
        is_light = d["kind"] == "light" or self.code in ("light", "switch_led")
        self.icon.set_from_icon_name(core.ICONS["light"] if is_light else d["icon"])
        self.name.set_label(d["name"])
        sub = control["label"] if control and control["label"] else ""
        if not d["online"]:
            state = d.get("offline_reason") or "Offline"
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
        live = on and d["online"]
        for w in (self.card, self.power):
            for cls, want in (("on", live), ("light", is_light)):
                (w.add_css_class if want else w.remove_css_class)(cls)
        for cls, want in (("offline", not d["online"]),):
            (self.add_css_class if want else self.remove_css_class)(cls)
        self.card.set_tooltip_text(d["name"] + (f" — {sub}" if sub else ""))

        key = power_key(d, self.win.ir_power.get(d["id"])) if not self.code else None
        self.power.set_visible(bool(self.code or key))
        self.power.set_sensitive(d["online"])
        if self.code == "power_go":
            tip = "Stop cleaning" if on else "Start cleaning"
        elif self.code:
            tip = "Turn off" if on else "Turn on"
        else:
            tip = {"PowerOn": "Turn on", "PowerOff": "Turn off"}.get(key, "Power")
        self.power.set_tooltip_text(tip)


def card_key(dev_id, code):
    return f"{dev_id}#{code or ''}"


GROUP = "group:"


def is_group_key(room):
    return isinstance(room, str) and room.startswith(GROUP)


def room_of(d):
    room = d["room"] or "Other"
    return f"{d['home']} · {room}" if d.get("home") else room


def power_key(d, last=None):
    """The IR key the power button sends. Remotes with separate On and Off
    keys alternate, starting with On."""
    keys = d.get("remote") or []
    if "Power" in keys:
        return "Power"
    if "PowerOn" in keys and "PowerOff" in keys:
        return "PowerOff" if last == "PowerOn" else "PowerOn"
    return next((k for k in ("PowerOn", "PowerOff") if k in keys), None)


class HomeWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Home", default_width=760,
                         default_height=600)
        self.set_size_request(360, 400)
        self.pool = ThreadPoolExecutor(4)
        self.cloud = None
        self.kasa = None
        self.brands = {}        # brand id -> Brand
        self.vpn_warned = set()
        self.brand_busy = set()
        self.brand_due = {}     # brand id -> monotonic time of next refresh
        self.brand_pool = ThreadPoolExecutor(8)
        self.settings = None
        self.devices = {}       # id -> dict
        self.scenes = []
        self.tiles = {}         # id -> [Tile]
        self.ir_power = {}      # remote id -> last PowerOn/PowerOff sent
        self.sections = []      # (header | None, flowbox, [(child, search text)])
        self.rooms = {}         # room -> [card keys] as shown
        self.room_heads = {}    # room -> (count label, turn-off button)
        self.layout = core.load_layout()
        self.layout_key = None
        self.page = None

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
        arrange = Gio.Menu()
        arrange.append("New Group…", "win.new-group")
        arrange.append("Reset Card Order", "win.reset-layout")
        menu.append_section(None, arrange)
        rest = Gio.Menu()
        rest.append("Settings", "win.settings")
        rest.append("About Home", "app.about")
        menu.append_section(None, rest)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       tooltip_text="Menu", primary=True))
        self.search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic",
                                           tooltip_text="Search (Ctrl+F)")
        header.pack_end(self.search_btn)
        view.add_top_bar(header)

        self.search = Gtk.SearchEntry(placeholder_text="Search devices and rooms",
                                      hexpand=True)
        self.search.connect("search-changed", lambda *_: self.apply_search())
        self.search.connect("stop-search", lambda *_: self.search_btn.set_active(False))
        self.search_bar = Gtk.SearchBar(child=Adw.Clamp(maximum_size=500, child=self.search))
        self.search_bar.connect_entry(self.search)
        self.search_bar.set_key_capture_widget(self)
        self.search_bar.bind_property("search-mode-enabled", self.search_btn, "active",
                                      GObject.BindingFlags.BIDIRECTIONAL
                                      | GObject.BindingFlags.SYNC_CREATE)
        self.search_bar.connect("notify::search-mode-enabled", lambda *_: (
            None if self.search_bar.get_search_mode() else self.search.set_text("")))
        view.add_top_bar(self.search_bar)

        self.banner = Adw.Banner(button_label="Link Kasa")
        self.banner.connect("button-clicked", lambda *_: self.open_settings())
        view.add_top_bar(self.banner)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        view.set_content(self.stack)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        for name, fn in (("refresh", self.refresh), ("settings", self.open_settings),
                         ("search", lambda: self.search_bar.set_search_mode(
                             not self.search_bar.get_search_mode()))):
            a = Gio.SimpleAction(name=name)
            a.connect("activate", lambda *_, f=fn: f())
            self.add_action(a)
        reset = Gio.SimpleAction(name="reset-layout")
        reset.connect("activate", lambda *_: self.reset_layout())
        self.add_action(reset)
        new_group = Gio.SimpleAction(name="new-group")
        new_group.connect("activate", lambda *_: self.ask_group_name())
        self.add_action(new_group)
        for name, fn in (("rename-group", lambda g: self.ask_group_name(g)),
                         ("delete-group", self.delete_group),
                         ("group-toggle", self.group_toggle)):
            a = Gio.SimpleAction(name=name, parameter_type=GLib.VariantType("s"))
            a.connect("activate", lambda _a, v, f=fn: f(v.get_string()))
            self.add_action(a)
        app.set_accels_for_action("win.new-group", ["<Ctrl>n"])
        self._sync_reset()
        app.set_accels_for_action("win.refresh", ["<Ctrl>r", "F5"])
        app.set_accels_for_action("win.settings", ["<Ctrl>comma"])
        app.set_accels_for_action("win.search", ["<Ctrl>f"])

        self._build_pages()
        self.connect("close-request", self.on_close)
        self.start()

    # ------------------------------------------------------------ pages

    def _page(self, name, child):
        self.stack.add_named(child, name)

    def _build_pages(self):
        # One-time setup of the device libraries.
        self.setup_btn = Gtk.Button(label="Set Up", halign=Gtk.Align.CENTER,
                                    css_classes=["pill", "suggested-action"])
        self.setup_btn.connect("clicked", lambda *_: self.install_runtime())
        self.setup_page = Adw.StatusPage(
            icon_name=core.ICON, title="One-time setup",
            description="Home needs its device libraries (about 60 MB).",
            child=self.setup_btn)
        self._page("setup", self.setup_page)

        self._page("loading", Adw.Spinner(halign=Gtk.Align.CENTER,
                                          valign=Gtk.Align.CENTER,
                                          width_request=32, height_request=32))

        retry = Gtk.Button(label="Try Again", halign=Gtk.Align.CENTER, css_classes=["pill"])
        retry.connect("clicked", lambda *_: self.refresh())
        self.error_page = Adw.StatusPage(icon_name="network-offline-symbolic",
                                         title="Couldn't reach Tuya", child=retry)
        self._page("error", self.error_page)

        self.empty_btn = Gtk.Button(label="Open Settings", halign=Gtk.Align.CENTER,
                                    css_classes=["pill", "suggested-action"])
        self.empty_btn.connect("clicked", lambda *_: self.open_settings())
        self.empty_page = Adw.StatusPage(icon_name=core.ICON, child=self.empty_btn)
        self._page("empty", self.empty_page)

        self.no_results = Adw.StatusPage(icon_name="system-search-symbolic",
                                         title="No matches")
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                               margin_top=6, margin_bottom=24, margin_start=16,
                               margin_end=16)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                      child=Adw.Clamp(maximum_size=1000,
                                                      child=self.content))
        overlay = Gtk.Overlay(child=scroller)
        overlay.add_overlay(self.no_results)
        self.no_results.set_visible(False)
        self._page("devices", overlay)

    def show(self, name):
        self.page = name
        self.stack.set_visible_child_name(name)
        self.refresh_btn.set_visible(name != "setup")
        self.search_btn.set_visible(name == "devices")
        if name != "devices":
            self.search_bar.set_search_mode(False)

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
        for bid in brands.linked_ids():
            cfg = brands.load_config(bid)
            if cfg is not None and brands.BY_ID[bid].available():
                self._start_brand(bid, cfg)
        GLib.timeout_add_seconds(5, self._brand_poll)
        auth = core.load_auth()
        cached = core.load_cache().get("brands", [])
        if cached:
            self.devices.update({d["id"]: d for d in cached if d.get("source") in self.brands})
        if auth:
            self.connect_cloud(auth)
            cache = core.load_cache()
            if cache.get("devices"):
                self.set_devices(cache["devices"], cache.get("scenes", []))
            else:
                self.show("loading")
            self.refresh()
        elif self.brands and not self.devices:
            self.show("loading")
        else:
            self.render()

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

    # ------------------------------------------------------------ accounts

    def open_settings(self):
        if self.page == "setup":
            return
        if self.settings is None:
            self.settings = home_settings.SettingsDialog(self)
            self.settings.connect("closed", lambda *_: setattr(self, "settings", None))
        self.settings.update()
        self.settings.present(self)

    def _settings_changed(self):
        if self.settings is not None:
            self.settings.update()

    def link_tuya(self, auth):
        self.connect_cloud(auth)
        self.refresh()

    def unlink_tuya(self):
        cloud, self.cloud = self.cloud, None
        if cloud:
            self.pool.submit(cloud.sign_out)
        core.clear_auth()
        self.devices = {k: d for k, d in self.devices.items() if not is_tuya(d)}
        self.scenes = []
        self.render()

    def on_kasa_linked(self):
        self.banner.set_revealed(False)
        self._settings_changed()

    # ------------------------------------------------------------ devices

    # ------------------------------------------------------------ other brands

    def _start_brand(self, bid, cfg):
        b = brands.BY_ID[bid](cfg, on_update=lambda d: idle(self.on_device_update, d))
        self.brands[bid] = b
        self.refresh_brand(bid)

    def link_brand(self, bid, cfg):
        old = self.brands.pop(bid, None)
        if old:
            self.brand_pool.submit(old.close)
        self._start_brand(bid, cfg)
        self._settings_changed()

    def unlink_brand(self, bid):
        b = self.brands.pop(bid, None)
        brands.forget(bid)
        if b:
            self.brand_pool.submit(b.close)
        self.devices = {k: d for k, d in self.devices.items() if d.get("source") != bid}
        self._save_brand_cache()
        self.render()

    def refresh_brand(self, bid, manual=False):
        b = self.brands.get(bid)
        if b is None or bid in self.brand_busy:
            return
        self.brand_busy.add(bid)
        self.brand_due[bid] = GLib.get_monotonic_time() / 1e6 + b.poll

        def done(fut):
            self.brand_busy.discard(bid)
            if self.brands.get(bid) is not b:
                return
            try:
                devices = fut.result()
            except Exception as e:
                for d in self.devices.values():
                    if d.get("source") == bid:
                        d["online"] = False
                if manual or not any(d.get("source") == bid for d in self.devices.values()):
                    self.toast(f"{b.name}: {brands.friendly(e, b.name)}")
                self.render()
                return
            for d in devices:
                old = self.devices.get(d["id"])
                if old is not None:
                    d["room"] = d["room"] or old.get("room")
            self.devices = {k: d for k, d in self.devices.items() if d.get("source") != bid}
            self.devices.update({d["id"]: d for d in devices})
            self._save_brand_cache()
            self.render()

        self.brand_pool.submit(b.load).add_done_callback(lambda f: idle(done, f))

    def _save_brand_cache(self):
        cache = core.load_cache()
        cache["brands"] = [d for d in self.devices.values() if d.get("source") in self.brands]
        core.save_cache(cache.get("devices", []), cache.get("scenes", []),
                        brands=cache["brands"])

    def _brand_poll(self):
        if not (self.get_visible() and self.page == "devices"):
            return True
        now = GLib.get_monotonic_time() / 1e6
        for bid in list(self.brands):
            if now >= self.brand_due.get(bid, 0):
                self.refresh_brand(bid)
        return True

    def refresh(self):
        if self.kasa:
            self.kasa.refresh()
        for bid in list(self.brands):
            self.refresh_brand(bid, manual=True)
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
                self.unlink_tuya()
                self.toast("Smart Life sign-in expired — link it again in Settings")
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
        kept = {k: d for k, d in self.devices.items() if not is_tuya(d)}
        self.devices = {d["id"]: d for d in devices if is_tuya(d)}
        self.devices.update(kept)
        self.scenes = scenes
        self.render()

    def _layout_key(self):
        return (tuple((s["id"], s["name"]) for s in self.scenes),
                tuple(sorted((d["id"], d["name"], d["room"], d.get("home"), d["kind"],
                              tuple(c["code"] for c in d["controls"]))
                             for d in self.devices.values())))

    def render(self):
        if self.page == "setup":
            return
        self._settings_changed()
        if not self.devices:
            linked = (self.cloud is not None or (self.kasa and self.kasa.linked)
                      or bool(self.brands))
            if self.brand_busy:
                self.show("loading")
                return
            self.empty_page.set_title("No devices yet" if linked else "Link your accounts")
            self.empty_page.set_description(
                "Devices from your linked accounts show up here." if linked
                else "Link Smart Life, Kasa, Hue, Home Assistant or one of 20 other "
                     "brands in Settings to control your devices.")
            self.empty_btn.set_visible(not linked)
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
        self.apply_search()

    def _room_head(self, title, room=None):
        head = Gtk.Box(spacing=8, css_classes=["room-head"])
        is_group = is_group_key(room)
        if is_group:
            head.append(Gtk.Image(icon_name="view-grid-symbolic", css_classes=["group-icon"]))
        head.append(Gtk.Label(label=title, xalign=0, css_classes=["room-title"],
                              ellipsize=Pango.EllipsizeMode.END))
        if room is not None:
            count = Gtk.Label(css_classes=["room-count"], hexpand=True, xalign=0)
            off = Gtk.Button(label="Turn Off", css_classes=["flat", "pill", "room-off"],
                             valign=Gtk.Align.CENTER, visible=False)
            off.connect("clicked", lambda *_: self.group_toggle(room))
            head.append(count)
            head.append(off)
            if is_group:
                menu = Gio.Menu()
                menu.append("Rename…", f"win.rename-group('{room}')")
                menu.append("Delete Group", f"win.delete-group('{room}')")
                head.append(Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu,
                                           css_classes=["flat", "circular"],
                                           valign=Gtk.Align.CENTER,
                                           tooltip_text="Group options"))
            self.room_heads[room] = (count, off, title)
            self.drop_target(head, lambda key: self.move_card(key, room))
        return head

    def _build_layout(self):
        while (child := self.content.get_first_child()):
            self.content.remove(child)
        self.tiles = {}
        self.sections = []
        self.rooms = {}
        self.room_heads = {}

        if self.scenes:
            title = self._room_head("Scenes")
            self.content.append(title)
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                               column_spacing=8, row_spacing=8,
                               max_children_per_line=20)
            items = []
            for s in sorted(self.scenes, key=lambda s: s["name"].lower()):
                b = Gtk.Button(label=s["name"], css_classes=["pill"])
                b.connect("clicked", lambda _b, s=s: self.run_scene(s))
                flow.append(b)
                items.append((b, f"{s['name']} scene".lower()))
            self._unfocus_children(flow)
            self.content.append(flow)
            self.sections.append((title, flow, items))

        # Each card goes to the room it was dragged to, else its own room;
        # inside a room, dragged order first, then online and named order.
        moved, order = self.layout["moved"], self.layout["order"]
        user_groups = {g["id"]: g["name"] for g in self.layout["groups"]}
        native, groups = {}, {gid: [] for gid in user_groups}
        for d in sorted(self.devices.values(), key=lambda d: (
                not d["online"], not (d["controls"] or d.get("remote")), d["name"].lower())):
            home_room = room_of(d)
            native[home_room] = min(native.get(home_room, 999), d.get("room_order", 999))
            for code in [c["code"] for c in d["controls"]] or [None]:
                key = card_key(d["id"], code)
                place = moved.get(key, home_room)
                if is_group_key(place) and place not in user_groups:
                    place = home_room      # its group was deleted
                groups.setdefault(place, []).append((key, d, code))
        real = sorted((r for r in groups if r not in user_groups),
                      key=lambda r: (r == "Other", native.get(r, 999), r.lower()))
        show_titles = len(real) > 1 or self.scenes or user_groups
        for room in [*user_groups, *real]:
            saved = {k: i for i, k in enumerate(order.get(room, []))}
            cards = sorted(groups[room], key=lambda c: saved.get(c[0], len(saved)))
            name = user_groups.get(room) or (room if len(real) > 1 or user_groups
                                             else "Devices")
            title = None
            if show_titles:
                title = self._room_head(name, room)
                self.content.append(title)
            if not cards:
                # An empty group: somewhere to drop the first card.
                hint = Gtk.Label(label="Drag cards here", css_classes=["group-empty"])
                self.drop_target(hint, lambda key, room=room: self.move_card(key, room))
                self.rooms[room] = []
                self.content.append(hint)
                self.sections.append((title, hint, [(None, name.lower())]))
                continue
            items = []
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                               column_spacing=8, row_spacing=8, css_classes=["room-flow"],
                               min_children_per_line=2, max_children_per_line=6)
            self.drop_target(flow, lambda key, room=room: self.move_card(key, room))
            for key, d, code in cards:
                t = Tile(self, d["id"], code, room)
                self.tiles.setdefault(d["id"], []).append(t)
                flow.append(t)
                label = next((c["label"] for c in d["controls"] if c["code"] == code), "")
                items.append((t, " ".join([d["name"], label, name, d["kind"]]).lower()))
            self.rooms[room] = [c[0] for c in cards]
            self._unfocus_children(flow)
            self.content.append(flow)
            self.sections.append((title, flow, items))

    # ------------------------------------------------------------ arranging

    def drop_target(self, widget, on_drop):
        """Let cards be dropped on `widget`; on_drop(card key)."""
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        target.connect("enter", lambda *_: (widget.add_css_class("drop-here"),
                                            Gdk.DragAction.MOVE)[1])
        target.connect("leave", lambda *_: widget.remove_css_class("drop-here"))

        def drop(_t, key, _x, _y):
            widget.remove_css_class("drop-here")
            if not isinstance(key, str) or "#" not in key:
                return False
            # Rebuilding removes the drag source mid-drop; let it finish first.
            idle(on_drop, key)
            return True
        target.connect("drop", drop)
        widget.add_controller(target)

    def move_card(self, key, room, onto=None):
        """Put card `key` in `room`: in the place of card `onto`, or last."""
        if key == onto:
            return
        src = next((r for r, keys in self.rooms.items() if key in keys), None)
        if src is None:
            return
        rooms = {r: list(keys) for r, keys in self.rooms.items()}
        old = rooms[src].index(key)
        dest = rooms.setdefault(room, [])
        at = dest.index(onto) if onto in dest else len(dest)
        rooms[src].pop(old)
        if src == room and onto is None:
            at = len(dest)
        dest.insert(at, key)
        dev = self.devices.get(key.rsplit("#", 1)[0])
        moved = dict(self.layout["moved"])
        if dev and room == room_of(dev):
            moved.pop(key, None)
        else:
            moved[key] = room
        order = dict(self.layout["order"])
        order[src] = rooms[src]
        order[room] = dest
        self._save_layout(order, moved)
        self.toast_moved(key, room, src)

    def _save_layout(self, order=None, moved=None, groups=None):
        self.layout = {
            "order": {r: k for r, k in (self.layout["order"] if order is None
                                        else order).items() if k},
            "moved": self.layout["moved"] if moved is None else moved,
            "groups": self.layout["groups"] if groups is None else groups}
        core.save_layout(self.layout)
        self._sync_reset()
        self.layout_key = None
        self.render()

    def toast_moved(self, key, room, src):
        if room == src or not is_group_key(room):
            return
        d = self.devices.get(key.rsplit("#", 1)[0])
        name = next((g["name"] for g in self.layout["groups"] if g["id"] == room), "")
        if d and name:
            self.toast(f"Added {d['name']} to {name}")

    def reset_layout(self):
        """Back to each room's own order. Groups stay, empty."""
        self._save_layout({}, {})
        if not self.layout["groups"]:
            core.save_layout(None)
        self._sync_reset()
        self.layout_key = None
        self.render()

    # ------------------------------------------------------------ groups

    def ask_group_name(self, gid=None):
        if self.page != "devices":
            return
        old = next((g["name"] for g in self.layout["groups"] if g["id"] == gid), "")
        entry = Gtk.Entry(text=old, activates_default=True,
                          placeholder_text="Desk, Bedtime, Outside…")
        dialog = Adw.AlertDialog(
            heading="Rename Group" if gid else "New Group",
            body="" if gid else "Drag cards into it to switch them together.",
            extra_child=entry, default_response="ok", close_response="cancel")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("ok", "Rename" if gid else "Create")
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        entry.connect("changed", lambda e: dialog.set_response_enabled(
            "ok", bool(e.get_text().strip())))
        dialog.set_response_enabled("ok", bool(old))

        def done(_d, response):
            name = entry.get_text().strip()
            if response != "ok" or not name:
                return
            groups = [dict(g) for g in self.layout["groups"]]
            if gid:
                for g in groups:
                    if g["id"] == gid:
                        g["name"] = name
            else:
                import uuid
                groups.insert(0, {"id": GROUP + uuid.uuid4().hex[:8], "name": name})
            self._save_layout(groups=groups)
            self.layout_key = None
            self.render()
        dialog.connect("response", done)
        dialog.present(self)
        idle(entry.grab_focus)

    def delete_group(self, gid):
        """Cards in it go back to their own rooms."""
        groups = [g for g in self.layout["groups"] if g["id"] != gid]
        moved = {k: r for k, r in self.layout["moved"].items() if r != gid}
        order = {r: k for r, k in self.layout["order"].items() if r != gid}
        self._save_layout(order, moved, groups)
        self._sync_reset()
        self.layout_key = None
        self.render()

    def group_toggle(self, room):
        """Turn everything off if anything is on; groups also turn on."""
        on = list(self._cards(room, True))
        if on:
            for d, code in on:
                self.send(d, {code: False})
        elif is_group_key(room):
            for d, code in list(self._cards(room, False)):
                self.send(d, {code: True})

    def _sync_reset(self):
        a = self.lookup_action("reset-layout")
        if a:
            a.set_enabled(bool(self.layout["order"] or self.layout["moved"]))

    def _cards(self, room, on):
        """(device, code) for each switchable card in `room` that is on / off."""
        for key in self.rooms.get(room, []):
            dev_id, code = key.rsplit("#", 1)
            d = self.devices.get(dev_id)
            if (d and code and code != "power_go" and d["online"]
                    and bool(d["status"].get(code)) == on):
                yield d, code

    def _update_rooms(self):
        for room, (count, btn, title) in self.room_heads.items():
            n = sum(1 for _ in self._cards(room, True))
            can_on = not n and is_group_key(room) and any(self._cards(room, False))
            count.set_label(f"{n} on" if n else "")
            verb = "off" if n else "on"
            btn.set_label(f"Turn {verb.title()}")
            btn.set_tooltip_text(f"Turn {verb} everything in {title}")
            btn.set_visible(bool(n) or can_on)

    def apply_search(self):
        words = self.search.get_text().lower().split()
        any_match = False
        for title, flow, items in self.sections:
            shown = 0
            for widget, text in items:
                match = all(w in text for w in words)
                if widget is not None:
                    widget.get_parent().set_visible(match)
                shown += match
            flow.set_visible(shown > 0)
            if title is not None:
                title.set_visible(shown > 0)
            any_match = any_match or shown > 0
        self.no_results.set_visible(bool(words) and not any_match)
        self.no_results.set_description(
            f"Nothing matches “{self.search.get_text().strip()}”" if words else "")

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
        self._update_rooms()

    def on_device_update(self, d):
        if d.get("vpn") and d["id"] not in self.vpn_warned:
            self.vpn_warned.add(d["id"])
            self.toasts.add_toast(Adw.Toast(timeout=10, title=GLib.markup_escape_text(
                f"{d['name']} is on your home network, but your VPN ({d['vpn']}) is "
                f"sending traffic for {d['host']} away from it")))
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

    def on_power_clicked(self, tile):
        d = self.devices.get(tile.dev_id)
        if not d or not d["online"]:
            return
        if tile.code:
            self.send(d, {tile.code: not bool(d["status"].get(tile.code))})
            return
        key = power_key(d, self.ir_power.get(d["id"]))
        if key:
            if key in ("PowerOn", "PowerOff"):
                self.ir_power[d["id"]] = key
            self.press(d, key)
            self._update_tiles(d["id"])

    def send(self, d, values):
        target = self._target(d)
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
                    self.unlink_tuya()
                    self.toast("Smart Life sign-in expired — link it again in Settings")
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

    def _target(self, d):
        src = d.get("source")
        if src == "kasa":
            return self.kasa
        if src in self.brands:
            return self.brands[src]
        return self.cloud if is_tuya(d) else None

    def press(self, d, key):
        """IR remote button: stateless, so no optimistic update."""
        target = self._target(d)
        if target is None:
            return
        send = (target.press_key if isinstance(target, brands.Brand)
                else lambda i, k: target.set(i, k, k))

        def done(fut):
            try:
                fut.result()
            except Exception as e:
                self.toast(f"Couldn't send {remote_label(key)}: {e}")

        self.pool.submit(send, d["id"], key).add_done_callback(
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
        if not n:
            self.banner.set_revealed(False)
        elif self.kasa and self.kasa.linked:
            self.banner.set_title("Kasa didn't accept your saved login — link it again")
            self.banner.set_revealed(True)
        else:
            self.banner.set_title(f"Found {n} Kasa device{'s' if n > 1 else ''} — "
                                  "link your Kasa account to control "
                                  f"{'them' if n > 1 else 'it'}")
            self.banner.set_revealed(True)
        self._settings_changed()

    def on_close(self, *_):
        if self.cloud:
            self.cloud.stop()
        for b in self.brands.values():
            self.brand_pool.submit(b.close)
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
        # The app icon ships next to the code, so it shows even before the
        # icon theme cache knows about it.
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(HERE)
        Gtk.Window.set_default_icon_name(core.ICON)
        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        about = Gio.SimpleAction(name="about")
        about.connect("activate", lambda *_: Adw.AboutDialog(
            application_name="Home", application_icon=core.ICON,
            version=core.VERSION, developer_name="voidrlm",
            comments="Turn your smart plugs, lights and switches on and off.",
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
