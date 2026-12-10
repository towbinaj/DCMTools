"""Network tool panels: Echo, Echo-All, Send, Query/Move, Retrieve, Commit."""

from __future__ import annotations

import csv
import threading
import time
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, ttk

import customtkinter as ctk
from pydicom import dcmread
from pydicom.multival import MultiValue

from .. import config, paths
from ..net import scu
from ..tools.fileops import find_dicom_files, expand_sources
from .base import ToolPanel
from .batch import BatchRunner
from .datepicker import DateRangePicker
from .theme import MUTED, style_treeview
from .widgets import (DestinationPicker, build_drop_zone, run_threaded, PAD)


def _name_for_query(value: str) -> str:
    """Make a Patient Name field forgiving for C-FIND.

    DICOM matches Patient Name against the whole ``Last^First^Middle``
    structure, so a bare surname like ``smith`` only matches a record whose
    name is *exactly* ``smith`` with no given name. If the user didn't already
    supply a wildcard (``*``/``?``) or a ``^`` component separator, append ``*``
    so a plain surname does a prefix match (``smith`` -> ``smith*`` matches
    ``SMITH^JOHN``). Empty stays empty (universal match / return key).
    """
    v = value.strip()
    if not v or any(c in v for c in "*?^"):
        return v
    return v + "*"


def _study_label(ds) -> str:
    """One-line description of a C-FIND study match for the results dropdown,
    including the Accession Number (blank if the archive didn't return one)."""
    def g(attr):
        return str(getattr(ds, attr, "") or "")
    acc = g("AccessionNumber")
    mod = g("ModalitiesInStudy")
    n = g("NumberOfStudyRelatedInstances")
    parts = [
        g("PatientName") or "?",
        g("PatientID") or "?",
        f"Acc {acc}" if acc else "Acc -",
        g("StudyDescription"),
        g("StudyDate"),
    ]
    if mod:
        parts.append(mod)
    if n:
        parts.append(f"{n} img")
    return "  |  ".join(p for p in parts if p)


# Query/Move results table: (column id, heading, width px, sort kind).
_QM_COLS = [
    ("name", "Patient Name", 180, "str"),
    ("pid", "Patient ID", 110, "str"),
    ("acc", "Accession", 110, "str"),
    ("desc", "Description", 180, "str"),
    ("date", "Study Date", 95, "date"),
    ("time", "Study Time", 85, "str"),
    ("mod", "Modality", 110, "str"),
    ("img", "Images", 65, "num"),
]


def _study_row(ds) -> dict:
    """Display values (one per table column) for a C-FIND study match."""
    def g(attr):
        v = getattr(ds, attr, None)
        if v is None:
            return ""
        # Multi-valued elements (e.g. ModalitiesInStudy) come back as a
        # pydicom MultiValue; join them instead of showing the list repr.
        if isinstance(v, MultiValue):
            return "/".join(str(x) for x in v)
        return str(v)
    d = g("StudyDate")
    date_disp = (f"{d[:4]}-{d[4:6]}-{d[6:8]}"
                 if len(d) == 8 and d.isdigit() else d)
    t = g("StudyTime").split(".")[0]   # drop fractional seconds
    time_disp = (f"{t[:2]}:{t[2:4]}:{t[4:6]}"
                 if len(t) >= 6 and t[:6].isdigit()
                 else (f"{t[:2]}:{t[2:4]}" if len(t) >= 4 and t[:4].isdigit()
                       else t))
    return {"name": g("PatientName"), "pid": g("PatientID"),
            "acc": g("AccessionNumber"), "desc": g("StudyDescription"),
            "date": date_disp, "time": time_disp,
            "mod": g("ModalitiesInStudy"),
            "img": g("NumberOfStudyRelatedInstances")}


class EchoPanel(ToolPanel):
    title = "C-Echo"
    description = "Verify connectivity to a remote DICOM node (DICOM ping)."

    def build(self) -> None:
        self.picker = DestinationPicker(self.body, self.app,
                                        remember_key="EchoPanel")
        self.picker.grid(row=0, column=0, sticky="ew", padx=PAD, pady=PAD)

        self.btn = ctk.CTkButton(self.body, text="Send C-ECHO",
                                 command=self._run)
        self.btn.grid(row=1, column=0, sticky="w", padx=PAD, pady=(0, PAD))

    def on_destinations_changed(self) -> None:
        self.picker.refresh()

    def _run(self) -> None:
        node = self.picker.get_node()
        if not node:
            self.log.write("No destination selected.")
            return
        self.btn.configure(state="disabled")
        self.log.write(f"--- Echo to {node.name} ---")
        my_ae = self.app.settings.my_aetitle
        tls = self.app.tls_args_for(node)

        def work():
            return scu.c_echo(my_ae, node, timeout=node.timeout,
                              progress=self.progress, tls_args=tls)

        def done(result):
            mark = "OK" if result.success else "FAIL"
            self.log.write(f"[{mark}] {result.message}")
            self.btn.configure(state="normal")

        def err(exc, tb):
            self.log.write(f"[ERROR] {exc}")
            self.btn.configure(state="normal")

        run_threaded(self, work, done, err)


