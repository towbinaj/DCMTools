"""PHI Check panel: scan a study's tags and flag where identity is present.

Lives with the other tag tools (Tag Lister, Tag Compare). Findings - which may
include PHI - are rendered in an in-memory frame and never mirrored to the
central log file; the bottom log carries only counts and status.
"""

from __future__ import annotations

import csv
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from ..tools import phi
from ..tools.compare import csv_safe
from .base import ToolPanel
from .panels_files import _DropSourceMixin
from .theme import MUTED
from .widgets import LogBox, run_threaded, PAD

# Per-category row colour for the results table (single hex - used for tk text
# tags, so no light/dark tuple).
_ROW_COLOR = {
    phi.IDENTITY: "#d9695f",   # red   - direct identifier
    phi.QUASI: "#d9a441",      # amber - quasi / linkage
    phi.POSSIBLE: "#7b8ce0",   # blue  - review
    phi.CLEAR: "#8a8a8a",      # grey  - no identity expected
}
_FILTERS = ["PHI + risk", "All"] + [phi.LABELS[c] for c in phi.CATEGORIES]

# Column widths for the monospace results table (field / value, like the Tag
# Lister). Value is clipped to keep columns aligned; the full value is in the
# CSV export.
_W_TAG, _W_VR, _W_KW, _W_VAL = 13, 4, 30, 30


