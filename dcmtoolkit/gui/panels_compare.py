"""Compare DICOM tags between two objects - two images, two series, or two
studies - and show the differences.

For series/study modes you load a folder (or files) for each side - the SAME
folder or different ones - and pick the specific series/study from a per-side
dropdown, so co-mingled exports can be compared series-by-series.
"""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ..tools import compare, tagclass, validity, conformance, phi
from .base import ToolPanel
from .table import SortableTable
from .theme import MUTED
from .widgets import run_threaded, PAD

_MODES = {"Images (2 files)": "images",
          "Series": "series",
          "Studies": "studies"}
_STATUS = {"different": "DIFF", "only_a": "A only", "only_b": "B only",
           "same": "same"}
# Row colour by diff status (amber = changed, blues = present on one side).
_DIFF_COLOR = {"different": "#d9a441", "only_a": "#7b8ce0",
               "only_b": "#b483d9", "same": ""}
_TC_COLS = [
    ("v", "V", 34, "str"),
    ("status", "Status", 80, "str"),
    ("phi", "PHI", 46, "str"),   # hidden unless Flag PHI is on
    ("cls", "Class", 110, "str"),
    ("tag", "Tag", 110, "str"),
    ("keyword", "Keyword", 220, "str"),
    ("a", "A", 240, "str"),
    ("b", "B", 240, "str"),
]
# Table columns when Flag PHI is off (the "phi" column stays hidden).
_TC_COLS_NO_PHI = ["v", "status", "cls", "tag", "keyword", "a", "b"]