class EchoAllPanel(ToolPanel):
    title = "Echo All (health)"
    description = ("Ping every saved destination with C-ECHO and show which are "
                  "reachable.")

    _COLS = [("name", "Destination"), ("ae", "AE Title"),
             ("host", "Host : Port"), ("group", "Group"),
             ("status", "Status"), ("lat", "Latency")]

    def build(self) -> None:
        self._sort_col = "name"
        self._sort_desc = False
        self._filter = "All"
        self._results: dict[str, dict] = {}
        self._cells: dict[str, tuple] = {}

        # Body fills the panel; the log row is hidden so it must not keep a
        # weighted (empty) row, which is what left the big blank area below.
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)
        self.body.grid_configure(sticky="nsew")
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(1, weight=1)
        self.log.grid_remove()

        bar = ctk.CTkFrame(self.body, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=PAD, pady=PAD)
        self.test_btn = ctk.CTkButton(bar, text="Test All", width=100,
                                      command=self._test_all)
        self.test_btn.pack(side="left")
        ctk.CTkLabel(bar, text="Show").pack(side="left", padx=(PAD, 4))
        self.filter_btn = ctk.CTkSegmentedButton(
            bar, values=["All", "OK", "Fail"], command=self._on_filter)
        self.filter_btn.set("All")
        self.filter_btn.pack(side="left")
        self.summary = ctk.CTkLabel(bar, text="", text_color=MUTED)
        self.summary.pack(side="left", padx=PAD)

        self.table = ctk.CTkScrollableFrame(self.body)
        self.table.grid(row=1, column=0, sticky="nsew", padx=PAD, pady=(0, PAD))
        self.table.grid_columnconfigure(0, weight=3, minsize=180)  # name
        self.table.grid_columnconfigure(1, weight=2, minsize=130)  # AE
        self.table.grid_columnconfigure(2, weight=2, minsize=160)  # host:port
        self.table.grid_columnconfigure(3, weight=1, minsize=120)  # group
        self.table.grid_columnconfigure(4, weight=1, minsize=110)  # status
        self.table.grid_columnconfigure(5, weight=1, minsize=90)   # latency

        self._sync_results()

    def on_destinations_changed(self) -> None:
        self._sync_results()

    @staticmethod
    def _key(node) -> str:
        return f"{node.aetitle}@{node.host}:{node.port}"

    def _sync_results(self) -> None:
        """Rebuild the results map from destinations, keeping prior statuses."""
        old = self._results
        self._results = {}
        for node in self.app.destinations:
            k = self._key(node)
            r = old.get(k) or {"status": "—", "ms": None, "ok": None}
            r["node"] = node
            self._results[k] = r
        self._render_table()

    # -- sorting / filtering --------------------------------------------
    def _sort_by(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col, self._sort_desc = col, False
        self._render_table()

    def _on_filter(self, value: str) -> None:
        self._filter = value
        self._render_table()

    def _passes_filter(self, r: dict) -> bool:
        if self._filter == "OK":
            return r["ok"] is True
        if self._filter == "Fail":
            return r["ok"] is False
        return True

    def _sort_key(self, r: dict):
        node = r["node"]
        col = self._sort_col
        if col == "ae":
            return node.aetitle.lower()
        if col == "host":
            return (node.host, node.port)
        if col == "group":
            return (node.group or "").lower()
        if col == "status":
            # OK first (asc), then failures, then untested.
            return 0 if r["ok"] else (1 if r["ok"] is False else 2)
        if col == "lat":
            return r["ms"] if r["ms"] is not None else 1 << 30
        return node.name.lower()

    @staticmethod
    def _status_color(r: dict):
        if r["ok"] is True:
            return "#2a2"
        if r["ok"] is False:
            return "#d33"
        return MUTED

    def _render_table(self) -> None:
        for w in self.table.winfo_children():
            w.destroy()
        self._cells = {}

        for ci, (ckey, ctext) in enumerate(self._COLS):
            arrow = ("  ▼" if self._sort_desc else "  ▲") \
                if self._sort_col == ckey else ""
            ctk.CTkButton(
                self.table, text=ctext + arrow, anchor="w", height=28,
                fg_color=("gray82", "gray26"), text_color=("gray10", "gray90"),
                hover_color=("gray72", "gray34"),
                font=ctk.CTkFont(weight="bold"),
                command=lambda k=ckey: self._sort_by(k)).grid(
                row=0, column=ci, sticky="ew", padx=1, pady=(0, 2))

        rows = [r for r in self._results.values() if self._passes_filter(r)]
        rows.sort(key=self._sort_key, reverse=self._sort_desc)
        if not rows:
            msg = ("No destinations - add some in Settings."
                   if not self._results else
                   f"No destinations match '{self._filter}'.")
            ctk.CTkLabel(self.table, text=msg, text_color=MUTED).grid(
                row=1, column=0, columnspan=len(self._COLS), sticky="w",
                padx=6, pady=6)
            return
        for i, r in enumerate(rows, start=1):
            node = r["node"]
            ctk.CTkLabel(self.table, text=node.name, anchor="w").grid(
                row=i, column=0, sticky="ew", padx=4, pady=1)
            ctk.CTkLabel(self.table, text=node.aetitle, anchor="w",
                         text_color=MUTED).grid(row=i, column=1, sticky="ew",
                                                padx=4)
            ctk.CTkLabel(self.table, text=f"{node.host}:{node.port}",
                         anchor="w", text_color=MUTED).grid(
                row=i, column=2, sticky="ew", padx=4)
            ctk.CTkLabel(self.table, text=node.group or "", anchor="w",
                         text_color=MUTED).grid(row=i, column=3, sticky="ew",
                                                padx=4)
            st = ctk.CTkLabel(self.table, text=r["status"], anchor="w",
                              text_color=self._status_color(r))
            st.grid(row=i, column=4, sticky="ew", padx=4)
            lat = ctk.CTkLabel(
                self.table, anchor="w", text_color=MUTED,
                text=(f"{r['ms']} ms" if r["ms"] is not None else "—"))
            lat.grid(row=i, column=5, sticky="ew", padx=4)
            self._cells[self._key(node)] = (st, lat)

    def _set_status(self, key: str, status: str, ms, ok) -> None:
        r = self._results.get(key)
        if r is None:
            return
        r.update(status=status, ms=ms, ok=ok)
        cell = self._cells.get(key)
        if cell:
            st, lat = cell
            st.configure(text=status, text_color=self._status_color(r))
            lat.configure(text=f"{ms} ms" if ms is not None else "—")

    # -- test ------------------------------------------------------------
    def _test_all(self) -> None:
        nodes = list(self.app.destinations)
        if not nodes:
            return
        self.test_btn.configure(state="disabled")
        self.summary.configure(text=f"Testing 0/{len(nodes)} ...")
        my_ae = self.app.settings.my_aetitle
        done_count = {"n": 0, "ok": 0}
        lock = threading.Lock()

        for node in nodes:
            key = self._key(node)
            self._set_status(key, "testing...", None, None)

            def work(n=node):
                t0 = time.time()
                res = scu.c_echo(my_ae, n, timeout=min(n.timeout, 15),
                                 tls_args=self.app.tls_args_for(n))
                return res, int((time.time() - t0) * 1000)

            def done(result, n=node, key=key):
                res, ms = result
                if res.success:
                    self._set_status(key, "OK", ms, True)
                else:
                    self._set_status(key, "FAIL", None, False)
                with lock:
                    done_count["n"] += 1
                    if res.success:
                        done_count["ok"] += 1
                    n_done = done_count["n"]
                    self.summary.configure(
                        text=f"Tested {n_done}/{len(nodes)}  "
                             f"({done_count['ok']} OK, "
                             f"{n_done - done_count['ok']} fail)")
                if n_done == len(nodes):
                    self.test_btn.configure(state="normal")
                    self._render_table()  # apply sort/filter to final results

            def err(exc, tb, key=key):
                self._set_status(key, "ERROR", None, False)
                with lock:
                    done_count["n"] += 1
                    n_done = done_count["n"]
                if n_done == len(nodes):
                    self.test_btn.configure(state="normal")
                    self._render_table()

            run_threaded(self, work, done, err)


class SendPanel(ToolPanel):
    title = "Send (C-Store)"
    description = "Send DICOM files or a folder to a destination."

    def build(self) -> None:
        self.grid_rowconfigure(1, weight=1)
        self.grid_rowconfigure(2, weight=0)
        self.log.configure(height=90)
        self.body.grid_configure(sticky="nsew")
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(5, weight=1)

        self.picker = DestinationPicker(self.body, self.app,
                                        remember_key="SendPanel")
        self.picker.grid(row=0, column=0, sticky="ew", padx=PAD, pady=PAD)

        self.files: list[Path] = []
        zone, self.count_lbl = build_drop_zone(
            self.app, self.body, self._on_drop, "Send",
            [("Add Files...", self._add_files, 110),
             ("Add Folder...", self._add_folder, 120),
             ("Clear", self._clear, 70)])
        zone.grid(row=1, column=0, sticky="ew", padx=PAD, pady=PAD)

        runbar = ctk.CTkFrame(self.body, fg_color="transparent")
        runbar.grid(row=3, column=0, sticky="ew", padx=PAD, pady=(PAD, 0))
        self.btn = ctk.CTkButton(runbar, text="Send", command=self._run)
        self.btn.pack(side="left")
        self.cancel_btn = ctk.CTkButton(runbar, text="Cancel",
                                        command=self._cancel, width=80,
                                        state="disabled", fg_color="#a33",
                                        hover_color="#c44")
        self.cancel_btn.pack(side="left", padx=PAD)
        ctk.CTkLabel(runbar, text="Parallel").pack(side="left", padx=(PAD, 4))
        self.workers = ctk.CTkOptionMenu(
            runbar, values=["1", "2", "4", "6", "8"], width=64)
        self.workers.set(str(self.app.settings.send_workers))
        self.workers.pack(side="left")

        self.runner = BatchRunner(self, verb="sent")
        self.runner.build(self.body).grid(row=5, column=0, sticky="nsew",
                                          padx=PAD, pady=PAD)

    def on_destinations_changed(self) -> None:
        self.picker.refresh()

    def _cancel(self) -> None:
        self.runner.cancel()

    def _ingest(self, paths) -> None:
        """Expand selected/dropped paths (folders + .zip archives) to DICOM
        files on a worker thread, then append to the queue."""
        paths = [Path(p) for p in paths]
        if not paths:
            return
        self.count_lbl.configure(text="Scanning (expanding any zips)...")

        def work():
            return expand_sources(paths)

        def done(found):
            found = list(found)
            self.files.extend(found)
            self.log.write(f"Added {len(found):,} file(s).")
            self._update_count()

        run_threaded(self, work, done)

    def _add_files(self) -> None:
        chosen = filedialog.askopenfilenames(
            title="Select DICOM files or a .zip",
            filetypes=[("DICOM / Zip", "*.dcm *.dic *.ima *.zip"),
                       ("All files", "*.*")])
        self._ingest(chosen)

    def _add_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select folder of DICOM files")
        if folder:
            self._ingest([folder])

    def _on_drop(self, dropped: list) -> None:
        self._ingest(dropped)

    def _clear(self) -> None:
        self.files = []
        self._update_count()

    def _update_count(self) -> None:
        self.files = list(dict.fromkeys(self.files))
        self.count_lbl.configure(text=f"{len(self.files):,} file(s) queued.")

    def requeue(self, requeue_paths: list) -> None:
        self.files = list(dict.fromkeys(Path(p) for p in requeue_paths))
        self._update_count()

    def _run(self) -> None:
        node = self.picker.get_node()
        if not node:
            self.log.write("No destination selected.")
            return
        if not self.files:
            self.log.write("No files queued.")
            return
        self.btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        my_ae = self.app.settings.my_aetitle
        files = list(self.files)
        total = len(files)
        tls = self.app.tls_args_for(node)
        try:
            workers = int(self.workers.get())
        except ValueError:
            workers = 8
        # Persist the chosen parallelism.
        if self.app.settings.send_workers != workers:
            self.app.settings.send_workers = workers
            config.save_settings(self.app.settings)
        # Per-folder totals so folder completion is accurate with parallel sends.
        folder_totals = {}
        for f in files:
            k = str(f.parent)
            folder_totals[k] = folder_totals.get(k, 0) + 1
        self.log.write(f"--- Sending {total:,} file(s) in "
                       f"{len(folder_totals)} folder(s) to {node.name} "
                       f"using {workers} parallel association(s) ---")

        def worker():
            return scu.c_store(my_ae, node, files, progress=self.progress,
                               should_cancel=lambda: self.runner.cancelled,
                               timeout=node.timeout, tls_args=tls,
                               on_file=self.runner.on_item, workers=workers)

        def on_done():
            self.btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")

        self.runner.run(total, "send", worker, on_done=on_done,
                        folder_totals=folder_totals)


class QueryMovePanel(ToolPanel):
    title = "Query / Move"
    description = ("Query a source node (C-FIND) and pull matching studies to a "
                  "destination AE (C-MOVE).")

    def build(self) -> None:
        self.body.grid_columnconfigure(0, weight=1)
        self.picker = DestinationPicker(self.body, self.app, label="Source",
                                        remember_key="QueryMovePanel")
        self.picker.grid(row=0, column=0, columnspan=4, sticky="ew",
                         padx=PAD, pady=PAD)

        # Query criteria
        crit = ctk.CTkFrame(self.body, fg_color="transparent")
        crit.grid(row=1, column=0, columnspan=4, sticky="ew", padx=PAD)
        self.fields: dict[str, ctk.CTkEntry] = {}
        for i, (key, label) in enumerate([
            ("PatientID", "Patient ID"),
            ("AccessionNumber", "Accession"),
            ("PatientName", "Patient Name"),
        ]):
            ctk.CTkLabel(crit, text=label, width=120, anchor="w").grid(
                row=i, column=0, sticky="w", pady=2)
            e = ctk.CTkEntry(crit, width=260)
            e.grid(row=i, column=1, sticky="w", pady=2)
            self.fields[key] = e
        # Study date: Any / On / From / Until / Range, with calendar pickers.
        ctk.CTkLabel(crit, text="Study Date", width=120, anchor="w").grid(
            row=3, column=0, sticky="w", pady=2)
        self.date_range = DateRangePicker(crit)
        self.date_range.grid(row=3, column=1, sticky="w", pady=2)

        self.query_btn = ctk.CTkButton(self.body, text="Query (C-FIND)",
                                       command=self._query)
        self.query_btn.grid(row=2, column=0, padx=PAD, pady=PAD, sticky="w")

        # Move destination row
        movebar = ctk.CTkFrame(self.body, fg_color="transparent")
        movebar.grid(row=3, column=0, columnspan=4, sticky="ew", padx=PAD)
        ctk.CTkLabel(movebar, text="Move to AE:", anchor="w").grid(
            row=0, column=0, padx=(0, PAD))
        # Editable dropdown: pick a configured destination's AE title, or type a
        # custom one the source archive already knows.
        self.dest_ae = ctk.CTkComboBox(movebar, width=200,
                                       values=self._dest_ae_values())
        self.dest_ae.set("")
        self.dest_ae.grid(row=0, column=1, sticky="w")
        self.move_btn = ctk.CTkButton(movebar, text="Move selected studies",
                                      command=self._move, state="disabled")
        self.move_btn.grid(row=0, column=2, padx=PAD)

        # Filter + selection controls (above the table, always visible).
        selbar = ctk.CTkFrame(self.body, fg_color="transparent")
        selbar.grid(row=4, column=0, columnspan=4, sticky="ew", padx=PAD,
                    pady=(PAD, 0))
        ctk.CTkLabel(selbar, text="Filter").pack(side="left", padx=(0, 4))
        self.filter_entry = ctk.CTkEntry(
            selbar, width=240,
            placeholder_text="substring match across all columns")
        self.filter_entry.pack(side="left")
        self.filter_entry.bind("<KeyRelease>", lambda _e: self._rebuild_table())
        ctk.CTkButton(selbar, text="Select all", width=90,
                      command=self._select_all).pack(side="left", padx=(PAD, 2))
        ctk.CTkButton(selbar, text="Clear", width=60, fg_color="gray40",
                      command=self._clear_sel).pack(side="left", padx=2)
        self.sel_count = ctk.CTkLabel(selbar, text="", text_color=MUTED)
        self.sel_count.pack(side="left", padx=PAD)

        # Results: a sortable / multi-select table (ttk.Treeview). Patient
        # name/ID are PHI - shown on screen only, never written to the log.
        tablewrap = ctk.CTkFrame(self.body, fg_color="transparent")
        tablewrap.grid(row=5, column=0, columnspan=4, sticky="nsew",
                       padx=PAD, pady=PAD)
        tablewrap.grid_columnconfigure(0, weight=1)
        tablewrap.grid_rowconfigure(0, weight=1)
        style_treeview()
        self.tree = ttk.Treeview(tablewrap, show="headings", height=13,
                                 selectmode="extended",
                                 columns=[c[0] for c in _QM_COLS])
        for cid, head, width, _kind in _QM_COLS:
            self.tree.heading(cid, text=head,
                              command=lambda c=cid: self._sort_by(c))
            self.tree.column(cid, width=width, minwidth=50, anchor="w",
                             stretch=(cid == "desc"))
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ctk.CTkScrollbar(tablewrap, command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_count())

        self._matches = []
        self._rows: list[dict] = []
        self._sort_col = ""
        self._sort_rev = False
        self._rebuild_table()

    def _dest_ae_values(self) -> list[str]:
        """Distinct AE titles from configured destinations (HL7/MLLP endpoints
        have none, so they drop out naturally)."""
        aes = {n.aetitle for n in self.app.destinations if n.aetitle}
        return sorted(aes, key=str.lower)

    def on_destinations_changed(self) -> None:
        self.picker.refresh()
        self.dest_ae.configure(values=self._dest_ae_values())

    def on_show(self) -> None:
        # Re-sync the table colours in case the appearance changed since build.
        style_treeview()

    # -- results table ---------------------------------------------------
    def _sort_by(self, col: str) -> None:
        """Toggle the sort on a column (first click ascending)."""
        if self._sort_col == col:
            self._sort_rev = not self._sort_rev
        else:
            self._sort_col, self._sort_rev = col, False
        self._rebuild_table()

    def _view_indices(self) -> list[int]:
        """Indices into ``self._matches`` passing the filter, then sorted."""
        text = self.filter_entry.get().strip().lower()
        view = []
        for i, row in enumerate(self._rows):
            if text and text not in " ".join(row.values()).lower():
                continue
            view.append(i)
        if self._sort_col:
            kind = next(k for c, _, _, k in _QM_COLS if c == self._sort_col)

            def key(i):
                v = self._rows[i].get(self._sort_col, "")
                if kind == "num":
                    try:
                        return (0, float(v))
                    except ValueError:
                        return (1, float("inf"))   # blanks / NA sort last
                return v.lower()

            view.sort(key=key, reverse=self._sort_rev)
        return view

    def _rebuild_table(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for cid, head, _w, _k in _QM_COLS:
            arrow = ""
            if cid == self._sort_col:
                arrow = "  ▼" if self._sort_rev else "  ▲"
            self.tree.heading(cid, text=head + arrow)
        for i in self._view_indices():
            row = self._rows[i]
            self.tree.insert("", "end", iid=str(i),
                             values=[row[c] for c, _, _, _ in _QM_COLS])
        self._update_count()

    def _select_all(self) -> None:
        self.tree.selection_set(self.tree.get_children())
        self._update_count()

    def _clear_sel(self) -> None:
        self.tree.selection_remove(self.tree.selection())
        self._update_count()

    def _selected_datasets(self) -> list:
        return [self._matches[int(iid)] for iid in self.tree.selection()]

    def _update_count(self) -> None:
        n = len(self.tree.selection())
        shown = len(self.tree.get_children())
        total = len(self._matches)
        if total:
            extra = f" ({shown} shown)" if shown != total else ""
            self.sel_count.configure(
                text=f"{n} selected · {total} result(s){extra}")
        else:
            self.sel_count.configure(text="")
        self.move_btn.configure(state="normal" if n else "disabled")

    def _criteria(self) -> dict[str, str]:
        c = {}
        for key, entry in self.fields.items():
            val = entry.get().strip()
            if key == "PatientName":
                val = _name_for_query(val)
            c[key] = val
        c["StudyDate"] = self.date_range.dicom_value()
        if c.get("PatientName"):
            # Name is PHI: show it on screen only, never mirror it to the log.
            self.log.append_private(f"Patient Name query: {c['PatientName']}")
        return c

    def _query(self) -> None:
        node = self.picker.get_node()
        if not node:
            self.log.write("No source selected.")
            return
        self.query_btn.configure(state="disabled")
        self.move_btn.configure(state="disabled")
        my_ae = self.app.settings.my_aetitle
        criteria = self._criteria()
        # Always request identifying return keys.
        # AccessionNumber comes through **criteria (empty -> universal return
        # key), so the response carries it back for display.
        ident = scu.build_query("STUDY",
                                StudyInstanceUID="",
                                StudyDescription="",
                                StudyTime="",
                                ModalitiesInStudy="",
                                NumberOfStudyRelatedInstances="",
                                **criteria)
        self.log.write("--- C-FIND ---")
        tls = self.app.tls_args_for(node)

        def work():
            return scu.c_find(my_ae, node, ident, model="STUDY",
                              timeout=node.timeout, progress=self.progress,
                              tls_args=tls)

        def done(result):
            self._matches = list(result.datasets)
            self._rows = [_study_row(ds) for ds in self._matches]
            self._rebuild_table()
            self.log.write(f"[DONE] {result.message}")
            self.query_btn.configure(state="normal")

        def err(exc, tb):
            self.log.write(f"[ERROR] {exc}")
            self.query_btn.configure(state="normal")

        run_threaded(self, work, done, err)

    def _move(self) -> None:
        sel = self._selected_datasets()
        if not sel:
            self.log.write("Select one or more studies to move.")
            return
        dest = self.dest_ae.get().strip()
        if not dest:
            self.log.write("Enter a Move-to AE title.")
            return
        node = self.picker.get_node()
        if not node:
            self.log.write("No source selected.")
            return
        my_ae = self.app.settings.my_aetitle
        tls = self.app.tls_args_for(node)
        total = len(sel)
        self.move_btn.configure(state="disabled")
        self.query_btn.configure(state="disabled")
        # Study labels carry PHI, so the log records only study counts and the
        # per-study object tallies (no patient-identifying detail).
        self.log.write(f"--- C-MOVE {total} study(ies) to {dest} ---")

        def work():
            agg = {"completed": 0, "failed": 0, "warning": 0, "ok": 0, "err": 0}
            for i, ds in enumerate(sel, 1):
                ident = scu.build_query(
                    "STUDY", StudyInstanceUID=str(ds.StudyInstanceUID))
                self.progress(f"[{i}/{total}] Moving study...")
                try:
                    res = scu.c_move(my_ae, node, dest, ident, model="STUDY",
                                     timeout=max(node.timeout, 120),
                                     progress=self.progress, tls_args=tls)
                    agg["completed"] += res.completed
                    agg["failed"] += res.failed
                    agg["warning"] += res.warning
                    agg["err" if res.failed else "ok"] += 1
                    self.progress(f"[{i}/{total}] {res.message}")
                except Exception as exc:  # noqa: BLE001
                    agg["err"] += 1
                    self.progress(f"[{i}/{total}] ERROR: {exc}")
            return agg

        def done(agg):
            self.log.write(
                f"[DONE] {agg['ok']} study(ies) moved, {agg['err']} with "
                f"error(s).  Objects: completed {agg['completed']}, failed "
                f"{agg['failed']}, warnings {agg['warning']}.")
            self.move_btn.configure(state="normal")
            self.query_btn.configure(state="normal")

        def err(exc, tb):
            self.log.write(f"[ERROR] {exc}")
            self.move_btn.configure(state="normal")
            self.query_btn.configure(state="normal")

        run_threaded(self, work, done, err)


class RetrievePanel(ToolPanel):
    title = "Retrieve (C-Get)"
    description = ("Query a source, then pull matching studies straight to a "
                  "local folder over one association (firewall-friendly).")

    def build(self) -> None:
        self.body.grid_columnconfigure(0, weight=1)
        self.picker = DestinationPicker(self.body, self.app, label="Source",
                                        remember_key="RetrievePanel")
        self.picker.grid(row=0, column=0, columnspan=4, sticky="ew",
                         padx=PAD, pady=PAD)

        crit = ctk.CTkFrame(self.body, fg_color="transparent")
        crit.grid(row=1, column=0, columnspan=4, sticky="ew", padx=PAD)
        self.fields: dict[str, ctk.CTkEntry] = {}
        for i, (key, label) in enumerate([
            ("PatientID", "Patient ID"),
            ("PatientName", "Patient Name"),
            ("AccessionNumber", "Accession"),
            ("StudyDate", "Study Date (YYYYMMDD)"),
        ]):
            ctk.CTkLabel(crit, text=label, width=150, anchor="w").grid(
                row=i, column=0, sticky="w", pady=2)
            e = ctk.CTkEntry(crit, width=260)
            e.grid(row=i, column=1, sticky="w", pady=2)
            self.fields[key] = e

        self.query_btn = ctk.CTkButton(self.body, text="Query (C-FIND)",
                                       command=self._query)
        self.query_btn.grid(row=2, column=0, padx=PAD, pady=PAD, sticky="w")

        outbar = ctk.CTkFrame(self.body, fg_color="transparent")
        outbar.grid(row=3, column=0, columnspan=4, sticky="ew", padx=PAD)
        ctk.CTkButton(outbar, text="Output folder...",
                      command=self._pick_out).pack(side="left")
        self.out_lbl = ctk.CTkLabel(outbar, text="(not set)",
                                    text_color=MUTED)
        self.out_lbl.pack(side="left", padx=PAD)
        self.retrieve_btn = ctk.CTkButton(outbar, text="Retrieve selected",
                                          command=self._retrieve,
                                          state="disabled")
        self.retrieve_btn.pack(side="left", padx=PAD)

        self.results = ctk.CTkOptionMenu(self.body, values=["(no results)"],
                                         width=560)
        self.results.grid(row=4, column=0, columnspan=4, sticky="ew",
                          padx=PAD, pady=PAD)

        self.retr_progress = ctk.CTkProgressBar(self.body)
        self.retr_progress.set(0)
        self.retr_progress.grid(row=5, column=0, columnspan=4, sticky="ew",
                                padx=PAD, pady=(PAD, 2))
        self.retr_status = ctk.CTkLabel(
            self.body, text="", anchor="w",
            font=ctk.CTkFont(size=14, weight="bold"))
        self.retr_status.grid(row=6, column=0, columnspan=4, sticky="w",
                              padx=PAD)
        self._matches = []
        self.out_dir: Path | None = None
        self._retr_state = {"n": 0, "remaining": 0, "last_ui": 0.0}

    def on_destinations_changed(self) -> None:
        self.picker.refresh()

    def _pick_out(self) -> None:
        folder = filedialog.askdirectory()
        if folder:
            self.out_dir = Path(folder)
            self.out_lbl.configure(text=folder)

    def _query(self) -> None:
        node = self.picker.get_node()
        if not node:
            self.log.write("No source selected.")
            return
        self.query_btn.configure(state="disabled")
        self.retrieve_btn.configure(state="disabled")
        my_ae = self.app.settings.my_aetitle
        criteria = {k: e.get().strip() for k, e in self.fields.items()}
        # Make a plain surname forgiving (smith -> smith*), same as Query/Move.
        criteria["PatientName"] = _name_for_query(criteria.get("PatientName", ""))
        if criteria["PatientName"]:
            # Name is PHI: show it on screen only, never mirror it to the log.
            self.log.append_private(
                f"Patient Name query: {criteria['PatientName']}")
        # PatientName now comes through **criteria (empty -> universal return key).
        ident = scu.build_query("STUDY", StudyInstanceUID="",
                                StudyDescription="",
                                ModalitiesInStudy="",
                                NumberOfStudyRelatedInstances="",
                                **criteria)
        self.log.write("--- C-FIND ---")
        tls = self.app.tls_args_for(node)

        def work():
            return scu.c_find(my_ae, node, ident, model="STUDY",
                              timeout=node.timeout, progress=self.progress,
                              tls_args=tls)

        def done(result):
            self._matches = result.datasets
            if result.datasets:
                labels = [_study_label(d) for d in result.datasets]
                self.results.configure(values=labels)
                self.results.set(labels[0])
                self.retrieve_btn.configure(state="normal")
            else:
                self.results.configure(values=["(no results)"])
                self.results.set("(no results)")
            self.log.write(f"[DONE] {result.message}")
            self.query_btn.configure(state="normal")

        def err(exc, tb):
            self.log.write(f"[ERROR] {exc}")
            self.query_btn.configure(state="normal")

        run_threaded(self, work, done, err)

    def _retrieve(self) -> None:
        vals = self.results._values
        cur = self.results.get()
        idx = vals.index(cur) if cur in vals else -1
        if idx < 0 or idx >= len(self._matches):
            self.log.write("Select a study to retrieve.")
            return
        if not self.out_dir:
            self.log.write("Choose an output folder first.")
            return
        node = self.picker.get_node()
        my_ae = self.app.settings.my_aetitle
        ds = self._matches[idx]
        ident = scu.build_query("STUDY",
                                StudyInstanceUID=str(ds.StudyInstanceUID))
        out = self.out_dir
        self.retrieve_btn.configure(state="disabled")
        self.retr_progress.set(0)
        self.retr_status.configure(text="Starting retrieve...")
        self.log.write(f"--- C-GET -> {out} ---")
        tls = self.app.tls_args_for(node)

        def on_object(n, remaining):
            # Called on the network thread; throttle UI updates to ~4/sec.
            now = time.monotonic()
            self._retr_state["n"] = n
            self._retr_state["remaining"] = remaining
            if now - self._retr_state["last_ui"] < 0.25:
                return
            self._retr_state["last_ui"] = now
            total = n + remaining
            frac = (n / total) if total else 0

            def apply():
                self.retr_progress.set(frac)
                extra = f" of ~{total:,}" if total else ""
                self.retr_status.configure(
                    text=f"Received {n:,}{extra} object(s)...")
            self.after(0, apply)

        def work():
            return scu.c_get(my_ae, node, ident, out, model="STUDY",
                             timeout=max(node.timeout, 120),
                             progress=self.progress, tls_args=tls,
                             on_object=on_object)

        def done(result):
            self.retr_progress.set(1.0)
            self.retr_status.configure(
                text=f"Done. Saved {result.saved:,} object(s), "
                     f"failed {result.failed}.")
            self.log.write(f"[DONE] {result.message}")
            if result.saved_files:
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                rep = paths.reports_dir() / f"retrieve_{stamp}_files.csv"
                try:
                    with open(rep, "w", newline="", encoding="utf-8") as fh:
                        w = csv.writer(fh)
                        w.writerow(["saved_file"])
                        for p in result.saved_files:
                            w.writerow([p])
                    self.log.write(f"Saved list of {len(result.saved_files):,} "
                                   f"received file(s) to {rep}")
                except OSError:
                    pass
            self.retrieve_btn.configure(state="normal")

        def err(exc, tb):
            self.retr_status.configure(text="Retrieve failed.")
            self.log.write(f"[ERROR] {exc}")
            self.retrieve_btn.configure(state="normal")

        run_threaded(self, work, done, err)


class StorageCommitPanel(ToolPanel):
    title = "Storage Commit"
    description = ("Ask an archive to confirm it has safely stored specific "
                  "objects (adds DICOM files to read their SOP UIDs).")

    def build(self) -> None:
        self.files: list[Path] = []
        self.body.grid_columnconfigure(0, weight=1)
        self.picker = DestinationPicker(self.body, self.app, label="Archive",
                                        remember_key="StorageCommitPanel")
        self.picker.grid(row=0, column=0, columnspan=4, sticky="ew",
                         padx=PAD, pady=PAD)

        bar = ctk.CTkFrame(self.body, fg_color="transparent")
        bar.grid(row=1, column=0, columnspan=4, sticky="ew", padx=PAD)
        ctk.CTkButton(bar, text="Add Files...",
                      command=self._add_files).pack(side="left")
        ctk.CTkButton(bar, text="Add Folder...",
                      command=self._add_folder).pack(side="left", padx=PAD)
        ctk.CTkButton(bar, text="Clear", width=70,
                      command=self._clear).pack(side="left", padx=PAD)
        self.count_lbl = ctk.CTkLabel(bar, text="No files.", text_color=MUTED)
        self.count_lbl.pack(side="left", padx=PAD)

        portbar = ctk.CTkFrame(self.body, fg_color="transparent")
        portbar.grid(row=2, column=0, columnspan=4, sticky="ew", padx=PAD,
                     pady=PAD)
        ctk.CTkLabel(portbar, text="Listen port (for result report):").pack(
            side="left")
        self.port = ctk.CTkEntry(portbar, width=90)
        self.port.insert(0, "11115")
        self.port.pack(side="left", padx=PAD)
        self.btn = ctk.CTkButton(portbar, text="Request Commitment",
                                 command=self._run)
        self.btn.pack(side="left", padx=PAD)

    def on_destinations_changed(self) -> None:
        self.picker.refresh()

    def _add_files(self):
        paths = filedialog.askopenfilenames(
            filetypes=[("DICOM", "*.dcm *.dic *.ima"), ("All files", "*.*")])
        self.files.extend(Path(p) for p in paths)
        self._update_count()

    def _add_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            self.files.extend(find_dicom_files(Path(folder)))
        self._update_count()

    def _update_count(self):
        self.files = list(dict.fromkeys(self.files))
        self.count_lbl.configure(text=f"{len(self.files)} file(s).")

    def _clear(self):
        self.files = []
        self._update_count()

    def _run(self):
        node = self.picker.get_node()
        if not node:
            self.log.write("No archive selected.")
            return
        if not self.files:
            self.log.write("Add the DICOM files whose storage you want "
                           "confirmed.")
            return
        try:
            port = int(self.port.get().strip())
        except ValueError:
            port = 11115
        my_ae = self.app.settings.my_aetitle
        files = list(self.files)
        self.btn.configure(state="disabled")
        self.log.write("--- Reading SOP UIDs ---")

        def work():
            refs = []
            for f in files:
                try:
                    ds = dcmread(str(f), force=True, stop_before_pixels=True)
                    refs.append((str(ds.SOPClassUID), str(ds.SOPInstanceUID)))
                except Exception:  # noqa: BLE001
                    pass
            refs = list(dict.fromkeys(refs))
            self.progress(f"Requesting commitment for {len(refs)} instance(s).")
            return scu.storage_commit(my_ae, node, refs, listen_port=port,
                                      timeout=60, progress=self.progress)

        def done(result):
            self.log.write(f"[DONE] {result.message}")
            if result.failed:
                self.log.write(f"   Failed instances: {len(result.failed)}")
            self.btn.configure(state="normal")

        def err(exc, tb):
            self.log.write(f"[ERROR] {exc}")
            self.btn.configure(state="normal")

        run_threaded(self, work, done, err)
