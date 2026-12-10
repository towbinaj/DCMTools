"""Shared visual theme: readable colors, fonts, and UI scaling.

Centralizes the tweaks that make the app easier to read: a higher-contrast
"muted" text color (instead of a flat mid-gray that washes out in both light and
dark), a slightly larger monospace font for log areas, and a user-adjustable
global widget scale.
"""

from __future__ import annotations

import customtkinter as ctk

# Secondary/hint text. Tuple = (light-mode, dark-mode). Darker-on-light and
# lighter-on-dark than a flat "gray", so it stays legible in both themes.
MUTED = ("gray30", "gray74")

# Named UI scales offered in Settings -> Text size.
# UI scale factor shown as a plain percentage. Scales the whole interface
# (widgets + fonts) uniformly; 115% is the default so the app is comfortably
# readable out of the box. 100% is the system-native size.
DEFAULT_SCALE = 1.15

SCALE_OPTIONS: dict[str, float] = {
    "90%": 0.9,
    "100%": 1.0,
    "115%": 1.15,
    "130%": 1.3,
    "150%": 1.5,
    "175%": 1.75,
}


def scale_name(value: float) -> str:
    for name, v in SCALE_OPTIONS.items():
        if abs(v - value) < 0.001:
            return name
    return "115%"


def apply_scale(value: float) -> None:
    """Scale every widget + font uniformly (CustomTkinter global setting)."""
    ctk.set_widget_scaling(value)


def mono(size: int = 13) -> ctk.CTkFont:
    return ctk.CTkFont(family="Consolas", size=size)


def style_treeview(row_height: int = 26) -> None:
    """Theme ttk.Treeview to match the current CustomTkinter appearance.

    ttk ignores background colours under the native Windows theme, so switch to
    'clam' first. Safe to call repeatedly (e.g. after the appearance changes);
    ttk styles are app-global.
    """
    from tkinter import ttk

    dark = ctk.get_appearance_mode() == "Dark"
    bg = "#2b2b2b" if dark else "#fbfbfb"
    fg = "#dce4ee" if dark else "#1a1a1a"
    head_bg = "#3a3a3a" if dark else "#e8e8e8"
    sel = "#1f6aa5"
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except Exception:  # noqa: BLE001
        pass
    style.configure("Treeview", background=bg, fieldbackground=bg,
                    foreground=fg, rowheight=row_height, borderwidth=0)
    style.map("Treeview", background=[("selected", sel)],
              foreground=[("selected", "#ffffff")])
    style.configure("Treeview.Heading", background=head_bg, foreground=fg,
                    relief="flat", font=("Segoe UI", 10, "bold"))
    style.map("Treeview.Heading",
              background=[("active", sel), ("pressed", sel)])


# Per-tool accent colors. Mid-tone hexes chosen to stay legible on both light
# and dark backgrounds. Used for the sidebar accent bar + panel title.
TOOL_COLORS: dict[str, str] = {
    "EchoPanel": "#4f9dde",          # blue
    "EchoAllPanel": "#3fb0a3",       # teal
    "SendPanel": "#e0894a",          # orange
    "QueryMovePanel": "#b57edc",     # purple
    "RetrievePanel": "#5cb85c",      # green
    "StorageCommitPanel": "#d9695f", # coral
    "TagListPanel": "#6fa8dc",       # light blue
    "PreviewPanel": "#56b6c2",       # cyan
    "ModifyPanel": "#d4a017",        # gold
    "SplitPanel": "#8e79c9",         # violet
    "EnhancedPanel": "#5bb5a8",      # teal-green
    "DumpPanel": "#4a9ca0",          # dark teal
    "DeidentifyPanel": "#cf6f9b",    # pink
    "QAPanel": "#5cb85c",            # green
    "ModalitySCUPanel": "#e0a94a",   # amber-gold
    "PatientEditPanel": "#5aa9c9",   # cyan
    "StudyEditPanel": "#b08cd8",     # lavender
    "SeriesEditPanel": "#d69f5b",    # amber
    "ReceiverPanel": "#7fa650",      # olive
    "LogPanel": "#9aa0a6",           # gray
    "SettingsPanel": "#8a8f94",      # gray
}

DEFAULT_ACCENT = "#5b9bd5"


def tool_color(key: str) -> str:
    return TOOL_COLORS.get(key, DEFAULT_ACCENT)
