"""File tool panels: Tag List, Modify, Split Multiframe, Dump."""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from .. import config
from ..tools import fileops
from ..tools import compare
from ..tools import dicomdir
from ..tools import dicomtags
from ..tools import enhanced
from ..tools import phi
from ..tools import tagclass
from ..tools import conformance
from ..tools import validity
from ..net import scu
from ..store.processing import ReceiverConfig
from .base import ToolPanel
from .batch import BatchRunner
from .table import SortableTable
from .theme import MUTED
from .widgets import (DestinationPicker, StepWizard, build_drop_zone,
                      run_threaded, PAD)


def _split(text: str) -> list[str]:
    return [p.strip() for p in text.split("|") if p.strip()]


# Tag Lister results table. "phi" is hidden unless Flag PHI is on.
_TL_COLS = [
    ("status", "St", 38, "str"),
    ("phi", "PHI", 46, "str"),
    ("cls", "Class", 110, "str"),
    ("tag", "Tag", 150, "str"),
    ("vr", "VR", 46, "str"),
    ("keyword", "Keyword", 230, "str"),
    ("value", "Value", 360, "str"),
]


def _folder_totals(files) -> dict:
    totals: dict = {}
    for f in files:
        k = str(Path(f).parent)
        totals[k] = totals.get(k, 0) + 1
    return totals


