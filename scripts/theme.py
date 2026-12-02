"""Color schemes for the finder.

Ink is the original dark look. Dusk is a cooler dark with stronger bar lines.
Paper is a light page; the cello neck stays ebony. A scheme can carry saved
overrides for the areas in SLOTS.
"""

from __future__ import annotations

import copy

import drum_roll
import preview_ui
import tab_roll

# group label, then (slot id, row label, palette bucket, attribute)
SLOTS = (
    ("Window", (
        ("window.background", "Background", "ui", "INK"),
        ("window.panels", "Panels", "ui", "PANEL"),
        ("window.fields", "Fields", "ui", "FIELD"),
        ("window.borders", "Borders", "ui", "LINE"),
        ("window.text", "Text", "ui", "TEXT"),
        ("window.muted", "Muted text", "ui", "MUTED"),
        ("window.accent", "Accent", "ui", "ACCENT"),
        ("window.on_accent", "Text on accent", "ui", "ACCENT_INK"),
    )),
    ("Rolls", (
        ("rolls.page", "Page", "roll", "CHART_BG"),
        ("rolls.header", "Header", "roll", "HEADER_BG"),
        ("rolls.header_text", "Header text", "roll", "HEADER_TEXT"),
        ("rolls.labels", "Labels", "roll", "LABEL_TEXT"),
        ("rolls.bar_lines", "Bar lines", "roll", "BAR_LINE"),
        ("rolls.beat_lines", "Beat lines", "roll", "BEAT_LINE"),
        ("rolls.bar_numbers", "Bar numbers", "roll", "BAR_TEXT"),
        ("rolls.playhead", "Playhead", "roll", "NOW_LINE"),
        ("rolls.played", "Played notes", "roll", "PLAYED"),
        ("rolls.note_letters", "Letters on notes", "roll", "NOTE_INK"),
        ("rolls.strings", "String lines", "string", "STRING_LINE"),
    )),
    ("Bar chart", (
        ("chart.page", "Page", "chart", "CHART_BG"),
        ("chart.text", "Text", "chart", "INK"),
        ("chart.muted", "Muted text", "chart", "MUTED"),
        ("chart.playhead", "Playhead", "chart", "PLAYHEAD"),
        ("chart.grid", "Grid lines", "chart", "GRID_BAR"),
        ("chart.selection", "Selection", "chart", "SELECT"),
        ("chart.ruler", "Ruler text", "chart", "RULER_TEXT"),
    )),
)
SLOT_INDEX = {
    slot: (bucket, attr)
    for _group, rows in SLOTS
    for slot, _label, bucket, attr in rows
}

