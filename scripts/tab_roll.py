"""Guitar, bass and vocal parts that scroll with the playhead, under the drum roll.

Each part has its own lane and the lanes stack, so any mix of the three can be shown at once. A
Songsterr guitar or bass part is drawn as a tab: each string is a line with the fret numbers
where the notes land. A vocal, or any part that comes from the MIDI itself, is drawn as a melody:
bars at their pitch. Cello mode rewrites whichever of those is showing onto the four cello strings,
in 1st through 4th position, shifted by octaves when the part sits above that. Every lane uses the
same window, playhead and bar lines as the drum roll, and a Songsterr part is lined up bar for bar
the way the chart has it. The notes live in memory only, like the drum rows.
"""

from __future__ import annotations

import bisect
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from drum_roll import (
    BEAT_LINE,
    BEHIND,
    CHART_BG,
    GUTTER,
    HEADER_BG,
    HEADER_H,
    HEADER_TEXT,
    LABEL_TEXT,
    BAR_LINE,
    MARGIN,
    NOTE_INK,
    readable,
    NOW_LINE,
    ROW_A,
    ROW_B,
    SlidingRoll,
    mix,
)

TAB_ROW_H = 20
STRIP_ROW_H = 13  # a line above the strings for section names and notes written on the tab, P.M. and let ring
BEND_RISE = 10  # how many pixels a bend of a whole tone climbs
MAX_TEXT = 46
RUN_GAP_MS = 350  # palm muting and let ring carry on across a gap this short
REST_BEATS = 0.45  # silences shorter than this, in beats, are left blank
LEAST_STRINGS = 4
KINDS = ("guitar", "bass", "vocal")
TITLES = {"guitar": "Guitar", "bass": "Bass", "vocal": "Vocal"}
KIND_COLORS = {"guitar": "#e8a24a", "bass": "#6fb0e8", "vocal": "#e87fb0"}
MELODY_ROWS = 6
NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
STRING_LINE = "#3a4150"
# Cello, high string first, the way a tab is drawn. Neck positions 1–4 only. The fingers
# sit a half step apart. On the A string the 1st finger homes are the usual ones:
# 1st on B, 2nd on C#, 3rd on D, 4th on E. ♭1 is the step below the 1st finger, and 4+
# is the step above the 4th. A note that fits in a lower position stays there, so E is
# the 4th finger in 2nd, and 4th position (1st finger on E, 4th finger on G) is for the
# notes above that. The octave A is thumb position, which this view does not finger.
CELLO_STRINGS = (57, 50, 43, 36)  # A3, D3, G2, C2
CELLO_LOW = 36  # open C
CELLO_BOARD = 31  # semitones from the nut to the end of the fingerboard, a fifth past the two-octave harmonic
CELLO_FRAMES = (
    {1: "♭1", 2: "1", 3: "2", 4: "3", 5: "4", 6: "4+"},  # 1st: Bb, B, C, C#, D, D#
    {3: "♭1", 4: "1", 5: "2", 6: "3", 7: "4", 8: "4+"},  # 2nd: C, C#, D, D#, E, F
    {4: "♭1", 5: "1", 6: "2", 7: "3", 8: "4", 9: "4+"},  # 3rd: C#, D, D#, E, F, F#
    {6: "♭1", 7: "1", 8: "2", 9: "3", 10: "4", 11: "4+"},  # 4th: D#, E, F, F#, G, G#
)
CELLO_REACH = max(max(frame) for frame in CELLO_FRAMES)  # one step above the 4th finger in 4th position
CELLO_HIGH = CELLO_STRINGS[0] + CELLO_REACH  # G#4 on the A string
# Guitar, high string first, the same order as a tab. Standard tuning.
GUITAR_TUNING = (64, 59, 55, 50, 45, 40)  # E4 B3 G3 D3 A2 E2
BASS_TUNING = (43, 38, 33, 28)  # G2 D2 A1 E1, high string first
GUITAR_FRETS = 24
CELLO_MARKS = ("", "", "2nd", "3rd", "4th")
CELLO_SHIFTS = (0, -12, 12, -24, 24, -36, 36)
# None keeps the automatic fit. The others are semitones from the written pitch.
CELLO_OCTAVES = (
    ("Fit", None),
    ("As written", 0),
    ("−1 octave", -12),
    ("+1 octave", 12),
    ("−2 octaves", -24),
    ("+2 octaves", 24),
)


def open_string_name(pitch: int) -> str:
    return NAMES[int(pitch) % 12]


def place_cello(pitch: int) -> tuple[int, str, int | None]:
    """Where one pitch sits on the cello: (string, finger, position).

    String 0 is the A string, drawn on top. Position is 0 for an open string, 1–4 for
    a neck position, or None when the note is below open C or above 4th position.
    An open string wins over the same note stopped on the string below. Otherwise the
    lowest position wins, even when its 1st finger is lowered or its 4th finger is up
    one step (4+), so a note that fits in 1st stays in 1st. 2nd, 3rd and 4th are for
    notes above that. A lower string wins a tie.
    """
    pitch = int(pitch)
    for index, open_pitch in enumerate(CELLO_STRINGS):
        if pitch == open_pitch:
            return index, "0", 0
    best: tuple | None = None
    for index, open_pitch in enumerate(CELLO_STRINGS):
        semis = pitch - open_pitch
        if not 0 < semis <= CELLO_REACH:
            continue
        for position, frame in enumerate(CELLO_FRAMES, start=1):
            finger = frame.get(semis)
            if finger is None:
                continue
            # The lower position, then a plain finger, then the lower string.
            rank = (position, finger.startswith("♭") or finger.endswith("+"), -index)
            if best is None or rank < best[0]:
                best = (rank, index, finger, position)
    if best is not None:
        _rank, index, finger, position = best
        return index, finger, position
    if pitch < CELLO_LOW:
        return len(CELLO_STRINGS) - 1, "", None
    return 0, "", None


def cello_text(pitch: int) -> tuple[int, str, int | None]:
    """The string, the words on it (note name and finger), and the position (None past 4th)."""
    string, finger, position = place_cello(pitch)
    name = NAMES[int(pitch) % 12]
    return string, f"{name} {finger}" if finger else name, position


def cello_mark(position: int | None, semis: int | None = None) -> str:
    """The small word above a note. 1st position and open strings stay unmarked.

    Past 4th position the note is still on the fingerboard, in thumb position, until it runs off the end.
    """
    if position is None:
        if semis is not None and CELLO_REACH < semis <= CELLO_BOARD:
            return "thumb"
        return "shift"
    if position >= 2:
        return CELLO_MARKS[position]
    return ""


def cello_spot(pitch: int) -> tuple[int, int, str, int | None, str]:
    """Where a pitch sits on the neck: (string, semitones from the nut, finger, position, note name).

    String 0 is the A string. Semitones run from 0 at the nut to the end of the fingerboard.
    1st through 4th position still name the finger. Above that the note keeps its place on the
    A string, and a note past the bridge end stays on that last spot.
    """
    pitch = int(pitch)
    string, finger, position = place_cello(pitch)
    name = NAMES[pitch % 12]
    if position is not None:
        semis = 0 if position == 0 else pitch - CELLO_STRINGS[string]
        return string, semis, finger, position, name
    semis = pitch - CELLO_STRINGS[0]
    if semis > CELLO_BOARD:
        return 0, CELLO_BOARD, "", None, name
    if semis < 0:
        return len(CELLO_STRINGS) - 1, 0, "", None, name
    return 0, semis, "", None, name


# Exact interval sets, measured up from the root. Major is a bare letter.
_CHORD_FORMS: tuple[tuple[frozenset[int], str], ...] = (
    (frozenset({0, 4, 7, 11}), "maj7"),
    (frozenset({0, 4, 7, 10}), "7"),
    (frozenset({0, 3, 7, 10}), "m7"),
    (frozenset({0, 3, 6, 10}), "m7♭5"),
    (frozenset({0, 3, 6, 9}), "dim7"),
    (frozenset({0, 4, 7, 9}), "6"),
    (frozenset({0, 3, 7, 9}), "m6"),
    (frozenset({0, 2, 4, 7}), "add9"),
    (frozenset({0, 4, 7}), ""),
    (frozenset({0, 3, 7}), "m"),
    (frozenset({0, 3, 6}), "dim"),
    (frozenset({0, 4, 8}), "aug"),
    (frozenset({0, 5, 7}), "sus4"),
    (frozenset({0, 2, 7}), "sus2"),
    (frozenset({0, 4, 10}), "7"),
    (frozenset({0, 3, 10}), "m7"),
    (frozenset({0, 4, 11}), "maj7"),
    (frozenset({0, 7}), "5"),
)
_POSITION_WORDS = ("1st", "2nd", "3rd", "4th")


def chord_name(pitches: list[int]) -> str:
    """The chord those MIDI pitches make, or "" when they are not one.

    Major is a bare letter, so G major is G. Minor is Am. A bare fifth is G5.
    The lowest note is the root when that name fits. Otherwise it is written
    after a slash, as in G/B.
    """
    if len(pitches) < 2:
        return ""
    numbers = [int(pitch) for pitch in pitches]
    classes = {pitch % 12 for pitch in numbers}
    if len(classes) < 2:
        return ""
    bass = min(numbers) % 12
    found: list[tuple[int, str]] = []
    for root in classes:
        intervals = frozenset((pitch - root) % 12 for pitch in classes)
        for form, suffix in _CHORD_FORMS:
            if intervals == form:
                found.append((root, suffix))
                break
    if not found:
        return ""
    found.sort(key=lambda item: (item[0] != bass, item[0]))
    root, suffix = found[0]
    name = f"{NAMES[root]}{suffix}"
    if root != bass:
        name = f"{name}/{NAMES[bass]}"
    return name


def cello_shift_word(current: set[int], position: int | None) -> str:
    """'to 3rd' when the coming note sits in a neck position the hand is not in."""
    if not isinstance(position, int) or not 1 <= position <= 4 or position in current:
        return ""
    return f"to {_POSITION_WORDS[position - 1]}"


def guitar_fingers(notes: list[tuple[int, int]]) -> dict[tuple[int, int], str]:
    """Finger numbers for a chord. Each note is (string, fret). Empty for a single note.

    A lone fretted note does not need a finger; the fret is enough. Two or more notes
    sounding together are a chord. The 1st finger takes the lowest fret, and each fret
    above that takes the next finger. Two notes that would share a finger on one fret
    take the next free finger when the shape fits in four fingers. When every fretted
    note is on that same fret, one finger covers the line, so they are all the 1st
    finger. A shape with more than four fretted notes bars the lowest fret with the
    1st finger. An open string is 0.
    """
    if len(notes) < 2:
        return {}
    assigned: dict[tuple[int, int], str] = {}
    fretted = [(string, fret) for string, fret in notes if fret > 0]
    for string, fret in notes:
        if fret <= 0:
            assigned[(string, fret)] = "0"
    if not fretted:
        return assigned
    fretted.sort(key=lambda item: (item[1], -item[0]))
    base = fretted[0][1]
    if all(fret == base for _string, fret in fretted):
        for string, fret in fretted:
            assigned[(string, fret)] = "1"
        return assigned
    if len(fretted) > 4:
        rest = []
        for string, fret in fretted:
            if fret == base:
                assigned[(string, fret)] = "1"
            else:
                rest.append((string, fret))
        finger = 2
        for string, fret in rest:
            assigned[(string, fret)] = str(min(4, finger))
            finger = min(4, finger + 1)
        return assigned
    used: set[int] = set()
    for string, fret in fretted:
        finger = min(4, fret - base + 1)
        if finger in used:
            for candidate in range(finger, 5):
                if candidate not in used:
                    finger = candidate
                    break
        assigned[(string, fret)] = str(finger)
        used.add(finger)
    return assigned


