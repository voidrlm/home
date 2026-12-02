"""Settings: link or unlink the Tuya (Smart Life) and Kasa accounts."""

from gi.repository import Adw, GLib, Gtk

import brands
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
        super().__init__(title="Settings", search_enabled=True,
                         content_width=560, content_height=680)
        self.win = win
        self.login = None
        self.poll_id = 0
        self.polling = False
        self.qr_matrix = None

        page = Adw.PreferencesPage(title="Accounts", icon_name="system-users-symbolic")
        self.add(page)

        groups = {}
        for gid, title in brands.GROUPS:
            groups[gid] = Adw.PreferencesGroup(title=title)
            page.add(groups[gid])

        self.tuya_row = Adw.ActionRow(title="Tuya / Smart Life")
        self.tuya_row.add_prefix(Gtk.Image(icon_name="home-plug-symbolic"))
        self.tuya_btn = Gtk.Button(valign=Gtk.Align.CENTER)
        self.tuya_btn.connect("clicked", lambda *_: self.on_tuya())
        self.tuya_row.add_suffix(self.tuya_btn)
        groups["plugs"].add(self.tuya_row)

        self.kasa_row = Adw.ActionRow(title="TP-Link Kasa and Tapo")
        self.kasa_row.add_prefix(Gtk.Image(icon_name="home-plug-symbolic"))
        self.kasa_btn = Gtk.Button(valign=Gtk.Align.CENTER)
        self.kasa_btn.connect("clicked", lambda *_: self.on_kasa())
        self.kasa_row.add_suffix(self.kasa_btn)
        groups["plugs"].add(self.kasa_row)

        self.brand_rows = {}
        for cls in brands.ALL:
            row = Adw.ActionRow(title=GLib.markup_escape_text(cls.name))
            row.add_prefix(Gtk.Image(icon_name=core.ICONS.get(cls.kind, core.ICONS["other"])))
            btn = Gtk.Button(valign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda _b, c=cls: self.on_brand(c))
            row.add_suffix(btn)
            groups[cls.group].add(row)
            self.brand_rows[cls.id] = (row, btn)

        self.connect("closed", lambda *_: self._stop_poll())
        self.update()

    # ------------------------------------------------------------ state

    def _count(self, source):
        n = sum(1 for d in self.win.devices.values()
                if (d.get("source") or "tuya") == source)
        return f"{n} device{'' if n == 1 else 's'}"

    def _set_button(self, btn, linked):
        btn.set_label("Unlink" if linked else "Link")
        for cls in ("suggested-action", "destructive-action"):
            btn.remove_css_class(cls)
        btn.add_css_class("destructive-action" if linked else "suggested-action")

    def update(self):
        linked = self.win.cloud is not None
        self.tuya_row.set_subtitle(f"Linked · {self._count('tuya')}" if linked
                                   else "Smart Life and Tuya Smart app devices")
        self._set_button(self.tuya_btn, linked)
        kasa = self.win.kasa
        linked = bool(kasa and kasa.linked)
        self.kasa_row.set_subtitle(f"Linked as {kasa.email} · {self._count('kasa')}"
                                   if linked else "Kasa and Tapo plugs, switches and bulbs, "
                                   "on your network")
        self._set_button(self.kasa_btn, linked)
        self.kasa_btn.set_sensitive(kasa is not None)
        for bid, (row, btn) in self.brand_rows.items():
            cls = brands.BY_ID[bid]
            linked = bid in self.win.brands
            if linked:
                n = sum(1 for d in self.win.devices.values() if d.get("source") == bid)
                busy = bid in self.win.brand_busy and not n
                row.set_subtitle("Linked · " + ("loading…" if busy else self._count(bid)))
            elif not cls.available():
                row.set_subtitle("Needs an update — reinstall Home")
            else:
                row.set_subtitle(GLib.markup_escape_text(cls.blurb))
            self._set_button(btn, linked)
            btn.set_sensitive(linked or cls.available())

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
        idle(code.grab_focus)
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
        idle(email.grab_focus)
        return _subpage("Kasa", Adw.StatusPage(
            icon_name="home-plug-symbolic", title="Link Kasa", css_classes=["compact"],
            description="Sign in with your TP-Link Kasa account. It unlocks your "
                        "devices on your own network; the login is kept in your "
                        "keyring.",
            child=Adw.Clamp(maximum_size=360, child=box)))

    # ------------------------------------------------------------ other brands

    def on_brand(self, cls):
        if cls.id in self.win.brands:
            self._confirm(f"Unlink {cls.name}?",
                          f"Home forgets this {cls.name} link and its devices disappear "
                          "from Home until you link again.",
                          lambda: (self.win.unlink_brand(cls.id), self.update()))
            return
        self.push_subpage(self._brand_page(cls))

    def _brand_page(self, cls):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        entries = {}
        if cls.fields:
            lst = Gtk.ListBox(css_classes=["boxed-list"],
                              selection_mode=Gtk.SelectionMode.NONE)
            for f in cls.fields:
                title = f.label + (" (optional)" if f.optional else "")
                row = (Adw.PasswordEntryRow(title=title) if f.kind == "password"
                       else Adw.EntryRow(title=title))
                row.set_text(f.default)
                lst.append(row)
                entries[f.key] = row
            box.append(lst)
        status = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER, visible=False,
                           css_classes=["dim-label"])
        go = _pill("Link")
        box.append(go)
        box.append(status)
        alive = {"page": True}

        def values():
            return {k: e.get_text().strip() if not isinstance(e, Adw.PasswordEntryRow)
                    else e.get_text() for k, e in entries.items()}

        def check(*_):
            v = values()
            go.set_sensitive(all(v[f.key] for f in cls.fields if not f.optional))

        for e in entries.values():
            e.connect("changed", check)
        check()

        def start(*_):
            if not go.get_sensitive():
                return
            go.set_sensitive(False)
            go.set_child(Adw.Spinner())
            status.set_label(cls.press_hint or "Looking for your devices…")
            status.set_visible(True)
            v = values()

            def done(fut):
                if not alive["page"]:
                    return
                go.set_child(None)
                go.set_label("Link")
                go.set_sensitive(True)
                status.set_visible(False)
                try:
                    cfg = fut.result()
                    brands.save_config(cls.id, cfg)
                except Exception as e:
                    self.add_toast(Adw.Toast(title=GLib.markup_escape_text(
                        brands.friendly(e, cls.name)), timeout=6))
                    return
                self.win.link_brand(cls.id, cfg)
                self.pop_subpage()
                self.update()
                self.add_toast(Adw.Toast(title=GLib.markup_escape_text(f"{cls.name} linked")))

            self.win.brand_pool.submit(cls.link, v).add_done_callback(
                lambda f: idle(done, f))

        go.connect("clicked", start)
        rows = list(entries.values())
        for i, e in enumerate(rows):
            if i + 1 < len(rows):
                e.connect("entry-activated", lambda _e, n=rows[i + 1]: n.grab_focus())
            else:
                e.connect("entry-activated", start)
        if rows:
            idle(rows[0].grab_focus)
        page = _subpage(cls.name, Adw.StatusPage(
            icon_name=core.ICONS.get(cls.kind, core.ICONS["other"]),
            title=GLib.markup_escape_text(f"Link {cls.name}"), css_classes=["compact"],
            description=GLib.markup_escape_text(cls.help),
            child=Adw.Clamp(maximum_size=380, child=box)))
        page.connect("hidden", lambda *_: alive.update(page=False))
        return page
