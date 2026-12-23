"""Settings panel: identity, appearance, and the destinations editor."""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import config
from ..net import scu
from ..importer import (import_legacy, import_any, export_csv, export_json)
from ..model import (Node, DEST_GROUPS, DEST_GROUP_STORAGE,
                     DEST_GROUP_WORKLIST, DEST_GROUP_HL7, validate_aetitle)
from .base import ToolPanel
from .theme import MUTED, SCALE_OPTIONS, DEFAULT_SCALE, apply_scale, scale_name
from .widgets import PAD, run_threaded


class _DestRow(ctk.CTkFrame):
    def __init__(self, master, node: Node, on_delete, on_group_change=None,
                 on_change=None, app=None):
        super().__init__(master)
        self._on_change = on_change
        self._app = app
        self.grid_columnconfigure((0, 1, 2), weight=1)
        # NB: only insert() when there's a value. CustomTkinter clears the
        # active placeholder the moment insert() runs - even insert(0, "") -
        # so inserting an empty string leaves a blank field with no hint until
        # the next focus-out re-activates it. Guarding keeps the hint visible
        # on a brand-new (blank) row.
        self.name = ctk.CTkEntry(self, placeholder_text="Name")
        if node.name:
            self.name.insert(0, node.name)
        self.name.grid(row=0, column=0, padx=2, pady=2, sticky="ew")
        self.aet = ctk.CTkEntry(self, placeholder_text="AE Title")
        if node.aetitle:
            self.aet.insert(0, node.aetitle)
        self.aet.grid(row=0, column=1, padx=2, pady=2, sticky="ew")
        self.host = ctk.CTkEntry(self, placeholder_text="Host")
        if node.host:
            self.host.insert(0, node.host)
        self.host.grid(row=0, column=2, padx=2, pady=2, sticky="ew")
        self.port = ctk.CTkEntry(self, width=64, placeholder_text="Port")
        if node.port:
            self.port.insert(0, str(node.port))
        self.port.grid(row=0, column=3, padx=2, pady=2)
        self.timeout = ctk.CTkEntry(self, width=52, placeholder_text="Tmo")
        if node.timeout:
            self.timeout.insert(0, str(node.timeout))
        self.timeout.grid(row=0, column=4, padx=2, pady=2)

        def group_cmd(_v):
            if on_group_change:
                on_group_change()
            self._changed()

        # Group: storage target vs worklist/MPPS server.
        self.group = ctk.CTkOptionMenu(self, values=DEST_GROUPS, width=140,
                                       command=group_cmd)
        self.group.set(node.group if node.group in DEST_GROUPS
                       else DEST_GROUP_STORAGE)
        self.group.grid(row=0, column=5, padx=2, pady=2)
        # Optional per-node calling AE (blank = use the app-wide My AE Title).
        self.calling = ctk.CTkEntry(self, width=110,
                                    placeholder_text="Calling AE (opt)")
        if node.calling_aetitle:
            self.calling.insert(0, node.calling_aetitle)
        self.calling.grid(row=0, column=6, padx=2, pady=2)
        self.tls = ctk.CTkCheckBox(self, text="TLS", width=48,
                                   command=self._changed)
        if node.tls:
            self.tls.select()
        self.tls.grid(row=0, column=7, padx=2, pady=2)
        # Test this destination with a C-ECHO, right here while editing - no
        # need to switch to the Echo All tab. Uses the row's current (possibly
        # unsaved) values and the app-wide My AE Title.
        self._def_test_fg = None
        self.test_btn = ctk.CTkButton(self, text="Test", width=48,
                                      command=self._test)
        self._def_test_fg = self.test_btn.cget("fg_color")
        self.test_btn.grid(row=0, column=8, padx=2)
        ctk.CTkButton(self, text="X", width=28, fg_color="#a33",
                      hover_color="#c44",
                      command=lambda: on_delete(self)).grid(
            row=0, column=9, padx=2)
        # Autosave when a field loses focus.
        for e in (self.name, self.aet, self.host, self.port, self.timeout,
                  self.calling):
            e.bind("<FocusOut>", lambda _ev: self._changed())
        # Live AE-title feedback right on the cell.
        self._def_border = self.aet.cget("border_color")
        for e in (self.aet, self.calling):
            e.bind("<KeyRelease>", lambda _ev: self._validate_fields())
        self._validate_fields()

    def _validate_fields(self) -> None:
        # HL7/MLLP endpoints have no AE title, so don't flag an empty one there.
        hl7 = self.group.get() == DEST_GROUP_HL7
        self.aet.configure(border_color=(
            "#d9695f" if validate_aetitle(self.aet.get().strip(),
                                          allow_empty=hl7)
            else self._def_border))
        self.calling.configure(border_color=(
            "#d9695f" if validate_aetitle(self.calling.get().strip(),
                                          allow_empty=True)
            else self._def_border))

    def _test(self) -> None:
        """C-ECHO this destination as currently typed and show the result."""
        if self.group.get() == DEST_GROUP_HL7:
            messagebox.showinfo(
                "Test destination",
                "C-ECHO doesn't apply to HL7 / MLLP endpoints.")
            return
        node = self.to_node()
        if node is None:
            messagebox.showinfo(
                "Test destination",
                "Enter an AE title and host before testing.")
            return
        if self._app is None:          # defensive; always set in normal use
            return
        my_ae = self._app.settings.my_aetitle
        tls = self._app.tls_args_for(node)
        self.test_btn.configure(state="disabled", text="…",
                                fg_color=self._def_test_fg)

        def work():
            return scu.c_echo(my_ae, node, timeout=min(node.timeout, 15),
                              tls_args=tls)

        def done(result):
            self.test_btn.configure(
                state="normal", text="Test",
                fg_color="#2e8b57" if result.success else "#d9695f")
            label = node.name or node.aetitle or node.host
            if result.success:
                messagebox.showinfo("Test destination",
                                    f"{label}: {result.message}")
            else:
                messagebox.showerror("Test destination",
                                     f"{label}: {result.message}")

        def err(exc, _tb):
            self.test_btn.configure(state="normal", text="Test",
                                    fg_color="#d9695f")
            messagebox.showerror("Test destination", f"Echo failed: {exc}")

        run_threaded(self, work, done, err)

    def _changed(self) -> None:
        self._validate_fields()
        if self._on_change:
            self._on_change()

    def to_node(self) -> Node | None:
        if not self.aet.get().strip() and not self.host.get().strip():
            return None
        try:
            port = int(self.port.get().strip() or "104")
        except ValueError:
            port = 104
        try:
            timeout = int(self.timeout.get().strip() or "30")
        except ValueError:
            timeout = 30
        return Node(name=self.name.get().strip() or self.aet.get().strip(),
                    aetitle=self.aet.get().strip(),
                    host=self.host.get().strip(), port=port,
                    timeout=timeout, tls=bool(self.tls.get()),
                    group=self.group.get(),
                    calling_aetitle=self.calling.get().strip())