PALETTES = {
    "Ink": {
        "ui": {
            "INK": "#101114", "PANEL": "#181b22", "FIELD": "#22262f", "LINE": "#343844",
            "TEXT": "#f3f1eb", "MUTED": "#bdb9af", "ACCENT": "#e4a24a", "ACCENT_INK": "#1c1408",
            "HOVER": "#2c313c", "ACCENT_HOVER": "#f0b35c", "DISABLED": "#2a2d34", "DISABLED_TEXT": "#8a867e",
        },
        "roll": {
            "CHART_BG": "#171a21", "HEADER_BG": "#252a34", "HEADER_TEXT": "#d6d9e0", "LABEL_TEXT": "#c2c6d0",
            "ROW_A": "#1b1f27", "ROW_B": "#171a21", "BAR_LINE": "#4a5163", "BEAT_LINE": "#2a303c",
            "BAR_TEXT": "#9aa3b4", "NOW_LINE": "#e24b3a", "PLAYED": "#6e7380", "NOTE_INK": "#171a21",
        },
        "chart": {
            "CHART_BG": "#171a21", "INK": "#f3f1eb", "MUTED": "#c2beb4", "PLAYHEAD": "#e24b3a",
            "GRID_BG": "#1c2029", "SELECT": "#4fc3ff", "SELECT_SHADE": "#3a4250", "PICK": "#ff4d4d",
            "GRID_LEVEL": "#242a35", "GRID_BAR": "#2a303c", "GRID_PHRASE": "#3c4453", "GRID_BEAT": "#232833",
            "GRID_PULSE": "#20242e", "GRID_METER": "#6b5a3a", "GRID_METER_TEXT": "#d9b56e",
            "TIP_BG": "#2b1f24", "RULER_BG": "#252a34", "RULER_TICK": "#7d8494", "RULER_TEXT": "#d6d9e0",
        },
        "string": "#3a4150",
    },
    "Dusk": {
        "ui": {
            "INK": "#0b0e14", "PANEL": "#121722", "FIELD": "#1a2130", "LINE": "#46516a",
            "TEXT": "#f5f7fb", "MUTED": "#aeb6c6", "ACCENT": "#e4a24a", "ACCENT_INK": "#1c1408",
            "HOVER": "#263044", "ACCENT_HOVER": "#f0b35c", "DISABLED": "#222836", "DISABLED_TEXT": "#7e8798",
        },
        "roll": {
            "CHART_BG": "#121722", "HEADER_BG": "#1c2434", "HEADER_TEXT": "#e4e8f2", "LABEL_TEXT": "#d0d6e4",
            "ROW_A": "#182030", "ROW_B": "#121722", "BAR_LINE": "#6d7b98", "BEAT_LINE": "#2e384c",
            "BAR_TEXT": "#b4bdd0", "NOW_LINE": "#ff5a48", "PLAYED": "#7d879c", "NOTE_INK": "#121722",
        },
        "chart": {
            "CHART_BG": "#121722", "INK": "#f5f7fb", "MUTED": "#aeb6c6", "PLAYHEAD": "#ff5a48",
            "GRID_BG": "#182030", "SELECT": "#4fc3ff", "SELECT_SHADE": "#2c384c", "PICK": "#ff5a48",
            "GRID_LEVEL": "#1e2838", "GRID_BAR": "#2e384c", "GRID_PHRASE": "#46516a", "GRID_BEAT": "#243044",
            "GRID_PULSE": "#1a2230", "GRID_METER": "#6b5a3a", "GRID_METER_TEXT": "#e4c98a",
            "TIP_BG": "#241820", "RULER_BG": "#1c2434", "RULER_TICK": "#8b95a8", "RULER_TEXT": "#e4e8f2",
        },
        "string": "#4a556c",
    },
    "Paper": {
        "ui": {
            "INK": "#f7f4ee", "PANEL": "#fffdf8", "FIELD": "#fffdf8", "LINE": "#a89f91",
            "TEXT": "#14110e", "MUTED": "#3a342c", "ACCENT": "#8f5a10", "ACCENT_INK": "#1c1408",
            "HOVER": "#e4d9c8", "ACCENT_HOVER": "#73480c", "DISABLED": "#e4dcd0", "DISABLED_TEXT": "#5c564c",
        },
        "roll": {
            "CHART_BG": "#fbf8f3", "HEADER_BG": "#efe6d6", "HEADER_TEXT": "#14110e", "LABEL_TEXT": "#14110e",
            "ROW_A": "#fffdf8", "ROW_B": "#f3eee4", "BAR_LINE": "#6f675c", "BEAT_LINE": "#c8bfb2",
            "BAR_TEXT": "#2a261f", "NOW_LINE": "#b42318", "PLAYED": "#5c564c", "NOTE_INK": "#14110e",
        },
        "chart": {
            "CHART_BG": "#fbf8f3", "INK": "#14110e", "MUTED": "#3a342c", "PLAYHEAD": "#b42318",
            "GRID_BG": "#efe6d6", "SELECT": "#1d4e89", "SELECT_SHADE": "#d4e2f2", "PICK": "#b42318",
            "GRID_LEVEL": "#ddd4c6", "GRID_BAR": "#8a8174", "GRID_PHRASE": "#5c564c", "GRID_BEAT": "#d2c8b8",
            "GRID_PULSE": "#e7dfd2", "GRID_METER": "#8a5a12", "GRID_METER_TEXT": "#3d2a0c",
            "TIP_BG": "#fff6e8", "RULER_BG": "#efe6d6", "RULER_TICK": "#5c564c", "RULER_TEXT": "#14110e",
        },
        "string": "#4a453c",
    },
}