class TagListPanel(ToolPanel):
    title = "Tag Lister"
    description = ("Inspect a DICOM header. Drop a file, or drop/open a folder "
                   "(subfolders are searched) to load the first DICOM found.")

    def build(self) -> None:
        self._rows = []        # all parsed tag rows for the loaded file
        self._path = None
        self._folder_sources = []   # folder(s) last dropped/opened (for DICOMDIR)
        self._conf = ({}, [], "")   # (per_tag code map, missing list, note)
        bar = ctk.CTkFrame(self.body, border_width=2,
                           border_color=("gray60", "gray45"), corner_radius=10)
        bar.grid(row=0, column=0, sticky="ew", padx=PAD, pady=PAD)
        ctk.CTkButton(bar, text="Open file...",
                      command=self._open, width=100).pack(side="left", padx=6,
                                                          pady=8)
        ctk.CTkButton(bar, text="Open folder...",
                      command=self._open_folder, width=110).pack(side="left",
                                                                 padx=2, pady=8)
        self.drop_hint = ctk.CTkLabel(
            bar, text="…or drag a file or folder here", text_color=MUTED)
        self.drop_hint.pack(side="left", padx=8)
        ctk.CTkButton(bar, text="Clear", width=70, command=self._clear).pack(
            side="right", padx=6, pady=8)
        # Export the loaded header as a formula-safe CSV that Tag Compare can
        # load as one side (Images mode) - saved snapshots can be diffed later
        # without needing both DICOM files to hand.
        self.export_btn = ctk.CTkButton(
            bar, text="Export tags...", width=120, command=self._export)
        self.export_btn.pack(side="right", padx=2, pady=8)
        # Build a media file-set (DICOMDIR) from the loaded folder(s) - handy
        # for importing a PACS export into a VNA / workstation as DICOM media.
        self.dicomdir_btn = ctk.CTkButton(
            bar, text="Create DICOMDIR...", width=150,
            command=self._make_dicomdir)
        self.dicomdir_btn.pack(side="right", padx=2, pady=8)
        self.path_lbl = ctk.CTkLabel(bar, text="", text_color=MUTED)
        self.path_lbl.pack(side="left", padx=PAD)

        def enter():
            bar.configure(border_color="#4f9dde")

        def leave():
            bar.configure(border_color=("gray60", "gray45"))

        if not self.app.enable_drop(bar, self._on_drop, enter, leave):
            self.drop_hint.configure(text="")
        else:
            self.app.enable_drop(self.drop_hint, self._on_drop, enter, leave)

        # Search / filter across any column (tag, VR, keyword, value).
        searchbar = ctk.CTkFrame(self.body, fg_color="transparent")
        searchbar.grid(row=1, column=0, sticky="ew", padx=PAD)
        searchbar.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(searchbar, text="Search").grid(row=0, column=0,
                                                    padx=(0, PAD))
        self.search = ctk.CTkEntry(
            searchbar, placeholder_text="filter tag / VR / keyword / value "
            "(e.g. 0010, PatientName, CT) - space-separated terms all match")
        self.search.grid(row=0, column=1, sticky="ew")
        self.search.bind("<KeyRelease>", lambda _e: self._render())
        self.match_lbl = ctk.CTkLabel(searchbar, text="", text_color=MUTED,
                                      width=140)
        self.match_lbl.grid(row=0, column=2, padx=PAD)

        # Multi-select class toggles (Patient / Study / Series / ...).
        classbar = ctk.CTkFrame(self.body, fg_color="transparent")
        classbar.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(2, 0))
        ctk.CTkLabel(classbar, text="Show classes:").pack(side="left",
                                                          padx=(0, PAD))
        self.class_vars = {}
        for cls in tagclass.CLASSES:
            var = ctk.CTkCheckBox(classbar, text=cls, width=20,
                                  command=self._render)
            var.select()
            var.pack(side="left", padx=4)
            self.class_vars[cls] = var
        ctk.CTkButton(classbar, text="All", width=46,
                      command=lambda: self._set_all_classes(True)).pack(
            side="left", padx=(PAD, 2))
        ctk.CTkButton(classbar, text="None", width=52,
                      command=lambda: self._set_all_classes(False)).pack(
            side="left", padx=2)

        # Validity: VR/value check always; optional IOD conformance overlay,
        # plus multi-select status filters.
        valbar = ctk.CTkFrame(self.body, fg_color="transparent")
        valbar.grid(row=3, column=0, sticky="ew", padx=PAD, pady=(2, 0))
        self.conf_chk = ctk.CTkCheckBox(valbar, text="Check IOD conformance",
                                        command=self._reload_for_conf)
        if not conformance.available():
            self.conf_chk.configure(state="disabled",
                                    text="Check IOD conformance (unavailable)")
        self.conf_chk.pack(side="left", padx=(0, PAD))
        ctk.CTkLabel(valbar, text="Show status:").pack(side="left")
        self.status_vars = {}
        for key in validity.CATEGORIES:
            cb = ctk.CTkCheckBox(
                valbar, width=20, command=self._render,
                text=f"{validity.ICONS[key]} {validity.LABELS[key]}")
            cb.select()
            cb.pack(side="left", padx=4)
            self.status_vars[key] = cb

        # PHI flagging, on its own row below the validity row: mark which tags
        # carry patient identity, with per-type choices (direct identifier /
        # quasi / review). Same PS3.15-grounded rules + icons as the PHI Check
        # tool. When on, the list is filtered to the selected PHI types.
        phibar = ctk.CTkFrame(self.body, fg_color="transparent")
        phibar.grid(row=4, column=0, sticky="ew", padx=PAD, pady=(2, 0))
        self.phi_chk = ctk.CTkCheckBox(phibar, text="⚑ Flag PHI",
                                       command=self._render)
        self.phi_chk.pack(side="left", padx=(0, PAD))
        ctk.CTkLabel(phibar, text="type:").pack(side="left")
        self.phi_type_vars = {}
        for cat in (phi.IDENTITY, phi.QUASI, phi.POSSIBLE):
            cb = ctk.CTkCheckBox(
                phibar, width=20, command=self._render,
                text=f"{phi.ICONS[cat]} {phi.LABELS[cat]}")
            cb.select()
            cb.pack(side="left", padx=4)
            self.phi_type_vars[cat] = cb

        # Results: the shared sortable table. Tag values can be PHI, so they
        # live only in this on-screen table - never mirrored to the log file.
        self.summary = ctk.CTkLabel(self.body, text="", text_color=MUTED,
                                    anchor="w", justify="left")
        self.summary.grid(row=5, column=0, sticky="ew", padx=PAD, pady=(4, 0))
        self.table = SortableTable(self.body, _TL_COLS, filter_box=False,
                                   selection_bar=False, selectmode="none",
                                   height=16)
        self.table.stretch_column("value")
        self.table.grid(row=6, column=0, sticky="nsew", padx=PAD, pady=(2, PAD))
        for key, col in validity.COLORS.items():
            if col:
                self.table.tag_style(f"st_{key}", foreground=col)
        for cat, col in phi.COLORS.items():
            self.table.tag_style(f"phi_{cat}", foreground=col)
        # Let the table (body) take most of the height; the log below keeps a
        # smaller strip for DICOMDIR / status messages.
        self.grid_rowconfigure(1, weight=3)
        self.body.grid_configure(sticky="nsew")
        self.body.grid_rowconfigure(6, weight=1)

    def on_show(self) -> None:
        self.table.restyle()

    def _set_all_classes(self, on: bool) -> None:
        for v in self.class_vars.values():
            v.select() if on else v.deselect()
        self._render()

    def _on_drop(self, dropped: list) -> None:
        self._ingest([Path(p) for p in dropped])

    def _ingest(self, paths: list) -> None:
        """Load a dropped/opened DICOM. A file loads directly; a folder is
        searched recursively (subfolders included, no DICOMDIR needed) and the
        first DICOM found is loaded."""
        files = [p for p in paths if p.is_file()]
        if files:
            self._folder_sources = []
            self._load(files[0])
            return
        folders = [p for p in paths if p.is_dir()]
        if not folders:
            return
        self._folder_sources = list(folders)
        self.path_lbl.configure(text="Scanning folder...")

        def work():
            found: list[Path] = []
            for d in folders:
                found.extend(fileops.find_dicom_files(d))
            # Prefer a real instance over a DICOMDIR index if both are present.
            non_dir = [f for f in found if f.name.upper() != "DICOMDIR"]
            return non_dir or found

        def done(found):
            if not found:
                self.path_lbl.configure(text="")
                self.log.set_text("No DICOM files found in the dropped "
                                  "folder(s) (searched subfolders too).")
                return
            note = f"(1 of {len(found):,} found)" if len(found) > 1 else ""
            self._load(found[0], note=note)

        def err(exc, tb):
            self.path_lbl.configure(text="")
            self.log.set_text(f"[ERROR] {exc}")

        run_threaded(self, work, done, err)

    def _clear(self) -> None:
        self._rows = []
        self._path = None
        self._folder_sources = []
        self._conf = ({}, [], "")
        self.log.clear()
        self.search.delete(0, "end")
        for v in self.class_vars.values():
            v.select()
        for v in self.status_vars.values():
            v.select()
        self.phi_chk.deselect()
        for v in self.phi_type_vars.values():
            v.select()
        self.table.clear()
        self.summary.configure(text="")
        self.match_lbl.configure(text="")
        self.path_lbl.configure(text="")

    def _open(self) -> None:
        p = filedialog.askopenfilename(
            title="Select a DICOM file",
            filetypes=[("DICOM", "*.dcm *.dic *.ima"), ("All files", "*.*")])
        if p:
            self._folder_sources = []
            self._load(Path(p))

    def _open_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select a folder of DICOM files")
        if folder:
            self._ingest([Path(folder)])

    def _make_dicomdir(self) -> None:
        """Build a conformant media file-set (DICOMDIR) from the loaded
        folder(s) - a copy suitable for importing into a VNA / workstation as
        DICOM media. Prompts for a folder if none is loaded. Sources are left
        untouched; the copy goes into a new folder the user chooses."""
        folders = list(getattr(self, "_folder_sources", []))
        if not folders:
            picked = filedialog.askdirectory(
                title="Select a folder of DICOM files to index")
            if not picked:
                return
            folders = [Path(picked)]
        parent = filedialog.askdirectory(
            title="Choose where to create the DICOMDIR file-set")
        if not parent:
            return
        out = dicomdir.unique_dir(Path(parent),
                                  (folders[0].name or "dicom") + "_fileset")
        self.path_lbl.configure(text="Building DICOMDIR...")
        self.log.set_text(f"Building DICOMDIR from {len(folders)} folder(s)\n"
                          f"  -> {out}\n(searching subfolders...)")
        self.dicomdir_btn.configure(state="disabled")

        def work():
            return dicomdir.make_dicomdir(folders, out, progress=lambda _m: None)

        def done(res):
            self.path_lbl.configure(text="")
            self.dicomdir_btn.configure(state="normal")
            if res.dicomdir:
                extra = (f"  Records via fallback: {res.custom:,}\n"
                         if res.custom else "")
                self.log.set_text(
                    "DICOMDIR file-set created.\n\n"
                    f"  Instances indexed: {res.added:,}\n"
                    f"  Patients: {res.patients}   Studies: {res.studies}   "
                    f"Series: {res.series}\n"
                    f"  Skipped (non-DICOM / invalid): {res.skipped:,}\n"
                    f"{extra}\n"
                    f"  Output folder: {out}\n"
                    f"  Index file:    {res.dicomdir}\n\n"
                    "Import this folder as DICOM media on the VNA / workstation.")
            else:
                self.log.set_text("No DICOMDIR written - no valid DICOM "
                                  "instances were found in the folder(s).")

        def err(exc, tb):
            self.path_lbl.configure(text="")
            self.dicomdir_btn.configure(state="normal")
            self.log.set_text(f"[ERROR] {exc}")

        run_threaded(self, work, done, err)

    def _export(self) -> None:
        """Export the loaded header to CSV (tag, VR, keyword, value). The whole
        header is written, untruncated - the on-screen search / class / status
        filters only affect the view, not the export - so the file is a faithful
        snapshot. Tag Compare's Images mode can load it as one side."""
        if not self._path or not self._rows:
            messagebox.showinfo("Tag Lister", "Load a DICOM file first.",
                                parent=self)
            return
        out = filedialog.asksaveasfilename(
            title="Export tag listing", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
            initialfile=f"{Path(self._path).stem}_tags.csv")
        if not out:
            return

        def work():
            # Re-read untruncated: the on-screen list clips long values, but a
            # snapshot meant for comparison must carry the whole value.
            rows = fileops.list_tags(self._path, max_value_len=None)
            compare.write_tags_csv(rows, out)
            return len(rows)

        def done(n):
            # Count only - no tag values - in the audit log (values may be PHI).
            if self.log._logger:
                self.log._logger.info(
                    "Tag Lister: exported %d element(s) to %s", n,
                    Path(out).name)
            messagebox.showinfo("Tag Lister",
                                f"Exported {n} element(s) to:\n{out}",
                                parent=self)

        def err(exc, tb):
            messagebox.showerror("Tag Lister", f"Export failed:\n{exc}",
                                 parent=self)

        run_threaded(self, work, done, err)

    def _reload_for_conf(self) -> None:
        if self._path is not None:
            self._load(self._path)

    def _load(self, path: Path, note: str = "") -> None:
        self._path = path
        self.path_lbl.configure(text=f"{path.name}  {note}".strip())
        self.log.clear()
        want_conf = bool(self.conf_chk.get())

        def work():
            rows = fileops.list_tags(path)
            conf = (conformance.issues_for_file(path) if want_conf
                    else ({}, [], ""))
            return rows, conf

        def done(result):
            self._rows, self._conf = result
            # One status line in the audit log (no tag values - those may be PHI).
            self.log._logger and self.log._logger.info(
                "Tag Lister: %s - %d element(s)", path.name, len(self._rows))
            self._render()

        def err(exc, tb):
            self._rows = []
            self._conf = ({}, [], "")
            self.log.set_text(f"[ERROR] {exc}")

        run_threaded(self, work, done, err)

    def _row_status(self, row) -> str:
        """Validity bucket (valid/error/warn/na) for a row - IOD conformance
        code (when checked) overrides VR validity."""
        code = None
        m = tagclass._TAG_RE.search(row.tag or "")
        if m:
            key = int(m.group(1), 16) << 16 | int(m.group(2), 16)
            code = self._conf[0].get(key)
        return validity.status(row.vr, row.value, code)

    def _row_phi(self, row) -> str:
        """PHI category (phi.classify) for a row, or CLEAR if the tag string
        can't be parsed into a (group, element)."""
        m = tagclass._TAG_RE.search(row.tag or "")
        if not m:
            return phi.CLEAR
        cat, _reason = phi.classify(int(m.group(1), 16), int(m.group(2), 16),
                                    row.vr, row.keyword)
        return cat

    def _render(self) -> None:
        """Populate the results table, filtered by the search terms (all must
        match somewhere in a row) AND the selected classes / statuses / PHI
        types. Tag values live only in this table - never in the log file."""
        terms = [t for t in self.search.get().lower().split() if t]
        sel = {c for c, v in self.class_vars.items() if v.get()}
        sel_status = {k for k, v in self.status_vars.items() if v.get()}
        phi_on = bool(self.phi_chk.get())
        # When flagging PHI, the list is filtered to the selected PHI types
        # (direct identifier / quasi / review); non-PHI (clear) tags drop out.
        sel_phi = ({c for c, v in self.phi_type_vars.items() if v.get()}
                   if phi_on else set())
        visible = (["status"] + (["phi"] if phi_on else [])
                   + ["cls", "tag", "vr", "keyword", "value"])
        self.table.set_visible_columns(visible)

        phi_counts = {phi.IDENTITY: 0, phi.QUASI: 0, phi.POSSIBLE: 0}
        rows_out = []
        for idx, r in enumerate(self._rows):
            cls = tagclass.classify_tag_str(r.tag)
            if cls not in sel:
                continue
            st = self._row_status(r)
            if st not in sel_status:
                continue
            hay = f"{r.tag} {r.vr} {r.keyword} {r.value} {cls}".lower()
            if not all(t in hay for t in terms):
                continue
            cat = None
            if phi_on:
                cat = self._row_phi(r)
                if cat not in sel_phi:
                    continue
                phi_counts[cat] = phi_counts.get(cat, 0) + 1
            vals = {"status": validity.ICONS[st],
                    "phi": phi.ICONS[cat] if phi_on else "",
                    "cls": cls, "tag": r.tag, "vr": r.vr,
                    "keyword": r.keyword, "value": r.value}
            tag = f"phi_{cat}" if phi_on else f"st_{st}"
            rows_out.append((idx, vals, tag))
        self.table.set_rows(rows_out)
        shown = len(rows_out)

        # Summary strip above the table: IOD conformance roll-up + PHI legend.
        _per_tag, _missing, _note = self._conf
        parts = []
        if self.conf_chk.get():
            if _note:
                parts.append(f"[IOD conformance] {_note}")
            elif self._rows:
                warn = sum(1 for c in _per_tag.values() if c == "TagUnexpected")
                err = sum(1 for c in _per_tag.values() if c != "TagUnexpected")
                if warn or err or _missing:
                    parts.append(
                        f"[IOD conformance]  {len(_missing)} required MISSING,  "
                        f"{err} error(s),  {warn} not-in-IOD (⚠)")
                else:
                    parts.append("[IOD conformance]  conformant - no issues")
            if _missing:
                parts.append("  missing: " + ", ".join(_missing[:12])
                             + (" ..." if len(_missing) > 12 else ""))
        if phi_on:
            legend = "   ".join(f"{phi.ICONS[c]} {phi.LABELS[c]}"
                                for c in (phi.IDENTITY, phi.QUASI,
                                          phi.POSSIBLE))
            parts.append(
                f"[PHI]  {legend}   —   {phi_counts[phi.IDENTITY]} direct, "
                f"{phi_counts[phi.QUASI]} quasi, {phi_counts[phi.POSSIBLE]} "
                "review")
        self.summary.configure(text="\n".join(parts))

        total = len(self._rows)
        filtered = (bool(terms) or len(sel) < len(self.class_vars)
                    or len(sel_status) < len(self.status_vars) or phi_on)
        self.match_lbl.configure(
            text=f"{shown} of {total}" if filtered else f"{total} element(s)")


