"""Settings: link or unlink the Tuya (Smart Life) and Kasa accounts."""

from gi.repository import Adw, GLib, Gtk

import home_core as core

USER_CODE_HELP = ("In the Smart Life app, go to Me → Settings (gear) → "
                  "Account and Security → User Code.")


def idle(fn, *args):
    GLib.idle_add(lambda: (fn(*args), False)[1])


def _subpage(title, child):
    view = Adw.ToolbarView(content=child)
    view.add_top_bar(Adw.HeaderBar())
    return Adw.NavigationPage(title=title, child=view)


def _pill(label, suggested=True):
    return Gtk.Button(label=label, halign=Gtk.Align.CENTER,
                      css_classes=["pill"] + (["suggested-action"] if suggested else []))


class SettingsDialog(Adw.PreferencesDialog):
    def __init__(self, win):
        super().__init__(title="Settings", search_enabled=False,
                         content_width=540, content_height=600)
        self.win = win
        self.login = None
        self.poll_id = 0
        self.polling = False
        self.qr_matrix = None

        page = Adw.PreferencesPage(title="Accounts", icon_name="system-users-symbolic")
        self.add(page)

        tuya = Adw.PreferencesGroup(
            title="Tuya / Smart Life",
            description="Devices from the Smart Life or Tuya Smart app, "
                        "controlled through Tuya's cloud.")
        self.tuya_row = Adw.ActionRow(title="Smart Life account")
        self.tuya_row.add_prefix(Gtk.Image(icon_name="home-light-symbolic"))
        self.tuya_btn = Gtk.Button(valign=Gtk.Align.CENTER)
        self.tuya_btn.connect("clicked", lambda *_: self.on_tuya())
        self.tuya_row.add_suffix(self.tuya_btn)
        tuya.add(self.tuya_row)
        page.add(tuya)

        kasa = Adw.PreferencesGroup(
            title="Kasa",
            description="TP-Link Kasa plugs, switches and bulbs, controlled "
                        "directly on your network.")
        self.kasa_row = Adw.ActionRow(title="Kasa account")
        self.kasa_row.add_prefix(Gtk.Image(icon_name="home-plug-symbolic"))
        self.kasa_btn = Gtk.Button(valign=Gtk.Align.CENTER)
        self.kasa_btn.connect("clicked", lambda *_: self.on_kasa())
        self.kasa_row.add_suffix(self.kasa_btn)
        kasa.add(self.kasa_row)
        page.add(kasa)

        self.connect("closed", lambda *_: self._stop_poll())
        self.update()

    # ------------------------------------------------------------ state

    def _count(self, source):
        n = sum(1 for d in self.win.devices.values()
                if (d.get("source") == "kasa") == (source == "kasa"))
        return f"{n} device{'' if n == 1 else 's'}"

    def _set_button(self, btn, linked):
        btn.set_label("Unlink" if linked else "Link")
        for cls in ("suggested-action", "destructive-action"):
            btn.remove_css_class(cls)
        btn.add_css_class("destructive-action" if linked else "suggested-action")

    def update(self):
        linked = self.win.cloud is not None
        self.tuya_row.set_subtitle(f"Linked · {self._count('tuya')}" if linked
                                   else "Not linked")
        self._set_button(self.tuya_btn, linked)
        kasa = self.win.kasa
        linked = bool(kasa and kasa.linked)
        self.kasa_row.set_subtitle(f"Linked as {kasa.email} · {self._count('kasa')}"
                                   if linked else "Not linked")
        self._set_button(self.kasa_btn, linked)
        self.kasa_btn.set_sensitive(kasa is not None)

    def _confirm(self, heading, body, then):
        dlg = Adw.AlertDialog(heading=heading, body=body, close_response="cancel")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("unlink", "Unlink")
        dlg.set_response_appearance("unlink", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.connect("response", lambda _d, r: then() if r == "unlink" else None)
        dlg.present(self)

    # ------------------------------------------------------------ tuya

    def on_tuya(self):
        if self.win.cloud is not None:
            self._confirm("Unlink Smart Life?",
                          "Your Tuya devices will disappear from Home until you "
                          "link again.",
                          lambda: (self.win.unlink_tuya(), self.update()))
            return
        self.push_subpage(self._tuya_page())

    def _tuya_page(self):
        stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        lst = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        code = Adw.EntryRow(title="User Code")
        lst.append(code)
        box.append(lst)
        go = _pill("Continue")
        go.set_sensitive(False)
        box.append(go)
        code.connect("changed", lambda r: go.set_sensitive(bool(r.get_text().strip())))
        stack.add_named(Adw.StatusPage(
            icon_name="home-light-symbolic", title="Link Smart Life",
            css_classes=["compact"],
            description=USER_CODE_HELP,
            child=Adw.Clamp(maximum_size=360, child=box)), "code")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                      halign=Gtk.Align.CENTER)
        qr = Gtk.DrawingArea(content_width=200, content_height=200)
        qr.set_draw_func(self._draw_qr)
        box.append(Gtk.Frame(child=qr, css_classes=["qr-card"], halign=Gtk.Align.CENTER))
        stack.add_named(Adw.StatusPage(
            title="Scan with Smart Life", css_classes=["compact"],
            description="In the Smart Life app, tap the scan icon at the top right "
                        "of the Home tab, scan this code and confirm.",
            child=box), "qr")

        def start(*_):
            text = code.get_text().strip()
            if not text or not go.get_sensitive():
                return
            go.set_sensitive(False)

            def work():
                login = core.QRLogin(text)
                return login, core.qr_matrix(login.start())

            def done(fut):
                go.set_sensitive(True)
                try:
                    self.login, self.qr_matrix = fut.result()
                except Exception as e:
                    self.add_toast(Adw.Toast(title=GLib.markup_escape_text(
                        str(e) or "Couldn't start linking")))
                    return
                qr.queue_draw()
                stack.set_visible_child_name("qr")
                self._stop_poll()
                self.poll_id = GLib.timeout_add_seconds(2, self._poll)

            self.win.pool.submit(work).add_done_callback(lambda f: idle(done, f))

        go.connect("clicked", start)
        code.connect("entry-activated", start)
        page = _subpage("Smart Life", stack)
        page.connect("hidden", lambda *_: self._stop_poll())
        GLib.idle_add(code.grab_focus)
        return page

    def _stop_poll(self):
        self.login = None
        if self.poll_id:
            GLib.source_remove(self.poll_id)
            self.poll_id = 0

    def _poll(self):
        login = self.login
        if login is None:
            self.poll_id = 0
            return False
        if self.polling:
            return True
        self.polling = True

        def done(fut):
            self.polling = False
            try:
                auth = fut.result()
            except Exception:
                return
            if auth and self.login is login:
                self._stop_poll()
                core.save_auth(auth)
                self.win.link_tuya(auth)
                self.pop_subpage()
                self.update()
                self.add_toast(Adw.Toast(title="Smart Life linked"))

        self.win.pool.submit(login.poll).add_done_callback(lambda f: idle(done, f))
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

    # ------------------------------------------------------------ kasa

    def on_kasa(self):
        kasa = self.win.kasa
        if kasa is None:
            return
        if kasa.linked:
            self._confirm("Unlink Kasa?",
                          "Home forgets your Kasa login. Devices that need it "
                          "will stop working here until you link again.",
                          self._unlink_kasa)
            return
        self.push_subpage(self._kasa_page())

    def _unlink_kasa(self):
        fut = self.win.kasa.unlink()
        fut.add_done_callback(lambda f: idle(self.update))
        self.update()

    def _kasa_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        lst = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        email = Adw.EntryRow(title="Email", input_purpose=Gtk.InputPurpose.EMAIL)
        password = Adw.PasswordEntryRow(title="Password")
        lst.append(email)
        lst.append(password)
        box.append(lst)
        go = _pill("Link")
        box.append(go)

        def start(*_):
            if not go.get_sensitive():
                return
            go.set_sensitive(False)
            go.set_child(Adw.Spinner())
            fut = self.win.kasa.link(email.get_text(), password.get_text())

            def done(f):
                go.set_child(None)
                go.set_label("Link")
                go.set_sensitive(True)
                try:
                    f.result()
                except Exception as e:
                    self.add_toast(Adw.Toast(title=GLib.markup_escape_text(str(e))))
                    return
                self.win.on_kasa_linked()
                self.pop_subpage()
                self.update()
                self.add_toast(Adw.Toast(title="Kasa linked"))

            fut.add_done_callback(lambda f: idle(done, f))

        go.connect("clicked", start)
        password.connect("entry-activated", start)
        email.connect("entry-activated", lambda *_: password.grab_focus())
        GLib.idle_add(email.grab_focus)
        return _subpage("Kasa", Adw.StatusPage(
            icon_name="home-plug-symbolic", title="Link Kasa", css_classes=["compact"],
            description="Sign in with your TP-Link Kasa account. It unlocks your "
                        "devices on your own network; the login is kept in your "
                        "keyring.",
            child=Adw.Clamp(maximum_size=360, child=box)))
