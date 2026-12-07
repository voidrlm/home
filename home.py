"""Home: turn smart plugs, lights and switches on and off, across brands.

This is the window's frame.  What's in it is home_view.HomeView: the page with your devices as cards, and
the shelf of rooms that stands beside it while the window has room for one.
"""

import json
import os
import site
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

import home_core as core  # noqa: E402
import home_view  # noqa: E402

HERE = os.path.dirname(os.path.realpath(__file__))
WINDOW_FILE = os.path.join(str(core.CONFIG_DIR), "window.json")     # the window's size, from last time
NARROW = 720            # under this width the shelf has no room: the page shows every room


def add_runtime():
    """Put the device libraries on Python's path (they're in an environment of their own), for when they
    were installed just now by the page's Set Up and Home wasn't started inside that environment."""
    data = os.environ.get("HOMEAPP_DATA_DIR") or os.path.join(
        os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "home")
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    found = [p for p in (os.path.join(data, "runtime", lib, version, "site-packages") for lib in ("lib64", "lib"))
             if os.path.isdir(p)]
    for path in reversed(found):
        if path not in sys.path:
            site.addsitedir(path)
    return bool(found)


def _saved_size():
    try:
        with open(WINDOW_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


class HomeWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        size = _saved_size()
        super().__init__(application=app, title="Home", default_width=int(size.get("width") or 1100),
                         default_height=int(size.get("height") or 760))
        self.add_css_class("home-win")
        self.set_size_request(360, 420)
        if size.get("maximized"):
            self.maximize()
        self.narrow = False
        self.shelf = None
        self.page = home_view.HomeView(self, add_runtime=add_runtime, on_shelf=self._sync_shelf)
        self.page.set_hexpand(True)
        self.insert_action_group("home", self.page.actions)     # (its keys work wherever the focus is)
        self.shelf = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_RIGHT,
                                  transition_duration=180, child=self.page.shelf)
        body = Gtk.Box()
        body.append(self.shelf)
        body.append(self.page)
        shell = Adw.ToolbarView()
        shell.add_top_bar(Adw.HeaderBar(show_title=False))
        shell.set_content(body)
        self.toasts = Adw.ToastOverlay(child=shell)
        self.set_content(self.toasts)

        point = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {NARROW}sp"))
        point.connect("apply", lambda *_: self._set_narrow(True))
        point.connect("unapply", lambda *_: self._set_narrow(False))
        self.add_breakpoint(point)

        shortcuts = Gio.SimpleAction(name="shortcuts")
        shortcuts.connect("activate", lambda *_: self._shortcuts())
        self.add_action(shortcuts)
        self.connect("close-request", self._on_close)
        self._sync_shelf()

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=3))

    def _set_narrow(self, narrow):
        self.narrow = narrow
        self._sync_shelf()

    def _sync_shelf(self):
        """The shelf stands beside the page while there's something on it to choose between (more than
        one room, or a group) and the window is wide enough."""
        if self.shelf is None:          # (the page says so while it's still being made)
            return
        beside = self.page.shelf_wanted() and not self.narrow
        self.shelf.set_reveal_child(beside)
        self.page.set_beside(beside)

    def _shortcuts(self):
        group = Adw.PreferencesGroup()
        for what, keys in (("Search devices and rooms", "Ctrl+F, or just type"), ("Refresh", "Ctrl+R"),
                           ("New group", "Ctrl+N"), ("Accounts", "Ctrl+,"), ("Quit", "Ctrl+Q")):
            row = Adw.ActionRow(title=what)
            row.add_suffix(Gtk.Label(label=keys, css_classes=["dim-label"]))
            group.add(row)
        page = Adw.PreferencesPage()
        page.add(group)
        dialog = Adw.PreferencesDialog(title="Keyboard Shortcuts", search_enabled=False)
        dialog.add(page)
        dialog.present(self)

    def _on_close(self, *_):
        self.page.stop()
        size = {"maximized": self.is_maximized()}
        if not self.is_maximized():
            size.update(width=self.get_width(), height=self.get_height())
        else:
            size.update({k: v for k, v in _saved_size().items() if k in ("width", "height")})
        try:
            os.makedirs(os.path.dirname(WINDOW_FILE), exist_ok=True)
            with open(WINDOW_FILE, "w", encoding="utf-8") as f:
                json.dump(size, f)
        except OSError:
            pass
        return False


class HomeApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=core.APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window = None
        GLib.set_application_name("Home")

    def do_startup(self):
        Adw.Application.do_startup(self)
        display = Gdk.Display.get_default()
        theme = Gtk.IconTheme.get_for_display(display)
        theme.add_search_path(os.path.join(HERE, "icons"))
        theme.add_search_path(HERE)     # the app icon is beside the code: it shows before the theme knows it
        Gtk.Window.set_default_icon_name(core.ICON)
        css = Gtk.CssProvider()
        css.load_from_string(home_view.CSS)
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        about = Gio.SimpleAction(name="about")
        about.connect("activate", lambda *_: Adw.AboutDialog(
            application_name="Home", application_icon=core.ICON,
            version=core.VERSION, developer_name="voidrlm",
            comments="Turn your smart plugs, lights and switches on and off.",
            website="https://github.com/voidrlm/home",
            license_type=Gtk.License.MIT_X11).present(self.window))
        self.add_action(about)
        for action, keys in (("home.new-group", ["<Ctrl>n"]), ("home.refresh", ["<Ctrl>r", "F5"]),
                             ("home.settings", ["<Ctrl>comma"]), ("home.search", ["<Ctrl>f"]),
                             ("win.shortcuts", ["<Ctrl>question"]), ("window.close", ["<Ctrl>w", "<Ctrl>q"])):
            self.set_accels_for_action(action, keys)

    def do_activate(self):
        if self.window is None or self.window not in self.get_windows():
            self.window = HomeWindow(self)
        self.window.present()


def main():
    status = HomeApp().run(sys.argv)
    sys.stdout.flush()
    os._exit(status)        # (a thread of the device libraries that hasn't finished mustn't keep Home running)


if __name__ == "__main__":
    main()