class _DropSourceMixin:
    """Shared Add Files / Add Folder / drag-drop into ``self.files``.

    Tools that accumulate many folders (send, modify, dump, ...) leave
    ``LOAD_REPLACES`` False so each load *appends*. Single-record tools (the
    demographic editors, the QA check) set it True so each load *replaces* the
    queue - loading a new folder swaps out the previous one instead of piling
    both together.
    """

    LOAD_REPLACES = False

    def _make_source(self, action_verb: str = "Run", extra_buttons=None):
        verb = "Load" if self.LOAD_REPLACES else "Add"
        specs = [(f"{verb} Files...", self._add_files, 120),
                 (f"{verb} Folder...", self._add_folder, 130),
                 ("Clear", self._clear, 70)]
        if extra_buttons:
            specs += extra_buttons
        zone, self.count_lbl = build_drop_zone(
            self.app, self.body, self._on_drop, action_verb, specs)
        return zone

    @property
    def _verbed(self) -> str:
        return "Loaded" if self.LOAD_REPLACES else "Added"

    def _begin_load(self):
        # Replace-mode tools show one record at a time, so start the log fresh
        # on each load - otherwise the bottom log keeps stale folder lines from
        # the previously loaded study.
        if self.LOAD_REPLACES:
            self.log.clear()

    def _clear(self):
        self.files = []
        self.log.clear()
        self._update_count()

    def _ingest(self, paths) -> None:
        """Expand dropped/selected paths (folders + .zip archives) to DICOM
        files on a worker thread, then replace or append the queue."""
        paths = [Path(p) for p in paths]
        if not paths:
            return
        self._begin_load()
        replace = self.LOAD_REPLACES
        base = [] if replace else list(self.files)
        self.count_lbl.configure(text="Scanning (expanding any zips)...")

        def work():
            return fileops.expand_sources(paths)

        def done(found):
            found = list(found)
            self.files = found if replace else base + found
            self.log.write(f"{self._verbed} {len(found):,} file(s).")
            self._update_count()

        run_threaded(self, work, done)

    def _add_files(self):
        chosen = filedialog.askopenfilenames(
            filetypes=[("DICOM / Zip", "*.dcm *.dic *.ima *.zip"),
                       ("All files", "*.*")])
        self._ingest(chosen)

    def _add_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            self._ingest([folder])

    def _on_drop(self, dropped: list):
        self._ingest(dropped)

    def _update_count(self):
        self.files = list(dict.fromkeys(self.files))
        self.count_lbl.configure(text=f"{len(self.files):,} file(s).")

    def requeue(self, requeue_paths: list):
        self.files = list(dict.fromkeys(Path(p) for p in requeue_paths))
        self._update_count()

    def _cancel(self):
        self.runner.cancel()

    def _workers_control(self, btnbar):
        ctk.CTkLabel(btnbar, text="Parallel").pack(side="left", padx=(PAD, 4))
        self.workers = ctk.CTkOptionMenu(
            btnbar, values=["1", "2", "4", "6", "8"], width=64)
        self.workers.set(str(self.app.settings.file_workers))
        self.workers.pack(side="left")

    def _get_workers(self):
        try:
            w = int(self.workers.get())
        except (ValueError, AttributeError):
            w = 8
        if self.app.settings.file_workers != w:
            self.app.settings.file_workers = w
            config.save_settings(self.app.settings)
        return w


