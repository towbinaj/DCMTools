"""A reusable sortable / filterable results table (ttk.Treeview wrapper).

One widget behind every results list in the app: column headers with
click-to-sort (numeric / date / alphabetic), a substring filter box, an
optional external filter predicate, single- or multi-select, per-row colour
(and optional font) tags, and light/dark theming.

Rows are supplied as ``(row_id, {col_id: text}, tag)`` where ``row_id`` is a
stable string the caller maps back to its own data and ``tag`` (or ``None``)
selects a colour configured via :meth:`tag_style`.
"""

from __future__ import annotations

import re
from tkinter import ttk
from typing import Callable

_NUM_RE = re.compile(r"-?[\d.]+")

import customtkinter as ctk

from .theme import MUTED, style_treeview
from .widgets import PAD

# (col_id, heading, width_px, sort_kind) - sort_kind in {"str","num","date"}.
Column = tuple


class SortableTable(ctk.CTkFrame):
    def __init__(self, master, columns: list, *, height: int = 12,
                 selectmode: str = "extended", on_select: Callable | None = None,
                 filter_box: bool = True, selection_bar: bool = True,
                 filter_label: str = "Filter", **kw):
        super().__init__(master, fg_color="transparent", **kw)
        self._columns = columns
        self._kinds = {c[0]: c[3] for c in columns}
        self._rows: list[tuple] = []      # (row_id, {col: text}, tag)
        self._sort_col = ""
        self._sort_rev = False
        self._on_select = on_select
        self._predicate: Callable | None = None

        self.grid_columnconfigure(0, weight=1)
        top_row = 0
        if filter_box or selection_bar:
            bar = ctk.CTkFrame(self, fg_color="transparent")
            bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
            if filter_box:
                ctk.CTkLabel(bar, text=filter_label).pack(side="left",
                                                          padx=(0, 4))
                self.filter_entry = ctk.CTkEntry(
                    bar, width=240,
                    placeholder_text="substring match across all columns")
                self.filter_entry.pack(side="left")
                self.filter_entry.bind("<KeyRelease>",
                                       lambda _e: self._rebuild())
            else:
                self.filter_entry = None
            if selection_bar and selectmode == "extended":
                ctk.CTkButton(bar, text="Select all", width=90,
                              command=self.select_all).pack(side="left",
                                                            padx=(PAD, 2))
                ctk.CTkButton(bar, text="Clear", width=60, fg_color="gray40",
                              command=self.clear_selection).pack(side="left",
                                                                 padx=2)
            self.count_lbl = ctk.CTkLabel(bar, text="", text_color=MUTED)
            self.count_lbl.pack(side="left", padx=PAD)
            top_row = 1
        else:
            self.filter_entry = None
            self.count_lbl = None

        self.grid_rowconfigure(top_row, weight=1)
        style_treeview()
        self.tree = ttk.Treeview(self, show="headings", height=height,
                                 selectmode=selectmode,
                                 columns=[c[0] for c in columns])
        for cid, head, width, _kind in columns:
            self.tree.heading(cid, text=head,
                              command=lambda c=cid: self._sort_by(c))
            self.tree.column(cid, width=width, minwidth=40, anchor="w",
                             stretch=False)
        self.tree.grid(row=top_row, column=0, sticky="nsew")
        sb = ctk.CTkScrollbar(self, command=self.tree.yview)
        sb.grid(row=top_row, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

    # -- configuration ---------------------------------------------------
    def stretch_column(self, col_id: str, stretch: bool = True) -> None:
        self.tree.column(col_id, stretch=stretch)

    def set_visible_columns(self, col_ids: list) -> None:
        """Show only these columns (in order); the rest stay defined but
        hidden. Pass the full list to show everything again."""
        self.tree.configure(displaycolumns=col_ids)

    def tag_style(self, tag: str, *, foreground: str | None = None,
                  font=None) -> None:
        """Configure a row tag's colour (and optional font)."""
        opts = {}
        if foreground:
            opts["foreground"] = foreground
        if font is not None:
            opts["font"] = font
        self.tree.tag_configure(tag, **opts)

    def set_filter_predicate(self, fn: Callable | None) -> None:
        """An extra per-row test: ``fn(row_id, values) -> bool``."""
        self._predicate = fn

    # -- data ------------------------------------------------------------
    def set_rows(self, rows: list) -> None:
        """Replace all rows. Each row is ``(row_id, {col: text}, tag)``."""
        self._rows = [(str(rid), vals, tag) for rid, vals, tag in rows]
        self._rebuild()

    def clear(self) -> None:
        self._rows = []
        self._rebuild()

    def refresh(self) -> None:
        """Re-apply the filter/predicate/sort (call after external filters
        change)."""
        self._rebuild()

    # -- sorting / filtering ---------------------------------------------
    def _sort_by(self, col: str) -> None:
        if self._sort_col == col:
            self._sort_rev = not self._sort_rev
        else:
            self._sort_col, self._sort_rev = col, False
        self._rebuild()

    def _passes(self, rid: str, vals: dict) -> bool:
        if self._predicate and not self._predicate(rid, vals):
            return False
        if self.filter_entry is not None:
            text = self.filter_entry.get().strip().lower()
            if text and text not in " ".join(
                    str(v) for v in vals.values()).lower():
                return False
        return True

    def _rebuild(self) -> None:
        view = [r for r in self._rows if self._passes(r[0], r[1])]
        if self._sort_col:
            kind = self._kinds.get(self._sort_col, "str")

            def key(row):
                v = row[1].get(self._sort_col, "")
                if kind == "num":
                    # Parse a leading number, ignoring any unit suffix
                    # ("123 ms" -> 123); blanks / NA sort last.
                    m = _NUM_RE.search(str(v).replace(",", ""))
                    return (0, float(m.group())) if m else (1, float("inf"))
                return str(v).lower()

            view.sort(key=key, reverse=self._sort_rev)
        self.tree.delete(*self.tree.get_children())
        for cid, head, _w, _k in self._columns:
            arrow = ("  ▼" if self._sort_rev else "  ▲") \
                if cid == self._sort_col else ""
            self.tree.heading(cid, text=head + arrow)
        for rid, vals, tag in view:
            self.tree.insert("", "end", iid=rid,
                             values=[vals.get(c[0], "") for c in self._columns],
                             tags=((tag,) if tag else ()))
        self._update_count()

    # -- selection -------------------------------------------------------
    def _on_tree_select(self, _event=None) -> None:
        self._update_count()
        if self._on_select:
            self._on_select(self.selected_ids())

    def selected_ids(self) -> list:
        return list(self.tree.selection())

    def select_all(self) -> None:
        self.tree.selection_set(self.tree.get_children())

    def clear_selection(self) -> None:
        self.tree.selection_remove(self.tree.selection())

    def shown_count(self) -> int:
        return len(self.tree.get_children())

    def total_count(self) -> int:
        return len(self._rows)

    def _update_count(self) -> None:
        if self.count_lbl is None:
            return
        total = len(self._rows)
        shown = len(self.tree.get_children())
        sel = len(self.tree.selection())
        if not total:
            self.count_lbl.configure(text="")
            return
        extra = f" ({shown} shown)" if shown != total else ""
        head = f"{sel} selected · " if sel else ""
        self.count_lbl.configure(text=f"{head}{total} result(s){extra}")

    def restyle(self) -> None:
        """Re-sync theming (e.g. after the appearance changes)."""
        style_treeview()