class ComparePanel(ToolPanel):
    title = "Tag Compare"
    description = ("Compare the DICOM tags of two images, two series, or two "
                  "studies and see what differs. In Images mode either side "
                  "may instead be a Tag Lister CSV export (a saved header).")

    def build(self) -> None:
        self._paths = {"a": [], "b": []}
        self._groups = {"a": [], "b": []}
        self._diff = []
        self._summ = {"a": None, "b": None}
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(5, weight=1)
        self.log.grid_remove()

        top = ctk.CTkFrame(self.body)
        top.grid(row=0, column=0, sticky="ew", padx=PAD, pady=PAD)
        top.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(top, text="Compare").grid(row=0, column=0, padx=PAD,
                                               pady=PAD, sticky="w")
        self.mode = ctk.CTkOptionMenu(top, values=list(_MODES),
                                      command=lambda _v: self._mode_changed())
        self.mode.grid(row=0, column=1, sticky="w", pady=PAD)

        self.sel = {}
        self.lbl = {}
        r = 1
        for side in ("a", "b"):
            ctk.CTkButton(top, text=f"Choose {side.upper()}...", width=110,
                          command=lambda s=side: self._choose(s)).grid(
                row=r, column=0, padx=PAD, pady=(0, 2))
            self.lbl[side] = ctk.CTkLabel(top, text=f"({side.upper()} not set)",
                                          text_color=MUTED, anchor="w")
            self.lbl[side].grid(row=r, column=1, sticky="ew", padx=PAD,
                                pady=(0, 2))
            self.sel[side] = ctk.CTkOptionMenu(top, values=["(load a folder)"],
                                               dynamic_resizing=False, width=460)
            self.sel[side].grid(row=r + 1, column=1, sticky="w", padx=PAD,
                                pady=(0, PAD))
            self.app.enable_drop(self.lbl[side],
                                 lambda p, s=side: self._set(s, p))
            r += 2

        # Compare + filters
        bar = ctk.CTkFrame(self.body, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", padx=PAD)
        self.cmp_btn = ctk.CTkButton(bar, text="Compare", command=self._run)
        self.cmp_btn.pack(side="left")
        self.only_diff = ctk.CTkCheckBox(bar, text="Only differences",
                                         command=self._render)
        self.only_diff.select()
        self.only_diff.pack(side="left", padx=PAD)
        ctk.CTkButton(bar, text="Export CSV...", width=120,
                      command=self._export).pack(side="right")
        self.search = ctk.CTkEntry(bar, placeholder_text="filter text...",
                                   width=220)
        self.search.pack(side="right", padx=PAD)
        self.search.bind("<KeyRelease>", lambda _e: self._render())

        classbar = ctk.CTkFrame(self.body, fg_color="transparent")
        classbar.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(2, 0))
        ctk.CTkLabel(classbar, text="Classes:").pack(side="left", padx=(0, PAD))
        self.class_vars = {}
        for cls in tagclass.CLASSES:
            cb = ctk.CTkCheckBox(classbar, text=cls, width=20,
                                 command=self._render)
            cb.select()
            cb.pack(side="left", padx=4)
            self.class_vars[cls] = cb
        ctk.CTkButton(classbar, text="All", width=46,
                      command=lambda: self._set_all_classes(True)).pack(
            side="left", padx=(PAD, 2))
        ctk.CTkButton(classbar, text="None", width=52,
                      command=lambda: self._set_all_classes(False)).pack(
            side="left", padx=2)

        statusbar = ctk.CTkFrame(self.body, fg_color="transparent")
        statusbar.grid(row=3, column=0, sticky="ew", padx=PAD, pady=(2, 0))
        ctk.CTkLabel(statusbar, text="Status:").pack(side="left", padx=(0, PAD))
        self.status_vars = {}
        for key in validity.CATEGORIES:
            cb = ctk.CTkCheckBox(
                statusbar, width=20, command=self._render,
                text=f"{validity.ICONS[key]} {validity.LABELS[key]}")
            cb.select()
            cb.pack(side="left", padx=4)
            self.status_vars[key] = cb

        # PHI flagging (same PS3.15-grounded rules + icons as Tag Lister and the
        # PHI Check tool). When on, rows are filtered to the selected PHI types.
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

        self.table = SortableTable(self.body, _TC_COLS, filter_box=False,
                                   selection_bar=False, selectmode="none",
                                   height=16)
        for col in ("keyword", "a", "b"):
            self.table.stretch_column(col)
        self.table.set_visible_columns(_TC_COLS_NO_PHI)   # phi hidden until on
        self.table.grid(row=5, column=0, sticky="nsew", padx=PAD, pady=PAD)
        for key, col in _DIFF_COLOR.items():
            if col:
                self.table.tag_style(f"d_{key}", foreground=col)
        for cat, col in phi.COLORS.items():
            self.table.tag_style(f"phi_{cat}", foreground=col)
        self.summary = ctk.CTkLabel(self.body, text="", anchor="w",
                                    text_color=MUTED)
        self.summary.grid(row=6, column=0, sticky="w", padx=PAD, pady=(0, PAD))

        self._mode_changed()

    def on_show(self) -> None:
        self.table.restyle()

    def _set_all_classes(self, on: bool) -> None:
        for v in self.class_vars.values():
            v.select() if on else v.deselect()
        self._render()

    # -- mode / loading --------------------------------------------------
    def _mode(self) -> str:
        return _MODES[self.mode.get()]

    def _mode_changed(self) -> None:
        self._paths = {"a": [], "b": []}
        self._groups = {"a": [], "b": []}
        picks = self._mode() != "images"
        for side in ("a", "b"):
            self.lbl[side].configure(text=f"({side.upper()} not set)",
                                     text_color=MUTED)
            if picks:
                self.sel[side].grid()
                self.sel[side].configure(values=["(load a folder)"])
                self.sel[side].set("(load a folder)")
            else:
                self.sel[side].grid_remove()

    def _choose(self, side: str) -> None:
        if self._mode() == "images":
            p = filedialog.askopenfilename(
                filetypes=[("DICOM or Tag Lister CSV",
                            "*.dcm *.dic *.ima *.csv"),
                           ("All files", "*.*")])
            paths = [p] if p else []
        else:
            d = filedialog.askdirectory(
                title=f"Folder for {side.upper()} "
                      f"({'series' if self._mode()=='series' else 'study'})")
            paths = [d] if d else []
        if paths:
            self._set(side, paths)

    def _set(self, side: str, paths) -> None:
        paths = [str(p) for p in paths]
        self._paths[side] = paths
        shown = Path(paths[0]).name if paths else "(none)"
        self.lbl[side].configure(text=f"{side.upper()}: {shown}",
                                 text_color=("gray10", "gray90"))
        if self._mode() != "images":
            self._enumerate(side, paths)

    def _enumerate(self, side: str, paths) -> None:
        level = self._mode()
        self.sel[side].configure(values=["scanning..."])
        self.sel[side].set("scanning...")

        def work():
            return compare.enumerate_groups(paths, level)

        def done(groups):
            self._groups[side] = groups
            labels = [g.label for g in groups] or ["(no DICOM found)"]
            self.sel[side].configure(values=labels)
            self.sel[side].set(labels[0])

        def err(exc, tb):
            self.sel[side].configure(values=[f"error: {exc}"])
            self.sel[side].set(f"error: {exc}")

        run_threaded(self, work, done, err)

    # -- compare ---------------------------------------------------------
    def _resolve(self, side: str):
        """(payload, SideSummary) for a side, read on the UI thread. ``payload``
        is a pydicom Dataset, or a ``{(g,e): (keyword, value, vr)}`` tag map when
        the side is a Tag Lister CSV export (Images mode only)."""
        mode = self._mode()
        paths = self._paths[side]
        if not paths:
            raise ValueError(f"Choose {side.upper()} first.")
        if mode == "images":
            if str(paths[0]).lower().endswith(".csv"):
                # A saved Tag Lister header stands in for a live object.
                return compare.read_tags_snapshot(paths[0])
            ds = compare.read_one(paths[0])
            return ds, compare.SideSummary(label=side.upper(), instances=1,
                                           series=1, studies=1)
        groups = self._groups[side]
        sel = self.sel[side].get()
        g = next((x for x in groups if x.label == sel), None)
        if g is None:
            raise ValueError(f"Pick a {mode[:-1]} for {side.upper()}.")
        return g.representative, compare.SideSummary(
            label=side.upper(), instances=g.instances,
            series=(1 if mode == "series" else g.series),
            studies=1)

    def _run(self) -> None:
        try:
            pa, sa = self._resolve("a")
            pb, sb = self._resolve("b")
        except ValueError as exc:
            self.table.clear()
            self.summary.configure(text=str(exc))
            return
        self.cmp_btn.configure(state="disabled")
        self.table.clear()
        self.summary.configure(text="Comparing...")

        def prep(payload):
            """A side -> (tag_map, conf_map). A snapshot (dict) is already a tag
            map and has no live dataset to run IOD conformance against; a dataset
            is normalised and (best-effort) conformance-checked."""
            if isinstance(payload, dict):
                return payload, {}
            conf = {}
            try:
                if conformance.available():
                    conf = conformance.conformance_issues(payload)[0]
            except Exception:  # noqa: BLE001
                conf = {}
            return compare.dataset_tags(payload), conf

        def work():
            # IOD conformance on each live side sharpens the per-row validity (so
            # the "Not in IOD" filter works); best-effort - skip if unavailable.
            ma, ca = prep(pa)
            mb, cb = prep(pb)
            return compare.diff_maps(ma, mb, conf_a=ca, conf_b=cb), sa, sb

        def done(result):
            self._diff, self._summ["a"], self._summ["b"] = result
            self._render()
            self.cmp_btn.configure(state="normal")

        def err(exc, tb):
            self.table.clear()
            self.summary.configure(text=f"[ERROR] {exc}")
            self.cmp_btn.configure(state="normal")

        run_threaded(self, work, done, err)

    def _row_phi(self, r) -> str:
        """PHI category (phi.classify) for a diff row, or CLEAR if the tag
        string can't be parsed into a (group, element)."""
        m = tagclass._TAG_RE.search(r.tag or "")
        if not m:
            return phi.CLEAR
        cat, _reason = phi.classify(int(m.group(1), 16), int(m.group(2), 16),
                                    r.vr, r.keyword)
        return cat

    def _render(self) -> None:
        if not self._diff:
            self.table.clear()
            return
        only_diff = bool(self.only_diff.get())
        sel = {c for c, v in self.class_vars.items() if v.get()}
        sel_status = {k for k, v in self.status_vars.items() if v.get()}
        terms = [t for t in self.search.get().lower().split() if t]
        phi_on = bool(self.phi_chk.get())
        # When flagging PHI, rows are filtered to the selected PHI types
        # (direct identifier / quasi / review); non-PHI (clear) tags drop out.
        sel_phi = ({c for c, v in self.phi_type_vars.items() if v.get()}
                   if phi_on else set())
        if phi_on:
            self.table.set_visible_columns(
                ["v", "status", "phi", "cls", "tag", "keyword", "a", "b"])
        else:
            self.table.set_visible_columns(_TC_COLS_NO_PHI)

        counts = {"different": 0, "only_a": 0, "only_b": 0, "same": 0}
        phi_counts = {phi.IDENTITY: 0, phi.QUASI: 0, phi.POSSIBLE: 0}
        rows_out = []
        for idx, r in enumerate(self._diff):
            counts[r.status] += 1
            if only_diff and r.status == "same":
                continue
            if r.cls not in sel:
                continue
            if r.validity not in sel_status:
                continue
            hay = f"{r.tag} {r.keyword} {r.a} {r.b} {r.cls}".lower()
            if not all(t in hay for t in terms):
                continue
            cat = None
            if phi_on:
                cat = self._row_phi(r)
                if cat not in sel_phi:
                    continue
                phi_counts[cat] = phi_counts.get(cat, 0) + 1
            vals = {"v": validity.ICONS[r.validity], "status": _STATUS[r.status],
                    "phi": phi.ICONS[cat] if phi_on else "",
                    "cls": r.cls, "tag": r.tag, "keyword": r.keyword,
                    "a": r.a, "b": r.b}
            tag = f"phi_{cat}" if phi_on else f"d_{r.status}"
            rows_out.append((idx, vals, tag))
        self.table.set_rows(rows_out)
        sa, sb = self._summ["a"], self._summ["b"]
        text = (f"A: {sa.instances} img   |   B: {sb.instances} img   |   "
                f"{counts['different']} different, {counts['only_a']} A-only, "
                f"{counts['only_b']} B-only, {counts['same']} same")
        if phi_on:
            legend = "   ".join(f"{phi.ICONS[c]} {phi.LABELS[c]}"
                                for c in (phi.IDENTITY, phi.QUASI,
                                          phi.POSSIBLE))
            text += (f"\n[PHI]  {legend}   —   {phi_counts[phi.IDENTITY]} "
                     f"direct, {phi_counts[phi.QUASI]} quasi, "
                     f"{phi_counts[phi.POSSIBLE]} review")
        self.summary.configure(text=text)

    def _export(self) -> None:
        if not self._diff:
            messagebox.showinfo("Compare", "Nothing to export - run a compare "
                                "first.", parent=self)
            return
        path = filedialog.asksaveasfilename(
            title="Export comparison", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")], initialfile="comparison.csv")
        if not path:
            return
        try:
            # Single escaped export path (engine-owned); values come from
            # arbitrary DICOM files, so every cell is neutralised there against
            # spreadsheet formula injection.
            compare.write_csv(self._diff, path)
        except OSError as exc:
            messagebox.showerror("Compare", f"Export failed:\n{exc}", parent=self)
            return
        messagebox.showinfo("Compare", f"Exported {len(self._diff)} row(s) to:\n"
                            f"{path}", parent=self)