class PhiCheckPanel(_DropSourceMixin, ToolPanel):
    title = "PHI Check"
    description = ("Scan every tag in a study and flag where patient identity "
                   "(PHI) is present - direct identifiers, quasi-identifiers, "
                   "and tags needing review. Header only; reports "
                   "BurnedInAnnotation as a pixel tripwire.")
    # Each load replaces the queue so a new study is scanned on its own.
    LOAD_REPLACES = True

    def build(self) -> None:
        self.files: list[Path] = []
        self._report: phi.PhiReport | None = None
        self._cancel = False
        self._scanned = False
        self._progress = {"i": 0, "total": 0}

        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(4, weight=1)
        self.log.configure(height=80)

        self._make_source("Scan").grid(row=0, column=0, sticky="ew",
                                       padx=PAD, pady=PAD)
        self.count_lbl.configure(font=ctk.CTkFont(size=13, weight="bold"))

        bar = ctk.CTkFrame(self.body, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", padx=PAD, pady=(PAD, 0))
        self.btn = ctk.CTkButton(bar, text="Scan", command=self._run)
        self.btn.pack(side="left")
        self.cancel_btn = ctk.CTkButton(bar, text="Cancel", width=80,
                                        command=self._do_cancel,
                                        state="disabled", fg_color="#a33",
                                        hover_color="#c44")
        self.cancel_btn.pack(side="left", padx=PAD)
        ctk.CTkLabel(bar, text="Show").pack(side="left", padx=(PAD, 4))
        self.filter = ctk.CTkOptionMenu(bar, values=_FILTERS, width=150,
                                        command=lambda _v: self._render())
        self.filter.set("PHI + risk")
        self.filter.pack(side="left")
        self.mask = ctk.CTkCheckBox(bar, text="Mask values",
                                    command=self._render)
        self.mask.pack(side="left", padx=PAD)
        self.export_btn = ctk.CTkButton(bar, text="Export CSV...", width=120,
                                        state="disabled", command=self._export)
        self.export_btn.pack(side="right")
        ctk.CTkButton(bar, text="Legend", width=80,
                      command=self._show_legend).pack(side="right", padx=PAD)

        statusf = ctk.CTkFrame(self.body, fg_color="transparent")
        statusf.grid(row=2, column=0, sticky="ew", padx=PAD, pady=(PAD, 0))
        statusf.grid_columnconfigure(0, weight=1)
        self.pbar = ctk.CTkProgressBar(statusf)
        self.pbar.set(0)
        self.pbar.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        self.status = ctk.CTkLabel(
            statusf, text="Add a study folder, then Scan.", anchor="w",
            font=ctk.CTkFont(size=14, weight="bold"))
        self.status.grid(row=1, column=0, sticky="w")

        self.summary = ctk.CTkLabel(self.body, text="", anchor="w",
                                    text_color=MUTED)
        self.summary.grid(row=3, column=0, sticky="w", padx=PAD)

        # Findings render as an aligned monospace table (field / value, like the
        # Tag Lister) in a read-only box. set_text never mirrors to the central
        # log file, so tag values (PHI) stay on screen only. wrap="none" keeps
        # the columns aligned; each row is coloured by category.
        self.results = LogBox(self.body)
        self.results.configure(wrap="none")
        self.results.grid(row=4, column=0, sticky="nsew", padx=PAD,
                          pady=(2, PAD))
        for cat, col in _ROW_COLOR.items():
            self.results.tag_config(cat, foreground=col)
        # Enlarge the leading icon glyph so the category marks read clearly.
        # Every line's first char gets the same bigger one-cell font, so the
        # columns stay aligned. CTkTextbox.tag_config forbids 'font', so set it
        # on the underlying tk Text; size tracks the widget scaling.
        import tkinter.font as tkfont
        from customtkinter import ScalingTracker
        try:
            ws = ScalingTracker.get_widget_scaling(self.results)
        except Exception:  # noqa: BLE001
            ws = 1.0
        self._icon_font = tkfont.Font(family="Consolas",
                                      size=max(1, round(14 * ws * 1.5)))
        self.results._textbox.tag_config("bigicon", font=self._icon_font)

    _LEGEND = (
        "PHI Check categories (worst first):\n"
        "  ● identity  - a direct identifier: a Person Name, or an attribute\n"
        "               the PS3.15 Basic Profile keeps a value for (patient /\n"
        "               physician names, patient & other IDs, accession, DOB).\n"
        "  ♦ quasi     - indirect / linkage: an instance UID the profile\n"
        "               re-maps, or any date / time.\n"
        "  ?  possible  - review: removed-as-precaution attributes, private tags\n"
        "               (unknown content), overlay / curve planes (may carry\n"
        "               burned-in text), and free-text fields.\n"
        "  ·  clear     - no identity expected (technical / pixel tags).\n\n"
        "Grounded in the DICOM PS3.15 Basic Application Confidentiality Profile\n"
        "- the same standard the De-identify tool applies - plus VR and private-\n"
        "tag heuristics. Sequences are searched too, so identity hidden in e.g.\n"
        "an Original Attributes sequence is caught.\n\n"
        "This checks HEADER tags only. It cannot read text burned into pixels; a\n"
        "BurnedInAnnotation=YES object is reported as a tripwire. Private tags are\n"
        "flagged as unknown, not proven safe. Use the De-identify tool to remove\n"
        "what is found.")

    def _show_legend(self) -> None:
        messagebox.showinfo("PHI Check legend", self._LEGEND, parent=self)

    # -- source ----------------------------------------------------------
    def _update_count(self):
        self.files = list(dict.fromkeys(self.files))
        self.count_lbl.configure(text=f"{len(self.files):,} file(s).")
        if self._scanned:
            self._scanned = False
            self.status.configure(
                text=f"Loaded {len(self.files):,} file(s) - changed since last "
                     "scan. Press Scan to refresh.", text_color="#d9a441")

    def _clear(self):
        self.files = []
        self._report = None
        self._scanned = False
        self.log.clear()
        self.results.set_text("")
        self.summary.configure(text="")
        self.export_btn.configure(state="disabled")
        self.pbar.set(0)
        self.count_lbl.configure(text="No files.")
        self.status.configure(text="Add a study folder, then Scan.",
                              text_color=("gray10", "gray90"))

    # -- scan ------------------------------------------------------------
    def _do_cancel(self):
        self._cancel = True
        self.log.write("Cancelling scan...")

    def _run(self):
        if not self.files:
            self.log.write("Add a study folder first.")
            return
        self._cancel = False
        self.results.set_text("")
        self.summary.configure(text="")
        self.export_btn.configure(state="disabled")
        self.btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.pbar.set(0)

        files = list(self.files)
        total = len(files)
        self._progress = {"i": 0, "total": total}
        self.status.configure(text=f"Scanning 0/{total:,} ...",
                              text_color=("gray10", "gray90"))
        # Count only - never tag values - in the audit log (values may be PHI).
        self.log.write(f"--- PHI check: scanning {total:,} file(s) ---")

        def on_progress(i, tot):
            self._progress["i"] = i

        def worker():
            return phi.scan_study(files, progress=on_progress,
                                  should_cancel=lambda: self._cancel)

        def done(report):
            self._report = report
            self._scanned = True
            self._render()
            self.pbar.set(1.0)
            self.btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")
            self.export_btn.configure(
                state="normal" if report.findings else "disabled")
            n = report.phi_tags
            if self._cancel:
                self.status.configure(
                    text=f"■ Cancelled - {report.files_read:,} file(s) "
                         f"read, {n:,} tag(s) with PHI so far.",
                    text_color="#d9a441")
            elif n or report.burned_in:
                self.status.configure(
                    text=f"⚠ {report.files_read:,} file(s) - {n:,} tag(s) "
                         "carry identity. Review below.",
                    text_color="#d9695f")
            else:
                self.status.configure(
                    text=f"✓ {report.files_read:,} file(s) - no identifying "
                         "header tags found.",
                    text_color=("#2e8b57", "#43c59e"))
            c = report.counts()
            self.log.write(
                f"[DONE] {report.files_read:,} file(s) read. "
                f"identity: {c[phi.IDENTITY]}  quasi: {c[phi.QUASI]}  "
                f"possible: {c[phi.POSSIBLE]}"
                + (f"  burned-in: {report.burned_in}" if report.burned_in
                   else ""))

        def err(exc, tb):
            self.log.write(f"[ERROR] {exc}")
            self.btn.configure(state="normal")
            self.cancel_btn.configure(state="disabled")

        run_threaded(self, worker, done, err)
        self.after(200, self._tick)

    def _tick(self):
        p = self._progress
        i, total = p["i"], p["total"]
        if i < total and self.cancel_btn.cget("state") == "normal":
            self.pbar.set(i / total if total else 0)
            self.status.configure(text=f"Scanning {i:,}/{total:,} ...")
            self.after(200, self._tick)

    # -- results ---------------------------------------------------------
    def _shown(self):
        if not self._report:
            return []
        choice = self.filter.get()
        findings = self._report.findings
        if choice == "All":
            return findings
        if choice == "PHI + risk":
            return [f for f in findings
                    if f.category != phi.CLEAR and f.has_value]
        for cat, label in phi.LABELS.items():
            if choice == label:
                return [f for f in findings if f.category == cat]
        return findings

    @staticmethod
    def _clip(s: str, n: int) -> str:
        s = s or ""
        return s if len(s) <= n else s[:n - 1] + "…"

    def _render(self):
        if not self._report:
            self.results.set_text("")
            return
        c = self._report.counts()
        burned = (f"   burned-in: {self._report.burned_in}"
                  if self._report.burned_in else "")
        self.summary.configure(
            text=f"identity: {c[phi.IDENTITY]}   quasi: {c[phi.QUASI]}   "
                 f"possible: {c[phi.POSSIBLE]}   clear: {c[phi.CLEAR]}{burned}")

        shown = self._shown()
        if not shown:
            self.results.set_text("Nothing in this view.")
            return

        mask = bool(self.mask.get())
        limit = 5000
        header = (f"{'':<3}{'Tag':<{_W_TAG}}{'VR':<{_W_VR}}"
                  f"{'Keyword':<{_W_KW}}{'Value':<{_W_VAL}}Why")
        lines = [header, "-" * (3 + _W_TAG + _W_VR + _W_KW + _W_VAL + 40)]
        cats = []
        for f in shown[:limit]:
            icon = phi.ICONS[f.category]
            kw = f.keyword or "(private)"
            if f.has_value:
                val = "•••" if mask else (f.sample or "")
            else:
                val = "(empty)"
            why = f.reason + ("  (in sequence)" if f.nested else "")
            if f.distinct > 1:
                why += f"  [{f.distinct} distinct / {f.instances} obj]"
            lines.append(
                f"{icon:<3}{self._clip(f.tag, _W_TAG - 1):<{_W_TAG}}"
                f"{self._clip(f.vr, _W_VR - 1):<{_W_VR}}"
                f"{self._clip(kw, _W_KW - 1):<{_W_KW}}"
                f"{self._clip(val, _W_VAL - 1):<{_W_VAL}}{why}")
            cats.append(f.category)
        if len(shown) > limit:
            lines.append("")
            lines.append(f"... and {len(shown) - limit:,} more "
                         "(Export CSV for the full list).")
        self.results.set_text("\n".join(lines))
        # Enlarge the leading glyph on every line (one-cell font keeps columns
        # aligned), then colour each data row by category (data starts after
        # the header + rule).
        for ln in range(1, len(lines) + 1):
            self.results.tag_add("bigicon", f"{ln}.0", f"{ln}.1")
        for k, cat in enumerate(cats):
            ln = 3 + k
            self.results.tag_add(cat, f"{ln}.0", f"{ln}.end")

    def _export(self):
        if not self._report or not self._report.findings:
            return
        path = filedialog.asksaveasfilename(
            title="Export PHI findings", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")], initialfile="phi_findings.csv")
        if not path:
            return
        try:
            # Values are DICOM-derived; neutralise every cell against
            # spreadsheet formula injection (shared with the compare export).
            with open(path, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["category", "tag", "keyword", "vr", "reason",
                            "instances", "distinct", "sample"])
                for f in self._report.findings:
                    w.writerow([csv_safe(f.category), csv_safe(f.tag),
                                csv_safe(f.keyword), csv_safe(f.vr),
                                csv_safe(f.reason), csv_safe(f.instances),
                                csv_safe(f.distinct), csv_safe(f.sample)])
        except OSError as exc:
            messagebox.showerror("PHI Check", f"Export failed:\n{exc}",
                                 parent=self)
            return
        # Count only in the audit log - the file itself holds the values.
        self.log.write(f"Exported {len(self._report.findings):,} row(s) to "
                       f"{Path(path).name}")
        messagebox.showinfo("PHI Check",
                            f"Exported {len(self._report.findings):,} row(s) "
                            f"to:\n{path}", parent=self)