def board_tuning(tuning, standard: tuple[int, ...]) -> tuple[int, ...]:
    """Open strings for a fretboard, high string first.

    A tab with at least as many strings as the instrument is used as written, up to six.
    Anything shorter falls back to that instrument's standard tuning.
    """
    pitches = [int(pitch) for pitch in tuning or ()]
    if len(pitches) >= len(standard):
        return tuple(pitches[:6])
    return standard


def guitar_strings(tuning) -> tuple[int, ...]:
    """The six open strings a guitar fretboard shows, high string first."""
    return board_tuning(tuning, GUITAR_TUNING)


def place_guitar(pitch: int, tuning: tuple[int, ...] | list[int] = GUITAR_TUNING, frets: int = GUITAR_FRETS):
    """The lowest fret that can play pitch: (string, fret), or None above the neck."""
    best: tuple | None = None
    for string, open_pitch in enumerate(tuning):
        fret = int(pitch) - int(open_pitch)
        if 0 <= fret <= frets and (best is None or (fret, -string) < best[0]):
            best = ((fret, -string), string, fret)
    if best is None:
        return None
    _rank, string, fret = best
    return string, fret


GUITAR_LOW = GUITAR_TUNING[-1]  # open low E
GUITAR_HIGH = GUITAR_TUNING[0] + GUITAR_FRETS  # the 24th fret of the high E


def guitar_octave_shift(pitches) -> int:
    """Semitones to add so a melody sits on a standard guitar.

    As written wins when the notes already fit. Otherwise the smaller move wins,
    and downward wins over upward.
    """
    pitches = [int(pitch) for pitch in pitches]
    if not pitches:
        return 0

    def rank(shift: int) -> tuple:
        inside = sum(GUITAR_LOW <= pitch + shift <= GUITAR_HIGH for pitch in pitches)
        return (-inside, abs(shift), shift > 0)

    return min(CELLO_SHIFTS, key=rank)


def guitar_caption(shift: int, automatic: bool = True) -> str:
    """The words beside the octave box while a melody is shown as guitar."""
    if automatic and not shift:
        return "standard tuning"
    return cello_caption(shift, automatic)


def octave_shift(pitches) -> int:
    """Semitones to add so a part sits on the cello.

    The shift that puts the most notes between open C and the high 4th finger in 4th position
    wins. A tie goes to the smaller move, and downward wins over upward, since a vocal
    usually needs to come down onto the neck.
    """
    pitches = [int(pitch) for pitch in pitches]
    if not pitches:
        return 0

    def rank(shift: int) -> tuple:
        inside = sum(CELLO_LOW <= pitch + shift <= CELLO_HIGH for pitch in pitches)
        return (-inside, abs(shift), shift > 0)

    return min(CELLO_SHIFTS, key=rank)


def cello_caption(shift: int, automatic: bool = True) -> str:
    """The words beside the octave box. Fit describes itself; a chosen octave says so."""
    if automatic and not shift:
        return "1st–4th position"
    if not automatic and not shift:
        return "as written"
    octaves = abs(shift) // 12
    word = "octave" if octaves == 1 else "octaves"
    return f"{octaves} {word} {'lower' if shift < 0 else 'higher'}"


def _place(bar: int, start: float, bar_ms: list[int], shift: int, half: bool) -> int | None:
    """Where a tab bar's position lands on the MIDI's bars (ms), or None when the line-up leaves it off the song."""
    if half:
        midi_bar, inner, share = bar // 2 + 1 + shift, (bar % 2) / 2, 0.5
    else:
        midi_bar, inner, share = bar + 1 + shift, 0.0, 1.0
    if not 1 <= midi_bar < len(bar_ms):
        return None
    span = bar_ms[midi_bar] - bar_ms[midi_bar - 1]
    return round(bar_ms[midi_bar - 1] + (inner + start * share) * span)


def map_notes(notes, bar_ms: list[int], shift: int, half: bool) -> list[tuple]:
    """A part's notes as (ms, length ms, string, fret, flags, detail) on the MIDI's bars.

    `notes` is a songsterr.TabNotes. Each tab bar lands on the MIDI bar the line-up says it
    belongs to, and notes keep their place inside the bar. Tab bars with no MIDI bar to land on
    are left out. This is the mapping the drum rows use.
    """
    out: list[tuple] = []
    if len(bar_ms) < 2:
        return out
    for item in notes.notes:
        bar, start, length, string, fret, flags = item[:6]
        detail = item[6] if len(item) > 6 else None
        if half:
            midi_bar, inner, share = bar // 2 + 1 + shift, (bar % 2) / 2, 0.5
        else:
            midi_bar, inner, share = bar + 1 + shift, 0.0, 1.0
        if not 1 <= midi_bar < len(bar_ms):
            continue
        span = bar_ms[midi_bar] - bar_ms[midi_bar - 1]
        out.append((
            round(bar_ms[midi_bar - 1] + (inner + start * share) * span),
            round(length * share * span),
            string,
            fret,
            flags,
            detail,
        ))
    out.sort(key=lambda item: (item[0], item[2]))
    return out


def map_marks(notes, bar_ms: list[int], shift: int, half: bool, fallback=()) -> list[tuple]:
    """The words on a part as (ms, text, kind), kind being "section" or "note".

    Sections are the part's own markers ("Guitar Solo", "Chorus 1"); a part with none uses `fallback`,
    the song's own section names as (tab bar, name). Notes are what is written over the beats.
    """
    out: list[tuple] = []
    sections = list(getattr(notes, "sections", None) or fallback)
    for bar, text in sections:
        ms = _place(bar, 0.0, bar_ms, shift, half)
        if ms is not None:
            out.append((ms, text, "section"))
    for bar, start, text in getattr(notes, "marks", None) or []:
        ms = _place(bar, start, bar_ms, shift, half)
        if ms is not None:
            out.append((ms, text, "note"))
    out.sort(key=lambda mark: (mark[0], mark[2] != "section"))
    return out


def map_rests(mapped: list[tuple], bar_ms: list[int], meters=()) -> list[tuple]:
    """The silences in a part as (start ms, end ms, bars long): every stretch with no note sounding.

    It runs from the first bar line to the last, so a part that comes in late starts with a rest.
    Stretches shorter than a short rest are left out.
    """
    if len(bar_ms) < 2 or not mapped:
        return []
    spans = sorted((item[0], item[0] + max(item[1], 1)) for item in mapped)
    gaps: list[tuple[int, int]] = []
    cursor = bar_ms[0]
    for begin, end in spans:
        if begin > cursor:
            gaps.append((cursor, begin))
        cursor = max(cursor, end)
    if bar_ms[-1] > cursor:
        gaps.append((cursor, bar_ms[-1]))
    out: list[tuple] = []
    for begin, end in gaps:
        bar = min(max(0, bisect.bisect_right(bar_ms, begin) - 1), len(bar_ms) - 2)
        span = max(1, bar_ms[bar + 1] - bar_ms[bar])
        beats = meters[bar][0] if bar < len(meters) and meters[bar][0] else 4
        if end - begin >= REST_BEATS * span / beats:
            out.append((begin, end, (end - begin) / span))
    return out


def runs_of(mapped: list[tuple], letter: str) -> list[tuple[int, int]]:
    """Stretches where every beat carries a flag (palm mute p, let ring r), as (start ms, end ms)."""
    out: list[list[int]] = []
    open_run: list[int] | None = None
    index = 0
    while index < len(mapped):
        ms = mapped[index][0]
        group = []
        while index < len(mapped) and mapped[index][0] == ms:
            group.append(mapped[index])
            index += 1
        end = max(item[0] + item[1] for item in group)
        if any(letter in item[4] for item in group):
            if open_run is not None and ms - open_run[1] <= RUN_GAP_MS:
                open_run[1] = max(open_run[1], end)
            else:
                open_run = [ms, end]
                out.append(open_run)
        else:
            open_run = None
    return [(begin, end) for begin, end in out]


def bend_label(tone: float) -> str:
    """How far a bend goes, written the way tabs write it."""
    steps = {25: "1/4", 50: "1/2", 75: "3/4", 100: "full", 125: "1 1/4", 150: "1 1/2", 175: "1 3/4", 200: "2"}
    nearest = min(steps, key=lambda value: abs(value - tone))
    return steps[nearest] if abs(nearest - tone) <= 12 else f"{tone / 100:g}"


def fret_text(fret: int, flags: str) -> str:
    """What is written on the string: the fret, in brackets when ghosted, in points when a harmonic.

    How a note is played (bends, slides, vibrato) is drawn around the number, not written in it.
    """
    if "d" in flags:
        return "x"
    text = str(fret)
    if "o" in flags:
        text = f"<{text}>"
    if "g" in flags:
        text = f"({text})"
    return text


