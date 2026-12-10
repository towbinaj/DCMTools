"""Dependency-free calendar date picker + a DICOM date-range control.

Pure CustomTkinter (no tkcalendar / babel), so nothing extra is bundled into
the one-file exe. ``DateRangePicker`` produces a DICOM ``StudyDate`` query value
("", "YYYYMMDD", "YYYYMMDD-", "-YYYYMMDD" or "YYYYMMDD-YYYYMMDD").
"""

from __future__ import annotations

import calendar
from datetime import date

import customtkinter as ctk

from .theme import MUTED
from .widgets import PAD

_DOW = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]
_CAL = calendar.Calendar(firstweekday=6)   # Sunday-first


def parse_date(text: str) -> date | None:
    """Parse ``YYYY-MM-DD`` or ``YYYYMMDD`` (the DICOM form); else ``None``."""
    t = (text or "").strip().replace("-", "")
    if len(t) != 8 or not t.isdigit():
        return None
    try:
        return date(int(t[:4]), int(t[4:6]), int(t[6:8]))
    except ValueError:
        return None


class _CalendarPopup(ctk.CTkToplevel):
    """A small month-grid popup; calls ``on_pick(date|None)`` and closes."""

    def __init__(self, master, initial: date | None, on_pick):
        super().__init__(master)
        self._on_pick = on_pick
        self.title("Pick a date")
        self.resizable(False, False)
        self.transient(master.winfo_toplevel())
        shown = initial or date.today()
        self._year, self._month = shown.year, shown.month
        self._today = date.today()
        self._selected = initial

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=PAD, pady=(PAD, 2))
        ctk.CTkButton(head, text="◀", width=28,
                      command=lambda: self._shift(-1)).pack(side="left")
        ctk.CTkButton(head, text="▶", width=28,
                      command=lambda: self._shift(1)).pack(side="right")
        # Month + year dropdowns so you can jump straight to a year.
        self._month_menu = ctk.CTkOptionMenu(
            head, width=108, command=self._pick_month,
            values=[calendar.month_name[m] for m in range(1, 13)])
        self._month_menu.pack(side="left", padx=4)
        this_year = date.today().year
        self._year_menu = ctk.CTkOptionMenu(
            head, width=78, command=self._pick_year,
            values=[str(y) for y in range(this_year + 1, 1969, -1)])
        self._year_menu.pack(side="left")

        self._grid = ctk.CTkFrame(self, fg_color="transparent")
        self._grid.pack(padx=PAD, pady=2)

        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(fill="x", padx=PAD, pady=(2, PAD))
        ctk.CTkButton(foot, text="Today", width=70,
                      command=lambda: self._choose(self._today)).pack(
            side="left")
        ctk.CTkButton(foot, text="Clear", width=70, fg_color="gray40",
                      command=lambda: self._choose(None)).pack(side="right")

        self._draw()
        self.update_idletasks()
        self._place(master)
        self.grab_set()
        self.bind("<Escape>", lambda _e: self.destroy())

    def _place(self, anchor) -> None:
        try:
            x = anchor.winfo_rootx()
            y = anchor.winfo_rooty() + anchor.winfo_height() + 2
            self.geometry(f"+{x}+{y}")
        except Exception:  # noqa: BLE001
            pass

    def _shift(self, months: int) -> None:
        m = self._month - 1 + months
        self._year += m // 12
        self._month = m % 12 + 1
        self._draw()

    def _pick_month(self, name: str) -> None:
        self._month = list(calendar.month_name).index(name)
        self._draw()

    def _pick_year(self, val: str) -> None:
        try:
            self._year = int(val)
        except ValueError:
            return
        self._draw()

    def _choose(self, d: date | None) -> None:
        self._on_pick(d)
        self.destroy()

    def _draw(self) -> None:
        for w in self._grid.winfo_children():
            w.destroy()
        self._month_menu.set(calendar.month_name[self._month])
        self._year_menu.set(str(self._year))
        for c, name in enumerate(_DOW):
            ctk.CTkLabel(self._grid, text=name, width=36,
                         text_color=MUTED).grid(row=0, column=c, padx=1, pady=1)
        for r, week in enumerate(
                _CAL.monthdayscalendar(self._year, self._month), start=1):
            for c, day in enumerate(week):
                if day == 0:
                    continue
                d = date(self._year, self._month, day)
                opts = {}
                if d == self._selected:
                    opts = {"fg_color": "#1f6aa5"}
                elif d == self._today:
                    opts = {"fg_color": "gray40"}
                else:
                    opts = {"fg_color": "transparent", "border_width": 1}
                ctk.CTkButton(self._grid, text=str(day), width=36, height=28,
                              command=lambda dd=d: self._choose(dd),
                              **opts).grid(row=r, column=c, padx=1, pady=1)