class ModifyPanel(_DropSourceMixin, ToolPanel):
    title = "Modify Header"
    description = ("Batch tag editor: load a study, then for each row pick any "
                   "of its tags from the dropdown (or type a name / ggggeeee "
                   "code), choose Set a value or Remove, then Apply.")

    def build(self) -> None:
        self.files: list[Path] = []
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)
        self.log.configure(height=80)
        self.body.grid_configure(sticky="nsew")
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(4, weight=1)

        self._make_source("Apply").grid(row=0, column=0, sticky="ew", padx=PAD,
                                        pady=PAD)

        opsframe = ctk.CTkFrame(self.body)
        opsframe.grid(row=1, column=0, sticky="ew", padx=PAD, pady=PAD)
        ctk.CTkLabel(opsframe, text="Action").grid(row=0, column=0, padx=PAD)
        ctk.CTkLabel(opsframe, text="Tag (choose or type)").grid(row=0, column=1)
        ctk.CTkLabel(opsframe, text="= resolved tag").grid(row=0, column=2)
        ctk.CTkLabel(opsframe, text="New value (for Set)").grid(
            row=0, column=3)
        ctk.CTkLabel(opsframe, text="Valid?").grid(row=0, column=4, padx=PAD)
        self._common = [""] + dicomtags.common_tag_labels()
        self.op_rows = []
        for i in range(4):
            action = ctk.CTkOptionMenu(
                opsframe, values=["set", "remove"], width=90,
                command=lambda _v, r=i: self._update_row(r))
            action.grid(row=i + 1, column=0, padx=PAD, pady=3)
            tag = ctk.CTkComboBox(opsframe, values=self._common, width=230,
                                  command=lambda _v, r=i: self._update_row(r))
            tag.set("")
            tag.grid(row=i + 1, column=1, padx=PAD, pady=3)
            name = ctk.CTkLabel(opsframe, text="", width=160, anchor="w",
                                text_color=MUTED)
            name.grid(row=i + 1, column=2, padx=PAD, pady=3, sticky="w")
            val = ctk.CTkEntry(opsframe, width=240)
            val.grid(row=i + 1, column=3, padx=PAD, pady=3)
            vok = ctk.CTkLabel(opsframe, text="", width=150, anchor="w",
                               justify="left", wraplength=190, text_color=MUTED)
            vok.grid(row=i + 1, column=4, padx=PAD, pady=3, sticky="w")
            for w in (tag, val):
                try:
                    w._entry.bind("<KeyRelease>",
                                  lambda _e, r=i: self._update_row(r))
                except Exception:  # noqa: BLE001
                    pass
            self.op_rows.append((action, tag, name, val, vok))

        self.in_place = ctk.CTkCheckBox(
            self.body, text="Overwrite files in place (else write to ./modified)")
        self.in_place.grid(row=2, column=0, sticky="w", padx=PAD, pady=PAD)

        btnbar = ctk.CTkFrame(self.body, fg_color="transparent")
        btnbar.grid(row=3, column=0, sticky="w", padx=PAD, pady=(0, PAD))
        self.btn = ctk.CTkButton(btnbar, text="Apply", command=self._run)
        self.btn.pack(side="left")
        self.cancel_btn = ctk.CTkButton(btnbar, text="Cancel",
                                        command=self._cancel, width=80,
                                        state="disabled", fg_color="#a33",
                                        hover_color="#c44")
        self.cancel_btn.pack(side="left", padx=PAD)
        self._workers_control(btnbar)

        self.runner = BatchRunner(self, verb="changed")
        self.runner.build(self.body).grid(row=4, column=0, sticky="nsew",
                                          padx=PAD, pady=(0, PAD))

    def _update_row(self, i: int) -> None:
        """Refresh a row's resolved-tag label and its value-validity note."""
        action, tag, name, val, vok = self.op_rows[i]
        t, kw = dicomtags.resolve_tag(tag.get())
        if t is not None:
            name.configure(text=f"= {kw or 'private'} "
                                f"({t.group:04X},{t.element:04X})",
                           text_color=MUTED)
        elif tag.get().strip():
            name.configure(text="unknown tag", text_color="#d9695f")
        else:
            name.configure(text="")
        text, color, _ok = self._value_check(action.get(), t, val.get())
        vok.configure(text=text, text_color=color)

    @staticmethod
    def _value_check(action: str, tag, value: str):
        """(note, colour, ok) for a row's value given its resolved tag. Checks
        the value against the tag's VR; 'remove', an unresolved tag, a dual/
        unknown VR, and an empty value (which just clears the tag) are never
        flagged as errors."""
        if action == "remove" or tag is None:
            return "", MUTED, True
        vr = dicomtags.vr_for_tag(tag)
        if not vr or " or " in vr:
            return f"{vr or '?'} - not checked", MUTED, True
        if value == "":
            return f"{vr} - empties tag", MUTED, True
        ok, msg = dicomtags.validate(vr, value)
        if ok:
            return f"{vr} OK", MUTED, True
        return f"{vr}: {msg}", "#d9695f", False

    def _update_count(self):
        super()._update_count()
        self._refresh_tag_choices()

    def _refresh_tag_choices(self) -> None:
        """Offer the tags present in the loaded study (the first file's header)
        in every row's dropdown, so any tag in the study is one pick away.
        Typing a keyword or ggggeeee code still works for tags you want to add.
        Falls back to the common-tag list when nothing is loaded."""
        choices = self._common
        if self.files:
            labels = dicomtags.file_tag_labels(self.files[0])
            if labels:
                choices = [""] + labels
        for _action, tag, _name, _val, _vok in self.op_rows:
            try:
                tag.configure(values=choices)
            except Exception:  # noqa: BLE001
                pass

    def _run(self) -> None:
        if not self.files:
            self.log.write("No files selected.")
            return
        ops = []
        invalid = []
        for action, tag, _name, val, _vok in self.op_rows:
            raw = tag.get().strip()
            if not raw:
                continue
            t, _kw = dicomtags.resolve_tag(raw)
            if t is None:
                self.log.write(f"Skipping unrecognized tag: {raw!r}")
                continue
            act = action.get()
            if act == "set":
                note, _c, ok = self._value_check(act, t, val.get())
                if not ok:
                    invalid.append(f"{raw} -> {note}")
            ops.append(fileops.ModifyOp(tag=dicomtags.to_hex(t),
                                        action=act, value=val.get()))
        if invalid:
            for line in invalid:
                self.log.write(f"Invalid value: {line}")
            self.log.write("Fix the value(s) shown in red, then Apply again.")
            return
        if not ops:
            self.log.write("No operations defined.")
            return
        files = list(self.files)
        total = len(files)
        in_place = bool(self.in_place.get())
        self.btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.log.write(f"--- Modifying {total:,} file(s) ---")

        def worker():
            return fileops.modify_files(
                files, ops, in_place=in_place, progress=self.progress,
                on_item=self.runner.on_item,
                should_cancel=lambda: self.runner.cancelled,
                workers=self._get_workers())

        def on_done():
            self.btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")

        self.runner.run(total, "modify", worker, on_done=on_done,
                        folder_totals=_folder_totals(files))