_applied_ui: dict[str, str] = dict(PALETTES["Ink"]["ui"])


def normalize_hex(value: str) -> str | None:
    """#rgb or #rrggbb, or None when it is not a color."""
    text = str(value).strip()
    if not text.startswith("#"):
        text = "#" + text
    if len(text) == 4:
        text = "#" + "".join(character * 2 for character in text[1:])
    if len(text) != 7:
        return None
    try:
        int(text[1:], 16)
    except ValueError:
        return None
    return text.lower()


def saved_overrides(settings: dict, name: str) -> dict[str, str] | None:
    """Overrides stored for one scheme, or None when that scheme has none."""
    raw = settings.get("colorOverrides") if isinstance(settings, dict) else None
    if not isinstance(raw, dict):
        return None
    chosen = raw.get(name if name in PALETTES else "Ink")
    if not isinstance(chosen, dict):
        return None
    cleaned = {key: value for key, value in chosen.items() if isinstance(key, str) and isinstance(value, str)}
    return cleaned or None


def base_color(name: str, slot: str) -> str:
    """The scheme's own color for a slot, before overrides."""
    chosen = name if name in PALETTES else "Ink"
    bucket, attr = SLOT_INDEX[slot]
    palette = PALETTES[chosen]
    if bucket == "string":
        return palette["string"]
    return palette[bucket][attr]


def slot_value(slot: str) -> str:
    """The color currently in use for a slot."""
    bucket, attr = SLOT_INDEX[slot]
    if bucket == "ui":
        return _applied_ui[attr]
    if bucket == "roll":
        return getattr(drum_roll, attr)
    if bucket == "string":
        return tab_roll.STRING_LINE
    return getattr(preview_ui, attr)


def applied_ui() -> dict[str, str]:
    """Window colors from the last apply(), including overrides."""
    return dict(_applied_ui)


def apply(name: str, overrides: dict | None = None) -> str:
    """Copy one scheme onto the modules that draw with it. An unknown name becomes Ink."""
    global _applied_ui
    chosen = name if name in PALETTES else "Ink"
    palette = copy.deepcopy(PALETTES[chosen])
    cleaned: dict[str, str] = {}
    for key, value in (overrides or {}).items():
        hex_color = normalize_hex(value) if key in SLOT_INDEX else None
        if hex_color:
            cleaned[key] = hex_color
    for slot, hex_color in cleaned.items():
        bucket, attr = SLOT_INDEX[slot]
        if bucket == "string":
            palette["string"] = hex_color
        else:
            palette[bucket][attr] = hex_color
    if "rolls.page" in cleaned:
        page = palette["roll"]["CHART_BG"]
        palette["roll"]["ROW_B"] = page
        palette["roll"]["ROW_A"] = drum_roll.mix(page, palette["roll"]["LABEL_TEXT"], 0.06)
    if "chart.selection" in cleaned:
        palette["chart"]["SELECT_SHADE"] = drum_roll.mix(
            palette["chart"]["CHART_BG"], palette["chart"]["SELECT"], 0.28
        )
    _applied_ui = palette["ui"]
    for key, value in palette["roll"].items():
        setattr(drum_roll, key, value)
        setattr(tab_roll, key, value)
    tab_roll.STRING_LINE = palette["string"]
    for key, value in palette["chart"].items():
        setattr(preview_ui, key, value)
    return chosen