class TabRoll(SlidingRoll):
    """One lane: a part of one kind, with its part picker, a switch to hear it, and a cello view."""

    def __init__(
        self, parent: tk.Misc, kind: str, shown: tk.BooleanVar, on_change=None, on_wheel=None, on_hear=None, on_pan=None
    ) -> None:
        super().__init__(parent, shown)
        self.kind = kind
        self.on_change = on_change
        self.on_wheel = on_wheel
        self.on_pan = on_pan
        self.on_hear = on_hear  # called when this part is switched on or off for hearing
        self.on_cello = None  # called when the cello fingering to show may have changed
        self.hear = tk.BooleanVar(master=parent, value=False)
        self.cello = tk.BooleanVar(master=parent, value=False)
        self.fretboard = tk.BooleanVar(master=parent, value=False)
        self.as_guitar = tk.BooleanVar(master=parent, value=False)
        self.guitar_shift = 0  # semitones added so a melody sits on the guitar
        self.cello_shift = 0  # semitones added so the part sits in 1st through 4th position
        self.cello_octave: int | None = None  # None fits the neck; a number is semitones from the written pitch
        self.part_name = tk.StringVar(master=parent, value="")
        self.parts: list[tuple[int | tuple, str]] = []
        self.strings = 6
        self.tuning: list[int] = []
        self.notes: list[tuple] = []
        self.times: list[int] = []
        self.mode = "tab"  # "tab" for strings and frets, "melody" for pitch bars
        self.melody_low = 48
        self.melody_span = 12
        self.midi_numbers = False  # bar numbers are the MIDI's own, not the tab's
        self.message = ""
        self.shift = 0
        self.half = False
        self.marks: list[tuple] = []  # (ms, text, kind) written over the part: section names and notes
        self.mark_times: list[int] = []
        self.runs: dict[str, list[tuple[int, int]]] = {}  # palm muted (p) and let ring (r) stretches
        self.links: dict[int, int] = {}  # note index -> the next note on its string, for slides and hammer-ons
        self.rests: list[tuple] | None = None  # worked out when drawn
        self.strip_rows: list[str] = []
        self.columnconfigure(0, weight=1)

        color = KIND_COLORS[kind]
        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        self.part_box = ttk.Combobox(head, textvariable=self.part_name, state="readonly", width=28, values=(), style="Flat.TCombobox")
        self.part_box.pack(side="left")
        self.part_box.bind("<<ComboboxSelected>>", lambda _event: self._part_changed())
        self.hear_check = ttk.Checkbutton(
            head, text="♪  Hear", variable=self.hear, command=self._hear_changed, takefocus=False,
            style=f"{TITLES[kind]}.Chip.TCheckbutton",
        )
        self.hear_check.pack(side="left", padx=(8, 0))
        if kind in ("guitar", "bass"):
            self.fret_check = ttk.Checkbutton(
                head, text="Fretboard", variable=self.fretboard, command=self._fretboard_toggled, takefocus=False,
                style=f"{TITLES[kind]}.Chip.TCheckbutton",
            )
            self.fret_check.pack(side="left", padx=(8, 0))
        if kind == "vocal":
            self.guitar_check = ttk.Checkbutton(
                head, text="Guitar", variable=self.as_guitar, command=self._guitar_toggled, takefocus=False,
                style=f"{TITLES[kind]}.Chip.TCheckbutton",
            )
            self.guitar_check.pack(side="left", padx=(8, 0))
        self.cello_check = ttk.Checkbutton(
            head, text="Cello", variable=self.cello, command=self._cello_toggled, takefocus=False,
            style=f"{TITLES[kind]}.Chip.TCheckbutton",
        )
        self.cello_check.pack(side="left", padx=(8, 0))
        self.octave_name = tk.StringVar(master=parent, value=CELLO_OCTAVES[0][0])
        self.octave_box = ttk.Combobox(
            head, textvariable=self.octave_name, state="readonly", width=11, style="Flat.TCombobox",
            values=[label for label, _shift in CELLO_OCTAVES],
        )
        self.octave_box.bind("<<ComboboxSelected>>", lambda _event: self._octave_changed())
        self.cello_note = ttk.Label(head, text="", style="Muted.TLabel")
        self.cello_note.pack(side="left", padx=(8, 0))
        self.hear_note = ttk.Label(head, text="", style="Muted.TLabel")
        self.hear_note.pack(side="left", padx=(10, 0))
        self.color = color

        self.canvas = tk.Canvas(self, bg=CHART_BG, highlightthickness=0, height=self.full_height())
        self.canvas.grid(row=1, column=0, sticky="ew")
        self.label_font = tkfont.Font(self.canvas, family="Segoe UI", size=8)
        self.bar_font = tkfont.Font(self.canvas, family="Segoe UI", size=8)
        self.head_font = tkfont.Font(self.canvas, family="Segoe UI", size=9, weight="bold")
        self.fret_font = tkfont.Font(self.canvas, family="Consolas", size=9, weight="bold")
        self.cello_font = tkfont.Font(self.canvas, family="Segoe UI", size=9, weight="bold")
        self.small_font = tkfont.Font(self.canvas, family="Segoe UI", size=7)
        self.note_font = tkfont.Font(self.canvas, family="Segoe UI", size=8, slant="italic")
        self.section_font = tkfont.Font(self.canvas, family="Segoe UI", size=8, weight="bold")
        self.canvas.bind("<Configure>", lambda _event: self.redraw())
        self.bind_drag()

    # sizes

    def lines(self) -> int:
        if self.cello.get():
            return len(CELLO_STRINGS)
        if self.as_guitar.get():
            return len(GUITAR_TUNING)
        return MELODY_ROWS if self.mode == "melody" else max(LEAST_STRINGS, self.strings)

    def visible_strip(self) -> list[str]:
        """Rows above the strings. Cello and guitar views keep section names and drop technique marks."""
        if self.cello.get() or self.as_guitar.get():
            return [name for name in self.strip_rows if name == "marks"]
        return self.strip_rows

    def strip_height(self) -> int:
        return STRIP_ROW_H * len(self.visible_strip())

    def full_height(self) -> int:
        return HEADER_H + self.strip_height() + self.lines() * TAB_ROW_H + 4

    def _prepare(self, marks: list[tuple] | None) -> None:
        """Work out what the notes need before they are drawn: the written line above, the runs, the links."""
        self.marks = sorted(marks or [], key=lambda mark: mark[0]) if self.notes else []
        self.mark_times = [mark[0] for mark in self.marks]
        self.rests = None
        self.runs, self.links = {}, {}
        if self.mode == "tab":
            self.runs = {letter: runs_of(self.notes, letter) for letter in ("p", "r")}
            following: dict[int, int] = {}
            for index in range(len(self.notes) - 1, -1, -1):
                string, flags = self.notes[index][2], self.notes[index][4]
                ahead = following.get(string)
                if ahead is not None and ("h" in flags or ("s" in flags and not any(letter in flags for letter in "uwij"))):
                    self.links[index] = ahead
                following[string] = index
        self.strip_rows = [
            name for name, wanted in (("marks", bool(self.marks)), ("p", bool(self.runs.get("p"))), ("r", bool(self.runs.get("r"))))
            if wanted
        ]

    # choices

    def part_index(self) -> int | tuple | None:
        name = self.part_name.get()
        return next((index for index, label in self.parts if label == name), None)

    def set_choices(self, parts: list[tuple], chosen: int | tuple | None) -> None:
        """The parts to pick from, best first, and which one is showing."""
        self.parts = list(parts)
        labels = [label for _index, label in self.parts]
        self.part_box.configure(values=labels, state="readonly" if len(labels) > 1 else "disabled")
        label = next((label for index, label in self.parts if index == chosen), labels[0] if labels else "")
        self.part_name.set(label)

    def _hear_changed(self) -> None:
        if self.on_hear:
            self.on_hear()

    def _part_changed(self) -> None:
        if self.on_change:
            self.on_change()

    def _fretboard_toggled(self) -> None:
        """Show this part's fretboard, or hide it. Hearing and the lane stay as they are."""
        self._tell_board()

    def _guitar_toggled(self) -> None:
        """Rewrite this melody as guitar tab, or put it back. Hearing is unchanged."""
        if self.as_guitar.get() and self.cello.get():
            self.cello.set(False)
        self._retune()

    def _cello_toggled(self) -> None:
        """Redraw this lane on the cello, or back on its own tab or melody. Hearing is unchanged."""
        if self.cello.get() and self.as_guitar.get():
            self.as_guitar.set(False)
        self._retune()

    def _retune(self) -> None:
        """Apply the view that is on, then redraw the lane and the neck."""
        self._refresh_cello()
        self.canvas.configure(height=self.full_height())
        self._dirty = True
        self.redraw()
        self._show_octave_box()
        self._tell_board()

    def _tell_board(self) -> None:
        if self.on_cello:
            self.on_cello(self.position)

    def cello_events(self, at_ms: float) -> list[dict]:
        """The fingering under the playhead, and the next one, for the fingerboard.

        Each event is the spot from cello_spot plus kind, color and whether it is still coming.
        """
        if not self.cello.get() or not self.notes:
            return []
        color = KIND_COLORS[self.kind]
        found: list[dict] = []
        high = bisect.bisect_right(self.times, at_ms)
        for item in self.notes[:high]:
            if item[0] <= at_ms < item[0] + max(int(item[1]), 1):
                event = self._cello_event(item, color, False)
                if event:
                    found.append(event)
        if high < len(self.notes):
            event = self._cello_event(self.notes[high], color, True)
            if event and not any(
                not other["next"] and other["string"] == event["string"] and other["semis"] == event["semis"] for other in found
            ):
                found.append(event)
        return found

    def _cello_event(self, item: tuple, color: str, upcoming: bool) -> dict | None:
        pitch = self.pitch_of(item)
        if pitch is None:
            return None
        string, semis, finger, position, name = cello_spot(pitch + self.cello_shift)
        return {
            "kind": self.kind, "string": string, "semis": semis, "finger": finger,
            "position": position, "name": name, "next": upcoming, "color": color,
        }

    def guitar_events(self, at_ms: float) -> list[dict]:
        """The fret under the playhead for a guitar lane."""
        if self.kind != "guitar":
            return []
        return self.fret_events(at_ms)

    def fret_events(self, at_ms: float, tuning: list[int] | None = None) -> list[dict]:
        """The fret under the playhead, and the next attack, for a guitar or bass fretboard.

        A chord is every note sounding together, or every note of the next strum.
        A vocal shown as guitar is placed on `tuning` when the neck is using one.
        """
        if self.cello.get() or not self.notes:
            return []
        if self.kind == "bass":
            standard = BASS_TUNING
        elif self.kind == "guitar" or (self.kind == "vocal" and self.as_guitar.get()):
            standard = GUITAR_TUNING
        else:
            return []
        chosen = tuning if self.kind == "vocal" and tuning else self.tuning
        tuning = list(board_tuning(chosen, standard))
        color = KIND_COLORS[self.kind]
        found: list[dict] = []
        for item in self.notes:
            if item[0] <= at_ms < item[0] + max(int(item[1]), 1):
                event = self._guitar_event(item, tuning, color, False)
                if event:
                    found.append(event)
        high = bisect.bisect_right(self.times, at_ms)
        if high < len(self.notes):
            start = self.notes[high][0]
            for item in self.notes[high:]:
                if item[0] > start + 40:
                    break
                event = self._guitar_event(item, tuning, color, True)
                if event and not any(
                    not other["next"] and other["string"] == event["string"] and other["fret"] == event["fret"]
                    for other in found
                ):
                    found.append(event)
        return found

    def _guitar_event(self, item: tuple, tuning: list[int], color: str, upcoming: bool) -> dict | None:
        if self.mode == "melody":
            pitch = int(item[2]) + (self.guitar_shift if self.as_guitar.get() else 0)
            placed = place_guitar(pitch, tuning)
            if placed is None:
                return None
            string, fret = placed
        else:
            string, fret = int(item[2]), int(item[3])
            if not 0 <= string < len(tuning) or fret < 0 or fret > GUITAR_FRETS:
                return None
        pitch = tuning[string] + fret
        return {
            "kind": "guitar", "string": string, "fret": fret, "pitch": pitch,
            "name": NAMES[pitch % 12], "next": upcoming, "color": color,
        }

    def pitch_of(self, item: tuple) -> int | None:
        """The MIDI pitch of one note: the melody's own pitch, or the tab's open string plus its fret."""
        try:
            if self.mode == "melody":
                return int(item[2])
            return int(self.tuning[int(item[2])]) + int(item[3])
        except (TypeError, ValueError, IndexError):
            return None

    def _octave_changed(self) -> None:
        """Use the octave the user picked, then draw the fingering there."""
        label = self.octave_name.get()
        self.cello_octave = next((shift for text, shift in CELLO_OCTAVES if text == label), None)
        self._refresh_cello()
        self._dirty = True
        self.redraw()
        self._tell_board()

    def _show_octave_box(self) -> None:
        """The octave choices sit beside the view, and only while Cello or Guitar is on."""
        if self.cello.get() or self.as_guitar.get():
            if not self.octave_box.winfo_manager():
                self.octave_box.pack(side="left", padx=(8, 0), before=self.cello_note)
        elif self.octave_box.winfo_manager():
            self.octave_box.pack_forget()

    def _refresh_cello(self) -> None:
        """Apply the chosen octave, or the fit, and say so beside the switch."""
        pitches = [pitch for pitch in (self.pitch_of(item) for item in self.notes) if pitch is not None]
        chosen = self.cello_octave
        self.cello_shift = (octave_shift(pitches) if pitches else 0) if chosen is None else chosen
        self.guitar_shift = (guitar_octave_shift(pitches) if pitches else 0) if chosen is None else chosen
        automatic = chosen is None
        if self.cello.get() and pitches:
            text = cello_caption(self.cello_shift, automatic)
        elif self.as_guitar.get() and pitches:
            text = guitar_caption(self.guitar_shift, automatic)
        else:
            text = ""
        self.cello_note.configure(text=text)

    # data

    def set_bars(self, bar_ms: list[int], meters: list[tuple[int, int]]) -> None:
        self.bar_ms = list(bar_ms)
        self.meters = list(meters)
        self.rests = None
        self._dirty = True
        self.redraw()

    def set_part(
        self,
        notes: list[tuple] | None,
        strings: int = 6,
        tuning: list[int] | None = None,
        message: str = "",
        shift: int = 0,
        half: bool = False,
        marks: list[tuple] | None = None,
    ) -> None:
        """Show a tab. Each note is (ms, length ms, string, fret, flags[, detail]); marks are (ms, text, kind)."""
        self.notes = list(notes or [])
        self.times = [item[0] for item in self.notes]
        self.message = message
        self.shift, self.half = shift, half
        self.mode = "tab"
        self.midi_numbers = False
        self.strings = max(1, min(12, strings))
        self.tuning = list(tuning or [])
        self._prepare(marks)
        self._refresh_cello()
        self._tell_board()
        self.canvas.configure(height=self.full_height())
        self._dirty = True
        self.redraw()

    def set_melody(
        self,
        notes: list[tuple] | None,
        message: str = "",
        midi_numbers: bool = False,
        shift: int = 0,
        half: bool = False,
        marks: list[tuple] | None = None,
    ) -> None:
        """Show notes as bars at their pitch. Each is (ms, length ms, pitch, velocity, kind, flags)."""
        self.notes = sorted(notes or [], key=lambda item: item[0])
        self.times = [item[0] for item in self.notes]
        self.message = message
        self.shift, self.half = shift, half
        self.mode = "melody"
        self.midi_numbers = midi_numbers
        self.strings = MELODY_ROWS
        self.tuning = []
        if self.notes:
            low = min(item[2] for item in self.notes)
            high = max(item[2] for item in self.notes)
            self.melody_span = max(12, high - low + 3)
            self.melody_low = low - 1 - (self.melody_span - (high - low + 3)) // 2
        self._prepare(marks)
        self._refresh_cello()
        self._tell_board()
        self.canvas.configure(height=self.full_height())
        self._dirty = True
        self.redraw()

    def clear(self) -> None:
        self.bar_ms, self.meters = [], []
        self.set_part([], message="")

    def set_window(self, window_ms: int) -> None:
        """Follow the drum roll's zoom so both show the same stretch of time."""
        if window_ms != self.window_ms:
            self.window_ms = window_ms
            self._dirty = True
            self.redraw()

    # drawing

    def bar_number(self, which: str, midi_bar: int) -> int:
        """The tab's own bar number at each bar line, or the MIDI's when the part comes from the MIDI."""
        if self.midi_numbers:
            return midi_bar
        if self.half:
            return (midi_bar - self.shift) * 2 - 1
        return midi_bar - self.shift

    def draw(self, width: int) -> None:
        canvas = self.canvas
        canvas.delete("all")
        self._notes = []
        self._played_i = 0
        self.redraws += 1
        self._dirty = False
        self._size = (width, self.window_ms)
        self._at = self._drawn_for = self.position
        left, right = GUTTER, width - 8
        plot = max(1, right - left)
        per_ms = plot / self.window_ms
        now_x = left + BEHIND * plot
        origin = self.position
        margin = self.window_ms * MARGIN
        start_ms = origin - BEHIND * self.window_ms - margin
        end_ms = origin + (1 - BEHIND) * self.window_ms + margin

        def x_of(ms: float) -> float:
            return now_x + (ms - origin) * per_ms

        cello = self.cello.get()
        guitar_view = self.as_guitar.get() and not cello
        lines = self.lines()
        body = HEADER_H + self.strip_height()
        bottom = body + lines * TAB_ROW_H
        color = self.color
        canvas.create_rectangle(0, 0, width, HEADER_H, fill=HEADER_BG, outline="")
        for index in range(lines):
            y = body + index * TAB_ROW_H
            canvas.create_rectangle(0, y, width, y + TAB_ROW_H, fill=ROW_A if index % 2 == 0 else ROW_B, outline="")
        self._bars("tab", HEADER_H, bottom, x_of, start_ms, end_ms)
        if not self.notes:
            text = self.message or "Reading the part…"
            canvas.create_text((left + right) // 2, (body + bottom) // 2, text=text, fill=LABEL_TEXT, font=self.label_font)
        elif cello:
            for index in range(len(CELLO_STRINGS)):
                y = body + index * TAB_ROW_H + TAB_ROW_H / 2
                canvas.create_line(left, y, right, y, fill=STRING_LINE)
            self._rests(body, bottom, x_of, start_ms, end_ms, color)
            self._cello_notes(body, per_ms, x_of, start_ms, end_ms, color)
            self._strip(left, x_of, start_ms, end_ms, color)
        elif guitar_view:
            for index in range(len(GUITAR_TUNING)):
                y = body + index * TAB_ROW_H + TAB_ROW_H / 2
                canvas.create_line(left, y, right, y, fill=STRING_LINE)
            self._rests(body, bottom, x_of, start_ms, end_ms, color)
            self._guitar_notes(body, per_ms, x_of, start_ms, end_ms, color)
            self._strip(left, x_of, start_ms, end_ms, color)
        elif self.mode == "melody":
            self._melody_notes(body, bottom, left, right, per_ms, x_of, start_ms, end_ms, color)
            self._strip(left, x_of, start_ms, end_ms, color)
        else:
            for index in range(self.strings):
                y = body + index * TAB_ROW_H + TAB_ROW_H / 2
                canvas.create_line(left, y, right, y, fill=STRING_LINE)
            self._rests(body, bottom, x_of, start_ms, end_ms, color)
            low = bisect.bisect_left(self.times, start_ms - self.window_ms)
            high = bisect.bisect_right(self.times, end_ms)
            for index in range(low, high):
                item = self.notes[index]
                if item[2] >= self.strings or item[0] + item[1] < start_ms:
                    continue
                self._tab_note(index, x_of, per_ms, body, color)
            self._strip(left, x_of, start_ms, end_ms, color)
        canvas.create_rectangle(0, 0, left, body, fill=HEADER_BG, outline="")
        canvas.create_rectangle(0, 0, 3, HEADER_H, fill=color, outline="")
        title = TITLES[self.kind]
        if cello:
            title += "  ·  cello"
        elif self.as_guitar.get():
            title += "  ·  guitar"
        canvas.create_text(12, HEADER_H // 2, text=title, anchor="w", fill=HEADER_TEXT, font=self.head_font)
        for index in range(lines):
            y = body + index * TAB_ROW_H
            canvas.create_rectangle(0, y, left - 2, y + TAB_ROW_H, fill=ROW_A if index % 2 == 0 else ROW_B, outline="")
            if cello and index < len(CELLO_STRINGS):
                label = open_string_name(CELLO_STRINGS[index])
            elif guitar_view and index < len(GUITAR_TUNING):
                label = open_string_name(GUITAR_TUNING[index])
            elif self.mode == "tab" and index < self.strings and index < len(self.tuning):
                label = open_string_name(self.tuning[index])
            else:
                continue
            canvas.create_text(
                left - 8, y + TAB_ROW_H // 2, text=label, anchor="e",
                fill=readable(CHART_BG, color, 0.85), font=self.label_font,
            )
        if self.mode == "melody" and self.notes and not cello and not guitar_view:
            self._melody_labels(body, bottom, left, color)
        canvas.create_line(now_x, 0, now_x, bottom, fill=NOW_LINE, width=2)
        self.paint_played()

    def _pitch_y(self, pitch: float, body: int, bottom: int) -> float:
        return bottom - (pitch - self.melody_low + 0.5) * (bottom - body) / self.melody_span

    def _melody_notes(self, body, bottom, left, right, per_ms, x_of, start_ms, end_ms, color) -> None:
        canvas = self.canvas
        for pitch in range(self.melody_low, self.melody_low + self.melody_span):
            if pitch % 12 in (0, 7):
                y = self._pitch_y(pitch, body, bottom)
                canvas.create_line(left, y, right, y, fill=STRING_LINE if pitch % 12 == 0 else BEAT_LINE)
        height = max(4.0, (bottom - body) / self.melody_span - 1)
        low = bisect.bisect_left(self.times, start_ms - self.window_ms)
        high = bisect.bisect_right(self.times, end_ms)
        for ms, length, pitch, velocity, _kind, _flags in self.notes[low:high]:
            if ms + length < start_ms:
                continue
            x0 = x_of(ms)
            x1 = max(x0 + 3, x_of(ms + length) - 1)
            y = self._pitch_y(pitch, body, bottom)
            fill = mix(CHART_BG, color, 0.35 + 0.65 * max(0, min(127, velocity)) / 127)
            bar = canvas.create_rectangle(x0, y - height / 2, x1, y + height / 2, fill=fill, outline="", tags="scroll")
            self.remember_note(bar, ms, fill)
            if height >= 8 and x1 - x0 >= 20:
                canvas.create_text(
                    x0 + 3, y, text=NAMES[pitch % 12], anchor="w", fill=NOTE_INK, font=self.label_font, tags="scroll"
                )

    def _melody_labels(self, body: int, bottom: int, left: int, color: str) -> None:
        """Octave labels in the gutter: each C, named with its octave."""
        for pitch in range(self.melody_low, self.melody_low + self.melody_span):
            if pitch % 12 == 0:
                self.canvas.create_text(
                    left - 8, self._pitch_y(pitch, body, bottom), text=f"C{pitch // 12 - 1}", anchor="e",
                    fill=readable(CHART_BG, color, 0.85), font=self.label_font,
                )

    # the written line above the strings

    def _strip(self, left: int, x_of, start_ms: float, end_ms: float, color: str) -> None:
        """Section names and notes written over the part, then the palm mute and let ring brackets."""
        canvas = self.canvas
        for row, name in enumerate(self.visible_strip()):
            top = HEADER_H + row * STRIP_ROW_H
            middle = top + STRIP_ROW_H / 2
            if name == "marks":
                low = bisect.bisect_left(self.mark_times, start_ms - self.window_ms)
                high = bisect.bisect_right(self.mark_times, end_ms)
                taken: list[tuple[float, float]] = []
                for kind in ("section", "note"):
                    for ms, text, mark_kind in self.marks[low:high]:
                        if mark_kind != kind:
                            continue
                        font = self.section_font if kind == "section" else self.note_font
                        shown = text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"
                        x = x_of(ms) + 4
                        width = font.measure(shown)
                        if kind == "note" and any(x < end + 8 and x + width > begin - 8 for begin, end in taken):
                            continue
                        taken.append((x, x + width))
                        fill = readable(CHART_BG, color, 0.95) if kind == "section" else LABEL_TEXT
                        canvas.create_text(x, middle, text=shown, anchor="w", fill=fill, font=font, tags="scroll")
            else:
                label = "P.M." if name == "p" else "let ring"
                for begin, end in self.runs.get(name, []):
                    if end < start_ms or begin > end_ms:
                        continue
                    xa, xb = x_of(begin), x_of(end)
                    canvas.create_text(xa, middle, text=label, anchor="w", fill=LABEL_TEXT, font=self.small_font, tags="scroll")
                    after = xa + self.small_font.measure(label) + 4
                    if xb > after + 4:
                        canvas.create_line(after, middle, xb, middle, fill=BAR_LINE, dash=(3, 3), tags="scroll")
                        canvas.create_line(xb, middle - 3, xb, middle + 3, fill=BAR_LINE, tags="scroll")

    def _rests(self, body: int, bottom: int, x_of, start_ms: float, end_ms: float, color: str) -> None:
        """A faint block wherever the part is silent, with how long when it is wide enough to say."""
        if self.rests is None:
            self.rests = map_rests(self.notes, self.bar_ms, self.meters)
        canvas = self.canvas
        middle = (body + bottom) / 2
        for begin, end, bars in self.rests:
            if end < start_ms - self.window_ms:
                continue
            if begin > end_ms:
                break
            xa, xb = x_of(begin) + 2, x_of(end) - 2
            if xb - xa < 3:
                continue
            canvas.create_rectangle(xa, middle - 3, xb, middle + 3, fill=mix(CHART_BG, color, 0.14), outline="", tags="scroll")
            if xb - xa >= 40:
                text = f"{round(bars)} bars rest" if bars >= 1.5 else "rest"
                canvas.create_text(xa + 8, middle, text=text, anchor="w", fill=readable(CHART_BG, color, 0.55), font=self.small_font, tags="scroll")

    # notes

    def _cello_notes(self, body: int, per_ms: float, x_of, start_ms: float, end_ms: float, color: str) -> None:
        """Each note as its name and finger. 2nd, 3rd and 4th position are written above it."""
        canvas = self.canvas
        low = bisect.bisect_left(self.times, start_ms - self.window_ms)
        high = bisect.bisect_right(self.times, end_ms)
        taken: dict[int, float] = {}
        for item in self.notes[low:high]:
            if item[0] + item[1] < start_ms:
                continue
            pitch = self.pitch_of(item)
            if pitch is None:
                continue
            sounding = pitch + self.cello_shift
            string, text, position = cello_text(sounding)
            ms, length = item[0], item[1]
            y = body + string * TAB_ROW_H + TAB_ROW_H / 2
            half = self.cello_font.measure(text) / 2 + 3
            x = x_of(ms)
            if x < taken.get(string, -1e9) + 2:
                x = taken[string] + 2
            taken[string] = x + half
            strength = 0.92 if position is not None else 0.5
            fill = readable(CHART_BG, color, strength)
            length_px = length * per_ms
            if length_px > 2 * half + 6:
                sustain = mix(CHART_BG, color, 0.35)
                line = canvas.create_line(x + half, y, x + length_px, y, fill=sustain, width=3, tags="scroll")
                self.remember_note(line, ms, sustain)
            canvas.create_rectangle(x - half, y - 8, x + half, y + 8, fill=CHART_BG, outline="", tags="scroll")
            number = canvas.create_text(x, y, text=text, fill=fill, font=self.cello_font, tags="scroll")
            self.remember_note(number, ms, fill)
            word = cello_mark(position, cello_spot(sounding)[1])
            if word:
                mark = canvas.create_text(x, y - 11, text=word, fill=fill, font=self.small_font, tags="scroll")
                self.remember_note(mark, ms, fill)

    def _guitar_notes(self, body: int, per_ms: float, x_of, start_ms: float, end_ms: float, color: str) -> None:
        """A melody written as guitar tab: the fret on the string that plays it lowest."""
        canvas = self.canvas
        low = bisect.bisect_left(self.times, start_ms - self.window_ms)
        high = bisect.bisect_right(self.times, end_ms)
        taken: dict[int, float] = {}
        for item in self.notes[low:high]:
            if item[0] + item[1] < start_ms:
                continue
            pitch = self.pitch_of(item)
            if pitch is None:
                continue
            placed = place_guitar(pitch + self.guitar_shift)
            if placed is None:
                continue
            string, fret = placed
            ms, length = item[0], item[1]
            text = str(fret)
            y = body + string * TAB_ROW_H + TAB_ROW_H / 2
            half = self.fret_font.measure(text) / 2 + 4
            x = x_of(ms)
            if x < taken.get(string, -1e9) + 2:
                x = taken[string] + 2
            taken[string] = x + half
            fill = readable(CHART_BG, color, 0.92)
            length_px = length * per_ms
            if length_px > 2 * half + 6:
                sustain = mix(CHART_BG, color, 0.35)
                line = canvas.create_line(x + half, y, x + length_px, y, fill=sustain, width=3, tags="scroll")
                self.remember_note(line, ms, sustain)
            canvas.create_rectangle(x - half, y - 8, x + half, y + 8, fill=CHART_BG, outline="", tags="scroll")
            number = canvas.create_text(x, y, text=text, fill=fill, font=self.fret_font, tags="scroll")
            self.remember_note(number, ms, fill)

    def _tab_note(self, index: int, x_of, per_ms: float, body: int, color: str) -> None:
        """One note: its fret on its string, and around it how it is played."""
        canvas = self.canvas
        item = self.notes[index]
        ms, length, string, fret, flags = item[:5]
        detail = item[5] if len(item) > 5 else None
        x = x_of(ms)
        y = body + string * TAB_ROW_H + TAB_ROW_H / 2
        length_px = length * per_ms
        strength = 0.85
        if "g" in flags or "d" in flags:
            strength = 0.5
        elif "p" in flags:
            strength = 0.68
        elif "a" in flags:
            strength = 1.0
        fill = readable(CHART_BG, color, strength)
        tied = "t" in flags
        text = "" if tied else fret_text(fret, flags)
        half = (len(text) * 6 + 4) / 2 if text else 0
        if length_px > 2 * half + 6:
            sustain = mix(CHART_BG, color, 0.35)
            line = canvas.create_line(x + half, y, x + length_px, y, fill=sustain, width=3, tags="scroll")
            self.remember_note(line, ms, sustain)
        if not tied:
            # Background blot under the fret stays dark; only the number turns gray once played.
            canvas.create_rectangle(x - half, y - 8, x + half, y + 8, fill=CHART_BG, outline="", tags="scroll")
            number = canvas.create_text(x, y, text=text, fill=fill, font=self.fret_font, tags="scroll")
            self.remember_note(number, ms, fill)
        around = readable(CHART_BG, color, 0.9)

        def draw_line(*points, **options) -> None:
            options.setdefault("fill", around)
            options.setdefault("tags", "scroll")
            self.remember_note(canvas.create_line(*points, **options), ms, options["fill"])

        def write(px: float, py: float, words: str, font, anchor: str = "center") -> None:
            self.remember_note(canvas.create_text(px, py, text=words, fill=around, font=font, anchor=anchor, tags="scroll"), ms, around)

        above = y - 11
        wide = max(length_px, 2 * half + 12)
        if "z" in flags:
            write(x - half, above, "tr", self.small_font, "w")
            self._wave(draw_line, x - half + 12, x + wide, above, 2.5)
        elif "v" in flags or "V" in flags:
            self._wave(draw_line, x - half, x + wide, above, 3.2 if "V" in flags else 2)
        if "b" in flags and detail and detail.get("bend"):
            self._bend(draw_line, write, x + half + 1, y, length_px, detail["bend"])
        if "a" in flags and not ("v" in flags or "V" in flags or "z" in flags):
            write(x, above, ">", self.small_font)
        if "k" in flags:
            write(x - half - 5, y, "T", self.small_font)
        if "c" in flags:
            self.remember_note(canvas.create_oval(x - 1, y + 9, x + 1, y + 11, fill=around, outline="", tags="scroll"), ms, around)
        if "s" in flags:
            self._slide(index, x, y, half, flags, x_of, draw_line)
        if "h" in flags and index in self.links:
            self._arc(index, x, y, half, x_of, draw_line, write)

    def _wave(self, draw_line, start: float, end: float, y: float, amplitude: float) -> None:
        """Vibrato: a wavy line over the note."""
        if end - start < 6:
            end = start + 6
        points: list[float] = []
        x, up = start, True
        while x < end:
            points += [x, y - amplitude if up else y + amplitude]
            x += 3
            up = not up
        points += [end, y]
        draw_line(*points, width=1)

    def _bend(self, draw_line, write, x: float, y: float, length_px: float, points) -> None:
        """A bend: the line the string takes up (and back), arrows where it ends, and how far it goes."""
        width = max(34.0, min(length_px, 110.0))
        base = y - 7

        def spot(position: float, tone: float) -> tuple[float, float]:
            return x + position / 60 * width, base - min(tone, 220) / 100 * BEND_RISE

        spots = [spot(position, tone) for position, tone in points]
        if len(spots) < 2:
            return
        flat = [value for spot_ in spots for value in spot_]
        draw_line(*flat, width=1.5)
        peak = max(points, key=lambda point: point[1])
        if peak[1] > points[0][1]:
            px, py = spot(*peak)
            draw_line(px - 3, py + 5, px, py, px + 3, py + 5, width=1.5)
            write(px, py - 6, bend_label(peak[1]), self.small_font)
        if points[-1][1] < peak[1] and len(spots) >= 2:
            ex, ey = spots[-1]
            draw_line(ex - 3, ey - 5, ex, ey, ex + 3, ey - 5, width=1.5)

    def _slide(self, index: int, x: float, y: float, half: float, flags: str, x_of, draw_line) -> None:
        """Slides: a short stroke going into or out of the fret, or a line to the next note."""
        reach = 8
        if "i" in flags:
            draw_line(x - half - reach - 1, y + 5, x - half - 1, y - 5, width=1.5)
        elif "j" in flags:
            draw_line(x - half - reach - 1, y - 5, x - half - 1, y + 5, width=1.5)
        elif "u" in flags:
            draw_line(x + half + 1, y + 5, x + half + reach + 1, y - 5, width=1.5)
        elif "w" in flags:
            draw_line(x + half + 1, y - 5, x + half + reach + 1, y + 5, width=1.5)
        elif index in self.links:
            other = self.notes[self.links[index]]
            reach_x = x_of(other[0]) - (len(fret_text(other[3], other[4])) * 6 + 4) / 2 - 1
            if reach_x - (x + half + 1) >= 4:
                going_up = other[3] >= self.notes[index][3]
                draw_line(x + half + 1, y + 4 if going_up else y - 4, reach_x, y - 4 if going_up else y + 4, width=1.5)

    def _arc(self, index: int, x: float, y: float, half: float, x_of, draw_line, write) -> None:
        """A hammer-on (H) or a pull-off (P): an arc over to the next note on the string."""
        other = self.notes[self.links[index]]
        if "t" in other[4] or other[3] == self.notes[index][3]:
            return
        reach_x = x_of(other[0]) - (len(fret_text(other[3], other[4])) * 6 + 4) / 2
        start = x + half
        if reach_x - start < 6:
            return
        middle = (start + reach_x) / 2
        draw_line(start, y - 8, middle, y - 14, reach_x, y - 8, smooth=True, width=1)
        write(middle, y - 17, "H" if other[3] > self.notes[index][3] else "P", self.small_font)


class Fingerboard(ttk.Frame):
    """The cello from the scroll through 4th position, with the body where it really joins the neck.

    Strings run C G D A, the way they face the player. A filled dot is the fingering under the
    playhead. An open dot is the next one. On a full-size cello the vibrating string is about
    695 mm and the neck, from the nut to the upper edge of the top, is about 280 mm. That edge
    is just under 9 semitones from the nut: around F# on the A string, the 3rd finger of 4th
    position. The 1st finger of 4th position is E, still on the neck, where the thumb meets the
    heel. The 4th finger is G, already over the body. The body is the landmark for that hand.
    It is not drawn at the 4th finger.
    """

    WIDTH = 440
    TOP = 168  # the nut. The scroll and pegbox sit above it.
    ROW = 56
    VIEW = CELLO_REACH  # one step above the 4th finger in 4th position
    STEPS = VIEW + 1
    HEEL = 8.93  # upper edge of the top: 280 mm along a 695 mm string
    FOOT = 84  # the upper bout, past the end of 4th position
    WOOD = "#8d6a42"
    WOOD_DARK = "#6a4e30"
    WOOD_EDGE = "#5c4128"
    BOARD = "#1e2128"
    NUT = "#e4d7c0"
    PEG = "#3c291f"
    BODY = "#7a3b2a"
    BODY_EDGE = "#4a2418"

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        ttk.Label(self, text="Fingerboard", style="Section.TLabel").pack(anchor="w")
        self.canvas = tk.Canvas(self, width=self.WIDTH, height=self.canvas_height(), bg=CHART_BG, highlightthickness=0)
        self.canvas.pack(pady=(4, 0))
        self.font = tkfont.Font(self.canvas, family="Segoe UI", size=10)
        self.small = tkfont.Font(self.canvas, family="Segoe UI", size=8)
        self.finger_font = tkfont.Font(self.canvas, family="Segoe UI", size=9, weight="bold")
        self._key: tuple | None = None
        self.show_events([])

    def canvas_height(self) -> int:
        return self.TOP + (self.STEPS - 1) * self.ROW + self.FOOT

    def reset(self) -> None:
        self._key = None

    def show_events(self, events: list[dict]) -> None:
        """Redraw only when the fingerings on the neck have changed."""
        key = tuple(sorted(
            (
                item["kind"], item["string"], item["semis"], item["finger"],
                -1 if item["position"] is None else item["position"], item["name"], item["next"],
            )
            for item in events
        ))
        if key == self._key:
            return
        self._key = key
        self._draw(events)

    def _metrics(self, semis: float) -> tuple[float, float, float]:
        """Where the strings sit. They spread a little toward the bridge, as on a cello.

        The spread is the real fingerboard's, so this short view does not fan too fast.
        Returns the C string's x, the gap to the next string, and how far the wood
        extends past the outer strings.
        """
        t = max(0.0, semis) / CELLO_BOARD
        return 128 - 4 * t, 36 + 3 * t, 14 + 2 * t

    def _string_x(self, string: int, semis: float) -> float:
        """String index 0 is A, on the right. The four strings face the player as C G D A."""
        origin, gap, _edge = self._metrics(semis)
        return origin + (3 - string) * gap

    def _edges(self, semis: float) -> tuple[float, float]:
        origin, gap, edge = self._metrics(semis)
        return origin - edge, origin + 3 * gap + edge

    def _body_flare(self, semis: float) -> float:
        """How far the body sticks out past the fingerboard. The neck has none."""
        if semis <= self.HEEL:
            return 0.0
        t = min(1.0, (semis - self.HEEL) / 2.2)
        t = t * t * (3 - 2 * t)
        return 46 * t

    def _draw_body(self, top: int, row: int) -> None:
        """The upper bout, from the real neck joint. 4th position's upper fingers cross onto it."""
        canvas = self.canvas
        last = self.VIEW + self.FOOT / row
        samples = [self.HEEL + i * (last - self.HEEL) / 10 for i in range(11)]
        points: list[float] = []
        for semis in samples:
            left, _right = self._edges(min(semis, self.VIEW))
            points.extend((left - self._body_flare(semis), top + semis * row))
        for semis in reversed(samples):
            _left, right = self._edges(min(semis, self.VIEW))
            points.extend((right + self._body_flare(semis), top + semis * row))
        canvas.create_polygon(*points, fill=self.BODY, outline=self.BODY_EDGE, smooth=True, width=1)

    def _draw(self, events: list[dict]) -> None:
        canvas = self.canvas
        canvas.delete("all")
        top, row = self.TOP, self.ROW
        bottom = top + (self.STEPS - 1) * row
        self._draw_neck(top, bottom)
        self._draw_marks(events, top, row)

    def _beside(self, semis: float) -> tuple[float, float]:
        """x just outside the body (or the neck, above the heel) for the labels."""
        left, right = self._edges(min(max(semis, 0.0), self.VIEW))
        flare = self._body_flare(semis)
        return left - flare - 8, right + flare + 10

    def _draw_neck(self, top: int, bottom: int) -> None:
        """Scroll, pegbox, nut, then the neck through 4th position, where the body starts."""
        canvas = self.canvas
        row = self.ROW
        left0, right0 = self._edges(0)
        left1, right1 = self._edges(self.VIEW)
        center = (left0 + right0) / 2
        heel_y = top + self.HEEL * row
        left_h, right_h = self._edges(self.HEEL)

        self._draw_body(top, row)
        # Maple shows beside the board from the nut down to the heel. Below that, the body does.
        canvas.create_polygon(
            left0 - 6, top, right0 + 6, top, right_h + 5, heel_y, left_h - 5, heel_y,
            fill=self.WOOD, outline="",
        )
        canvas.create_polygon(
            left0, top, right0, top, right1, bottom, left1, bottom,
            fill=self.BOARD, outline=self.BOARD,
        )
        canvas.create_line(left0, top, left1, bottom, fill="#12141a", width=2)
        canvas.create_line(right0, top, right1, bottom, fill="#3a3e4a", width=1)
        canvas.create_line(left1, bottom, right1, bottom, fill="#12141a", width=2)

        # Pegbox, wider than the nut, with the squared shoulders of a cello.
        # The scroll is the same maple, overlapping the top so it reads as one piece.
        pb_top, pb_bot = 54, top - 22
        half_top, half_bot = 22, 46
        shoulder = pb_bot - 16
        canvas.create_polygon(
            center - half_bot, pb_bot,
            center - half_bot, shoulder,
            center - half_top, pb_top,
            center + half_top, pb_top,
            center + half_bot, shoulder,
            center + half_bot, pb_bot,
            fill=self.WOOD, outline=self.WOOD_EDGE,
        )
        canvas.create_polygon(
            center - half_top + 1, pb_top + 6,
            center - 16, 28,
            center - 18, 14,
            center - 6, 6,
            center + 8, 8,
            center + 16, 18,
            center + 14, 32,
            center + half_top - 1, pb_top + 6,
            fill=self.WOOD, outline="",
        )
        canvas.create_line(
            center - half_top, pb_top + 2,
            center - 16, 28, center - 18, 14, center - 6, 6,
            center + 8, 8, center + 16, 18, center + 14, 32,
            center + half_top, pb_top + 2,
            smooth=True, fill=self.WOOD_EDGE,
        )
        canvas.create_arc(center - 8, 12, center + 8, 28, start=60, extent=250, style="arc", outline="#5c4330", width=1.2)
        canvas.create_polygon(
            center - half_bot + 9, pb_bot - 4,
            center - half_bot + 9, shoulder,
            center - half_top + 6, pb_top + 4,
            center + half_top - 6, pb_top + 4,
            center + half_bot - 9, shoulder,
            center + half_bot - 9, pb_bot - 4,
            fill=self.WOOD_DARK, outline="",
        )

        # Facing the cello: C is the lower peg on the left, G the upper one.
        # D is the upper peg on the right, A the lower one.
        upper, lower = pb_top + 24, shoulder - 10
        pegs = ((2, -1, upper), (1, 1, upper), (3, -1, lower), (0, 1, lower))
        gauges = {3: 4, 2: 3, 1: 2, 0: 1}
        colors = {3: "#9c968b", 2: "#b5b0a4", 1: "#cec9be", 0: "#e6e1d6"}
        canvas.create_rectangle(left0 - 3, top - 3, right0 + 3, top + 3, fill=self.NUT, outline="#cbbba0")
        holes: list[tuple[int, float, float, int]] = []
        for string, side, peg_y in pegs:
            span = shoulder - pb_top
            half = half_bot if peg_y >= shoulder else half_top + (half_bot - half_top) * ((peg_y - pb_top) / span)
            outer = center + side * half
            hole = center + side * (half - 12)
            sx = self._string_x(string, 0)
            bx = self._string_x(string, self.VIEW)
            canvas.create_line(
                hole, peg_y, sx, top, bx, bottom + 6,
                fill=colors[string], width=gauges[string], capstyle="round", joinstyle="round",
            )
            holes.append((string, outer, peg_y, side))
        for string, wall, peg_y, side in holes:
            self._draw_peg(wall, peg_y, side)

        for string in range(4):
            x = self._string_x(string, 0)
            canvas.create_text(x, top - 11, text=open_string_name(CELLO_STRINGS[string]), fill=LABEL_TEXT, font=self.small)

    def _draw_peg(self, wall: float, y: float, side: int) -> None:
        """One peg. side is -1 on the C/G side and 1 on the D/A side."""
        canvas = self.canvas
        head = wall + side * 18
        canvas.create_polygon(
            wall - side * 8, y - 1.6,
            head, y - 2.2,
            head, y + 2.2,
            wall - side * 8, y + 1.6,
            fill=self.PEG, outline="#2a1b14",
        )
        canvas.create_polygon(
            head - side * 2, y - 3.4,
            head + side * 6, y - 2.6,
            head + side * 6, y + 2.6,
            head - side * 2, y + 3.4,
            fill="#5c4032", outline="#2a1b14",
        )

    def _hands(self, events: list[dict]) -> list[tuple[int, str]]:
        """Each neck position under the playhead, in order, with the color of its note.

        Open strings and notes past 4th position are not a hand. A chord can sit in more than one.
        """
        found: dict[int, str] = {}
        for item in events:
            position = item.get("position")
            if item["next"] or not isinstance(position, int) or not 1 <= position <= 4:
                continue
            found.setdefault(position, item["color"])
        return [(position, found[position]) for position in range(1, 5) if position in found]

    def _highlight(self, position: int, color: str, top: int, row: int) -> None:
        """Wash one hand, from the lowered 1st finger through the step above the 4th."""
        canvas = self.canvas
        frame = CELLO_FRAMES[position - 1]
        low, high = min(frame), max(frame)
        y0 = top + low * row - row / 2
        y1 = top + high * row + row / 2
        left_a, right_a = self._edges(max(0.0, min(self.VIEW, (y0 - top) / row)))
        left_b, right_b = self._edges(max(0.0, min(self.VIEW, (y1 - top) / row)))
        canvas.create_polygon(
            left_a + 2, y0, right_a - 2, y0, right_b - 2, y1, left_b + 2, y1,
            fill=mix(self.BOARD, color, 0.45), outline=color, width=1,
        )
        canvas.create_text(
            self._beside(low)[0], y0 + 2, text=("1st", "2nd", "3rd", "4th")[position - 1], anchor="ne",
            fill=readable(CHART_BG, color, 0.9), font=self.small,
        )

    def _draw_marks(self, events: list[dict], top: int, row: int) -> None:
        """Name 1st through 4th, wash the hand in use, then center each note on its tick."""
        canvas = self.canvas
        hands = self._hands(events)
        active = {position for position, _color in hands}
        for position, frame in enumerate(CELLO_FRAMES, start=1):
            if position in active:
                continue
            home = next(semis for semis, finger in frame.items() if finger == "1")
            canvas.create_text(
                self._beside(home)[0], top + home * row, text=("1st", "2nd", "3rd", "4th")[position - 1],
                anchor="e", fill=LABEL_TEXT, font=self.small,
            )
        for position, color in hands:
            self._highlight(position, color, top, row)
        for string in range(4):
            for semis in range(1, self.STEPS):
                y = top + semis * row
                sx = self._string_x(string, semis)
                canvas.create_line(sx - 18, y, sx + 18, y, fill="#7b8494")
        taken_y: list[float] = []
        current_positions = {position for position, _color in hands}
        announced: set[int] = set()
        for item in sorted(events, key=lambda item: (item["next"], item["semis"], item["string"])):
            if item["semis"] > self.VIEW:
                continue
            x = self._string_x(item["string"], item["semis"])
            y = top + item["semis"] * row  # the tick for this semitone; the dot never leaves it
            color = item["color"]
            finger = item["finger"] or "·"
            radius = 13
            half = max(radius, self.finger_font.measure(finger) / 2 + 4)
            if item["next"]:
                canvas.create_oval(x - half, y - radius, x + half, y + radius, outline=color, width=2, tags="note")
                canvas.create_text(x, y, text=finger, fill=color, font=self.finger_font)
            else:
                canvas.create_oval(x - half, y - radius, x + half, y + radius, fill=color, outline="", tags="note")
                canvas.create_text(x, y, text=finger, fill=NOTE_INK, font=self.finger_font)
            label_y = y
            while any(abs(label_y - other) < 14 for other in taken_y):
                label_y += 14
            taken_y.append(label_y)
            words = item["name"]
            if item["finger"]:
                words = f"{words} {item['finger']}"
            coming = cello_shift_word(current_positions, item["position"]) if item["next"] else ""
            if coming and item["position"] not in announced:
                announced.add(item["position"])
                words = f"next {words} {coming}"
            else:
                mark = cello_mark(item["position"], item["semis"])
                if mark:
                    words = f"{words} {mark}"
                if item["next"]:
                    words = f"next {words}"
            canvas.create_text(
                self._beside(item["semis"])[1], label_y, text=words, anchor="w",
                fill=readable(CHART_BG, color, 0.7 if item["next"] else 1), font=self.font,
            )


class GuitarBoard(ttk.Frame):
    """A neck with the nut at the top, tall enough to read every fret.

    Strings face the player, the lowest on the left. A filled dot is the note under the
    playhead. An open dot is the next one. A single note is marked with its fret. A chord
    is marked with finger numbers, and its name is written once beside the shape.
    """

    TITLE = "Guitar"
    STANDARD = GUITAR_TUNING
    INLAY = "crescent"
    WIDTH = 380
    NUT_Y = 36
    FRETS = GUITAR_FRETS
    GAP_TOP = 56  # the first fret, in pixels
    GAP_END = 40  # the 24th fret still has room for its number
    FOOT = 28
    CX = 132
    BOARD = "#3c261c"
    FRET_INK = "#c8c4b8"
    PEARL = "#e7e1d4"
    NUT = "#e4d7c0"
    IDLE_STRING = "#c8c4bc"

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        ttk.Label(self, text=self.TITLE, style="Section.TLabel").pack(anchor="w")
        self.canvas = tk.Canvas(
            self, width=self.WIDTH, height=self.canvas_height(), bg=CHART_BG, highlightthickness=0,
        )
        self.canvas.pack(pady=(4, 0))
        self.font = tkfont.Font(self.canvas, family="Segoe UI", size=10)
        self.small = tkfont.Font(self.canvas, family="Segoe UI", size=8)
        self.dot_font = tkfont.Font(self.canvas, family="Segoe UI", size=8, weight="bold")
        self._key: tuple | None = None
        self.show_events([])

    def canvas_height(self) -> int:
        return int(self.fret_y(self.FRETS) + self.FOOT)

    def reset(self) -> None:
        self._key = None

    def _gap(self, fret: int) -> float:
        """Pixels between this fret wire and the one above it. The top frets stay readable."""
        if self.FRETS <= 1:
            return float(self.GAP_TOP)
        t = (fret - 1) / (self.FRETS - 1)
        return self.GAP_TOP + (self.GAP_END - self.GAP_TOP) * t

    def fret_y(self, fret: int) -> float:
        """The fret wire. Fret 0 is the nut."""
        if fret <= 0:
            return float(self.NUT_Y)
        y = float(self.NUT_Y)
        for wire in range(1, fret + 1):
            y += self._gap(wire)
        return y

    def finger_y(self, fret: int) -> float:
        """Where the finger sits: just behind the fret, or on the nut for an open string."""
        if fret <= 0:
            return self.NUT_Y + 7
        before = self.fret_y(fret - 1)
        return before + (self.fret_y(fret) - before) * 0.68

    def show_events(self, events: list[dict], tuning=None) -> None:
        """Draw the notes, and name the open strings from the tab's tuning."""
        strings = board_tuning(tuning, self.STANDARD)
        key = (
            strings,
            tuple(sorted((item["string"], item["fret"], item["name"], item["next"]) for item in events)),
        )
        if key == self._key:
            return
        self._key = key
        self.tuning = strings
        self._draw(events)

    def _half(self, along: float) -> float:
        """Half the fretboard's width. along is 0 at the nut and 1 at the bridge."""
        return 54 + 12 * along

    def _edges(self, along: float) -> tuple[float, float]:
        half = self._half(along)
        return self.CX - half, self.CX + half

    def _string_x(self, string: int, along: float) -> float:
        """String 0 is the highest string, on the right."""
        left, right = self._edges(along)
        inset = 15
        gaps = max(len(self.tuning) - 1, 1)
        return right - inset - string * (right - left - 2 * inset) / gaps

    def _along(self, y: float) -> float:
        span = self.fret_y(self.FRETS) - self.NUT_Y
        return min(1.0, max(0.0, (y - self.NUT_Y) / span))

    def _draw(self, events: list[dict]) -> None:
        canvas = self.canvas
        canvas.delete("all")
        playing = {item["string"]: item["color"] for item in events if not item["next"]}
        self._draw_neck(playing)
        self._draw_marks(events)

    def _draw_neck(self, playing: dict[int, str] | None = None) -> None:
        """Rosewood, frets, and strings. The board stops at the 24th fret."""
        canvas = self.canvas
        nut = self.NUT_Y
        end = self.fret_y(self.FRETS)
        left0, right0 = self._edges(0)
        left1, right1 = self._edges(1)
        canvas.create_polygon(
            left0, nut, right0, nut, right1, end + 12, left1, end + 12,
            fill=self.BOARD, outline="#24140e",
        )
        canvas.create_rectangle(left0 - 2, nut - 4, right0 + 2, nut + 3, fill=self.NUT, outline="#cbbba0")
        for fret in range(1, self.FRETS + 1):
            y = self.fret_y(fret)
            left, right = self._edges(self._along(y))
            canvas.create_line(left, y, right, y, fill=self.FRET_INK, width=2)
        for fret in (3, 5, 7, 9, 12, 15, 17, 19, 21, 24):
            if fret > self.FRETS:
                continue
            y = (self.fret_y(fret - 1) + self.fret_y(fret)) / 2
            along = self._along(y)
            left, _right = self._edges(along)
            self._inlay(fret, y)
            canvas.create_text(left - 10, y, text=str(fret), anchor="e", fill=LABEL_TEXT, font=self.small, tags="guide")
        count = len(self.tuning)
        sounding = playing or {}
        for string in range(count):
            sx = self._string_x(string, 0)
            bx = self._string_x(string, 1)
            low = string / max(count - 1, 1)
            tags = ("string", "played") if string in sounding else ("string",)
            canvas.create_line(
                sx, nut - 2, bx, end + 8,
                fill=sounding.get(string, self.IDLE_STRING),
                width=1 + 3 * low, capstyle="round", tags=tags,
            )
        for string, pitch in enumerate(self.tuning):
            canvas.create_text(
                self._string_x(string, 0), nut - 14, text=open_string_name(pitch),
                fill=LABEL_TEXT, font=self.small, tags="open",
            )

    def _inlay(self, fret: int, y: float) -> None:
        """A crescent on the guitar. A bass uses dots, two of them at the 12th fret."""
        if self.INLAY == "dot":
            radius = 4
            if fret % 12 == 0:
                for side in (-1, 1):
                    cx = self.CX + side * 10
                    self.canvas.create_oval(cx - radius, y - radius, cx + radius, y + radius, fill=self.PEARL, outline="")
            else:
                self.canvas.create_oval(self.CX - radius, y - radius, self.CX + radius, y + radius, fill=self.PEARL, outline="")
            return
        self._bat(self.CX, y, 8 if fret == 12 else 6)

    def _bat(self, x: float, y: float, size: float) -> None:
        """One pearloid crescent, the Damien inlay as it reads down the board."""
        s = size
        self.canvas.create_arc(
            x - s * 0.7, y - s, x + s * 0.7, y + s,
            start=255, extent=210, style="arc", outline=self.PEARL, width=max(2.0, s * 0.34),
        )

    def _draw_barre(self, fingers: dict[tuple[int, int], str], color: str) -> None:
        """A line under the dots where the 1st finger holds more than one string at one fret."""
        groups: dict[int, list[int]] = {}
        for (string, fret), finger in fingers.items():
            if finger == "1" and fret > 0:
                groups.setdefault(fret, []).append(string)
        for fret, strings in groups.items():
            if len(strings) < 2:
                continue
            y = self.finger_y(fret)
            along = self._along(y)
            x0 = self._string_x(min(strings), along)
            x1 = self._string_x(max(strings), along)
            self.canvas.create_line(x0, y, x1, y, fill=color, width=6, capstyle="round", tags="barre")

    def _draw_marks(self, events: list[dict]) -> None:
        canvas = self.canvas
        current = [item for item in events if not item["next"]]
        upcoming = [item for item in events if item["next"]]
        fingers = guitar_fingers([(item["string"], item["fret"]) for item in current])
        next_fingers = guitar_fingers([(item["string"], item["fret"]) for item in upcoming])
        if current:
            self._draw_barre(fingers, current[0]["color"])
        if upcoming:
            self._draw_barre(next_fingers, upcoming[0]["color"])
        names = {
            False: chord_name([item["pitch"] for item in current]) if len(current) >= 2 else "",
            True: chord_name([item["pitch"] for item in upcoming]) if len(upcoming) >= 2 else "",
        }
        taken: list[float] = []
        ordered = sorted(events, key=lambda item: (item["next"], item["fret"], item["string"]))
        for item in ordered:
            fret = item["fret"]
            if fret > self.FRETS:
                continue
            y = self.finger_y(fret)
            along = self._along(y)
            x = self._string_x(item["string"], along)
            chord = next_fingers if item["next"] else fingers
            number = chord.get((item["string"], fret), str(fret))
            kind = "finger" if (item["string"], fret) in chord and number != "0" else "fret"
            spacing = self.fret_y(max(fret, 1)) - self.fret_y(max(fret, 1) - 1)
            radius = max(8, min(14, spacing * 0.36))
            color = item["color"]
            if item["next"]:
                canvas.create_oval(x - radius, y - radius, x + radius, y + radius, outline=color, width=2, tags="note")
                ink = color
            else:
                canvas.create_oval(x - radius, y - radius, x + radius, y + radius, fill=color, outline="", tags="note")
                ink = NOTE_INK
            canvas.create_text(x, y, text=number, fill=ink, font=self.dot_font, tags=("note", kind))
            if names[item["next"]]:
                continue
            label_y = y
            while any(abs(label_y - other) < 13 for other in taken):
                label_y += 13
            taken.append(label_y)
            words = f"{item['name']} {number}"
            if item["next"]:
                words = f"next {words}"
            _left, right = self._edges(along)
            canvas.create_text(
                right + 10, label_y, text=words, anchor="w",
                fill=readable(CHART_BG, color, 0.7 if item["next"] else 1), font=self.font, tags="label",
            )
        for upcoming, group in ((False, current), (True, upcoming)):
            text = names[upcoming]
            if not text:
                continue
            ys = [self.finger_y(item["fret"]) for item in group if item["fret"] <= self.FRETS]
            if not ys:
                continue
            label_y = sum(ys) / len(ys)
            while any(abs(label_y - other) < 13 for other in taken):
                label_y += 13
            taken.append(label_y)
            if upcoming:
                text = f"next {text}"
            _left, right = self._edges(self._along(label_y))
            canvas.create_text(
                right + 10, label_y, text=text, anchor="w",
                fill=readable(CHART_BG, group[0]["color"], 0.7 if upcoming else 1), font=self.font,
                tags=("label", "chord"),
            )


class BassBoard(GuitarBoard):
    """The bass neck. Four strings unless the tab has more, with dot inlays."""

    TITLE = "Bass"
    STANDARD = BASS_TUNING
    INLAY = "dot"


class TabRolls(ttk.Frame):
    """The parts panel: a switch for each of guitar, bass and vocal, and a lane under the drum roll for each one on.

    The lanes stack in that order, so any mix can be read together. One volume sets how loud the
    parts are when they are heard with the drums; each lane has its own switch for being heard.
    """

    def __init__(
        self, parent: tk.Misc, on_change=None, on_wheel=None, on_hear=None, on_pan=None,
        board: Fingerboard | None = None, guitar: GuitarBoard | None = None, bass: BassBoard | None = None,
    ) -> None:
        super().__init__(parent)
        self.on_pan = on_pan
        self.on_change = on_change
        self.on_hear = on_hear
        self.shown = {kind: tk.BooleanVar(master=parent, value=False) for kind in KINDS}
        self.hear_volume = tk.IntVar(master=parent, value=60)
        self.columnconfigure(0, weight=1)

        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(head, text="Band parts", style="Section.TLabel").pack(side="left")
        self.chips: dict[str, ttk.Checkbutton] = {}
        for index, kind in enumerate(KINDS):
            chip = ttk.Checkbutton(
                head, text=TITLES[kind], variable=self.shown[kind], takefocus=False,
                command=lambda kind=kind: self._toggled(kind), style=f"{TITLES[kind]}.Chip.TCheckbutton",
            )
            chip.pack(side="left", padx=(12 if index == 0 else 4, 0))
            self.chips[kind] = chip
        self.volume = ttk.Scale(head, from_=0, to=100, variable=self.hear_volume, length=84, takefocus=False)
        self.volume.pack(side="right")
        self.volume.bind("<ButtonRelease-1>", lambda _event: self._hear_changed())
        ttk.Label(head, text="Volume", style="Muted.TLabel").pack(side="right", padx=(0, 8))

        self.board = board if board is not None else Fingerboard(self)
        self.guitar = guitar if guitar is not None else GuitarBoard(self.board.master)
        self.bass = bass if bass is not None else BassBoard(self.board.master)
        if board is None:
            self.guitar.grid(row=0, column=1, rowspan=3, sticky="n", padx=(10, 0))
            self.guitar.grid_remove()
            self.bass.grid(row=1, column=1, rowspan=3, sticky="n", padx=(10, 0), pady=(10, 0))
            self.bass.grid_remove()
            self.board.grid(row=2, column=1, rowspan=3, sticky="n", padx=(10, 0))
            self.board.grid_remove()

        self.lanes: dict[str, TabRoll] = {}
        for row, kind in enumerate(KINDS, start=1):
            lane = TabRoll(self, kind, self.shown[kind], on_change=on_change, on_wheel=on_wheel, on_hear=self._hear_changed, on_pan=on_pan)
            lane.on_cello = self.sync_board
            lane.grid(row=row, column=0, sticky="ew", pady=(0, 8))
            lane.grid_remove()
            self.lanes[kind] = lane

    def _toggled(self, kind: str) -> None:
        lane = self.lanes[kind]
        if self.shown[kind].get():
            lane.grid()
            lane._dirty = True
            lane.redraw()
        else:
            lane.grid_remove()
        self.sync_board()
        if self.on_change:
            self.on_change()

    def _hear_changed(self) -> None:
        if self.on_hear:
            self.on_hear()

    def shown_kinds(self) -> list[str]:
        return [kind for kind in KINDS if self.shown[kind].get()]

    def show_kind(self, kind: str, shown: bool = True) -> None:
        """Switch a lane on or off the way its button does."""
        if self.shown[kind].get() != shown:
            self.chips[kind].invoke()

    def hearing(self) -> list[str]:
        return [kind for kind in KINDS if self.lanes[kind].hear.get()]

    # the lanes follow the song together

    def set_bars(self, bar_ms: list[int], meters: list[tuple[int, int]]) -> None:
        for lane in self.lanes.values():
            lane.set_bars(bar_ms, meters)

    def set_window(self, window_ms: int) -> None:
        for lane in self.lanes.values():
            lane.set_window(window_ms)

    def show(self, position: float) -> None:
        """Move every lane that is showing to song time position (ms). The necks follow."""
        for kind in KINDS:
            if self.shown[kind].get():
                self.lanes[kind].show(position)
        self.sync_board(position)

    def _show_piece(self, piece, show: bool) -> None:
        if show:
            if not piece.winfo_manager():
                piece.grid()
        elif piece.winfo_manager():
            piece.grid_remove()
            piece.reset()

    def _show_column(self) -> None:
        """The finder keeps both necks in one column. Show that column while either neck is up."""
        pieces = (self.guitar, self.bass, self.board)
        parents = {piece.master for piece in pieces if piece.master is not self}
        for parent in parents:
            # The finder keeps the column in a dock that does not scroll with the page.
            dock = getattr(parent, "dock", parent)
            visible = any(piece.winfo_manager() for piece in pieces if piece.master is parent)
            managed = bool(dock.winfo_manager())
            if visible and not managed:
                dock.grid()
            elif not visible and managed:
                dock.grid_remove()
                canvas = getattr(dock, "canvas", None)
                if canvas is not None:
                    canvas.yview_moveto(0)
            if visible and hasattr(dock, "fit"):
                dock.fit()

    def sync_board(self, position: float | None = None) -> None:
        """Show a fretboard when its button is on, and the cello neck while Cello is on.

        Guitar on the vocal lane puts that melody on the guitar fretboard too.
        Cello on a lane replaces that lane's fretboard. Guitar and bass can both be up.
        """
        cello = [kind for kind in KINDS if self.shown[kind].get() and self.lanes[kind].cello.get()]
        vocal = self.lanes["vocal"]

        def fret_on(kind: str) -> bool:
            lane = self.lanes[kind]
            return self.shown[kind].get() and lane.fretboard.get() and not lane.cello.get()

        vocal_guitar = self.shown["vocal"].get() and vocal.as_guitar.get() and not vocal.cello.get()
        guitar_on = fret_on("guitar") or vocal_guitar
        bass_on = fret_on("bass")
        self._show_piece(self.guitar, guitar_on)
        self._show_piece(self.bass, bass_on)
        self._show_piece(self.board, bool(cello))
        self._show_column()
        at = None if position is None else position
        if cello:
            when = self.lanes[cello[0]].position if at is None else at
            events: list[dict] = []
            for kind in cello:
                events.extend(self.lanes[kind].cello_events(when))
            self.board.show_events(events)
        if bass_on:
            lane = self.lanes["bass"]
            when = lane.position if at is None else at
            self.bass.show_events(lane.fret_events(when), lane.tuning)
        if guitar_on:
            guitar_lane = self.lanes["guitar"]
            if at is not None:
                when = at
            elif vocal_guitar and not fret_on("guitar"):
                when = vocal.position
            else:
                when = guitar_lane.position
            strings = board_tuning(guitar_lane.tuning, GUITAR_TUNING) if fret_on("guitar") else GUITAR_TUNING
            events = []
            if fret_on("guitar"):
                events.extend(guitar_lane.fret_events(when))
            if vocal_guitar:
                events.extend(vocal.fret_events(when, list(strings)))
            self.guitar.show_events(events, strings)

    def clear(self) -> None:
        for lane in self.lanes.values():
            lane.clear()
        self.sync_board(0)