class SplitPanel(_DropSourceMixin, ToolPanel):
    title = "Split Multiframe"
    description = "Split multi-frame DICOM objects into single-frame files."

    def build(self) -> None:
        self.files: list[Path] = []
        self.out_dir: Path | None = None
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)
        self.log.configure(height=80)
        self.body.grid_configure(sticky="nsew")
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(3, weight=1)

        self._make_source("Split").grid(row=0, column=0, sticky="ew", padx=PAD,
                                        pady=PAD)

        outbar = ctk.CTkFrame(self.body, fg_color="transparent")
        outbar.grid(row=1, column=0, sticky="ew", padx=PAD)
        ctk.CTkButton(outbar, text="Output folder...",
                      command=self._pick_out).pack(side="left")
        self.out_lbl = ctk.CTkLabel(outbar, text="(not set)",
                                    text_color=MUTED)
        self.out_lbl.pack(side="left", padx=PAD)

        btnbar = ctk.CTkFrame(self.body, fg_color="transparent")
        btnbar.grid(row=2, column=0, sticky="w", padx=PAD, pady=PAD)
        self.btn = ctk.CTkButton(btnbar, text="Split", command=self._run)
        self.btn.pack(side="left")
        self.cancel_btn = ctk.CTkButton(btnbar, text="Cancel",
                                        command=self._cancel, width=80,
                                        state="disabled", fg_color="#a33",
                                        hover_color="#c44")
        self.cancel_btn.pack(side="left", padx=PAD)
        self._workers_control(btnbar)

        self.runner = BatchRunner(self, verb="split")
        self.runner.build(self.body).grid(row=3, column=0, sticky="nsew",
                                          padx=PAD, pady=(0, PAD))

    def _pick_out(self) -> None:
        folder = filedialog.askdirectory()
        if folder:
            self.out_dir = Path(folder)
            self.out_lbl.configure(text=folder)

    def _run(self) -> None:
        if not self.files:
            self.log.write("No files selected.")
            return
        out = self.out_dir or (self.files[0].parent / "split")
        files = list(self.files)
        total = len(files)
        self.btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.log.write(f"--- Splitting {total:,} file(s) -> {out} ---")

        def worker():
            return fileops.split_multiframe(
                files, out, progress=self.progress,
                on_item=self.runner.on_item,
                should_cancel=lambda: self.runner.cancelled,
                workers=self._get_workers())

        def on_done():
            self.btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")

        self.runner.run(total, "split", worker, on_done=on_done,
                        folder_totals=_folder_totals(files))


class EnhancedPanel(_DropSourceMixin, ToolPanel):
    title = "Enhanced -> Classic"
    description = ("Convert Enhanced CT/MR/PET multi-frame objects to classic "
                  "single-frame DICOM (functional groups flattened).")

    def build(self) -> None:
        self.files: list[Path] = []
        self.out_dir: Path | None = None
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)
        self.log.configure(height=80)
        self.body.grid_configure(sticky="nsew")
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(4, weight=1)

        self._make_source("Convert").grid(row=0, column=0, sticky="ew",
                                           padx=PAD, pady=PAD)

        outbar = ctk.CTkFrame(self.body, fg_color="transparent")
        outbar.grid(row=1, column=0, sticky="ew", padx=PAD)
        ctk.CTkButton(outbar, text="Output folder...",
                      command=self._pick_out).pack(side="left")
        self.out_lbl = ctk.CTkLabel(outbar, text="(default: ./classic beside "
                                    "each source)", text_color=MUTED)
        self.out_lbl.pack(side="left", padx=PAD)

        opts = ctk.CTkFrame(self.body, fg_color="transparent")
        opts.grid(row=2, column=0, sticky="w", padx=PAD, pady=(PAD, 0))
        self.new_series = ctk.CTkCheckBox(opts, text="New Series UID (recommended)")
        self.new_series.select()
        self.new_series.pack(side="left")
        self.split_stacks = ctk.CTkCheckBox(
            opts, text="Split stacks/dimensions into separate series")
        self.split_stacks.pack(side="left", padx=PAD)

        btnbar = ctk.CTkFrame(self.body, fg_color="transparent")
        btnbar.grid(row=3, column=0, sticky="w", padx=PAD, pady=PAD)
        self.btn = ctk.CTkButton(btnbar, text="Convert", command=self._run)
        self.btn.pack(side="left")
        self.cancel_btn = ctk.CTkButton(btnbar, text="Cancel", width=80,
                                        command=self._cancel, state="disabled",
                                        fg_color="#a33", hover_color="#c44")
        self.cancel_btn.pack(side="left", padx=PAD)
        self._workers_control(btnbar)

        self.runner = BatchRunner(self, verb="converted")
        self.runner.build(self.body).grid(row=4, column=0, sticky="nsew",
                                          padx=PAD, pady=(0, PAD))

    def _pick_out(self) -> None:
        folder = filedialog.askdirectory()
        if folder:
            self.out_dir = Path(folder)
            self.out_lbl.configure(text=folder)

    def _run(self) -> None:
        if not self.files:
            self.log.write("No files selected.")
            return
        out = self.out_dir or (self.files[0].parent / "classic")
        files = list(self.files)
        total = len(files)
        new_series = bool(self.new_series.get())
        split = bool(self.split_stacks.get())
        self.btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.log.write(f"--- Converting {total:,} file(s) -> {out} "
                       f"(new series: {'yes' if new_series else 'no'}, "
                       f"split stacks: {'yes' if split else 'no'}) ---")

        self._last_result = None

        def worker():
            res = enhanced.convert_enhanced(
                files, out, new_series=new_series, split_stacks=split,
                on_item=self.runner.on_item,
                should_cancel=lambda: self.runner.cancelled,
                workers=self._get_workers())
            self._last_result = res
            return res

        def on_done():
            self.btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")
            r = self._last_result
            if r is not None:
                self.log.write(
                    f"[SUMMARY] converted {r.converted:,} enhanced file(s) "
                    f"-> {r.frames_written:,} classic instance(s) in "
                    f"{r.series_written:,} series; {r.skipped:,} skipped, "
                    f"{len(r.errors):,} error(s).")

        self.runner.run(total, "enhanced", worker, on_done=on_done,
                        folder_totals=_folder_totals(files))


class DumpPanel(_DropSourceMixin, ToolPanel):
    title = "Folder Dump"
    description = "Scan files/folders and export study/exam metadata to CSV."

    def build(self) -> None:
        self.files: list[Path] = []
        self._last_dump = None
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)
        self.log.configure(height=80)
        self.body.grid_configure(sticky="nsew")
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(2, weight=1)

        self._make_source("Scan").grid(row=0, column=0, sticky="ew", padx=PAD,
                                       pady=PAD)

        btnbar = ctk.CTkFrame(self.body, fg_color="transparent")
        btnbar.grid(row=1, column=0, sticky="w", padx=PAD, pady=PAD)
        self.btn = ctk.CTkButton(btnbar, text="Scan + Export CSV",
                                 command=self._run)
        self.btn.pack(side="left")
        self.cancel_btn = ctk.CTkButton(btnbar, text="Cancel",
                                        command=self._cancel, width=80,
                                        state="disabled", fg_color="#a33",
                                        hover_color="#c44")
        self.cancel_btn.pack(side="left", padx=PAD)
        self._workers_control(btnbar)

        self.runner = BatchRunner(self, verb="read")
        self.runner.build(self.body).grid(row=2, column=0, sticky="nsew",
                                          padx=PAD, pady=(0, PAD))

    def _run(self) -> None:
        if not self.files:
            self.log.write("Add files or a folder first.")
            return
        files = list(self.files)
        total = len(files)
        self.btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.log.write(f"--- Scanning {total:,} file(s) ---")

        def worker():
            self._last_dump = fileops.dump_files(
                files, progress=self.progress, on_item=self.runner.on_item,
                should_cancel=lambda: self.runner.cancelled,
                workers=self._get_workers())
            return self._last_dump

        def on_done():
            self.btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")
            res = self._last_dump
            if res and res.rows:
                out = filedialog.asksaveasfilename(
                    defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                    initialfile="dump.csv")
                if out:
                    fileops.write_dump_csv(res, Path(out))
                    self.log.write(f"Saved {len(res.rows):,} rows to {out}")

        self.runner.run(total, "dump", worker, on_done=on_done,
                        folder_totals=_folder_totals(files))