class SettingsPanel(ToolPanel):
    title = "Settings"
    description = "Local AE identity, appearance, and saved destinations."

    def build(self) -> None:
        # Hide the log box; settings doesn't need it.
        self.log.grid_remove()
        self.grid_rowconfigure(1, weight=1)

        # Identity + appearance - a simple labelled form (label | control[s]),
        # so each control's meaning and its hint are unambiguous.
        top = ctk.CTkFrame(self.body)
        top.grid(row=0, column=0, sticky="ew", padx=PAD, pady=PAD)
        top.grid_columnconfigure(1, weight=1)
        self._form_row = 0

        def frow(label: str) -> ctk.CTkFrame:
            r = self._form_row
            ctk.CTkLabel(top, text=label, anchor="w", width=130).grid(
                row=r, column=0, padx=PAD, pady=(PAD if r == 0 else 5, 5),
                sticky="w")
            cell = ctk.CTkFrame(top, fg_color="transparent")
            cell.grid(row=r, column=1, padx=PAD,
                      pady=(PAD if r == 0 else 5, 5), sticky="w")
            self._form_row += 1
            return cell

        # My AE Title (+ inline validation message to its right)
        c = frow("My AE Title")
        self.my_ae = ctk.CTkEntry(c, width=220)
        self.my_ae.insert(0, self.app.settings.my_aetitle)
        self.my_ae.pack(side="left")
        self._ae_def_border = self.my_ae.cget("border_color")
        self.my_ae.bind("<FocusOut>", lambda _e: self._autosave())
        self.my_ae.bind("<KeyRelease>", lambda _e: self._validate_my_ae())
        self.ae_warn = ctk.CTkLabel(c, text="", text_color="#d9695f",
                                    anchor="w", font=ctk.CTkFont(size=11))
        self.ae_warn.pack(side="left", padx=10)

        # Appearance
        c = frow("Appearance")
        self.appearance = ctk.CTkOptionMenu(
            c, values=["system", "light", "dark"],
            command=self._change_appearance)
        self.appearance.set(self.app.settings.appearance)
        self.appearance.pack(side="left")

        # UI scale (menu + Apply now + a hint that clearly belongs to this row)
        c = frow("UI scale")
        self.text_size = ctk.CTkOptionMenu(c, width=90,
                                           values=list(SCALE_OPTIONS),
                                           command=self._on_scale_pick)
        self.text_size.set(scale_name(self.app.settings.ui_scale))
        self.text_size.pack(side="left")
        ctk.CTkButton(c, text="Apply now", width=90,
                      command=self._apply_scale_now).pack(side="left", padx=6)
        ctk.CTkLabel(c, text="saved instantly; the resize runs on restart, "
                     "or click Apply now", text_color=MUTED,
                     font=ctk.CTkFont(size=11)).pack(side="left", padx=6)

        # Bug report email (+ Report a Bug button)
        c = frow("Bug report email")
        self.bug_email = ctk.CTkEntry(
            c, width=240, placeholder_text="where 'Report a Bug' sends")
        self.bug_email.insert(0, self.app.settings.bug_report_email)
        self.bug_email.pack(side="left")
        self.bug_email.bind("<FocusOut>", lambda _e: self._autosave())
        ctk.CTkButton(c, text="Report a Bug", width=120, fg_color="#b5651d",
                      hover_color="#c8761f",
                      command=self.app._report_bug).pack(side="left", padx=10)

        # Version + updates
        from .. import updater
        c = frow(f"Version {updater.current_version()}")
        ctk.CTkButton(c, text="Check for updates", width=150,
                      command=self._check_updates).pack(side="left")

        # Outgoing TLS (used by destinations flagged 'TLS')
        tlsf = ctk.CTkFrame(self.body)
        tlsf.grid(row=1, column=0, sticky="ew", padx=PAD, pady=(0, PAD))
        ctk.CTkLabel(tlsf, text="Client TLS (for TLS destinations):",
                     font=ctk.CTkFont(weight="bold")).grid(
            row=0, column=0, columnspan=3, padx=PAD, pady=(PAD, 2), sticky="w")
        self.tls_verify = ctk.CTkCheckBox(tlsf, text="Verify server certificate",
                                          command=self._autosave)
        if self.app.settings.tls_verify:
            self.tls_verify.select()
        self.tls_verify.grid(row=0, column=3, padx=PAD, sticky="w")

        s = self.app.settings
        self.tls_ca = self._file_row(tlsf, 1, "CA / trust file (verify server)",
                                     s.tls_ca_file)
        self.tls_cert = self._file_row(tlsf, 2, "Client cert (mutual TLS)",
                                       s.tls_cert_file)
        self.tls_key = self._file_row(tlsf, 3, "Client key (mutual TLS)",
                                      s.tls_key_file)
        tlsf.grid_columnconfigure(1, weight=1)

        # Destinations editor
        editor = ctk.CTkFrame(self.body)
        editor.grid(row=3, column=0, sticky="nsew", padx=PAD, pady=PAD)
        editor.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(3, weight=1)

        # Title on its own row, buttons on a second row (they don't fit on one).
        ctk.CTkLabel(editor, text="Destinations  (Tmo = timeout secs)",
                     font=ctk.CTkFont(size=15, weight="bold")).grid(
            row=0, column=0, sticky="w", padx=PAD, pady=(PAD, 2))
        btnbar = ctk.CTkFrame(editor, fg_color="transparent")
        btnbar.grid(row=1, column=0, sticky="ew", padx=PAD, pady=(0, 4))
        ctk.CTkButton(btnbar, text="+ PACS / Storage", width=130,
                      command=lambda: self._add_blank(DEST_GROUP_STORAGE)
                      ).pack(side="left", padx=(0, 4))
        ctk.CTkButton(btnbar, text="+ Worklist / MPPS", width=140,
                      command=lambda: self._add_blank(DEST_GROUP_WORKLIST)
                      ).pack(side="left", padx=4)
        ctk.CTkButton(btnbar, text="+ HL7 / MLLP", width=110,
                      command=lambda: self._add_blank(DEST_GROUP_HL7)
                      ).pack(side="left", padx=4)
        ctk.CTkButton(btnbar, text="Export...", width=80,
                      command=self._export).pack(side="right", padx=(4, 0))
        ctk.CTkButton(btnbar, text="Import legacy folder...", width=150,
                      command=self._import_legacy).pack(side="right", padx=4)
        ctk.CTkButton(btnbar, text="Import file...", width=110,
                      command=self._import_file).pack(side="right", padx=4)

        self.rows_frame = ctk.CTkScrollableFrame(editor, height=300)
        self.rows_frame.grid(row=2, column=0, sticky="nsew", pady=PAD)
        self.rows_frame.grid_columnconfigure(0, weight=1)
        editor.grid_rowconfigure(2, weight=1)

        self._rows: list[_DestRow] = []
        self._load_rows()

        # Everything autosaves; this label just confirms it.
        self.saved_lbl = ctk.CTkLabel(self.body, text="Changes save automatically",
                                      text_color=MUTED, anchor="w")
        self.saved_lbl.grid(row=4, column=0, sticky="w", padx=PAD, pady=PAD)

        self._applied_scale = self.app.settings.ui_scale
        self._loaded = True   # enable autosave now that widgets are populated

    def _file_row(self, parent, row: int, label: str, value: str):
        ctk.CTkLabel(parent, text=label, anchor="w", width=200).grid(
            row=row, column=0, padx=PAD, pady=2, sticky="w")
        entry = ctk.CTkEntry(parent)
        if value:
            entry.insert(0, value)
        entry.grid(row=row, column=1, columnspan=2, padx=PAD, pady=2,
                   sticky="ew")
        entry.bind("<FocusOut>", lambda _e: self._autosave())
        ctk.CTkButton(parent, text="...", width=32,
                      command=lambda: self._browse_file(entry)).grid(
            row=row, column=3, padx=PAD, pady=2)
        return entry

    def _browse_file(self, entry) -> None:
        f = filedialog.askopenfilename(
            filetypes=[("Certificates/keys", "*.pem *.crt *.cer *.key"),
                       ("All files", "*.*")])
        if f:
            entry.delete(0, "end")
            entry.insert(0, f)
            self._autosave()

    def _load_rows(self) -> None:
        for r in self._rows:
            r.destroy()
        self._rows = []
        self._headers = []
        # Alphabetical within each group; groups shown with a header.
        nodes = sorted(self.app.destinations,
                       key=lambda n: ((n.group or DEST_GROUP_STORAGE).lower(),
                                      n.name.lower()))
        for node in nodes:
            self._rows.append(_DestRow(self.rows_frame, node,
                                       on_delete=self._delete_row,
                                       on_group_change=self._relayout,
                                       on_change=self._autosave))
        self._relayout()

    def _relayout(self) -> None:
        """(Re)place every row under a header for its *current* group value, so
        a row always sits in the section matching its Group dropdown - including
        a freshly added blank row and any row whose group was just changed."""
        for h in getattr(self, "_headers", []):
            h.destroy()
        self._headers = []
        rows = sorted(self._rows,
                      key=lambda r: (r.group.get().lower(),
                                     r.name.get().strip().lower()))
        # Always show both group headers so it's obvious you can add to either.
        current = None
        for grp in DEST_GROUPS:
            hdr = ctk.CTkLabel(self.rows_frame, text=grp.upper(), anchor="w",
                               text_color=MUTED,
                               font=ctk.CTkFont(size=12, weight="bold"))
            hdr.grid(sticky="w", padx=4, pady=(8, 0))
            self._headers.append(hdr)
            for row in rows:
                if row.group.get() == grp:
                    row.grid_forget()
                    row.grid(sticky="ew", pady=1)

    def _add_blank(self, group: str = DEST_GROUP_STORAGE) -> None:
        port = {DEST_GROUP_STORAGE: 104, DEST_GROUP_WORKLIST: 105,
                DEST_GROUP_HL7: 2575}.get(group, 104)
        row = _DestRow(self.rows_frame,
                       Node(name="", aetitle="", host="", port=port,
                            group=group),
                       on_delete=self._delete_row,
                       on_group_change=self._relayout,
                       on_change=self._autosave, app=self.app)
        self._rows.append(row)
        self._relayout()
        # Scroll the new row into view - a new HL7/MLLP or Worklist row lands at
        # the bottom of a long list, so without this it looks like nothing
        # happened. Also confirm in the status line.
        self._scroll_into_view(row)
        row.name.focus_set()
        self._flash_saved(f"Added a blank {group} row below - fill it in")
        # New blank row has no AE/host yet, so _autosave won't persist it until
        # it's filled in (to_node skips empty rows).

    def _scroll_into_view(self, row) -> None:
        self.rows_frame.update_idletasks()
        canvas = getattr(self.rows_frame, "_parent_canvas", None)
        if canvas is None:
            return
        try:
            inner_h = self.rows_frame.winfo_height() or 1
            canvas.yview_moveto(max(0.0, min(1.0, row.winfo_y() / inner_h)))
        except Exception:  # noqa: BLE001
            pass

    def _append_row(self, node: Node) -> None:
        """Add a row for ``node`` (caller calls ``_relayout`` when done)."""
        self._rows.append(_DestRow(self.rows_frame, node,
                                   on_delete=self._delete_row,
                                   on_group_change=self._relayout,
                                   on_change=self._autosave, app=self.app))

    def _delete_row(self, row: _DestRow) -> None:
        row.destroy()
        self._rows.remove(row)
        self._relayout()
        self._autosave()

    def _check_updates(self) -> None:
        self.app._check_updates_async(manual=True)

    def _change_appearance(self, mode: str) -> None:
        ctk.set_appearance_mode(mode)
        self._autosave()

    # -- autosave --------------------------------------------------------
    def _autosave(self) -> None:
        """Persist settings + destinations immediately (no Save button). Called
        from field focus-out, toggles, and row edits. The heavy UI rescale is
        NOT done here - only the value is stored; `_on_scale_pick` applies it."""
        if not getattr(self, "_loaded", False):
            return
        s = self.app.settings
        s.my_aetitle = self.my_ae.get().strip() or "DICOMTOOLKIT"
        s.appearance = self.appearance.get()
        s.ui_scale = SCALE_OPTIONS.get(self.text_size.get(), DEFAULT_SCALE)
        s.tls_verify = bool(self.tls_verify.get())
        s.tls_ca_file = self.tls_ca.get().strip()
        s.tls_cert_file = self.tls_cert.get().strip()
        s.tls_key_file = self.tls_key.get().strip()
        s.bug_report_email = self.bug_email.get().strip()
        try:
            config.save_settings(s)
            nodes = self._collect_rows()
            self.app.destinations = nodes
            config.save_destinations(nodes)
            self.app.broadcast_destinations_changed()
            self._flash_saved(f"Saved ({len(nodes)} destination(s))")
        except Exception as exc:  # noqa: BLE001
            self._flash_saved(f"Save failed: {exc}", ok=False)
        # AE-title feedback shows inline (at the field), not down here.
        self._validate_my_ae()

    def _validate_my_ae(self) -> None:
        """Show any My-AE-Title violation inline, right at the field."""
        problem = validate_aetitle(self.my_ae.get().strip())
        self.my_ae.configure(
            border_color="#d9695f" if problem else self._ae_def_border)
        if hasattr(self, "ae_warn"):
            self.ae_warn.configure(
                text=(f"Invalid AE Title: {problem}" if problem else ""))

    def _flash_saved(self, text: str, ok: bool = True) -> None:
        if hasattr(self, "saved_lbl"):
            self.saved_lbl.configure(
                text=f"✓ {text}" if ok else f"⚠ {text}",
                text_color=(MUTED if ok else "#d9695f"))

    def _on_scale_pick(self, _name: str) -> None:
        # Just persist the choice (instant). The heavy rescale is applied only
        # on restart or when the user clicks "Apply now".
        self._autosave()
        self._flash_saved("UI scale saved - applies on restart (or Apply now)")

    def _apply_scale_now(self) -> None:
        val = SCALE_OPTIONS.get(self.text_size.get(), DEFAULT_SCALE)
        if abs(val - self._applied_scale) > 1e-6:
            apply_scale(val)
            self._applied_scale = val

    def _import_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Import destinations (CSV or JSON)",
            filetypes=[("Destinations", "*.csv *.json"),
                       ("CSV", "*.csv"), ("JSON", "*.json"),
                       ("All files", "*.*")])
        if not path:
            return
        try:
            res = import_any(Path(path))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Import failed", str(exc))
            return
        self._merge_result(res)

    def _import_legacy(self) -> None:
        folder = filedialog.askdirectory(
            title="Select folder containing DCMSend/QueryMove/DropMove CSVs")
        if not folder:
            return
        res = import_legacy(Path(folder))
        if not res.source_files:
            messagebox.showwarning("Import",
                                   "No legacy CSV files found in that folder.")
            return
        self._merge_result(res)

    def _merge_result(self, res) -> None:
        """Merge an ImportResult into the editor by DICOM identity."""
        existing = {(n.aetitle.upper(), n.host, n.port)
                    for n in self._collect_rows()}
        added = 0
        for n in res.nodes:
            if (n.aetitle.upper(), n.host, n.port) not in existing:
                self._append_row(n)
                existing.add((n.aetitle.upper(), n.host, n.port))
                added += 1
        if added:
            self._relayout()
            self._autosave()
        msg = [f"Imported {added} new destination(s) from "
               f"{', '.join(res.source_files)}."]
        if res.conflicts:
            msg.append("\nConflicts (same name, different endpoint):")
            msg.extend("  - " + c for c in res.conflicts)
        if res.warnings:
            msg.append("\nWarnings:")
            msg.extend("  - " + w for w in res.warnings)
        if added:
            msg.append("\nSaved automatically.")
        messagebox.showinfo("Import complete", "\n".join(msg))

    def _export(self) -> None:
        nodes = self._collect_rows()
        if not nodes:
            messagebox.showinfo("Export", "No destinations to export.")
            return
        path = filedialog.asksaveasfilename(
            title="Export destinations",
            defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("JSON", "*.json")],
            initialfile="destinations.csv")
        if not path:
            return
        try:
            if Path(path).suffix.lower() == ".json":
                export_json(nodes, Path(path))
            else:
                export_csv(nodes, Path(path))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Export failed", str(exc))
            return
        messagebox.showinfo("Export",
                            f"Exported {len(nodes)} destination(s) to:\n{path}")

    def _collect_rows(self) -> list[Node]:
        nodes = []
        for r in self._rows:
            n = r.to_node()
            if n:
                nodes.append(n)
        return nodes