class DatePicker(ctk.CTkFrame):
    """A date entry (YYYY-MM-DD) with a calendar popup button."""

    def __init__(self, master, width: int = 110, **kw):
        super().__init__(master, fg_color="transparent", **kw)
        self.entry = ctk.CTkEntry(self, width=width,
                                  placeholder_text="YYYY-MM-DD")
        self.entry.pack(side="left")
        ctk.CTkButton(self, text="📅", width=34,
                      command=self._open).pack(side="left", padx=(4, 0))

    def _open(self) -> None:
        _CalendarPopup(self, parse_date(self.entry.get()), self._set)

    def _set(self, d: date | None) -> None:
        self.entry.delete(0, "end")
        if d is not None:
            self.entry.insert(0, d.isoformat())

    def get_date(self) -> date | None:
        return parse_date(self.entry.get())

    def get_dicom(self) -> str:
        d = self.get_date()
        return d.strftime("%Y%m%d") if d else ""

    def set_date(self, d: date | None) -> None:
        self._set(d)

    def clear(self) -> None:
        self.entry.delete(0, "end")


_MODES = ["Any date", "On", "From", "Until", "Range"]


class DateRangePicker(ctk.CTkFrame):
    """Mode selector + one/two :class:`DatePicker`s, yielding a DICOM date
    range value for a ``StudyDate`` C-FIND key."""

    def __init__(self, master, on_change=None, **kw):
        super().__init__(master, fg_color="transparent", **kw)
        self._on_change = on_change
        self.mode = ctk.CTkOptionMenu(self, values=_MODES, width=110,
                                      command=lambda _v: self._sync())
        self.mode.set("Any date")
        self.mode.grid(row=0, column=0, sticky="w")
        self.from_lbl = ctk.CTkLabel(self, text="", width=40, anchor="e")
        self.from_lbl.grid(row=0, column=1, padx=(PAD, 4))
        self.from_dp = DatePicker(self)
        self.from_dp.grid(row=0, column=2, sticky="w")
        self.to_lbl = ctk.CTkLabel(self, text="to", width=20, anchor="e")
        self.to_lbl.grid(row=0, column=3, padx=(PAD, 4))
        self.to_dp = DatePicker(self)
        self.to_dp.grid(row=0, column=4, sticky="w")
        self._sync()

    def _sync(self) -> None:
        """Show only the date pickers the current mode needs."""
        mode = self.mode.get()
        show_from = mode in ("On", "From", "Range")
        show_to = mode in ("Until", "Range")
        self.from_lbl.configure(
            text={"On": "date", "From": "on/after",
                  "Range": "from"}.get(mode, ""))
        self._vis(self.from_lbl, show_from and mode != "On", col=1)
        self._vis(self.from_dp, show_from, col=2)
        self._vis(self.to_lbl, show_to, col=3)
        self._vis(self.to_dp, show_to, col=4)
        if self._on_change:
            self._on_change()

    @staticmethod
    def _vis(widget, show: bool, col: int) -> None:
        if show:
            widget.grid(row=0, column=col,
                        padx=(PAD, 4) if col in (1, 3) else 0, sticky="w")
        else:
            widget.grid_remove()

    def dicom_value(self) -> str:
        """DICOM ``StudyDate`` value for the chosen mode (empty = any)."""
        mode = self.mode.get()
        f = self.from_dp.get_dicom()
        t = self.to_dp.get_dicom()
        if mode == "On":
            return f
        if mode == "From":
            return f"{f}-" if f else ""
        if mode == "Until":
            return f"-{t}" if t else ""
        if mode == "Range":
            if f and t:
                return f"{f}-{t}"
            if f:
                return f"{f}-"
            if t:
                return f"-{t}"
        return ""

    def clear(self) -> None:
        self.mode.set("Any date")
        self.from_dp.clear()
        self.to_dp.clear()
        self._sync()