class DicomDirPanel(_DropSourceMixin, ToolPanel):
    title = "Make DICOMDIR"
    description = ("Build a DICOM media file-set (DICOMDIR) from files / folders "
                   "- a standard-conformant copy you can import as DICOM media "
                   "into a VNA or workstation. The source files are left "
                   "untouched.")
    LOAD_REPLACES = False

    def build(self) -> None:
        self.files: list[Path] = []
        self.out_dir: Path | None = None
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)
        self.log.configure(height=80)
        self.body.grid_configure(sticky="nsew")
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(3, weight=1)

        self._make_source("Build").grid(row=0, column=0, sticky="ew", padx=PAD,
                                        pady=PAD)

        outbar = ctk.CTkFrame(self.body, fg_color="transparent")
        outbar.grid(row=1, column=0, sticky="ew", padx=PAD)
        ctk.CTkButton(outbar, text="Output folder...",
                      command=self._pick_out).pack(side="left")
        self.out_lbl = ctk.CTkLabel(
            outbar, text="(you'll be asked where to create it)",
            text_color=MUTED)
        self.out_lbl.pack(side="left", padx=PAD)
        ctk.CTkLabel(outbar, text="File-set ID").pack(side="left", padx=(PAD, 4))
        self.fsid = ctk.CTkEntry(outbar, width=150)
        self.fsid.insert(0, "DCMTOOLKIT")
        self.fsid.pack(side="left")

        btnbar = ctk.CTkFrame(self.body, fg_color="transparent")
        btnbar.grid(row=2, column=0, sticky="w", padx=PAD, pady=PAD)
        self.btn = ctk.CTkButton(btnbar, text="Build DICOMDIR",
                                 command=self._run)
        self.btn.pack(side="left")
        self.cancel_btn = ctk.CTkButton(btnbar, text="Cancel",
                                        command=self._cancel, width=80,
                                        state="disabled", fg_color="#a33",
                                        hover_color="#c44")
        self.cancel_btn.pack(side="left", padx=PAD)

        self.runner = BatchRunner(self, verb="indexed")
        self.runner.build(self.body).grid(row=3, column=0, sticky="nsew",
                                          padx=PAD, pady=(0, PAD))

    def _pick_out(self) -> None:
        folder = filedialog.askdirectory(
            title="Choose where to create the DICOMDIR file-set")
        if folder:
            self.out_dir = Path(folder)
            self.out_lbl.configure(text=folder)

    def _run(self) -> None:
        if not self.files:
            self.log.write("Add files or a folder first.")
            return
        files = list(self.files)
        parent = self.out_dir
        if parent is None:
            picked = filedialog.askdirectory(
                title="Choose where to create the DICOMDIR file-set")
            if not picked:
                return
            parent = Path(picked)
        out = dicomdir.unique_dir(parent, f"{files[0].parent.name or 'dicom'}"
                                          "_fileset")
        fsid = self.fsid.get().strip() or "DCMTOOLKIT"
        total = len(files)
        self.btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.log.write(f"--- Building DICOMDIR from {total:,} file(s) -> "
                       f"{out} ---")
        self._last = None

        def worker():
            self._last = dicomdir.make_dicomdir(
                files, out, fileset_id=fsid, progress=self.progress,
                on_item=self.runner.on_item,
                should_cancel=lambda: self.runner.cancelled)
            return self._last

        def on_done():
            self.btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")
            r = self._last
            if r and r.dicomdir:
                self.log.write(
                    f"[SUMMARY] {r.added:,} instance(s) -> {r.patients} "
                    f"patient(s), {r.studies} study(ies), {r.series} series; "
                    f"{r.skipped:,} skipped"
                    + (f", {r.custom:,} via fallback records" if r.custom
                       else "") + ".")
                self.log.write(f"DICOMDIR: {r.dicomdir}")
            elif r:
                self.log.write("No file-set written (no valid instances).")

        self.runner.run(total, "dicomdir", worker, on_done=on_done,
                        folder_totals=_folder_totals(files))


class DeidentifyPanel(_DropSourceMixin, ToolPanel):
    title = "De-identify Files"
    description = ("Anonymize / morph / pixel-blank local DICOM files to an "
                  "output folder (same engine as the Store Receiver).")

    def build(self) -> None:
        self.files: list[Path] = []
        self.base_dir: Path | None = None
        self.out_dir: Path | None = None

        self.log.configure(height=80)
        self.body.grid_configure(sticky="nsew")
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(0, weight=1)

        # Three steps: Select files -> Configure de-identify -> Run (+ optional
        # C-STORE of the output). Next is gated so you can't reach the options
        # without files; the finish button runs the de-identification.
        self.wiz = StepWizard(
            self.body, ["Select files", "Configure de-identify", "Run"],
            on_finish=self._run, finish_text="De-identify",
            validate=self._validate_step)
        self.wiz.grid(row=0, column=0, sticky="nsew", padx=PAD, pady=PAD)

        # -- Step 1: select files --
        sel = self.wiz.step(0)
        sel.grid_rowconfigure(0, weight=1)
        zone, self.count_lbl = build_drop_zone(
            self.app, sel, self._on_drop, "De-identify",
            [("Add Files...", self._add_files, 110),
             ("Add Folder...", self._add_folder, 120),
             ("Output folder...", self._pick_out, 130),
             ("Clear", self._clear, 70)])
        zone.grid(row=0, column=0, sticky="ew")

        # -- Step 2: configure --
        self.wiz.step(1).grid_rowconfigure(0, weight=1)
        form = ctk.CTkScrollableFrame(self.wiz.step(1))
        form.grid(row=0, column=0, sticky="nsew")
        form.grid_columnconfigure(1, weight=1)
        r = 0

        def row(label, widget):
            nonlocal r
            ctk.CTkLabel(form, text=label, anchor="w", width=170).grid(
                row=r, column=0, sticky="w", padx=PAD, pady=3)
            widget.grid(row=r, column=1, sticky="ew", padx=PAD, pady=3)
            r += 1
            return widget

        def entry(width=280):
            return ctk.CTkEntry(form, width=width)

        # Anonymization profile selector: applies a saved profile's flags +
        # per-tag rules. "Custom" means use the checkboxes/fields below as-is.
        self._profile_rules: list = []
        profbar = ctk.CTkFrame(form, fg_color="transparent")
        self.profile_menu = ctk.CTkOptionMenu(
            profbar, width=240, values=self._profile_names(),
            command=self._on_profile)
        self.profile_menu.set("Custom")
        self.profile_menu.pack(side="left")
        ctk.CTkButton(profbar, text="Manage profiles…", width=140,
                      command=self._manage_profiles).pack(side="left", padx=PAD)
        self.rules_lbl = ctk.CTkLabel(profbar, text="", text_color=MUTED)
        self.rules_lbl.pack(side="left", padx=4)
        row("Profile", profbar)

        basicbar = ctk.CTkFrame(form, fg_color="transparent")
        self.basic_profile = ctk.CTkCheckBox(
            basicbar, text="DICOM PS3.15 Basic Confidentiality Profile "
            "(recommended)")
        self.basic_profile.select()   # safe default: actually de-identify
        self.basic_profile.pack(side="left")
        ctk.CTkButton(basicbar, text="What's in Basic?", width=120,
                      command=self._explain_basic).pack(side="left", padx=PAD)
        row("", basicbar)
        self.retain_dates = ctk.CTkCheckBox(
            form, text="   └ retain study dates (longitudinal)")
        row("", self.retain_dates)
        self.rm_private = ctk.CTkCheckBox(form, text="Remove private tags")
        self.rm_private.select()
        row("", self.rm_private)
        self.rm_groups = row("Remove Groups (gggg|..)", entry())
        self.rm_tags = row("Remove Tags (ggggeeee|..)", entry())
        self.anon_tags = ctk.CTkCheckBox(form, text="Anonymize tags via file")
        row("", self.anon_tags)
        anonbar = ctk.CTkFrame(form, fg_color="transparent")
        self.anon_file = ctk.CTkEntry(anonbar, width=360)
        self.anon_file.pack(side="left")
        ctk.CTkButton(anonbar, text="...", width=32,
                      command=lambda: self._browse_into(self.anon_file)).pack(
            side="left", padx=4)
        row("Anonymize File", anonbar)
        self.calc_dates = ctk.CTkCheckBox(
            form, text="Shift dates (DOB → 1900-01-01, keep age; "
            "study/series dates shifted to match)")
        row("", self.calc_dates)
        self.img_top = row("Remove Image Top %", entry(80))
        self.img_top_mod = row("  ...top modalities", entry())
        self.img_left = row("Remove Image Left %", entry(80))
        self.img_left_mod = row("  ...left modalities", entry())
        self.allow_burned_in = ctk.CTkCheckBox(
            form, text="Allow burned-in (skip the BurnedInAnnotation=YES guard)")
        row("", self.allow_burned_in)
        self.sanitize_enabled = ctk.CTkCheckBox(
            form, text="Structural sanitize (strip icon/overlay/curve/"
            "encapsulated carriers - for untrusted sources)")
        row("", self.sanitize_enabled)
        # Morphing: map tag values per-object from a crosswalk file.
        self._morph_targets = []        # [(hex, keyword)]
        common = [""] + dicomtags.common_tag_labels()
        self.morph_tags = ctk.CTkCheckBox(
            form, text="Enable morphing (set tag values per file from a "
            "crosswalk)")
        row("", self.morph_tags)

        # Key tag (the value looked up in the crosswalk).
        self.morph_key = ctk.CTkComboBox(form, values=common, width=260)
        self.morph_key.set("Accession Number (00080050)")
        row("Key tag (lookup)", self.morph_key)

        # Overwrite tags (set from the matching crosswalk row, in order).
        tbar = ctk.CTkFrame(form, fg_color="transparent")
        self.morph_target_combo = ctk.CTkComboBox(tbar, values=common, width=220)
        self.morph_target_combo.pack(side="left")
        ctk.CTkButton(tbar, text="+ Add", width=60,
                      command=self._morph_add_target).pack(side="left", padx=4)
        ctk.CTkButton(tbar, text="Clear", width=60, fg_color="gray40",
                      command=self._morph_clear_targets).pack(side="left")
        row("Overwrite tags", tbar)
        self.morph_targets_lbl = ctk.CTkLabel(form, text="(none)",
                                              text_color=MUTED, anchor="w")
        row("  → will set", self.morph_targets_lbl)

        # Crosswalk file + header option.
        morphbar = ctk.CTkFrame(form, fg_color="transparent")
        self.morph_file = ctk.CTkEntry(morphbar, width=320)
        self.morph_file.pack(side="left")
        ctk.CTkButton(morphbar, text="...", width=32,
                      command=self._browse_morph_file).pack(side="left", padx=4)
        self.morph_header = ctk.CTkCheckBox(morphbar, text="has header row")
        self.morph_header.select()
        self.morph_header.pack(side="left", padx=PAD)
        row("Crosswalk file (CSV)", morphbar)
        self.morph_hint = ctk.CTkLabel(
            form, text="CSV columns, in order: <key value>, then one column per "
            "overwrite tag above.", text_color=MUTED, anchor="w",
            font=ctk.CTkFont(size=11))
        row("", self.morph_hint)

        # -- Step 3: run (+ optional C-STORE of the output) --
        run = self.wiz.step(2)
        run.grid_rowconfigure(2, weight=1)
        sendbar = ctk.CTkFrame(run, fg_color="transparent")
        sendbar.grid(row=0, column=0, sticky="ew", pady=(0, 2))
        sendbar.grid_columnconfigure(1, weight=1)
        self.send_after = ctk.CTkCheckBox(
            sendbar, text="Then C-STORE output to:", command=self._toggle_send)
        self.send_after.grid(row=0, column=0, sticky="w")
        self.send_picker = DestinationPicker(sendbar, self.app, label="",
                                             remember_key="DeidentifySend")
        self.send_picker.grid(row=0, column=1, sticky="ew", padx=PAD)

        ctlbar = ctk.CTkFrame(run, fg_color="transparent")
        ctlbar.grid(row=1, column=0, sticky="w", pady=(0, 2))
        self.cancel_btn = ctk.CTkButton(ctlbar, text="Cancel",
                                        command=self._cancel, width=80,
                                        state="disabled", fg_color="#a33",
                                        hover_color="#c44")
        self.cancel_btn.pack(side="left")
        # Start over on the next study without closing the app: clear the
        # queue and jump back to step 1, keeping the options + output folder.
        self.reset_btn = ctk.CTkButton(
            ctlbar, text="↺ De-identify another", command=self._reset,
            width=170, fg_color="gray40", hover_color="gray30")
        self.reset_btn.pack(side="left", padx=PAD)
        self._workers_control(ctlbar)

        self.runner = BatchRunner(self, verb="written")
        self.runner.build(run).grid(row=2, column=0, sticky="nsew")

    def _validate_step(self, i: int):
        if i == 0 and not self.files:
            return False, "Add DICOM files or a folder first."
        return True, ""

    def _explain_basic(self) -> None:
        from .. import anon_profiles as ap
        messagebox.showinfo("PS3.15 Basic Confidentiality Profile",
                            ap.BASIC_PROFILE_EXPLANATION, parent=self)

    def _toggle_send(self) -> None:
        self.wiz.set_finish_text("De-identify + Send" if self.send_after.get()
                                 else "De-identify")

    def on_destinations_changed(self) -> None:
        self.send_picker.refresh()

    def _cancel(self):
        self.runner.cancel()

    def _reset(self) -> None:
        """Clear the file queue and return to step 1, ready for the next
        study, without restarting the app. Keeps the configured options and
        output folder so repeat de-identifications don't need reconfiguring."""
        if self.runner.is_running:
            self.log.write("A run is in progress - cancel it first.")
            return
        self.files = []
        self.base_dir = None
        self._update_count()
        self.log.clear()
        self.runner.reset()
        self.wiz.show(0)

    def _add_files(self):
        chosen = filedialog.askopenfilenames(
            filetypes=[("DICOM", "*.dcm *.dic *.ima"), ("All files", "*.*")])
        self.files.extend(Path(p) for p in chosen)
        self._update_count()

    def _add_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            self.base_dir = Path(folder)
            self.count_lbl.configure(text="Scanning folder...")

            def work():
                return fileops.find_dicom_files(Path(folder))

            def done(found):
                self.files.extend(found)
                self.log.write(f"Added {len(found):,} file(s) from {folder}")
                self._update_count()

            run_threaded(self, work, done)

    def _on_drop(self, dropped: list):
        chosen = [Path(p) for p in dropped]
        loose = [p for p in chosen if p.is_file()]
        self.files.extend(loose)
        if loose:
            self.log.write(f"Added {len(loose):,} dropped file(s).")
        folders = [p for p in chosen if p.is_dir()]
        if folders:
            self.base_dir = folders[0]
            self.count_lbl.configure(text="Scanning dropped folder(s)...")

            def work():
                return [(d, fileops.find_dicom_files(d)) for d in folders]

            def done(results):
                for d, found in results:
                    self.files.extend(found)
                    self.log.write(f"  + {d.name}:  {len(found):,} file(s)")
                self._update_count()

            run_threaded(self, work, done)
        else:
            self._update_count()

    def _pick_out(self):
        folder = filedialog.askdirectory()
        if folder:
            self.out_dir = Path(folder)
            self.log.write(f"Output: {folder}")

    def _browse_into(self, entry):
        f = filedialog.askopenfilename(filetypes=[("Text", "*.txt"),
                                                  ("All", "*.*")])
        if f:
            entry.delete(0, "end")
            entry.insert(0, f)

    def _update_count(self):
        self.files = list(dict.fromkeys(self.files))
        self.count_lbl.configure(text=f"{len(self.files):,} file(s).")

    def requeue(self, requeue_paths: list):
        self.files = list(dict.fromkeys(Path(p) for p in requeue_paths))
        self._update_count()

    # -- anonymization profiles -----------------------------------------
    def _profile_names(self) -> list[str]:
        from .. import anon_profiles as ap
        return ["Custom"] + [p.name for p in ap.load_profiles()]

    def _on_profile(self, name: str) -> None:
        from .. import anon_profiles as ap
        if name == "Custom":
            self._profile_rules = []
            self.rules_lbl.configure(text="")
            return
        prof = next((p for p in ap.load_profiles() if p.name == name), None)
        if prof is None:
            return
        (self.basic_profile.select if prof.basic_profile
         else self.basic_profile.deselect)()
        (self.retain_dates.select if prof.retain_dates
         else self.retain_dates.deselect)()
        (self.rm_private.select if prof.remove_private
         else self.rm_private.deselect)()
        self._profile_rules = prof.custom_rules()
        self.rules_lbl.configure(
            text=f"{len(self._profile_rules)} tag rule(s)")

    def _manage_profiles(self) -> None:
        from .anon_dialog import AnonProfileDialog

        def saved(active_name: str) -> None:
            self.profile_menu.configure(values=self._profile_names())
            if active_name in self._profile_names():
                self.profile_menu.set(active_name)
                self._on_profile(active_name)

        AnonProfileDialog(self.app, on_saved=saved,
                          select=self.profile_menu.get())

    def _cfg(self) -> ReceiverConfig:
        def to_int(s, d=0):
            try:
                return int(str(s).strip())
            except ValueError:
                return d
        return ReceiverConfig(
            basic_profile=bool(self.basic_profile.get()),
            retain_dates=bool(self.retain_dates.get()),
            custom_rules=list(self._profile_rules),
            remove_private_tags=bool(self.rm_private.get()),
            remove_groups=_split(self.rm_groups.get()),
            remove_tags=_split(self.rm_tags.get()),
            anonymize_tags=bool(self.anon_tags.get()),
            anonymize_file=self.anon_file.get().strip(),
            calculated_dates=bool(self.calc_dates.get()),
            remove_image_top=to_int(self.img_top.get(), 0),
            remove_image_top_modality=_split(self.img_top_mod.get()),
            remove_image_left=to_int(self.img_left.get(), 0),
            remove_image_left_modality=_split(self.img_left_mod.get()),
            allow_burned_in=bool(self.allow_burned_in.get()),
            sanitize_enabled=bool(self.sanitize_enabled.get()),
            morph_tags=bool(self.morph_tags.get()),
            morphing_file_format=self._morph_format(),
            morphing_file=self.morph_file.get().strip(),
            morph_has_header=bool(self.morph_header.get()),
        )

    # -- morphing helpers ------------------------------------------------
    def _resolve_hex(self, text: str):
        """(hex, keyword) for a tag picker value, or (None, '')."""
        try:
            tag, kw = dicomtags.resolve_tag(text)
            if tag is None:
                return None, ""
            return dicomtags.to_hex(tag), (kw or dicomtags.to_hex(tag))
        except Exception:  # noqa: BLE001
            return None, ""

    def _morph_add_target(self) -> None:
        hexv, kw = self._resolve_hex(self.morph_target_combo.get())
        if hexv and hexv not in [h for h, _ in self._morph_targets]:
            self._morph_targets.append((hexv, kw))
            self._refresh_morph_targets()

    def _morph_clear_targets(self) -> None:
        self._morph_targets = []
        self._refresh_morph_targets()

    def _refresh_morph_targets(self) -> None:
        self.morph_targets_lbl.configure(
            text=", ".join(kw for _, kw in self._morph_targets) or "(none)")

    def _morph_format(self) -> str:
        """Build 'key|target1|target2' from the pickers (empty if incomplete)."""
        key, _ = self._resolve_hex(self.morph_key.get())
        targets = [h for h, _ in self._morph_targets]
        if not key or not targets:
            return ""
        return "|".join([key] + targets)

    def _browse_morph_file(self) -> None:
        f = filedialog.askopenfilename(
            filetypes=[("Crosswalk", "*.csv *.txt"), ("All files", "*.*")])
        if f:
            self.morph_file.delete(0, "end")
            self.morph_file.insert(0, f)

    def _run(self):
        if not self.files:
            self.log.write("No files selected.")
            return
        out = self.out_dir or (self.files[0].parent / "deidentified")
        cfg = self._cfg()
        # Safety net: warn if the chosen options won't strip patient identity
        # (Basic Profile off and no anonymize-rules file -> name/ID/accession
        # would pass through untouched).
        if not cfg.basic_profile and not (cfg.anonymize_tags
                                          and cfg.anonymize_file):
            if not messagebox.askyesno(
                    "De-identification is OFF",
                    "The PS3.15 Basic Confidentiality Profile is unchecked and "
                    "no anonymize-rules file is set.\n\n"
                    "Patient Name, Patient ID, Accession Number and other "
                    "identifiers will NOT be removed.\n\n"
                    "Proceed anyway?"):
                self.log.write("Cancelled: Basic Profile was off "
                               "(no identifiers would be removed).")
                return
        # Resolve the send destination up front (on the UI thread).
        send_node = None
        if self.send_after.get():
            send_node = self.send_picker.get_node()
            if send_node is None:
                self.log.write("Pick a destination to send to, or untick "
                               "'Then C-STORE output'.")
                return
        files = list(self.files)
        base = self.base_dir
        total = len(files)
        self.wiz.set_busy(True)
        self.cancel_btn.configure(state="normal")
        self.log.write(f"--- De-identifying {total:,} file(s) -> {out} ---")
        self._last_deident = None

        def worker():
            res = fileops.deidentify_files(
                files, cfg, out, base_dir=base, progress=self.progress,
                on_item=self.runner.on_item,
                should_cancel=lambda: self.runner.cancelled,
                workers=self._get_workers())
            self._last_deident = res
            return res

        def on_done():
            self.wiz.set_busy(False)
            self.cancel_btn.configure(state="disabled")
            res = self._last_deident
            if send_node is not None and res and res.written_paths:
                self._send_output(send_node, list(res.written_paths))

        self.runner.run(total, "deident", worker, on_done=on_done,
                        folder_totals=_folder_totals(files))

    def _send_output(self, node, paths) -> None:
        """C-STORE the de-identified output to ``node`` (the pipeline step)."""
        my_ae = self.app.settings.my_aetitle
        tls = self.app.tls_args_for(node)
        self.log.write(f"--- C-STORE {len(paths):,} de-identified file(s) "
                       f"to {node.name} ({node.aetitle}@{node.host}:"
                       f"{node.port}) ---")
        self.wiz.set_busy(True)

        def work():
            return scu.c_store(my_ae, node, paths, progress=self.progress,
                               tls_args=tls)

        def done(result):
            self.log.write(f"[SEND DONE] {result.sent} sent, {result.failed} "
                           f"failed, {result.warnings} warning(s).")
            self.wiz.set_busy(False)

        def err(exc, tb):
            self.log.write(f"[SEND ERROR] {exc}")
            self.wiz.set_busy(False)

        run_threaded(self, work, done, err)
