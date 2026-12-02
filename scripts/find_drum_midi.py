"""Find a free MIDI on MIDIfind or MIDIWORLD, or build one from a Songsterr drum tab, then read its drum kit.

The saved song list opens in this window with the section chart. A new
download gets a suggested intro, two loops, two fills, and an ending.
You still type those numbers into Rhythm Converter.

Run:
  python scripts/find_drum_midi.py
"""

from __future__ import annotations

import ctypes
import hashlib
import html
import http.cookiejar
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
import unicodedata
import winsound
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from tkinter import colorchooser, filedialog, messagebox, ttk
from tkinter import font as tkfont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import album_art
import drum_roll
import build_section_chart as chart
import keep_tracks
import midi_export
import songsterr
import string_synth
import suggest_sections
import tab_roll
import theme
from pedal_sim import PedalMachine, PedalWindow
import preview_ui
from preview_ui import ROLE, SectionChart, bar_lanes, render_section

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # The packaged .exe: read-only files (the icon) sit beside it,
    # and everything the app writes goes to the user's own folders.
    BUNDLE = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    ROOT = Path.home() / "Documents" / "MidiTool"
    _APP_DATA = Path(os.environ.get("LOCALAPPDATA") or ROOT) / "MidiTool"
else:
    BUNDLE = Path(__file__).resolve().parents[1]
    ROOT = BUNDLE
    _APP_DATA = ROOT
ARTWORK = _APP_DATA / "artwork"
ICON = BUNDLE / "assets" / "drum-finder.ico"
INCOMING = _APP_DATA / "incoming"
ALLOWED_HOSTS = {"midifind.com", "www.midifind.com", "midiworld.com", "www.midiworld.com"}
BROWSER = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
INK = "#101114"
PANEL = "#181b22"
FIELD = "#22262f"
LINE = "#343844"
TEXT = "#f3f1eb"
MUTED = "#bdb9af"
ACCENT = "#e4a24a"
ACCENT_INK = "#1c1408"
HOVER = "#2c313c"
ACCENT_HOVER = "#f0b35c"
DISABLED = "#2a2d34"
DISABLED_TEXT = "#8a867e"


def install_theme(name: str, overrides: dict | None = None) -> str:
    """Copy a color scheme into every module that draws with it. An unknown name becomes Ink."""
    chosen = theme.apply(name, overrides)
    for key, value in theme.applied_ui().items():
        globals()[key] = value
    return chosen


def page_is_dark() -> bool:
    """True when the window background is dark enough for a dark title bar."""
    return drum_roll.luminance(INK) < 0.45


UI_FONT = "FinderUI"
TITLE_FONT = "FinderTitle"
REPORT_FONT = "FinderMono"
SECTION_FONT = "FinderSection"
SONG_FONT = "FinderSong"
SMALL_FONT = "FinderSmall"
FONT_SPECS = {
    UI_FONT: ("Segoe UI", 10, "normal"),
    TITLE_FONT: ("Segoe UI", 14, "normal"),
    REPORT_FONT: ("Cascadia Mono", 10, "normal"),
    SECTION_FONT: ("Segoe UI", 9, "normal"),
    SONG_FONT: ("Segoe UI", 14, "normal"),
    SMALL_FONT: ("Segoe UI", 9, "normal"),
}
TEXT_SCALES = (80, 150)

DIVISIONS = (
    ("intro", "Intro", False),
    ("pattern1", "Pattern 1", False),
    ("pattern1Fill", "Pattern 1 fill", True),
    ("pattern2", "Pattern 2", False),
    ("pattern2Fill", "Pattern 2 fill", True),
    ("ending", "Ending", False),
)

# Song-list artist rows: click the star to pin favorites to the top.
STAR_ON = "★"
STAR_OFF = "☆"
# What the Find online box can list from Songsterr: (label, part kind).
SONGSTERR_SEARCH_KINDS = (("Drum tabs", "drums"), ("Guitar tabs", "guitar"), ("Bass tabs", "bass"))

# Named lists ("folders") at the top of the song list. A song joins one with "lists": ["Name"] in its entry.
LIST_MARK = "≡"


@dataclass
class Hit:
    site: str
    title: str
    page_url: str
    download_url: str
    more: bool = False
    tab: songsterr.Tab | None = None
    note: str = ""  # shown after the title in the results list


class Web:
    def __init__(self) -> None:
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def get(self, url: str, referer: str, limit: int) -> tuple[str, bytes]:
        host = urllib.parse.urlparse(url).hostname or ""
        if host not in ALLOWED_HOSTS:
            raise ValueError(f"Refusing to open {host or url}")
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": BROWSER,
                "Accept": "*/*",
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": referer,
            },
        )
        with self.opener.open(request, timeout=30) as response:
            final = response.geturl()
            final_host = urllib.parse.urlparse(final).hostname or ""
            if final_host not in ALLOWED_HOSTS:
                raise ValueError("The download left MIDIfind and MIDIWORLD")
            data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("That file is larger than the finder will save")
        return final, data


def words(text: str) -> list[str]:
    return [word for word in re.findall(r"[a-z0-9']+", text.lower()) if len(word) > 2]


def rank(title: str, artist: str, song: str) -> int:
    text = title.lower()
    song_words = words(song)
    artist_words = words(artist)
    points = 3 * sum(word in text for word in song_words)
    points += sum(word in text for word in artist_words)
    if song_words and all(word in text for word in song_words):
        points += 10
    if "drum" in text:
        points += 2
    if song_words and not any(word in text for word in song_words):
        points -= 5
    return points


def visible_text(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment)
    return " ".join(html.unescape(text).split())


def search_midifind(web: Web, query: str) -> tuple[list[Hit], bool]:
    web.get("https://midifind.com/", "https://midifind.com/", 500_000)
    short = query if len(query) <= 30 else query[:30].rsplit(" ", 1)[0]
    url = "https://midifind.com/search/?" + urllib.parse.urlencode({"q": short or query[:30]})
    _final, data = web.get(url, "https://midifind.com/", 1_500_000)
    page = re.sub(r"<noindex>.*?</noindex>", "", data.decode("utf-8", "replace"), flags=re.S)
    found: list[Hit] = []
    seen: set[str] = set()
    for href, inner in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, flags=re.S):
        if not re.search(r"/files/.+/\d+-\d+-\d+-\d+$", href):
            continue
        title = visible_text(inner)
        if not title or href in seen:
            continue
        seen.add(href)
        page_url = urllib.parse.urljoin("https://midifind.com/", href)
        found.append(Hit("MIDIfind", title, page_url, ""))
    more = "swchItem-next" in page
    return found, more


def search_midiworld(web: Web, query: str) -> tuple[list[Hit], bool]:
    url = "https://www.midiworld.com/search/?" + urllib.parse.urlencode({"q": query})
    _final, data = web.get(url, "https://www.midiworld.com/", 1_500_000)
    page = data.decode("utf-8", "replace")
    found: list[Hit] = []
    seen: set[str] = set()
    pattern = re.compile(
        r"<li>\s*(.*?)\s*-\s*<a href=\"(https://www\.midiworld\.com/download/\d+)\"",
        re.S,
    )
    for inner, href in pattern.findall(page):
        title = visible_text(inner)
        if not title or href in seen:
            continue
        seen.add(href)
        found.append(Hit("MIDIWORLD", title, href, href))
    more = bool(re.search(r">\s*next", page, re.I))
    return found, more


def search(artist: str, song: str, sites: list[str], tab_kind: str = "drums") -> tuple[list[Hit], str]:
    query = " ".join(part for part in (artist.strip(), song.strip()) if part)
    web = Web()
    notes: list[str] = []
    hits: list[Hit] = []
    failed: list[str] = []

    def attempt(site: str, run: Callable[[], None]) -> None:
        try:
            run()
        except Exception as exc:
            failed.append(f"{site} ({exc})")

    def midifind() -> None:
        found, more = search_midifind(web, query)
        hits.extend(found)
        if len(query) > 30:
            notes.append("MIDIfind only accepts 30 characters, so that search was shortened.")
        if more:
            notes.append("MIDIfind has another page. Add a word and search again.")

    def midiworld() -> None:
        # MIDIWORLD lists a song as "Title (Artist)", so the song title matches.
        # The artist still moves the closer files to the top.
        found, more = search_midiworld(web, song.strip() or query)
        hits.extend(found)
        if more:
            notes.append("MIDIWORLD has another page. Add a word and search again.")

    if "MIDIfind" in sites:
        attempt("MIDIfind", midifind)
    if "MIDIWORLD" in sites:
        attempt("MIDIWORLD", midiworld)
    if "Songsterr" in sites:
        attempt("Songsterr", lambda: hits.extend(search_songsterr(query, tab_kind)))
    if failed and len(failed) == len(sites):
        raise RuntimeError("The search failed: " + "; ".join(failed))
    if failed:
        notes.append("Could not search " + "; ".join(failed) + ".")
    hits.sort(key=lambda hit: rank(hit.title, artist, song), reverse=True)
    return hits, " ".join(notes)


def search_songsterr(query: str, kind: str = "drums") -> list[Hit]:
    """Songsterr songs with a drum part, or with a guitar or bass part. Downloading one turns its drum part into a MIDI.

    A guitar or bass search says whether each song has drums; one without cannot be built into a MIDI.
    """
    found = []
    for tab in songsterr.search_tabs(query, kind=kind):
        if kind == "drums":
            part = next((part for part in tab.parts if part.index == tab.drum_track), None)
            note = ""
        else:
            part = tab.best_part(kind)
            note = "  ·  with drums" if tab.drum_track is not None else "  ·  NO DRUMS"
        player = f"  ·  {part.name}" if part and part.name not in ("Drums", "Unnamed part") else ""
        page = tab.url if tab.drum_track is not None or part is None else tab.part_url(part.index)
        found.append(Hit("Songsterr", f"{tab.artist} — {tab.title}{player}", page, "", tab=tab, note=note))
    return found


def tab_kept(tab: songsterr.Tab, drums: songsterr.TabDrums, ppq: int) -> list[keep_tracks.Kept]:
    """The tab's most viewed guitar, bass and vocal, on the drums' bars. A part that cannot be read is left out."""
    kept = []
    for channel, kind in ((0, "guitar"), (1, "bass"), (2, "vocal")):
        part = tab.best_part(SONGSTERR_KIND.get(kind, kind))
        if part is None:
            continue
        try:
            notes = songsterr.part_to_notes(songsterr.fetch_part(tab, part.index))
            track = keep_tracks.from_tab(notes, drums.bounds, ppq, channel, notes.program, kind)
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            continue
        if track is not None:
            kept.append(track)
    return kept


def songsterr_midi(tab: songsterr.Tab, ppq: int = 480) -> Path:
    """Write the tab's drums, with its guitar, bass and vocal as extra tracks, as a MIDI in incoming."""
    _meta, track = songsterr.drum_part(tab)
    drums = songsterr.drums_to_midi(track, ppq)
    if not drums.ticks:
        raise ValueError("Songsterr's drum part for this song has no notes.")
    data = midi_export.build(
        ppq, drums.ticks, drums.tempos, drums.bounds, drums.meters, f"{tab.artist} - {tab.title}",
        extra=tab_kept(tab, drums, ppq),
    )
    INCOMING.mkdir(parents=True, exist_ok=True)
    name = safe_name(f"{tab.artist} - {tab.title} [Songsterr {tab.song_id}].mid", "songsterr.mid")
    path = unique_path(INCOMING / name)
    path.write_bytes(data)
    return path


def resolve_download(web: Web, hit: Hit) -> tuple[str, str]:
    if hit.site == "MIDIWORLD":
        return hit.download_url, hit.title + ".mid"
    _final, data = web.get(hit.page_url, "https://midifind.com/", 1_500_000)
    page = data.decode("utf-8", "replace")
    match = re.search(
        r'href="(/files/0-0-1-\d+-\d+)"[^>]*download="([^"]+)"',
        page,
    )
    if not match:
        raise ValueError("MIDIfind did not offer a .mid download on that page")
    return urllib.parse.urljoin("https://midifind.com/", match.group(1)), match.group(2)


def save_midi(web: Web, hit: Hit) -> Path:
    if hit.tab is not None:
        return songsterr_midi(hit.tab)
    referer = hit.page_url if hit.site == "MIDIfind" else "https://www.midiworld.com/"
    url, filename = resolve_download(web, hit)
    _final, data = web.get(url, referer, 8_000_000)
    if not data.startswith(b"MThd"):
        raise ValueError("The site did not return a MIDI file")
    INCOMING.mkdir(parents=True, exist_ok=True)
    cleaned = safe_name(filename, "download.mid")
    if not cleaned.lower().endswith((".mid", ".midi")):
        cleaned += ".mid"
    path = unique_path(INCOMING / cleaned)
    path.write_bytes(data)
    return path


def song_id(title: str) -> str:
    text = re.sub(r"['\u2018\u2019]", "", title.lower())
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    if not slug:
        slug = re.sub(r"[\W_]+", "-", text).strip("-")
    return slug or "song"


WINDOWS_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}


def safe_name(name: str, fallback: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip().rstrip(". ")
    if cleaned.split(".")[0].strip().upper() in WINDOWS_DEVICE_NAMES:
        cleaned = "_" + cleaned  # CON.mid, NUL.mid and the like are devices, not files, on Windows
    return cleaned or fallback


def artist_dir(root: Path, artist: str) -> Path:
    wanted = safe_name(artist, "")
    if not wanted:
        raise ValueError("Enter an artist so the file has a folder.")
    if root.is_dir():
        for child in root.iterdir():
            if child.is_dir() and child.name.lower() == wanted.lower():
                return child
    return root / wanted


def audio_command(command: str, optional: bool = False) -> None:
    error = ctypes.windll.winmm.mciSendStringW(command, None, 0, None)
    if error and not optional:
        raise RuntimeError(f"Playback failed ({error})")


def open_preview(path: Path) -> None:
    audio_command("close drum", optional=True)
    audio_command(f'open "{path}" type waveaudio alias drum')
    audio_command("set drum time format milliseconds")


def play_at(ms: int) -> None:
    audio_command(f"seek drum to {max(0, int(round(ms)))}")
    audio_command("play drum")


def pause_preview() -> None:
    audio_command("pause drum")


def resume_preview() -> None:
    audio_command("resume drum")


def close_preview() -> None:
    audio_command("stop drum", optional=True)
    audio_command("close drum", optional=True)


RHYTHM_CONVERTER = Path(r"C:\Program Files (x86)\BOSS\RC-10R Rhythm Converter\RC-10R Rhythm Converter.exe")
EXPORTS = ROOT / "exports"
SETTINGS_PATH = Path(os.environ.get("APPDATA") or ROOT) / "MidiTool" / "finder-settings.json"
# Caches stay on this computer, out of OneDrive.
LOCAL_DATA = Path(os.environ.get("LOCALAPPDATA") or ROOT) / "MidiTool"
SONGSTERR_CACHE = LOCAL_DATA / "songsterr"
PREVIEWS = LOCAL_DATA / "previews"
ERROR_LOG = LOCAL_DATA / "errors.log"
KEEP_PREVIEWS = 4
# The bar chart grows with the window up to this height, and shrinks again once the window is too short for it.
CHART_MAX = 520
CHART_MIN = 300
# Playback speed as a share of the song's own tempo. Slower than this makes the preview file very long.
MIN_SPEED = 0.25
MAX_SPEED = 2.0
# One-click practice speeds, as a share of the song's own tempo.
SPEED_PRESETS = (0.9, 0.75, 0.5, 0.25)
KEEP_SESSIONS = 20
MIDI_SUFFIXES = {".mid", ".midi", ".kar"}
COVER_SIZE = 88
PART_NOUNS = {"drums": "drum", "guitar": "guitar", "bass": "bass"}
# Songsterr calls a vocal part "vocals".
SONGSTERR_KIND = {"vocal": "vocals"}
SCAN_MS = 4000
HISTORY_LIMIT = 200
# Undo steps that do not change the saved MIDI, so they leave nothing unsaved.
LINEUP_LABELS = {"move the Songsterr line-up", "line up Songsterr"}


def load_settings() -> dict:
    try:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return settings if isinstance(settings, dict) else {}


def save_settings(settings: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(SETTINGS_PATH, (json.dumps(settings, indent=2) + "\n").encode("utf-8"))


def write_atomic(path: Path, data: bytes) -> None:
    """Write through a temporary file so a crash or a OneDrive lock never leaves half a file."""
    temp = path.with_name(path.name + ".tmp")
    temp.write_bytes(data)
    for attempt in range(5):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 4:
                temp.unlink(missing_ok=True)
                raise
            time.sleep(0.1)


def log_error(exc_type: type[BaseException], exc: BaseException, tb: object) -> None:
    """Keep a traceback in errors.log. pythonw has no console to show it."""
    try:
        ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        with ERROR_LOG.open("a", encoding="utf-8") as log:
            log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')}\n{text}\n")
    except OSError:
        pass


def clean_name(text: str) -> str:
    """Drop download-site tags, copy numbers and underscores from a file name."""
    text = text.replace("_", " ")
    text = re.sub(r"\[[^\]]*\]", "", text)
    text = re.sub(r"\((?:\d+|RC-10R[^)]*|drums?)\)", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+drums?\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^(.*?)\s*\(The\)", r"The \1", text.strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip(" -—")


def guess_artist_title(path: Path) -> tuple[str, str]:
    """Artist and title from "Artist - Title.mid", or from an artist folder above the file."""
    stem = clean_name(path.stem)
    parts = re.split(r"\s+[-—–]\s+", stem, maxsplit=1)
    if len(parts) == 2:
        return clean_name(parts[0]), clean_name(parts[1])
    parent = path.parent
    if parent.parent.name.casefold() == "artists":
        return parent.name, stem
    return "", stem


def work_area() -> tuple[int, int, int, int]:
    """Left, top, width and height of the desktop area not covered by the taskbar."""
    rect = (ctypes.c_long * 4)()
    if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
        return rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1]
    return 0, 0, 1280, 720


def start_geometry(saved: str) -> str:
    """The last window size and place if it still fits on screen, else a compact window."""
    left, top, width, height = work_area()
    found = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", saved or "")
    if found:
        w, h, x, y = map(int, found.groups())
        if w <= width and h <= height - 30 and left <= x <= left + width - 200 and top <= y <= top + height - 100:
            return saved
    w = min(1240, width - 40)
    h = min(820, height - 40)
    return f"{w}x{h}+{left + (width - w) // 2}+{top + max(0, (height - h - 30) // 2)}"


def brief_meters(text: str, keep: int = 3) -> str:
    """The first few meters of a list like "4/4, 3/4 at bar 20, …", with a count of the rest."""
    parts = text.split(", ")
    if len(parts) <= keep:
        return text
    return ", ".join(parts[:keep]) + f" and {len(parts) - keep} more meter changes"


def short_path(path: Path) -> str:
    parts = path.parts
    return str(path) if len(parts) <= 3 else "…\\" + "\\".join(parts[-2:])


def artist_key(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    folded = "".join(char for char in decomposed if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]", "", folded) or re.sub(r"[\W_]", "", folded)


def same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def scan_midi(folder: Path) -> list[Path]:
    """Every MIDI file under a folder, sorted by path."""
    found = []
    for base, _dirs, names in os.walk(folder):
        found.extend(Path(base) / name for name in names if Path(name).suffix.casefold() in MIDI_SUFFIXES)
    return sorted(found, key=lambda path: str(path).casefold())


def source_artist(path: Path, folder: Path, known: dict[str, str]) -> str:
    """The artist a source file belongs under: a saved artist if the folder or file name matches one."""
    artist, _title = guess_artist_title(path)
    try:
        relative = path.relative_to(folder)
        folder_name = relative.parts[0] if len(relative.parts) > 1 else ""
    except ValueError:
        folder_name = ""
    for name in (folder_name, artist):
        if name and artist_key(name) in known:
            return known[artist_key(name)]
    return folder_name or artist or "Other files"


class _FileOp(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.c_uint),
        ("pFrom", ctypes.c_wchar_p),
        ("pTo", ctypes.c_wchar_p),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", ctypes.c_int),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.c_wchar_p),
    ]


def to_recycle_bin(path: Path) -> None:
    """Move a file to the Recycle Bin so it can still be restored."""
    operation = _FileOp()
    operation.wFunc = 3  # FO_DELETE
    operation.pFrom = str(path.resolve()) + "\0"
    operation.fFlags = 0x40 | 0x10 | 0x4 | 0x400  # allow undo, no confirm, silent, no error UI
    result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    if result != 0 or operation.fAnyOperationsAborted:
        raise OSError(f"Windows could not move {path.name} to the Recycle Bin (code {result}).")


def session_key(path: Path, editable: bool) -> str:
    name = hashlib.md5(os.path.normcase(str(path)).encode("utf-8")).hexdigest()[:12]
    return f"{'edit' if editable else 'saved'}-{name}"


def file_stamp(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def preview_path(key: str, generation: int) -> Path:
    return PREVIEWS / f"{key}-{generation}.wav"


def clear_previews(keep: set[Path] | None = None) -> None:
    """Delete preview wavs, except the ones in keep. Old INCOMING previews are swept too."""
    keep = keep or set()
    for folder, pattern in ((PREVIEWS, "*.wav"), (INCOMING, "preview-*.wav")):
        if not folder.is_dir():
            continue
        for path in folder.glob(pattern):
            if path in keep:
                continue
            try:
                path.unlink()
            except OSError:
                pass


def lookup_songsterr(artist: str, title: str) -> tuple[songsterr.Tab | None, str]:
    """The Songsterr tab with its sections, or None and a reason."""
    try:
        return songsterr.find_cached(artist, title, SONGSTERR_CACHE), ""
    except OSError as exc:
        return None, f"Songsterr could not be reached ({exc})."
    except Exception as exc:
        # Workers wait on this answer, so an odd reply must not escape.
        log_error(type(exc), exc, exc.__traceback__)
        return None, f"Songsterr sent something this finder cannot read ({exc})."


def tempo_at(tempos: list[tuple[int, int]], tick: int) -> int:
    return midi_export.tempo_at(tempos, tick)


def cut_tempos(tempos: list[tuple[int, int]], cut_a: int, cut_b: int) -> list[tuple[int, int]]:
    """Tempo map after the ticks from cut_a to cut_b are removed."""
    gap = cut_b - cut_a
    kept = [(tick, us) for tick, us in tempos if tick < cut_a]
    kept.append((cut_a, tempo_at(tempos, cut_b)))
    kept.extend((tick - gap, us) for tick, us in tempos if tick > cut_b)
    return midi_export.clean_tempos(kept)


def insert_tempos(tempos: list[tuple[int, int]], anchor: int, gap: int) -> list[tuple[int, int]]:
    """Tempo map after gap ticks of silence are added at anchor, at the tempo playing there."""
    kept = [(tick, us) for tick, us in tempos if tick < anchor]
    kept.append((anchor, tempo_at(tempos, anchor)))
    kept.extend((tick + gap, us) for tick, us in tempos if tick >= anchor)
    return midi_export.clean_tempos(kept)


def bar_meters(meters: list[tuple[int, int, int]], count: int) -> list[tuple[int, int]]:
    """One (numerator, denominator) per bar from the list of meter changes."""
    changes = {bar: (numerator, denominator) for bar, numerator, denominator in meters}
    current = changes.get(1, (4, 4))
    out = []
    for bar in range(1, count + 1):
        current = changes.get(bar, current)
        out.append(current)
    return out


def hits_per_bar(events: list, boundaries: list[int]) -> list[int]:
    count = max(0, len(boundaries) - 1)
    hits = [0] * count
    index = 0
    for tick, _note, _velocity in events:
        while index < count - 1 and tick >= boundaries[index + 1]:
            index += 1
        if count and boundaries[0] <= tick < boundaries[-1]:
            hits[index] += 1
    return hits


def shift_parts_for_cut(parts: list, cut_start: int, cut_end: int, new_length: int) -> list:
    shifted_parts = []
    for start, end, name in parts:
        shifted = shift_span(start, end, cut_start, cut_end)
        if shifted is None:
            continue
        left, right = shifted
        if right < 1 or left > new_length:
            continue
        left = min(max(1, left), new_length)
        right = min(max(left, right), new_length)
        shifted_parts.append((left, right, name))
    return shifted_parts


def shift_parts_for_insert(parts: list, at: int, count: int, new_length: int) -> list:
    moved = []
    for start, end, name in parts:
        if end < at:
            left, right = start, end
        elif start >= at:
            left, right = start + count, end + count
        else:
            left, right = start, end + count
        left = min(max(1, left), new_length)
        right = min(max(left, right), new_length)
        moved.append((left, right, name))
    return moved


def song_length(ms: float) -> str:
    seconds = max(0, round(ms / 1000))
    return f"{seconds // 60}:{seconds % 60:02d}"


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    number = 2
    while True:
        candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
        if not candidate.exists():
            return candidate
        number += 1


def file_notes(path: Path) -> list[str]:
    """Warnings about the file, saved with the song in the song list."""
    midi = chart.parse_midi(path)
    _bar_hits, meters, _boundaries = chart.build_measures(midi)
    kit_named = [track for track in midi["tracks"] if chart.is_kit_track(track["name"])]
    notes: list[str] = []
    tempos = [us for _tick, us in midi["tempos"] if us]
    if len({round(60_000_000 / us) for us in tempos}) > 1:
        notes.append(
            "This file has many tempo changes. Set one tempo in Rhythm Converter before you assign. "
            "This chart does not rewrite the file."
        )
    if len({(numerator, denominator) for _bar, numerator, denominator in meters}) > 1:
        notes.append("The meter changes, so a straight bar count can land on the wrong music.")
    if not kit_named:
        notes.append("No track is named drum. Channel 10 was counted, the same way as the charts.")
    if not midi["events"]:
        notes.append("This file has no drum-kit notes.")
    return notes


def parse_length(start_text: str, length_text: str, label: str) -> tuple[int, int]:
    try:
        start = int(start_text.strip())
        length = int(length_text.strip())
    except ValueError:
        raise ValueError(f"{label} needs a whole number for the start measure and the length.") from None
    if start < 1 or length < 1:
        raise ValueError(f"{label} starts at measure 1 or later, and the length is at least 1.")
    return start, length


def divisions_from(raw: dict[str, tuple[str, str]]) -> dict[str, list[int]]:
    divisions: dict[str, list[int]] = {}
    for key, label, _fill in DIVISIONS:
        start, length = parse_length(*raw[key], label)
        divisions[key] = [start, start + length - 1]
    return divisions


def typing_lines(divisions: dict[str, list[int]]) -> list[str]:
    lines = []
    for key, label, _fill in DIVISIONS:
        start, end = divisions[key]
        lines.append(f"{label} {start} × {end - start + 1}")
    return lines


def load_catalog(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def format_catalog(catalog: dict, newline: str = "\n") -> str:
    text = json.dumps(catalog, indent=2, ensure_ascii=False)
    text = re.sub(r"\[\n\s+(\d+),\n\s+(\d+)\n\s+\]", r"[\1, \2]", text)
    if newline != "\n":
        text = text.replace("\n", newline)
    if not text.endswith(newline):
        text += newline
    return text


def write_catalog(path: Path, catalog: dict) -> None:
    newline = "\r\n" if path.is_file() and b"\r\n" in path.read_bytes() else "\n"
    write_atomic(path, format_catalog(catalog, newline).encode("utf-8"))


def song_entry(
    artist: str,
    title: str,
    relative: str,
    divisions: dict[str, list[int]],
    notes: list[str],
    slug: str | None = None,
) -> dict:
    cleaned = [note.strip() for note in notes if note.strip()]
    return {
        "id": slug or song_id(title),
        "title": title,
        "artist": artist,
        "file": relative,
        "divisions": divisions,
        "notes": cleaned,
    }


def place_midi(src: Path, artist: str, drum_root: Path) -> tuple[str, Path, bool]:
    if not src.is_file():
        raise ValueError(f"The downloaded file is missing: {src}")
    try:
        relative = src.resolve().relative_to(drum_root.resolve()).as_posix()
        return relative, src, False
    except ValueError:
        pass
    folder = artist_dir(drum_root, artist)
    folder.mkdir(parents=True, exist_ok=True)
    filename = safe_name(src.name, "download.mid")
    if not filename.lower().endswith((".mid", ".midi")):
        filename += ".mid"
    dest = unique_path(folder / filename)
    created = not dest.exists()
    shutil.copy2(src, dest)
    relative = dest.relative_to(drum_root).as_posix()
    return relative, dest, created


def add_to_list(
    src: Path,
    artist: str,
    title: str,
    divisions: dict[str, list[int]],
    extra_note: str = "",
    *,
    catalog_path: Path = chart.MAP_PATH,
    drum_root: Path | None = None,
) -> tuple[str, str]:
    """Add or replace a song. Returns the report and the song's id in the list."""
    artist = artist.strip()
    title = title.strip()
    if not artist or not title:
        raise ValueError("Enter the artist and the song title.")
    catalog = load_catalog(catalog_path)
    slug = list_id(catalog, artist, title)
    if chart.is_locked(slug, catalog):
        raise ValueError(
            f"{title} is already in the song list with fixed ranges. This finder will not replace it."
        )
    root = drum_root or chart.drum_root(catalog)
    notes = file_notes(src)
    relative, dest, created = place_midi(src, artist, root)
    if extra_note.strip():
        notes.append(extra_note.strip())
    entry = song_entry(artist, title, relative, divisions, notes, slug)
    replaced = False
    for index, current in enumerate(catalog["songs"]):
        if current["id"] == slug:
            if current.get("lists"):
                entry["lists"] = list(current["lists"])
            catalog["songs"][index] = entry
            replaced = True
            break
    if not replaced:
        catalog["songs"].append(entry)
    try:
        write_catalog(catalog_path, catalog)
    except Exception:
        if created and dest.exists():
            dest.unlink()
        raise
    verb = "Replaced" if replaced else "Added"
    report = (
        f"{verb} {artist} — {title} in the song list.\n"
        f"File: {dest}\n"
        + "\n".join(typing_lines(divisions))
    )
    return report, slug


def list_id(catalog: dict, artist: str, title: str) -> str:
    """The id for this song: the entry it replaces, or a new id that no other song uses.

    Ids come from the title, so a different song that slugs the same (another
    artist's "Intro", or titles with no Latin letters) gets the artist added.
    """
    base = song_id(title)
    taken = {song.get("id"): song for song in catalog.get("songs", [])}
    candidates = [base, f"{base}-{song_id(artist)}"]
    candidates += [f"{candidates[1]}-{n}" for n in range(2, 100)]
    for slug in candidates:
        current = taken.get(slug)
        if current is None:
            return slug
        same_artist = artist_key(current.get("artist", "")) == artist_key(artist)
        if same_artist and song_id(current.get("title", "")) == base:
            return slug
    raise ValueError("Too many songs share this title.")


_FONTS: dict[str, tkfont.Font] = {}


def make_fonts(root: tk.Misc) -> None:
    for name, (family, size, weight) in FONT_SPECS.items():
        if name in _FONTS:
            _FONTS[name].configure(family=family, size=size, weight=weight)
        else:
            _FONTS[name] = tkfont.Font(root, name=name, family=family, size=size, weight=weight)


def scale_fonts(root: tk.Misc, scale: float) -> None:
    """Resize every named finder font; widgets using them follow on their own."""
    for name, (_family, size, _weight) in FONT_SPECS.items():
        _FONTS[name].configure(size=max(7, round(size * scale)))
    line = _FONTS[UI_FONT].metrics("linespace")
    ttk.Style(root).configure("Songs.Treeview", rowheight=line + 8)


def apply_theme(root: tk.Tk) -> None:
    make_fonts(root)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=INK, foreground=TEXT, font=UI_FONT)
    style.configure("TFrame", background=INK)
    style.configure("TLabel", background=INK, foreground=TEXT)
    style.configure("Title.TLabel", font=TITLE_FONT, background=INK, foreground=TEXT)
    style.configure("Muted.TLabel", background=INK, foreground=MUTED)
    style.configure("Section.TLabel", background=INK, foreground=MUTED, font=SECTION_FONT)
    style.configure("Song.TLabel", background=INK, foreground=TEXT, font=SONG_FONT)
    style.configure("Kit.TLabel", background=INK, foreground=ACCENT, font=UI_FONT)
    style.configure("TNotebook", background=INK, borderwidth=0, tabmargins=(0, 0, 0, 0))
    style.configure(
        "TNotebook.Tab",
        background=PANEL,
        foreground=MUTED,
        padding=(14, 5),
        borderwidth=0,
        lightcolor=INK,
        bordercolor=INK,
        font=UI_FONT,
    )
    style.map(
        "TNotebook.Tab",
        background=[("selected", FIELD), ("active", HOVER)],
        foreground=[("selected", TEXT)],
        lightcolor=[("selected", FIELD)],
    )
    style.configure(
        "Horizontal.TScale",
        background="#9aa0ad",
        troughcolor=FIELD,
        bordercolor=INK,
        lightcolor=PANEL,
        darkcolor=PANEL,
        sliderthickness=14,
    )
    style.map("Horizontal.TScale", background=[("active", ACCENT)])
    style.configure(
        "TEntry",
        fieldbackground=FIELD,
        foreground=TEXT,
        bordercolor=LINE,
        lightcolor=LINE,
        darkcolor=LINE,
        insertcolor=TEXT,
        padding=(6, 4),
        relief="flat",
    )
    style.map(
        "TEntry",
        bordercolor=[("focus", ACCENT)],
        lightcolor=[("focus", ACCENT)],
        darkcolor=[("focus", ACCENT)],
        fieldbackground=[("disabled", PANEL)],
        foreground=[("disabled", TEXT)],
    )
    style.configure(
        "TCombobox",
        fieldbackground=FIELD,
        background=PANEL,
        foreground=TEXT,
        arrowcolor=TEXT,
        bordercolor=LINE,
        lightcolor=LINE,
        darkcolor=LINE,
        padding=(6, 3),
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", FIELD), ("disabled", PANEL)],
        foreground=[("readonly", TEXT), ("disabled", TEXT)],
        selectbackground=[("readonly", FIELD)],
        selectforeground=[("readonly", TEXT)],
        arrowcolor=[("disabled", DISABLED_TEXT)],
        bordercolor=[("focus", ACCENT)],
    )
    style.master.option_add("*TCombobox*Listbox.background", FIELD)
    style.master.option_add("*TCombobox*Listbox.foreground", TEXT)
    style.master.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    style.master.option_add("*TCombobox*Listbox.selectForeground", ACCENT_INK)
    style.configure(
        "TButton",
        background=PANEL,
        foreground=TEXT,
        borderwidth=0,
        focusthickness=0,
        focuscolor=INK,
        padding=(12, 5),
        relief="flat",
    )
    style.map(
        "TButton",
        background=[("active", HOVER), ("disabled", DISABLED)],
        foreground=[("disabled", DISABLED_TEXT)],
    )
    style.configure(
        "Accent.TButton",
        background=ACCENT,
        foreground=ACCENT_INK,
        borderwidth=0,
        focusthickness=0,
        focuscolor=INK,
        padding=(14, 5),
    )
    style.map(
        "Accent.TButton",
        background=[("active", ACCENT_HOVER), ("disabled", "#3a342c")],
        foreground=[("disabled", "#7a7268")],
    )
    style.configure(
        "Menu.TMenubutton",
        background=PANEL,
        foreground=TEXT,
        arrowsize=0,
        borderwidth=0,
        relief="flat",
        padding=(10, 4),
        width=-2,
        font=UI_FONT,
    )
    style.layout("Menu.TMenubutton", [("Menubutton.border", {"sticky": "nswe", "children": [
        ("Menubutton.padding", {"sticky": "nswe", "children": [("Menubutton.label", {"sticky": "nswe"})]})
    ]})])
    style.map("Menu.TMenubutton", background=[("active", HOVER), ("pressed", HOVER)])
    # Chips are the toggles on the rolls: flat like the buttons above, lit when on. The part toggles
    # take the colour their lane is drawn in.
    chip_layout = [("Toolbutton.border", {"sticky": "nswe", "children": [
        ("Toolbutton.padding", {"sticky": "nswe", "children": [("Toolbutton.label", {"sticky": "nswe"})]})
    ]})]
    chip_colors = {"Chip": ACCENT, **{f"{title}.Chip": color for title, color in (
        ("Guitar", tab_roll.KIND_COLORS["guitar"]), ("Bass", tab_roll.KIND_COLORS["bass"]), ("Vocal", tab_roll.KIND_COLORS["vocal"]),
    )}}
    for base in ("TCheckbutton", "TRadiobutton"):
        for prefix, color in chip_colors.items():
            name = f"{prefix}.{base}"
            lit = drum_roll.mix(PANEL, color, 0.2)
            lit_hover = drum_roll.mix(PANEL, color, 0.32)
            style.layout(name, chip_layout)
            style.configure(
                name, background=PANEL, foreground=MUTED, padding=(12, 4), borderwidth=0, relief="flat",
                focusthickness=0, focuscolor=PANEL, anchor="center", font=UI_FONT,
                bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL,
            )
            style.map(
                name,
                background=[("disabled", PANEL), ("selected", "active", lit_hover), ("selected", lit), ("active", HOVER)],
                foreground=[("disabled", DISABLED_TEXT), ("selected", color)],
                relief=[("disabled", "flat"), ("!disabled", "flat")],
                bordercolor=[("selected", lit), ("active", HOVER), ("!active", PANEL)],
                lightcolor=[("selected", lit), ("active", HOVER), ("!active", PANEL)],
                darkcolor=[("selected", lit), ("active", HOVER), ("!active", PANEL)],
            )
    style.configure(
        "Flat.TCombobox",
        fieldbackground=PANEL,
        background=PANEL,
        foreground=TEXT,
        arrowcolor=MUTED,
        bordercolor=PANEL,
        lightcolor=PANEL,
        darkcolor=PANEL,
        padding=(8, 4),
    )
    style.map(
        "Flat.TCombobox",
        fieldbackground=[("readonly", "active", HOVER), ("readonly", PANEL), ("disabled", PANEL)],
        background=[("active", HOVER), ("disabled", PANEL)],
        foreground=[("readonly", TEXT), ("disabled", MUTED)],
        selectbackground=[("readonly", PANEL), ("readonly", "active", HOVER)],
        selectforeground=[("readonly", TEXT)],
        arrowcolor=[("disabled", PANEL), ("active", TEXT)],
        bordercolor=[("focus", ACCENT), ("active", HOVER)],
        lightcolor=[("active", HOVER)],
        darkcolor=[("active", HOVER)],
    )
    style.configure("Small.TButton", padding=(10, 4), width=-3)
    style.configure("SmallAccent.TButton", background=ACCENT, foreground=ACCENT_INK, padding=(10, 4), width=-3)
    style.map(
        "SmallAccent.TButton",
        background=[("active", ACCENT_HOVER), ("disabled", "#3a342c")],
        foreground=[("disabled", "#7a7268")],
    )
    style.configure(
        "TCheckbutton",
        background=INK,
        foreground=TEXT,
        indicatorbackground=FIELD,
        indicatorforeground=ACCENT_INK,
    )
    style.map(
        "TCheckbutton",
        background=[("active", INK)],
        indicatorbackground=[("selected", ACCENT), ("!selected", FIELD)],
    )
    style.configure(
        "Dark.Vertical.TScrollbar",
        background=FIELD,
        troughcolor=PANEL,
        bordercolor=INK,
        arrowcolor=MUTED,
        lightcolor=FIELD,
        darkcolor=FIELD,
    )
    style.map("Dark.Vertical.TScrollbar", background=[("active", HOVER)])
    style.configure(
        "Dark.Horizontal.TScrollbar",
        background=FIELD,
        troughcolor=PANEL,
        bordercolor=INK,
        arrowcolor=MUTED,
        lightcolor=FIELD,
        darkcolor=FIELD,
    )
    style.map("Dark.Horizontal.TScrollbar", background=[("active", HOVER)])
    style.configure(
        "Songs.Treeview",
        background=FIELD,
        fieldbackground=FIELD,
        foreground=TEXT,
        borderwidth=0,
        relief="flat",
        rowheight=30,
        font=UI_FONT,
        indent=16,
    )
    style.map(
        "Songs.Treeview",
        background=[("selected", ACCENT)],
        foreground=[("selected", ACCENT_INK)],
    )
    style.layout("Songs.Treeview", [("Songs.Treeview.treearea", {"sticky": "nswe"})])


def dark_titlebar(window: tk.Misc, dark: bool = True) -> None:
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        for attribute in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)
            )
    except Exception:
        return


def styled_list(parent: tk.Misc) -> tk.Listbox:
    return tk.Listbox(
        parent,
        height=8,
        font=UI_FONT,
        bg=FIELD,
        fg=TEXT,
        selectbackground=ACCENT,
        selectforeground=ACCENT_INK,
        activestyle="none",
        exportselection=False,
        relief="flat",
        borderwidth=0,
        highlightthickness=1,
        highlightbackground=LINE,
        highlightcolor=ACCENT,
    )


class FieldComplete:
    """A short list under an entry, filtered as the text is typed."""

    def __init__(self, entry: ttk.Entry, choices, on_return, on_pick=None, tip: Tooltip | None = None) -> None:
        self.entry = entry
        self.choices = choices
        self.on_return = on_return
        self.on_pick = on_pick
        self.tip = tip
        self.popup: tk.Toplevel | None = None
        self.listbox: tk.Listbox | None = None
        self.hide_job: str | None = None
        self.filling = False
        entry.bind("<KeyRelease>", self._typed)
        entry.bind("<Down>", self._down)
        entry.bind("<Up>", self._up)
        entry.bind("<Return>", self._return)
        entry.bind("<Escape>", lambda _event: self.hide())
        entry.bind("<FocusOut>", self._focus_out)

    def _typed(self, event: tk.Event) -> None:
        if self.filling or event.keysym in {
            "Up", "Down", "Return", "Escape", "Tab", "Left", "Right",
            "Shift_L", "Shift_R", "Control_L", "Control_R",
        }:
            return
        self.show(self.choices())

    def refresh(self) -> None:
        if self.entry.focus_get() is self.entry:
            self.show(self.choices())

    def show(self, matches: list[str]) -> None:
        if not matches:
            self.hide()
            return
        if self.tip is not None:
            self.tip._hide()
        if self.popup is None:
            self.popup = tk.Toplevel(self.entry)
            self.popup.wm_overrideredirect(True)
            self.popup.attributes("-topmost", True)
            self.popup.configure(bg=LINE)
            self.listbox = styled_list(self.popup)
            self.listbox.configure(width=0)
            self.listbox.pack(fill="both", expand=True)
            self.listbox.bind("<ButtonPress-1>", self._keep)
            self.listbox.bind("<ButtonRelease-1>", self._pick)
        assert self.listbox is not None
        self.listbox.delete(0, "end")
        for name in matches:
            self.listbox.insert("end", "  " + name)
        self.listbox.configure(height=len(matches))
        self.entry.update_idletasks()
        line = tkfont.Font(name=UI_FONT, exists=True).metrics("linespace")
        width = max(self.entry.winfo_width(), 180)
        height = line * len(matches) + 4
        x = self.entry.winfo_rootx()
        y = self.entry.winfo_rooty() + self.entry.winfo_height()
        self.popup.geometry(f"{width}x{height}+{x}+{y}")
        self.popup.deiconify()
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(0)
        self.listbox.activate(0)

    def hide(self) -> None:
        if self.hide_job is not None:
            self.entry.after_cancel(self.hide_job)
            self.hide_job = None
        if self.popup is not None:
            self.popup.withdraw()

    def _keep(self, _event: object) -> None:
        if self.hide_job is not None:
            self.entry.after_cancel(self.hide_job)
            self.hide_job = None

    def _focus_out(self, _event: tk.Event) -> None:
        self.hide_job = self.entry.after(200, self.hide)

    def _pick(self, event: tk.Event) -> str:
        self._keep(None)
        if self.listbox is not None:
            index = self.listbox.nearest(event.y)
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(index)
        self._use()
        return "break"

    def _current(self) -> str:
        if self.listbox is None or self.popup is None or not self.popup.winfo_viewable():
            return ""
        picked = self.listbox.curselection()
        return self.listbox.get(picked[0]).strip() if picked else ""

    def _use(self) -> bool:
        name = self._current()
        if not name:
            return False
        value = self.on_pick(name) if self.on_pick is not None else name
        if not value:
            value = name
        self.filling = True
        self.entry.delete(0, "end")
        self.entry.insert(0, value)
        self.filling = False
        self.hide()
        self.entry.focus_set()
        return True

    def _move(self, step: int) -> str:
        if not self._current():
            return "break"
        assert self.listbox is not None
        index = max(0, min(self.listbox.size() - 1, self.listbox.curselection()[0] + step))
        self.listbox.selection_clear(0, "end")
        self.listbox.selection_set(index)
        self.listbox.activate(index)
        return "break"

    def _down(self, _event: tk.Event) -> str:
        if not self._current():
            self.show(self.choices())
            return "break"
        return self._move(1)

    def _up(self, _event: tk.Event) -> str:
        return self._move(-1)

    def _return(self, _event: tk.Event) -> str:
        if not self._use():
            self.on_return()
        return "break"


def styled_tree(parent: tk.Misc) -> ttk.Treeview:
    return ttk.Treeview(parent, style="Songs.Treeview", show="tree", selectmode="browse")


def scroll_around(parent: tk.Misc, build) -> tuple[ttk.Frame, tk.Misc]:
    holder = ttk.Frame(parent)
    widget = build(holder)
    ybar = ttk.Scrollbar(holder, orient="vertical", command=widget.yview, style="Dark.Vertical.TScrollbar")
    xbar = ttk.Scrollbar(holder, orient="horizontal", command=widget.xview, style="Dark.Horizontal.TScrollbar")
    widget.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
    widget.grid(row=0, column=0, sticky="nsew")
    ybar.grid(row=0, column=1, sticky="ns")
    xbar.grid(row=1, column=0, sticky="ew")
    holder.rowconfigure(0, weight=1)
    holder.columnconfigure(0, weight=1)
    return holder, widget


class Tooltip:
    """Text that appears when the pointer rests on a widget."""

    def __init__(self, widget: tk.Misc, text: str = "") -> None:
        self.widget = widget
        self.text = text
        self.tip: tk.Toplevel | None = None
        self.job: str | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def __setitem__(self, key: str, value: str) -> None:
        self.text = value

    def __getitem__(self, key: str) -> str:
        return self.text

    def _schedule(self, _event: object = None) -> None:
        self._hide()
        if self.text:
            self.job = self.widget.after(450, self._show)

    def _show(self) -> None:
        self.job = None
        if not self.text or not self.widget.winfo_viewable():
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.attributes("-topmost", True)
        tk.Label(
            tip, text=self.text, bg="#2a2f3a", fg=TEXT, font=SMALL_FONT, justify="left",
            wraplength=440, padx=10, pady=6, relief="solid", bd=1,
        ).pack()
        x = self.widget.winfo_rootx() + 6
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        tip.wm_geometry(f"+{x}+{y}")
        self.tip = tip

    def _hide(self, _event: object = None) -> None:
        if self.job is not None:
            self.widget.after_cancel(self.job)
            self.job = None
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


class MenuEntry:
    """A menu item that is enabled, disabled, and relabelled the way a button is."""

    def __init__(self, places: list[tuple[tk.Menu, int]], prefix: str = "") -> None:
        self.places = places
        self.prefix = prefix
        menu, index = places[0]
        self.text = menu.entrycget(index, "label")[len(prefix):]

    def configure(self, state: str | None = None, text: str | None = None, **_ignored: object) -> None:
        for menu, index in self.places:
            if state is not None:
                menu.entryconfigure(index, state=state)
            if text is not None:
                menu.entryconfigure(index, label=self.prefix + (text or "—"))
        if text is not None:
            self.text = text

    config = configure

    def __setitem__(self, key: str, value: str) -> None:
        self.configure(**{key: value})

    def __getitem__(self, key: str) -> str:
        if key == "text":
            return self.text
        menu, index = self.places[0]
        return str(menu.entrycget(index, key))


class Flow(ttk.Frame):
    """Children laid out left to right, wrapping onto more rows when the frame is narrow."""

    def __init__(self, parent: tk.Misc, gap: int = 6, row_gap: int = 4) -> None:
        super().__init__(parent, width=200, height=30)
        self.items: list[tuple[tk.Misc, int]] = []
        self.gap = gap
        self.row_gap = row_gap
        self._job: str | None = None
        self.bind("<Configure>", lambda _event: self.relayout_soon())

    def add(self, widget: tk.Misc, space: int = 0) -> tk.Misc:
        self.items.append((widget, space))
        widget.bind("<Configure>", lambda _event: self.relayout_soon(), add="+")
        self.relayout_soon()
        return widget

    def relayout_soon(self) -> None:
        if self._job is None:
            self._job = self.after_idle(self.relayout)

    def relayout(self) -> None:
        self._job = None
        width = max(self.winfo_width(), 200)
        rows: list[list[tuple[tk.Misc, int, int, int]]] = [[]]
        x = 0
        for widget, space in self.items:
            w, h = widget.winfo_reqwidth(), widget.winfo_reqheight()
            lead = self.gap + space if x else 0
            if x and x + lead + w > width:
                rows.append([])
                x, lead = 0, 0
            rows[-1].append((widget, x + lead, w, h))
            x += lead + w
        y = 0
        for row in rows:
            tall = max((h for _w, _x, _width, h in row), default=0)
            for widget, left, _width, h in row:
                widget.place(x=left, y=y + (tall - h) // 2)
            y += tall + self.row_gap
        height = max(1, y - self.row_gap)
        if int(self.cget("height")) != height:
            self.configure(height=height)


class NeckDock(ttk.Frame):
    """The guitar fretboard and the cello neck. They stay put while the page scrolls.

    When the pictures are taller than the window, the wheel over them moves the pictures.
    """

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        self.canvas = tk.Canvas(self, bg=INK, highlightthickness=0, bd=0, width=10, height=10)
        self.canvas.pack(fill="both", expand=True)
        self.inner = ttk.Frame(self.canvas)
        self.inner.dock = self
        self.window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self._width = 0
        self._fitting = False
        self.inner.bind("<Configure>", lambda _event: self.fit())
        self.canvas.bind("<Configure>", lambda _event: self.fit())

    def fit(self) -> None:
        if self._fitting:
            return
        self._fitting = True
        try:
            self.inner.update_idletasks()
            width = self.inner.winfo_reqwidth()
            height = self.inner.winfo_reqheight()
            if width < 2:
                return
            if width != self._width:
                self._width = width
                self.canvas.configure(width=width)
                self.canvas.itemconfigure(self.window, width=width)
            view = max(self.canvas.winfo_height(), 1)
            self.canvas.configure(scrollregion=(0, 0, width, max(height, view)))
        finally:
            self._fitting = False

    def scroll(self, units: int) -> None:
        if self.inner.winfo_reqheight() > self.canvas.winfo_height() + 1:
            self.canvas.yview_scroll(units, "units")


class ScrollArea(ttk.Frame):
    """Fills the space it is given, and scrolls when what is inside is taller."""

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        self.canvas = tk.Canvas(self, bg=INK, highlightthickness=0, bd=0, width=200, height=200)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview, style="Dark.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.inner = ttk.Frame(self.canvas)
        self.item = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.showing = False
        self._size = (0, 0)
        self.before_fit = None
        self.canvas.bind("<Configure>", lambda _event: self.fit())
        self._poll()

    def _poll(self) -> None:
        self.fit()
        self.after(200, self._poll)

    def fit(self) -> None:
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if width < 2:
            return
        if self.before_fit is not None:
            self.before_fit(height)
            self.inner.update_idletasks()
        need = self.inner.winfo_reqheight()
        tall = need > height + 1
        if tall != self.showing:
            self.showing = tall
            if tall:
                self.bar.grid(row=0, column=1, sticky="ns", padx=(4, 0))
            else:
                self.bar.grid_remove()
                self.canvas.yview_moveto(0)
        size = (width, max(height, need))
        if size != self._size:
            self._size = size
            self.canvas.itemconfigure(self.item, width=size[0], height=size[1])
            self.canvas.configure(scrollregion=(0, 0, size[0], size[1]))

    def contains(self, widget: tk.Misc | None) -> bool:
        return widget is not None and str(widget).startswith(str(self.canvas))

    def scroll(self, units: int) -> None:
        if self.showing:
            self.canvas.yview_scroll(units, "units")


class Finder:
    def __init__(self) -> None:
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MidiTool.DrumFinder")
        except Exception:
            pass
        self.root = tk.Tk()
        self.root.report_callback_exception = self.on_error
        threading.excepthook = lambda args: log_error(args.exc_type, args.exc_value, args.exc_traceback)
        self.root.title("Drum MIDI finder")
        if ICON.is_file():
            self.root.iconbitmap(default=str(ICON))
        self.settings = load_settings()
        raw_theme = str(self.settings.get("theme") or "Ink")
        self.theme_name = install_theme(raw_theme, theme.saved_overrides(self.settings, raw_theme))
        self.theme_var = tk.StringVar(value=self.theme_name)
        self.root.geometry(start_geometry(self.settings.get("geometry", "")))
        self.root.minsize(860, 520)
        self.root.configure(bg=INK)
        apply_theme(self.root)
        dark_titlebar(self.root, page_is_dark())
        self.root.bind_all("<Key-space>", self.on_space)
        self.root.bind_all("<Delete>", self.on_delete_key)
        self.root.bind_all("<Left>", self.on_arrow)
        self.root.bind_all("<Right>", self.on_arrow)
        self.hits: list[Hit] = []
        self.songs: list[dict] = []
        self.catalog: dict = {}
        self.busy = False
        self.view: dict | None = None
        self.playing: dict | None = None
        self.preparing = False
        self.play_token = 0
        self.selection: tuple[int, int] | None = None
        self.loop_on = tk.BooleanVar(value=False)
        self.bpm_text = tk.StringVar(self.root, value="")
        self.show_roll = tk.BooleanVar(self.root, value=True)
        self.roll_source = tk.StringVar(self.root, value="midi")
        self.roll_refs: tuple | None = None
        self.roll_place: float | None = None  # where the rolls were scrolled to while nothing is playing
        self.roll_tab_key: tuple | None = None
        self.roll_tabs: dict[int, dict] = {}
        self.tab_roll_refs: tuple | None = None
        self.tab_roll_keys: dict[str, tuple | None] = {}  # what each lane shows, so it is only drawn again when that changes
        self.tab_roll_choices: dict[str, tuple | None] = {}  # what each lane's part picker offers
        self.tab_parts: dict[tuple[int, int], dict] = {}
        self.pending_hold = False
        self.songsterr_token = 0
        self.songsterr_search = ""
        self.link_tab: songsterr.Tab | None = None
        self.songsterr_queue: queue.Queue[tuple[int, songsterr.Tab | None, str]] = queue.Queue()
        self.worker_calls: queue.Queue[Callable[[], None]] = queue.Queue()
        self.tab: songsterr.Tab | None = None
        self.show_tab_parts = tk.BooleanVar(value=True)
        self.undo_stack: list[dict] = []
        self.redo_stack: list[dict] = []
        self.pedal = PedalMachine()
        self.pedal_window: PedalWindow | None = None
        self.pending_pedal = False
        self.loop_start = tk.StringVar()
        self.loop_bars = tk.StringVar()
        self._selecting = False
        self.rendered_generation: int | None = None
        self.rendered_hear: tuple | None = None  # what was mixed into the rendered audio besides the drums
        self.render_hear: tuple | None = None
        self.hear_with = ""
        self.sessions: dict[str, dict] = {}
        clear_previews()
        self.device_open = False
        self.pending_start: tuple[int, str, tuple[int, int] | None] | None = None
        self.cover_token = 0
        self.cover_photo: tk.PhotoImage | None = None
        self.cover_queue: queue.Queue[tuple[int, tuple[Path, str] | None]] = queue.Queue()
        self.after_id: str | None = None
        self._loading = False
        self.starts: dict[str, tk.StringVar] = {}
        self.lengths: dict[str, tk.StringVar] = {}
        self.source_files: list[Path] = []
        self.file_by_iid: dict[str, Path] = {}
        self.scan_queue: queue.Queue[tuple[str, list[Path]]] = queue.Queue()
        self.scanning = False
        self.dirty = False
        self.text_scale = tk.IntVar(value=int(round(float(self.settings.get("textScale", 1.0)) * 100)))
        self._applied_scale: int | None = None
        self._scale_job: str | None = None
        favs = self.settings.get("favoriteArtists") or []
        self.favorite_artists = {artist_key(name) for name in favs if isinstance(name, str)}
        self.song_search = tk.StringVar(self.root, value="")
        self._song_search_job: str | None = None
        self.build_menus()

        outer = ttk.Frame(self.root, padding=(10, 6, 10, 4))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)

        top = ttk.Frame(outer)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        top.columnconfigure(0, weight=1)
        bar = Flow(top, gap=4)
        bar.grid(row=0, column=0, sticky="ew")
        for label, menu in (
            ("File", self.file_menu),
            ("Edit", self.edit_menu),
            ("View", self.view_menu),
            ("Songsterr", self.songsterr_menu),
            ("Help", self.help_menu),
        ):
            bar.add(ttk.Menubutton(bar, text=label, menu=menu, style="Menu.TMenubutton"))

        def tool(text: str, command, accent: bool = False, space: int = 0, tip: str = "") -> ttk.Button:
            # No focus on click, or Space would press the button and also play or pause.
            button = ttk.Button(
                bar, text=text, command=command, style="SmallAccent.TButton" if accent else "Small.TButton", takefocus=False
            )
            bar.add(button, space)
            if tip:
                Tooltip(button, tip)
            return button

        self.play_all = tool("▶  Play", lambda: self.play("all"), accent=True, space=16, tip="Play the song from the selected bar. Space plays and pauses.")
        self.pause_button = tool("Pause", self.on_pause_button)
        tool("Stop", self.on_stop)
        bars_button = self.bars_button = ttk.Menubutton(bar, text="Selected bars  ▾", menu=self.bars_menu, style="Menu.TMenubutton")
        bar.add(bars_button, 12)
        Tooltip(bars_button, "Make the selected bars a pedal part, or delete or blank them. A fill uses the last selected bar.")
        tool("Pedal rehearsal", self.open_pedal, space=12, tip="Practise the RC-10R footswitch along with this song.")

        sizer = ttk.Frame(top)
        sizer.grid(row=0, column=1, sticky="ne", padx=(12, 0), pady=(4, 0))
        ttk.Label(sizer, text="Text size", style="Section.TLabel").pack(side="left")
        ttk.Scale(
            sizer,
            from_=TEXT_SCALES[0],
            to=TEXT_SCALES[1],
            orient="horizontal",
            length=110,
            variable=self.text_scale,
            command=lambda _value: self.on_text_scale(),
        ).pack(side="left", padx=(8, 6))
        self.scale_label = ttk.Label(sizer, text="", style="Section.TLabel", width=5)
        self.scale_label.pack(side="left")

        self.body = body = tk.PanedWindow(outer, orient=tk.HORIZONTAL, bg=LINE, sashwidth=6, sashrelief=tk.FLAT, bd=0, opaqueresize=True)
        body.grid(row=1, column=0, sticky="nsew")

        left = ttk.Frame(body, padding=(0, 0, 8, 0))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        tabs = ttk.Notebook(left)
        tabs.grid(row=0, column=0, sticky="nsew")
        self.left_tabs = tabs
        songs = ttk.Frame(tabs, padding=(0, 6, 0, 0))
        songs.rowconfigure(1, weight=1)
        songs.columnconfigure(0, weight=1)
        head = ttk.Frame(songs)
        head.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        head.columnconfigure(0, weight=1)
        self.saved_label = ttk.Label(head, text="", style="Section.TLabel")
        self.saved_label.grid(row=0, column=0, sticky="w")
        Tooltip(self.saved_label, "White songs are in the song list with saved ranges. Grey ones are MIDI files in your source folder; click one to parse it. Click ★ / ☆ on an artist to pin favorites at the top.")
        self.song_search_entry = ttk.Entry(head, textvariable=self.song_search)
        self.song_search_entry.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        Tooltip(self.song_search_entry, "Find a song by title or artist without scrolling the whole list.")
        self.song_search.trace_add("write", lambda *_args: self.schedule_song_search())
        song_actions = ttk.Frame(head)
        song_actions.grid(row=2, column=0, sticky="w", pady=(4, 0))
        self.expand_songs = ttk.Button(
            song_actions, text="Expand all", style="Small.TButton", command=self.expand_song_artists, takefocus=False
        )
        self.expand_songs.pack(side="left")
        Tooltip(self.expand_songs, "Open every artist group so all songs show.")
        self.collapse_songs = ttk.Button(
            song_actions, text="Collapse all", style="Small.TButton", command=self.collapse_song_artists, takefocus=False
        )
        self.collapse_songs.pack(side="left", padx=(6, 0))
        Tooltip(self.collapse_songs, "Close every artist group to the artist names only.")
        saved_holder, self.saved_list = scroll_around(songs, lambda parent: styled_tree(parent))
        saved_holder.grid(row=1, column=0, sticky="nsew")
        self.saved_list.bind("<<TreeviewSelect>>", self.on_saved)
        self.saved_list.bind("<Button-1>", self.on_song_tree_press, add="+")
        tabs.add(songs, text="Songs")

        find = ttk.Frame(tabs, padding=(0, 6, 0, 0))
        find.columnconfigure(0, weight=1)
        find.rowconfigure(6, weight=1)
        ttk.Label(find, text="Artist", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.artist = ttk.Entry(find)
        self.artist.grid(row=1, column=0, sticky="ew", pady=(2, 6))
        self.artist_names: list[str] = []
        self.popular_songs: list[tuple[str, str]] = []
        artist_tip = Tooltip(
            self.artist,
            "Songsterr's most played artists. Type a few letters, then click a name or press Enter.",
        )
        self.artist_complete = FieldComplete(
            self.artist, lambda: songsterr.artist_matches(self.artist_names, self.artist.get()), self.on_search, tip=artist_tip
        )
        ttk.Label(find, text="Song title", style="Section.TLabel").grid(row=2, column=0, sticky="w")
        self.title = ttk.Entry(find)
        self.title.grid(row=3, column=0, sticky="ew", pady=(2, 6))
        title_tip = Tooltip(
            self.title,
            "Songsterr's most played songs. With an artist filled in, only that artist's songs are offered.",
        )
        self.title_complete = FieldComplete(
            self.title,
            lambda: songsterr.song_matches(self.popular_songs, self.title.get(), self.artist.get()),
            self.on_search,
            self.pick_song,
            title_tip,
        )
        self.use_midifind = tk.BooleanVar(value=True)
        self.use_midiworld = tk.BooleanVar(value=True)
        sites = ttk.Frame(find)
        sites.grid(row=4, column=0, sticky="w")
        self.use_songsterr = tk.BooleanVar(value=True)
        songsterr_box = ttk.Checkbutton(sites, text="Songsterr", variable=self.use_songsterr)
        songsterr_box.grid(row=0, column=0, sticky="w")
        self.songsterr_kind = tk.StringVar(value=SONGSTERR_SEARCH_KINDS[0][0])
        self.songsterr_kind_box = ttk.Combobox(
            sites, textvariable=self.songsterr_kind, state="readonly", width=11, style="Flat.TCombobox",
            values=[label for label, _kind in SONGSTERR_SEARCH_KINDS],
        )
        self.songsterr_kind_box.grid(row=0, column=1, sticky="w", padx=(6, 0))
        Tooltip(
            self.songsterr_kind_box,
            "Which Songsterr tabs to list. Guitar and bass tabs are for learning those parts. The MIDI is still built "
            "from the song's drums, so songs with drums come first and the ones without are marked NO DRUMS.",
        )
        ttk.Checkbutton(sites, text="MIDIfind", variable=self.use_midifind).grid(row=1, column=0, sticky="w", pady=(2, 0))
        ttk.Checkbutton(sites, text="MIDIWORLD", variable=self.use_midiworld).grid(row=1, column=1, sticky="w", padx=(10, 0), pady=(2, 0))
        Tooltip(songsterr_box, "Search Songsterr's tabs for any song. Downloading one turns its drum tab into a MIDI, with its guitar, bass and vocal kept.")
        self.search_button = ttk.Button(find, text="Search", style="Accent.TButton", command=self.on_search)
        self.search_button.grid(row=5, column=0, sticky="ew", pady=6)
        result_holder, self.results = scroll_around(find, lambda parent: styled_list(parent))
        self.results.configure(width=24)
        result_holder.grid(row=6, column=0, sticky="nsew")
        self.results.bind("<<ListboxSelect>>", lambda _event: self.refresh_buttons())
        self.download_button = ttk.Button(find, text="Download and parse", command=self.on_download)
        self.download_button.grid(row=7, column=0, sticky="ew", pady=(6, 0))
        tabs.add(find, text="Find online")

        cover = ttk.Frame(left)
        cover.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self.cover_holder = tk.Frame(cover, width=COVER_SIZE, height=COVER_SIZE, bg=FIELD, highlightthickness=1, highlightbackground=LINE)
        self.cover_holder.pack_propagate(False)
        self.cover_holder.pack(side="left")
        self.cover_label = tk.Label(self.cover_holder, bg=FIELD, fg=MUTED, font=SMALL_FONT, text="")
        self.cover_label.pack(fill="both", expand=True)
        self.album_caption = ttk.Label(cover, text="", style="Muted.TLabel", wraplength=140, justify="left")
        self.album_caption.pack(side="left", padx=(10, 0))

        self.right_area = ScrollArea(body)
        right = self.right_area.inner
        right.configure(padding=(10, 0, 4, 0))
        body.add(left, minsize=200, width=260, stretch="never")
        body.add(self.right_area, minsize=520, stretch="always")
        right.columnconfigure(0, weight=1)
        # The necks sit beside the page, not inside it, so scrolling the song leaves them where they are.
        self.neck_dock = NeckDock(self.right_area)
        self.neck_dock.grid(row=0, column=2, sticky="ns", padx=(12, 0))
        self.neck_dock.grid_remove()
        self.neck_column = self.neck_dock.inner
        self.guitarboard = tab_roll.GuitarBoard(self.neck_column)
        self.guitarboard.grid(row=0, column=0, sticky="n")
        self.guitarboard.grid_remove()
        self.bassboard = tab_roll.BassBoard(self.neck_column)
        self.bassboard.grid(row=1, column=0, sticky="n", pady=(10, 0))
        self.bassboard.grid_remove()
        self.fingerboard = tab_roll.Fingerboard(self.neck_column)
        self.fingerboard.grid(row=2, column=0, sticky="n", pady=(10, 0))
        self.fingerboard.grid_remove()
        self.heading = ttk.Label(right, text="Pick a song", style="Song.TLabel")
        self.heading.grid(row=0, column=0, sticky="w")
        self.meta = ttk.Label(right, text="", style="Muted.TLabel")
        self.meta.grid(row=1, column=0, sticky="w")
        info = ttk.Frame(right)
        info.grid(row=2, column=0, sticky="ew", pady=(2, 6))
        info.columnconfigure(0, weight=1)
        self.tab_info = ttk.Label(info, text="Songsterr: pick a song.", style="Muted.TLabel", justify="left")
        self.tab_info.grid(row=0, column=0, sticky="w")
        self.tab_tip = Tooltip(self.tab_info)
        info.bind(
            "<Configure>",
            lambda event: self.tab_info.configure(wraplength=max(240, event.width - 24)),
        )
        # Line-up arrows just above the chart, so the tab can be nudged one
        # bar at a time without opening the Songsterr menu.
        # It wraps onto a second line when the chart area is narrow.
        shift_row = Flow(info, gap=0)
        shift_row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.chart_shift_down = ttk.Button(shift_row, text="◀", width=3, command=lambda: self.on_shift(-1), state="disabled")
        shift_row.add(self.chart_shift_down)
        # Play and pause sit between the arrows. It says Play or Pause in words, because a ▶ here
        # would look the same as the right arrow.
        self.chart_play = ttk.Button(shift_row, text="Play", width=7, command=self.toggle_play, state="disabled")
        shift_row.add(self.chart_play, 4)
        self.chart_shift_up = ttk.Button(shift_row, text="▶", width=3, command=lambda: self.on_shift(1), state="disabled")
        shift_row.add(self.chart_shift_up, 4)
        # The loop controls sit with the line-up arrows, so the chart's controls are in one place.
        # The line-up text goes last because its length changes.
        loop = ttk.Frame(shift_row)
        shift_row.add(loop, 14)
        ttk.Checkbutton(loop, text="Loop", variable=self.loop_on, command=self.on_loop_toggle, takefocus=False).pack(side="left")
        self.loop_start_entry = ttk.Entry(loop, textvariable=self.loop_start, width=4)
        self.loop_start_entry.pack(side="left", padx=(6, 0))
        ttk.Label(loop, text="×", style="Muted.TLabel").pack(side="left", padx=4)
        self.loop_bars_entry = ttk.Entry(loop, textvariable=self.loop_bars, width=3)
        self.loop_bars_entry.pack(side="left")
        Tooltip(loop, "Loop from a bar, for a number of bars. Drag on the bars to pick them. Left and Right move the loop; Shift resizes it.")
        # Playback speed is set as a tempo: type a BPM, or step it with − and +.
        speed = ttk.Frame(shift_row)
        shift_row.add(speed, 14)
        ttk.Label(speed, text="BPM", style="Muted.TLabel").pack(side="left")
        self.bpm_down = ttk.Button(speed, text="−", width=2, command=lambda: self.nudge_bpm(-1), state="disabled")
        self.bpm_down.pack(side="left", padx=(6, 0))
        self.bpm_entry = ttk.Entry(speed, textvariable=self.bpm_text, width=5, justify="center", state="disabled")
        self.bpm_entry.pack(side="left", padx=2)
        self.bpm_up = ttk.Button(speed, text="+", width=2, command=lambda: self.nudge_bpm(1), state="disabled")
        self.bpm_up.pack(side="left")
        self.bpm_reset = ttk.Button(speed, text="Reset", width=5, command=self.reset_bpm, state="disabled")
        self.bpm_reset.pack(side="left", padx=(6, 0))
        self.speed_presets: dict[float, ttk.Button] = {}
        for share in SPEED_PRESETS:
            button = ttk.Button(
                speed, text=f"{round(share * 100)}%", style="Small.TButton", width=4, takefocus=False,
                command=lambda share=share: self.set_speed(share), state="disabled",
            )
            button.pack(side="left", padx=(6, 0) if share == SPEED_PRESETS[0] else (2, 0))
            self.speed_presets[share] = button
        self.bpm_note = ttk.Label(speed, text="", style="Muted.TLabel")
        self.bpm_note.pack(side="left", padx=(6, 0))
        Tooltip(
            speed,
            f"Playback tempo. Type a BPM and press Enter, or use − and +. − and + stop playback so the "
            f"change is instant; press Play to hear it. The drums keep their pitch. "
            f"The range is {round(MIN_SPEED * 100)}%–{round(MAX_SPEED * 100)}% of the song's tempo. "
            "The 90%, 75%, 50% and 25% buttons set a practice speed in one click.",
        )
        self.bpm_entry.bind("<Return>", self.on_bpm_entered)
        self.bpm_entry.bind("<FocusOut>", self.on_bpm_entered)
        self.chart_shift_label = ttk.Label(shift_row, text="Songsterr line-up", style="Muted.TLabel")
        shift_row.add(self.chart_shift_label, 14)
        Tooltip(self.chart_play, "Play or pause the drums. Space does the same.")
        Tooltip(self.chart_shift_down, "Move the Songsterr tab one bar earlier")
        Tooltip(self.chart_shift_up, "Move the Songsterr tab one bar later")
        for entry in (self.loop_start_entry, self.loop_bars_entry):
            entry.bind("<FocusOut>", self.on_loop_fields)
            entry.bind("<Return>", self.on_loop_fields)
        # The chart is tall enough to read, but not taller than CHART_MAX. Spare room below it stays empty.
        self.chart_holder = ttk.Frame(right, height=CHART_MAX)
        self.chart_holder.grid(row=3, column=0, sticky="ew", pady=(0, 6))
        self.chart_holder.grid_propagate(False)
        self.chart = SectionChart(self.chart_holder)
        self.chart.on_zoom_changed = self.refresh_zoom
        self.chart.on_bar_click = self.on_bar_click
        self.chart.on_bars_chosen = self.on_bars_chosen
        self.chart.on_bars_inserted = self.on_bars_inserted
        self.chart.on_deselect = self.clear_selection
        self.chart.on_bar_double = self.on_bar_double
        self.chart.place(x=0, y=0, relwidth=1, relheight=1)
        self.right_area.before_fit = self.fit_chart

        self.roll = drum_roll.DrumRoll(right, self.show_roll, self.roll_source, on_change=self.on_roll_switch)
        self.roll.grid(row=4, column=0, sticky="ew", pady=(0, 8))
        self.roll.clock = self.roll_clock
        self.roll.on_pan = self.move_roll
        self.tab_roll = tab_roll.TabRolls(
            right, on_change=self.on_tab_roll_switch, on_wheel=self.roll.zoom, on_hear=self.on_hear_changed,
            on_pan=self.move_roll, board=self.fingerboard, guitar=self.guitarboard, bass=self.bassboard,
        )
        self.tab_roll.grid(row=5, column=0, sticky="ew", pady=(0, 4))
        # The drum roll's frame moves the part lanes too, so they never drift apart.
        self.roll.followers.append(self.tab_roll.show)
        self.roll.on_zoom = self.tab_roll.set_window
        lower = ttk.Frame(right)
        lower.grid(row=6, column=0, sticky="ew")
        lower.columnconfigure(1, weight=1)
        header = ttk.Frame(lower)
        header.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        ranges_label = ttk.Label(header, text="Rhythm Converter ranges", style="Section.TLabel")
        ranges_label.pack(side="left")
        self.summary = Tooltip(ranges_label)
        self.kit_value = ttk.Label(header, text="", style="Kit.TLabel")
        self.kit_value.pack(side="left", padx=(14, 0))
        self.kit_reason = Tooltip(self.kit_value)
        ranges = ttk.Frame(lower)
        ranges.grid(row=1, column=0, sticky="nw")
        self.range_entries: list[ttk.Entry] = []
        for index, (key, label, _fill) in enumerate(DIVISIONS):
            row = index % 3
            base = 0 if index < 3 else 7
            family = {"pattern1Fill": "pattern1", "pattern2Fill": "pattern2"}.get(key, key)
            swatch_color = "#f3f1eb" if key.endswith("Fill") else ROLE[family]
            tk.Label(ranges, text="  ", bg=swatch_color, width=2).grid(
                row=row, column=base, sticky="w", pady=2, padx=(0 if base == 0 else 20, 6)
            )
            ttk.Label(ranges, text=label, width=12).grid(row=row, column=base + 1, sticky="w")
            start = tk.StringVar()
            length = tk.StringVar()
            self.starts[key] = start
            self.lengths[key] = length
            start_entry = ttk.Entry(ranges, textvariable=start, width=5)
            length_entry = ttk.Entry(ranges, textvariable=length, width=5)
            start_entry.grid(row=row, column=base + 2, sticky="w", padx=(2, 4))
            ttk.Label(ranges, text="×", style="Muted.TLabel").grid(row=row, column=base + 3, sticky="w")
            length_entry.grid(row=row, column=base + 4, sticky="w", padx=(4, 4))
            for entry in (start_entry, length_entry):
                entry.bind("<FocusOut>", self.on_ranges)
                entry.bind("<Return>", self.on_ranges)
                self.range_entries.append(entry)
            ttk.Button(ranges, text="▶", style="Small.TButton", width=2, command=lambda key=key: self.play(key)).grid(
                row=row, column=base + 5, sticky="w"
            )
        actions = ttk.Frame(lower)
        actions.grid(row=1, column=2, sticky="ne", padx=(16, 0))
        self.export_button = ttk.Button(actions, text="Save MIDI…", style="Accent.TButton", command=self.open_export)
        self.export_button.pack(fill="x")
        Tooltip(self.export_button, "Write a type 0 drum MIDI with your edits for Rhythm Converter (Ctrl+S).")
        self.add_button = ttk.Button(actions, text="Add to song list…", command=self.on_add)
        self.add_button.pack(fill="x", pady=(4, 0))
        Tooltip(self.add_button, "Save these ranges in the song list.")
        self.copy_button = ttk.Button(actions, text="Copy ranges", command=self.copy_ranges)
        self.copy_button.pack(fill="x", pady=(4, 0))

        self.status = ttk.Label(outer, text="", style="Muted.TLabel")
        self.status.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        outer.bind("<Configure>", lambda event: self.status.configure(wraplength=max(400, event.width - 30)), add="+")
        self.root.bind_all("<MouseWheel>", self.on_wheel, add="+")
        self.root.bind_all("<Shift-MouseWheel>", self.on_zoom_wheel, add="+")
        self.root.bind_all("<Control-MouseWheel>", self.on_zoom_wheel, add="+")
        for widget in (self.saved_list, self.results, self.chart.canvas):
            widget.bind("<MouseWheel>", self.on_wheel)
            widget.bind("<Shift-MouseWheel>", self.on_zoom_wheel)
            widget.bind("<Control-MouseWheel>", self.on_zoom_wheel)
        self.root.after(100, self.poll_covers)
        self.root.protocol("WM_DELETE_WINDOW", self.on_quit)
        self.source_files = scan_midi(self.source_folder()) if self.source_folder().is_dir() else []
        self.root.after(SCAN_MS, self.poll_sources)
        self.on_text_scale()
        self.chart.set_scale(self.text_scale.get() / 100)
        self.reload_songs()
        self.refresh_buttons()
        self.refresh_transport()
        threading.Thread(target=self.load_popular, daemon=True).start()
        first = next(iter(self.song_iids.values()), None)
        if first:
            self.saved_list.selection_set(first)
            self.saved_list.focus(first)
            self.saved_list.see(first)
            self.on_saved()

    def load_popular(self) -> None:
        """Songsterr's most played artists and the songs they came from. Cached after the first download."""
        try:
            artists, songs = songsterr.popular_catalog_cached(SONGSTERR_CACHE)
        except OSError:
            artists, songs = [], []
        except Exception as exc:
            log_error(type(exc), exc, exc.__traceback__)
            artists, songs = [], []
        self.from_worker(lambda: self.show_popular(artists, songs))

    def show_popular(self, artists: list[str], songs: list[tuple[str, str]]) -> None:
        self.artist_names = artists
        self.popular_songs = songs
        self.artist_complete.refresh()
        self.title_complete.refresh()

    def pick_song(self, label: str) -> str:
        """A song choice fills the title, and the artist when the label names one."""
        title, _mark, artist = label.partition("  ·  ")
        if artist:
            self.artist_complete.filling = True
            self.artist.delete(0, "end")
            self.artist.insert(0, artist)
            self.artist_complete.filling = False
        return title

    def songsterr_search_kind(self) -> str:
        """The kind of Songsterr tab to list: drums, guitar or bass."""
        label = self.songsterr_kind.get()
        return next((kind for text, kind in SONGSTERR_SEARCH_KINDS if text == label), "drums")

    def chosen_sites(self) -> list[str]:
        sites = []
        if self.use_midifind.get():
            sites.append("MIDIfind")
        if self.use_midiworld.get():
            sites.append("MIDIWORLD")
        if self.use_songsterr.get():
            sites.append("Songsterr")
        return sites

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.refresh_buttons()

    def refresh_buttons(self) -> None:
        state = "disabled" if self.busy else "normal"
        self.search_button["state"] = state
        selected = bool(self.results.curselection()) and not self.busy
        self.download_button["state"] = "normal" if selected else "disabled"
        editable = bool(self.view and self.view["editable"] and not self.busy)
        self.add_button["state"] = "normal" if editable else "disabled"
        for entry in self.range_entries:
            entry.configure(state="normal" if editable else "disabled")

    def set_status(self, text: str) -> None:
        self.status["text"] = text

    def on_error(self, exc_type: type[BaseException], exc: BaseException, tb: object) -> None:
        log_error(exc_type, exc, tb)
        if hasattr(self, "status"):
            self.set_status(f"Something went wrong ({exc_type.__name__}: {exc}). Details are in {ERROR_LOG}.")

    def reload_songs(self) -> None:
        try:
            catalog = load_catalog(chart.ensure_song_list())
            songs = list(catalog["songs"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # Keep what was shown and never write over the file the user can still fix.
            message = f"The song list {chart.MAP_PATH} could not be read: {exc}"
            self.root.after_idle(lambda: self.set_status(message))
            if self.catalog:
                return
            catalog = {**chart.BLANK_LIST, "songs": []}
            songs = []
        self.catalog = catalog
        self.songs = songs
        self.fill_song_tree()

    def schedule_song_search(self) -> None:
        """Rebuild the song list shortly after typing, so each keystroke is not a full redraw."""
        if self._song_search_job is not None:
            self.root.after_cancel(self._song_search_job)
        self._song_search_job = self.root.after(120, self._run_song_search)

    def _run_song_search(self) -> None:
        self._song_search_job = None
        self.fill_song_tree()

    def on_song_tree_press(self, event: tk.Event) -> str | None:
        """A click on ★ / ☆ pins or unpins that artist at the top of the list."""
        tree = self.saved_list
        row = tree.identify_row(event.y)
        if not row.startswith("artist:"):
            return None
        bbox = tree.bbox(row)
        if not bbox:
            return None
        # The star sits at the end of the row label, just after the artist's name.
        text = tree.item(row, "text")
        if not text.endswith((STAR_ON, STAR_OFF)):
            return None
        y = bbox[1] + bbox[3] // 2
        text_left = next((x for x in range(bbox[0], bbox[0] + 80) if tree.identify_element(x, y) == "text"), None)
        if text_left is None:
            return None
        font = _FONTS[UI_FONT]
        if event.x < text_left + font.measure(text[:-1]) - 4 or event.x > text_left + font.measure(text) + 6:
            return None
        self.toggle_favorite_artist(row)
        return "break"

    def artist_key_from_iid(self, iid: str) -> str:
        raw = iid[len("artist:") :]
        return "" if raw == "other" else raw

    def toggle_favorite_artist(self, iid: str) -> None:
        key = self.artist_key_from_iid(iid)
        if key in self.favorite_artists:
            self.favorite_artists.discard(key)
        else:
            self.favorite_artists.add(key)
        self.settings["favoriteArtists"] = sorted(self.favorite_artists)
        try:
            save_settings(self.settings)
        except OSError as exc:
            self.set_status(f"Could not save favorites: {exc}")
        self.fill_song_tree()

    def fill_song_tree(self) -> None:
        """Draw artists and songs: favorites first, then A–Z, optionally filtered by the search box."""
        tree = self.saved_list
        children = tree.get_children("")
        # Artists start closed. What was opened by hand stays open when the list is drawn again,
        # but groups a search opened are closed once the search is cleared.
        was_searching = getattr(self, "_song_tree_searched", False)
        opened_artists = (
            set() if was_searching else {iid for iid in children if iid.startswith("artist:") and tree.item(iid, "open")}
        )
        self._song_tree_searched = bool(self.song_search.get().strip())
        opened_lists = {iid for iid in children if iid.startswith("list:") and tree.item(iid, "open")}
        selected = tree.selection()
        if children:
            tree.delete(*children)
        self.song_by_iid = {}
        self.song_iids = {}
        self.file_by_iid = {}
        root = chart.drum_root(self.catalog)
        saved_paths = [root / song["file"] for song in self.songs]
        known = {artist_key(song["artist"]): song["artist"] for song in self.songs}
        groups: dict[str, list[tuple[str, str, object]]] = {}
        names: dict[str, str] = {}

        def group(artist: str) -> list:
            key = artist_key(artist) or artist.casefold()
            names.setdefault(key, artist)
            return groups.setdefault(key, [])

        for song in self.songs:
            group(song["artist"]).append(("song", song["title"], song))
        extra = 0
        folder = self.source_folder()
        for path in self.source_files:
            if any(same_file(path, saved) for saved in saved_paths):
                continue
            _artist, title = guess_artist_title(path)
            group(source_artist(path, folder, known)).append(("file", title or path.stem, path))
            extra += 1

        query = self.song_search.get().strip().casefold()
        shown = 0

        def artist_sort(key: str) -> tuple:
            return (0 if key in self.favorite_artists else 1, names[key].casefold())

        # Named lists come first. A song in a list also stays under its artist.
        lists: dict[str, list[dict]] = {}
        for song in self.songs:
            for name in song.get("lists") or []:
                if isinstance(name, str) and name.strip():
                    lists.setdefault(name.strip(), []).append(song)
        for name in sorted(lists, key=str.casefold):
            members = sorted(lists[name], key=lambda song: (song["artist"].casefold(), song["title"].casefold()))
            if query and query not in name.casefold():
                members = [
                    song for song in members if query in song["artist"].casefold() or query in song["title"].casefold()
                ]
                if not members:
                    continue
            list_iid = f"list:{name}"
            parent = tree.insert(
                "", "end", iid=list_iid, text=f"{LIST_MARK}  {name}  ({len(members)})",
                open=True if query else list_iid in opened_lists,
            )
            for song in members:
                song_iid = tree.insert(parent, "end", iid=f"list:{name}:{song['id']}", text=f"{song['artist']}  -  {song['title']}")
                self.song_by_iid[song_iid] = song

        for key in sorted(groups, key=artist_sort):
            # Titles A–Z under each artist; a saved song wins a tie with a grey source file of the same name.
            entries = sorted(groups[key], key=lambda entry: (entry[1].casefold(), entry[0] != "song"))
            artist_name = names[key]
            if query:
                artist_hit = query in artist_name.casefold()
                if not artist_hit:
                    entries = [entry for entry in entries if query in entry[1].casefold()]
                if not entries:
                    continue
            iid = f"artist:{key or 'other'}"
            star = STAR_ON if key in self.favorite_artists else STAR_OFF
            # While searching, open matches so the song is visible without an extra click.
            opened = True if query else iid in opened_artists
            parent = tree.insert("", "end", iid=iid, text=f"{artist_name}  {star}", open=opened)
            titles = [text.casefold() for _kind, text, _item in entries]
            for kind, text, item in entries:
                if kind == "song":
                    song_iid = tree.insert(parent, "end", iid=f"song:{item['id']}", text=text)
                    self.song_by_iid[song_iid] = item
                    self.song_iids[item["id"]] = song_iid
                    shown += 1
                    continue
                file_iid = "file:" + hashlib.md5(os.path.normcase(str(item)).encode("utf-8")).hexdigest()[:16]
                label = f"{text}  ·  {item.name}" if titles.count(text.casefold()) > 1 else text
                tree.insert(parent, "end", iid=file_iid, text=label, tags=("file",))
                self.file_by_iid[file_iid] = item
                shown += 1
        tree.tag_configure("file", foreground=MUTED)
        kept = [iid for iid in selected if tree.exists(iid)]
        if kept:
            self._keep_selection = kept[0]
            tree.selection_set(kept[0])
            tree.see(kept[0])
        more = f"  ·  {extra} new" if extra else ""
        if query:
            self.saved_label["text"] = f"Songs  ·  {shown} match{more}"
        else:
            self.saved_label["text"] = f"Songs  ·  {len(self.songs)} saved{more}"
        if not groups:
            tree.insert("", "end", iid="hint:empty", text="No songs yet.", tags=("hint",))
            tree.insert("", "end", iid="hint:find", text="Use Find online to search", tags=("hint",))
            tree.insert("", "end", iid="hint:sites", text="Songsterr, MIDIfind, or MIDIWORLD.", tags=("hint",))
            tree.tag_configure("hint", foreground=MUTED)
        elif query and shown == 0:
            tree.insert("", "end", iid="hint:none", text="No songs match that search.", tags=("hint",))
            tree.tag_configure("hint", foreground=MUTED)

    def expand_song_artists(self) -> None:
        """Open every artist group in the song list."""
        tree = self.saved_list
        for iid in tree.get_children(""):
            if iid.startswith("artist:"):
                tree.item(iid, open=True)

    def collapse_song_artists(self) -> None:
        """Close every artist group so only the artist names show."""
        tree = self.saved_list
        for iid in tree.get_children(""):
            if iid.startswith("artist:"):
                tree.item(iid, open=False)

    def on_saved(self, _event: object = None) -> None:
        selected = self.saved_list.selection()
        if not selected:
            return
        if getattr(self, "_keep_selection", None) == selected[0]:
            self._keep_selection = None
            return
        self._keep_selection = None
        if selected[0].startswith("hint:"):
            self.saved_list.selection_set(())
            self.left_tabs.select(1)
            self.title.focus_set()
            return
        path = self.file_by_iid.get(selected[0])
        if path is not None:
            self.open_source(path)
            return
        song = self.song_by_iid.get(selected[0])
        if song is None:
            return
        path = chart.drum_root(self.catalog) / song["file"]
        if not path.is_file():
            self.set_status(f"Missing MIDI file: {path}")
            return
        try:
            self.show_file(
                path,
                song["artist"],
                song["title"],
                {key: list(span) for key, span in song["divisions"].items()},
                editable=False,
                summary="Saved in the song list. Type these into Rhythm Converter. Intro and the ending play once. Patterns and fills loop.",
            )
        except (OSError, ValueError) as exc:
            self.set_status(f"{path.name} could not be read: {exc}")
            return
        self.results.selection_clear(0, "end")
        self.view["song_id"] = song["id"]

    def show_file(
        self,
        path: Path,
        artist: str,
        title: str,
        divisions: dict[str, list[int]],
        editable: bool,
        summary: str,
        midi: dict | None = None,
    ) -> bool:
        """Show a song. Returns True when it was open before and comes back as it was left.

        The file is read before the open song is put away, so a file that cannot
        be read leaves the open song as it was and raises.
        """
        key = session_key(path, editable)

        def read() -> tuple:
            data = midi if midi is not None else chart.parse_midi(path)
            hits, meters, boundaries = chart.build_measures(data)
            parts = suggest_sections.song_parts(data["events"], boundaries)
            kit, kit_reason = suggest_sections.recommend_kit(data, artist, title, meters)
            tempo = chart.tempo_text(data["tempos"])
            meter = brief_meters(chart.meter_text(meters))
            return data, hits, meters, boundaries, parts, kit, kit_reason, tempo, meter

        stored = self.sessions.get(key)
        fresh = read() if stored is None or stored["stamp"] != file_stamp(path) else None
        self.park_view()
        self.stop(drop_audio=True)
        self.pedal.stop_all()
        self.pedal.clear_tracks()
        session = self.sessions.pop(key, None)
        if session is not None and session["stamp"] == file_stamp(path):
            self.resume_session(session)
            self.show_view(resumed=True)
            if self.link_tab is None:
                self.request_songsterr(self.view["artist"], self.view["title"])
            return True
        midi, hits, meters, boundaries, parts, kit, kit_reason, tempo, meter = fresh or read()
        self.view = {
            "path": path,
            "artist": artist,
            "title": title,
            "ppq": midi["ppq"],
            "ticks": [[tick, note, velocity] for tick, note, velocity in midi["events"]],
            "kept": list(midi.get("kept") or []),
            "bounds": list(boundaries),
            "tempos": midi_export.clean_tempos(midi["tempos"]),
            "meters": bar_meters(meters, len(hits)),
            "divisions": divisions,
            "parts": parts,
            "tab_parts": [],
            "tab_shift": 0,
            "tab_half": False,
            "tab_sure": False,
            "tab_score": 0.0,
            "bars_changed": False,
            "kit": kit,
            "kit_reason": kit_reason,
            "editable": editable,
            "summary": summary,
            "tempo": tempo,
            "meter": meter,
            "generation": 1,
            "speed": 1.0,
            "key": key,
            "stamp": file_stamp(path),
        }
        self.derive()
        self.undo_stack = []
        self.redo_stack = []
        self.dirty = False
        self.tab = None
        self.link_tab = None
        self.selection = None
        self._loading = True
        self.loop_on.set(False)
        self.loop_start.set("")
        self.loop_bars.set("")
        self._loading = False
        self.roll_place = None
        self.show_view(resumed=False)
        self.request_songsterr(artist, title)
        return False

    def show_view(self, resumed: bool) -> None:
        """Fill the panel from self.view, for a song just parsed or one coming back."""
        view = self.view
        self.roll_place = None
        self.heading["text"] = f"{view['artist']} — {view['title']}"
        self.kit_value["text"] = f"RC-10R kit: {view['kit']}"
        self.kit_reason["text"] = view["kit_reason"]
        self.summary["text"] = view["summary"]
        self.meta["text"] = f"{view['tempo']}  ·  {view['meter']}  ·  {len(view['hits'])} measures  ·  {song_length(view['bar_ms'][-1] - view['bar_ms'][0])}"
        self.sync_entries()
        self.chart._selection = self.selection
        self.chart.show_selection(*(self.selection or (None, None)))
        self.redraw_chart()
        self.refresh_buttons()
        self.refresh_transport()
        self.refresh_tab_panel(keep_info=resumed)
        self.update_pedal_display()
        self.set_status("Back where you left this song." if resumed and self.undo_stack else "")
        self.load_cover(view["artist"], view["title"])

    SESSION_FIELDS = ("view", "undo_stack", "redo_stack", "dirty", "tab", "link_tab", "songsterr_search", "selection", "rendered_generation", "rendered_hear")

    def park_view(self) -> None:
        """Keep the open song's state so selecting it again needs no parsing, lookup, or render."""
        view = self.view
        if view is None or "key" not in view:
            return
        session = {name: getattr(self, name) for name in self.SESSION_FIELDS}
        session["stamp"] = view["stamp"]
        session["loop"] = (self.loop_on.get(), self.loop_start.get(), self.loop_bars.get())
        session["tab_info"] = (self.tab_info["text"], self.tab_tip["text"])
        self.sessions[view["key"]] = session
        while len(self.sessions) > KEEP_SESSIONS:
            oldest = next((key for key, item in self.sessions.items() if not item["dirty"]), None)
            if oldest is None:
                break
            del self.sessions[oldest]
        self.view = None
        self.songsterr_token += 1

    def resume_session(self, session: dict) -> None:
        for name in self.SESSION_FIELDS:
            setattr(self, name, session[name])
        self._loading = True
        looping, start, bars = session["loop"]
        self.loop_on.set(looping)
        self.loop_start.set(start)
        self.loop_bars.set(bars)
        self._loading = False
        self.set_tab_info(*session["tab_info"])

    def prune_previews(self) -> None:
        """Keep rendered audio for the open song and the few most recent others."""
        keep: set[Path] = set()
        if self.view and self.rendered_generation is not None:
            keep.add(preview_path(self.view["key"], self.rendered_generation))
        recent = list(self.sessions.items())[::-1]
        for index, (key, session) in enumerate(recent):
            if session["rendered_generation"] is None:
                continue
            if len(keep) < KEEP_PREVIEWS:
                keep.add(preview_path(key, session["rendered_generation"]))
            else:
                session["rendered_generation"] = None
        clear_previews(keep)

    def forget_session(self, path: Path) -> None:
        for editable in (True, False):
            self.sessions.pop(session_key(path, editable), None)

    def unsaved_songs(self) -> int:
        count = sum(1 for session in self.sessions.values() if session["dirty"])
        return count + (1 if self.dirty and self.view else 0)

    def derive(self) -> None:
        """Recompute times, hit counts, and drum lanes from the tick timeline."""
        view = self.view
        if view is None:
            return
        convert = chart.tick_to_ms(view["tempos"], view["ppq"])
        view["bar_ms"] = [convert(tick) for tick in view["bounds"]]
        view["events"] = [[convert(tick), note, velocity] for tick, note, velocity in view["ticks"]]
        view["hits"] = hits_per_bar(view["ticks"], view["bounds"])
        view["lanes"], view["crashes"] = bar_lanes(view["ticks"], view["bounds"])
        view["tempo"] = chart.tempo_text(view["tempos"])
        view["meter"] = brief_meters(chart.meter_text([(bar, *meter) for bar, meter in enumerate(view["meters"], start=1)]))
        self.meta["text"] = f"{view['tempo']}  ·  {view['meter']}  ·  {len(view['hits'])} measures  ·  {song_length(view['bar_ms'][-1] - view['bar_ms'][0])}"

    def chart_parts(self) -> list:
        view = self.view
        if view is None:
            return []
        if self.show_tab_parts.get() and view.get("tab_parts"):
            return view["tab_parts"]
        return view["parts"]

    def redraw_chart(self) -> None:
        view = self.view
        if view is None:
            return
        self.chart.draw(
            view["hits"], view["divisions"], self.chart_parts(), view["lanes"], view["crashes"], view["meters"], view["bar_ms"]
        )
        self.refresh_zoom()

    def sync_entries(self) -> None:
        if self.view is None:
            return
        self._loading = True
        for key, _label, _fill in DIVISIONS:
            start, end = self.view["divisions"][key]
            self.starts[key].set(str(start))
            self.lengths[key].set(str(end - start + 1))
        self._loading = False

    SNAPSHOT_KEYS = (
        "ticks", "kept", "bounds", "tempos", "meters", "divisions", "parts", "tab_parts",
        "tab_shift", "tab_half", "tab_sure", "tab_score", "bars_changed",
    )

    def snapshot(self, label: str) -> dict:
        view = self.view
        state = {key: view[key] for key in self.SNAPSHOT_KEYS}
        state["divisions"] = {key: list(span) for key, span in view["divisions"].items()}
        state["label"] = label
        state["selection"] = self.selection
        return state

    def remember(self, label: str) -> None:
        """Save the current state so Undo can bring it back."""
        if self.view is None:
            return
        self.undo_stack.append(self.snapshot(label))
        if len(self.undo_stack) > HISTORY_LIMIT:
            del self.undo_stack[0]
        self.redo_stack.clear()
        if label not in LINEUP_LABELS:
            self.dirty = True
        self.refresh_history()

    def restore(self, state: dict) -> None:
        if state["label"] not in LINEUP_LABELS:
            self.dirty = True
        view = self.view
        self.stop(drop_audio=True)
        self.pedal.reset()
        for key in self.SNAPSHOT_KEYS:
            view[key] = state[key]
        view["divisions"] = {key: list(span) for key, span in state["divisions"].items()}
        view["generation"] = view.get("generation", 1) + 1
        self.derive()
        self.sync_entries()
        selection = state.get("selection")
        if selection and selection[1] <= len(view["hits"]):
            self.chart._selection = selection
            self.apply_selection(*selection)
        else:
            self.selection = None
            self.chart.show_selection(None, None)
        self.redraw_chart()
        self.refresh_transport()
        self.refresh_tab_panel()
        self.update_pedal_display()

    def on_undo(self) -> None:
        if not self.view or not self.undo_stack:
            return
        state = self.undo_stack.pop()
        self.redo_stack.append(self.snapshot(state["label"]))
        self.restore(state)
        self.refresh_history()
        more = f" {len(self.undo_stack)} more to undo." if self.undo_stack else " Nothing left to undo."
        self.set_status(f"Undid: {state['label']}.{more}")

    def on_redo(self) -> None:
        if not self.view or not self.redo_stack:
            return
        state = self.redo_stack.pop()
        self.undo_stack.append(self.snapshot(state["label"]))
        self.restore(state)
        self.refresh_history()
        self.set_status(f"Redid: {state['label']}.")

    def refresh_history(self) -> None:
        self.undo_button.configure(state="normal" if self.undo_stack else "disabled")
        self.redo_button.configure(state="normal" if self.redo_stack else "disabled")

    def edited(self, status: str) -> None:
        """Redraw after a bar edit. The wav is rebuilt on the next play."""
        view = self.view
        view["generation"] = view.get("generation", 1) + 1
        self.derive()
        self.sync_entries()
        self.redraw_chart()
        self.refresh_transport()
        self.update_pedal_display()
        self.set_status(status)

    def load_cover(self, artist: str, title: str) -> None:
        self.cover_token += 1
        token = self.cover_token
        ready = album_art.cached(artist, title, ARTWORK)
        if ready is not None:
            self.show_cover(token, ready)
            return
        self.cover_photo = None
        self.cover_label.configure(image="", text="")
        self.album_caption["text"] = "Finding the album cover…"

        def work() -> None:
            try:
                found = album_art.cover_for(artist, title, ARTWORK)
            except Exception:
                found = None
            self.cover_queue.put((token, found))

        threading.Thread(target=work, daemon=True).start()

    def poll_covers(self) -> None:
        # Scheduled first so one failing result cannot stop every later one.
        self.root.after(50, self.poll_covers)
        try:
            while True:
                token, found = self.cover_queue.get_nowait()
                self.show_cover(token, found)
        except queue.Empty:
            pass
        try:
            while True:
                token, tab, error = self.songsterr_queue.get_nowait()
                self.show_songsterr(token, tab, error)
        except queue.Empty:
            pass
        try:
            while True:
                self.worker_calls.get_nowait()()
        except queue.Empty:
            pass

    def from_worker(self, call: Callable[[], None]) -> None:
        """Run call on the Tk thread. Tk must not be touched from a worker thread."""
        self.worker_calls.put(call)

    def show_cover(self, token: int, found: tuple[Path, str] | None) -> None:
        if token != self.cover_token:
            return
        if found is None:
            self.cover_photo = None
            self.cover_label.configure(image="", text="No cover")
            self.album_caption["text"] = ""
            return
        path, album = found
        try:
            photo = tk.PhotoImage(file=str(path))
        except tk.TclError:
            self.cover_photo = None
            self.cover_label.configure(image="", text="No cover")
            self.album_caption["text"] = ""
            return
        biggest = max(photo.width(), photo.height())
        if biggest > COVER_SIZE:
            zoom, shrink = max(
                ((z, s) for z in (1, 2, 3) for s in range(1, 40) if biggest * z / s <= COVER_SIZE),
                key=lambda pair: pair[0] / pair[1],
                default=(1, -(-biggest // COVER_SIZE)),
            )
            photo = photo.zoom(zoom).subsample(shrink) if zoom > 1 else photo.subsample(shrink)
        self.cover_photo = photo
        self.cover_label.configure(image=self.cover_photo, text="")
        self.album_caption["text"] = album

    def on_ranges(self, _event: object = None) -> None:
        if self._loading or not self.view or not self.view["editable"]:
            return
        try:
            divisions = self.current_divisions()
        except ValueError as exc:
            self.set_status(str(exc))
            return
        if divisions == self.view["divisions"]:
            return
        self.remember("range change")
        self.view["divisions"] = divisions
        self.stop()
        self.pedal.reset()
        self.redraw_chart()
        self.update_pedal_display()
        self.set_status("Updated the suggestion. Type these into Rhythm Converter.")

    def on_assign(self, key: str) -> None:
        if not self.view or not self.selection:
            self.set_status("Drag across some bars first, then choose what they are.")
            return
        start, end = self.selection
        label = dict(chart.DIVISION_ORDER)[key]
        if key.endswith("Fill"):
            start = end
        if self.view["divisions"][key] == [start, end]:
            self.set_status(f"{label} is already {start} × {end - start + 1}.")
            return
        self.remember(f"set {label}")
        divisions = {name: list(span) for name, span in self.view["divisions"].items()}
        divisions[key] = [start, end]
        self.view["divisions"] = divisions
        self.stop()
        self.pedal.reset()
        self.sync_entries()
        self.redraw_chart()
        self.refresh_transport()
        self.update_pedal_display()
        note = ""
        if divisions["pattern1"] == divisions["pattern2"]:
            note = " Pattern 1 and Pattern 2 now cover the same bars."
        self.set_status(f"{label} is now {start} × {end - start + 1}.{note}")

    def current_divisions(self) -> dict[str, list[int]]:
        raw = {key: (self.starts[key].get(), self.lengths[key].get()) for key, _label, _fill in DIVISIONS}
        return divisions_from(raw)

    def on_search(self) -> None:
        song = self.title.get().strip()
        artist = self.artist.get().strip()
        sites = self.chosen_sites()
        if not song:
            messagebox.showinfo("Drum MIDI finder", "Enter a song title.")
            return
        if not sites:
            messagebox.showinfo("Drum MIDI finder", "Choose at least one of MIDIfind, MIDIWORLD, and Songsterr.")
            return
        query = " ".join(part for part in (artist, song) if part)
        site_text = ", ".join(sites[:-1]) + " and " + sites[-1] if len(sites) > 1 else sites[0]
        if not messagebox.askyesno(
            "Search",
            f'Search {site_text} for "{query}"?\n\nThis sends that title to the sites you checked.',
        ):
            self.set_status("Search cancelled.")
            return
        # Only warm the tab cache. The open song keeps its own Songsterr tab.
        threading.Thread(target=lookup_songsterr, args=(artist, song), daemon=True).start()
        self.set_busy(True)
        self.set_status(f"Searching {site_text}…")
        threading.Thread(
            target=self.search_worker, args=(artist, song, sites, self.songsterr_search_kind()), daemon=True
        ).start()

    def search_worker(self, artist: str, song: str, sites: list[str], tab_kind: str = "drums") -> None:
        try:
            hits, note = search(artist, song, sites, tab_kind)
            error = ""
        except Exception as exc:
            hits, note, error = [], "", str(exc)
        self.from_worker(lambda: self.show_hits(hits, note, error))

    def show_hits(self, hits: list[Hit], note: str, error: str) -> None:
        self.set_busy(False)
        self.hits = hits
        self.results.delete(0, "end")
        for hit in hits:
            self.results.insert("end", f"  {hit.site}   {hit.title}{hit.note}")
        if error:
            self.set_status(error)
            return
        if not hits:
            self.set_status("No files found. " + note)
            return
        self.set_status(f"{len(hits)} files. Pick one, then download it. {note}".strip())

    def on_download(self) -> None:
        selection = self.results.curselection()
        if not selection:
            return
        hit = self.hits[selection[0]]
        if hit.tab is not None and hit.tab.drum_track is None:
            messagebox.showwarning(
                "No drums",
                f'Songsterr has no drum part for "{hit.title}", so there are no drums to build the MIDI from.\n\n'
                "Pick a version marked \"with drums\", or try MIDIfind or MIDIWORLD for this song.",
            )
            self.set_status("That Songsterr tab has no drums, so there is nothing to build a MIDI from.")
            return
        what = (
            f'Download the drum tab for "{hit.title}" from Songsterr, turn it into a MIDI, and suggest loop sections?'
            if hit.tab is not None
            else f'Download "{hit.title}" from {hit.site} and suggest loop sections?'
        )
        if not messagebox.askyesno(
            "Download",
            f"{what}\n\nThe file is saved in incoming. Nothing is added to the song list until you click Add to song list.",
        ):
            self.set_status("Download cancelled.")
            return
        self.set_busy(True)
        self.set_status("Downloading…")
        threading.Thread(target=self.download_worker, args=(hit,), daemon=True).start()

    def download_worker(self, hit: Hit) -> None:
        try:
            path = save_midi(Web(), hit)
            error = ""
        except Exception as exc:
            path, error = None, str(exc)
        self.from_worker(lambda: self.show_download(path, error, hit.tab))

    def show_download(self, path: Path | None, error: str, tab: songsterr.Tab | None = None) -> None:
        self.set_busy(False)
        if error or path is None:
            self.set_status(error or "The download failed.")
            return
        try:
            midi = chart.parse_midi(path)
            _hits, _meters, boundaries = chart.build_measures(midi)
            idea = suggest_sections.suggest(midi["events"], boundaries)
        except Exception as exc:
            self.set_status(str(exc))
            return
        self.saved_list.selection_set(())
        self.show_file(
            path,
            (tab.artist if tab else self.artist.get().strip()) or "Unknown",
            (tab.title if tab else self.title.get().strip()) or path.stem,
            idea.divisions,
            editable=True,
            summary=idea.summary,
        )
        self.set_status("Suggestion ready. Add to song list keeps it, or change a number if a section landed in the wrong place.")

    def fit_chart(self, room: int) -> None:
        """Give the bar chart the room the window has, between CHART_MIN and CHART_MAX."""
        current = int(self.chart_holder.cget("height"))
        others = self.right_area.inner.winfo_reqheight() - current - 6
        target = max(CHART_MIN, min(CHART_MAX, room - others - 6))
        if target != current:
            self.chart_holder.configure(height=target)

    def play(self, key: str) -> None:
        if not self.view:
            self.set_status("Pick a saved song or download a file first.")
            return
        if key == "all":
            if self.loop_on.get() and self.selection:
                start, end = self.selection
                self.start_playback(start, self.span_label(start, end), (start, end))
            else:
                self.start_playback(self.selection[0] if self.selection else 1, "the drum track", None)
            return
        try:
            if self.view["editable"]:
                self.view["divisions"] = self.current_divisions()
            start, end, loop, label = self.section_span(key)
        except ValueError as exc:
            self.set_status(str(exc))
            return
        hits = self.view["hits"]
        if start < 1 or end > len(hits) or end < start:
            self.set_status("That range does not fit this file.")
            return
        if self.view["bar_ms"][end] <= self.view["bar_ms"][start - 1]:
            self.set_status("That section has no time in the file.")
            return
        self.apply_selection(start, end)
        self._selecting = True
        self.loop_on.set(loop)
        self._selecting = False
        self.start_playback(start, label, (start, end) if loop else None)

    def span_label(self, start: int, end: int) -> str:
        if start == end:
            return f"bar {start}"
        return f"bars {start}–{end}"

    def loop_bounds(self, start: int, end: int) -> tuple[int, int] | None:
        bar_ms = self.view["bar_ms"]
        if start < 1 or end >= len(bar_ms) or end < start or bar_ms[end] <= bar_ms[start - 1]:
            return None
        return bar_ms[start - 1], bar_ms[end]

    def apply_selection(self, start: int, end: int) -> None:
        if not self.view or not self.view["hits"]:
            return
        count = len(self.view["hits"])
        start, end = sorted((int(start), int(end)))
        start = max(1, min(count, start))
        end = max(start, min(count, end))
        self.selection = (start, end)
        self.roll_place = None
        self._selecting = True
        self.loop_start.set(str(start))
        self.loop_bars.set(str(end - start + 1))
        self._selecting = False
        self.chart.show_selection(start, end)
        self.refresh_transport()

    def current_bar(self) -> int:
        if not self.view or not self.view["hits"]:
            return 1
        if self.playing:
            index = bar_index(self.view["bar_ms"], self.playhead_ms())
            return min(len(self.view["hits"]), index + 1)
        return 1

    def nudge_selection(self, direction: int, resize: bool) -> None:
        if not self.view or not self.view["hits"]:
            return
        count = len(self.view["hits"])
        if self.selection:
            start, end = self.selection
        else:
            start = self.current_bar()
            end = start
        if resize:
            if direction < 0:
                if end <= start:
                    return
                end -= 1
            elif end >= count:
                return
            else:
                end += 1
        elif direction < 0:
            if start <= 1:
                return
            start -= 1
            end -= 1
        elif end >= count:
            return
        else:
            start += 1
            end += 1
        self.apply_selection(start, end)
        self.chart.reveal(end if direction > 0 else start)
        self._selecting = True
        self.loop_on.set(True)
        self._selecting = False
        self.start_playback(start, self.span_label(start, end), (start, end))

    def on_arrow(self, event: tk.Event) -> str | None:
        widget = self.root.focus_get()
        if widget is not None and widget.winfo_class() in {"Entry", "TEntry", "Text", "Listbox", "Treeview"}:
            return None
        if event.keysym not in {"Left", "Right"}:
            return None
        self.nudge_selection(-1 if event.keysym == "Left" else 1, bool(event.state & 0x0001))
        return "break"

    def on_bars_chosen(self, start: int, end: int) -> None:
        self.apply_selection(start, end)

    def clear_selection(self) -> None:
        if not self.view or self.selection is None:
            return
        self.selection = None
        self.roll_place = None
        self._selecting = True
        self.loop_start.set("")
        self.loop_bars.set("")
        self._selecting = False
        self.chart.show_selection(None, None)
        self.refresh_transport()

    def on_bar_click(self, bar: int) -> None:
        """Select the bar; Play or Space starts from it. With Loop on, the loop moves there and keeps its length."""
        if not self.view:
            return
        if self.loop_on.get() and self.selection:
            if not self.selection[0] <= bar <= self.selection[1]:
                length = self.selection[1] - self.selection[0] + 1
                self.apply_selection(bar, min(len(self.view["hits"]), bar + length - 1))
            return
        self.apply_selection(bar, bar)

    def on_bar_double(self, bar: int) -> None:
        """Play from the double-clicked bar, or loop the selection there when Loop is on."""
        if not self.view:
            return
        self.on_bar_click(bar)
        if self.loop_on.get() and self.selection:
            start, end = self.selection
            self.start_playback(start, self.span_label(start, end), (start, end))
        else:
            self.start_playback(bar, "the drum track", None)

    def on_loop_toggle(self) -> None:
        if self._selecting or self._loading or not self.view:
            return
        if not self.loop_on.get():
            if self.playing:
                self.playing["loop"] = None
                self.playing["label"] = "the drum track"
            return
        if not self.selection:
            self._selecting = True
            self.loop_on.set(False)
            self._selecting = False
            self.set_status("Drag across the bars you want to loop.")
            return
        start, end = self.selection
        self.start_playback(start, self.span_label(start, end), (start, end))

    def on_loop_fields(self, _event: object = None) -> None:
        if self._selecting or not self.view:
            return
        try:
            start = int(self.loop_start.get().strip())
            bars = int(self.loop_bars.get().strip())
        except ValueError:
            return
        count = len(self.view["hits"])
        if start < 1 or bars < 1 or start > count:
            return
        end = min(count, start + bars - 1)
        self.selection = (start, end)
        self.roll_place = None
        self._selecting = True
        self.loop_start.set(str(start))
        self.loop_bars.set(str(end - start + 1))
        self._selecting = False
        self.chart.show_selection(start, end)
        self.refresh_transport()
        if not (self.loop_on.get() and self.playing):
            return
        self.playing["loop"] = self.loop_bounds(start, end)
        self.playing["label"] = self.span_label(start, end)
        if self.playing.get("paused"):
            return
        position = self.playhead_ms()
        bounds = self.playing["loop"]
        if bounds and not bounds[0] <= position < bounds[1]:
            self.start_playback(start, self.playing["label"], (start, end))

    def on_delete_key(self, _event: tk.Event) -> str | None:
        if self.typing_focus():
            return None
        self.on_delete_bars()
        return "break"

    def on_delete_bars(self) -> None:
        if not self.view or not self.selection:
            self.set_status("Drag across the bars you want, then delete them.")
            return
        start, end = self.selection
        total = len(self.view["hits"])
        if end - start + 1 >= total:
            self.set_status("Leave at least one bar.")
            return
        span = f"bar {start}" if start == end else f"bars {start}–{end}"
        if not messagebox.askyesno(
            "Delete bars",
            f"Remove {span} from this preview?\n\n"
            "Later bars move up to close the gap. The MIDI file is not changed.",
        ):
            self.set_status("Delete cancelled.")
            return
        self.remember(f"delete {span}")
        self.stop(drop_audio=True)
        self.pedal.reset()
        view = self.view
        cut_a = view["bounds"][start - 1]
        cut_b = view["bounds"][end]
        hits, bounds, ticks, divisions, parts = remove_bars(
            view["hits"], view["bounds"], view["ticks"], view["divisions"], view["parts"], start, end
        )
        view["bounds"] = bounds
        view["ticks"] = ticks
        view["kept"] = keep_tracks.cut(view["kept"], cut_a, cut_b)
        view["divisions"] = divisions
        view["parts"] = parts
        view["tab_parts"] = shift_parts_for_cut(view["tab_parts"], start, end, len(hits))
        view["tempos"] = cut_tempos(view["tempos"], cut_a, cut_b)
        view["meters"] = view["meters"][: start - 1] + view["meters"][end:]
        view["bars_changed"] = True
        self._loading = True
        self.loop_on.set(False)
        self.loop_start.set("")
        self.loop_bars.set("")
        self._loading = False
        self.selection = None
        self.chart.show_selection(None, None)
        note = ""
        if divisions["pattern1"] == divisions["pattern2"]:
            note = " Pattern 1 and Pattern 2 now cover the same bars."
        self.edited(f"Removed {span}. Later bars moved up. Undo brings them back. The MIDI file is unchanged.{note}")

    def on_blank_bars(self) -> None:
        if not self.view or not self.selection:
            self.set_status("Drag across the bars you want, then blank them.")
            return
        start, end = self.selection
        span = f"bar {start}" if start == end else f"bars {start}–{end}"
        if not messagebox.askyesno(
            "Blank bars",
            f"Replace {span} with silence?\n\n"
            "The bars stay where they are, with the same length and time, so the song does not get shorter. "
            "The MIDI file is not changed.",
        ):
            self.set_status("Blank cancelled.")
            return
        self.remember(f"blank {span}")
        self.stop(drop_audio=True)
        self.pedal.reset()
        view = self.view
        _hits, ticks = silence_bars(view["hits"], view["bounds"], view["ticks"], start, end)
        view["ticks"] = ticks
        view["kept"] = keep_tracks.blank(view["kept"], view["bounds"][start - 1], view["bounds"][end])
        view["bars_changed"] = True
        self.edited(f"Blanked {span}. They stay in place, so the song is the same length. Undo brings the hits back.")

    def on_bars_inserted(self, at: int, count: int) -> None:
        if not self.view or count < 1:
            return
        span = "1 silent bar" if count == 1 else f"{count} silent bars"
        self.remember(f"add {span}")
        self.stop(drop_audio=True)
        self.pedal.reset()
        view = self.view
        bounds = view["bounds"]
        total = len(view["hits"])
        place_at = max(1, min(at, total + 1))
        if place_at <= total:
            anchor = bounds[place_at - 1]
            duration = bounds[place_at] - bounds[place_at - 1]
            meter = view["meters"][place_at - 1]
        else:
            anchor = bounds[-1]
            duration = bounds[-1] - bounds[-2]
            meter = view["meters"][-1]
        hits, new_bounds, ticks, divisions, parts = insert_bars(
            view["hits"], bounds, view["ticks"], view["divisions"], view["parts"], at, count
        )
        view["bounds"] = new_bounds
        view["ticks"] = ticks
        view["kept"] = keep_tracks.insert(view["kept"], anchor, max(int(duration), 1) * count)
        view["divisions"] = divisions
        view["parts"] = parts
        view["tab_parts"] = shift_parts_for_insert(view["tab_parts"], place_at, count, len(hits))
        view["tempos"] = insert_tempos(view["tempos"], anchor, max(int(duration), 1) * count)
        view["meters"] = view["meters"][: place_at - 1] + [meter] * count + view["meters"][place_at - 1 :]
        view["bars_changed"] = True
        self.chart._selection = (place_at, place_at + count - 1)
        self.edited(f"Added {span} at bar {place_at}. The song is longer and stays on the beat. The MIDI file is unchanged.")
        self.apply_selection(place_at, place_at + count - 1)

    def start_playback(self, bar: int, label: str, loop_bars: tuple[int, int] | None) -> None:
        if not self.view:
            return
        bar_ms = self.view["bar_ms"]
        if bar < 1 or bar >= len(bar_ms):
            return
        loop = self.loop_bounds(*loop_bars) if loop_bars else None
        self.pending_start = (bar_ms[bar - 1], label, loop)
        self.cancel_tick()
        self.ensure_rendered()

    def ensure_rendered(self) -> None:
        view = self.view
        if view is None:
            return
        generation = view["generation"]
        path = preview_path(view["key"], generation)
        hear = self.hear_key()
        if self.rendered_generation == generation and path.is_file() and self.rendered_hear == hear:
            if hear is None:
                self.hear_with = ""
            self.finish_start()
            return
        if self.preparing:
            return
        if self.device_open:
            close_preview()
            self.device_open = False
        self.preparing = True
        self.play_token += 1
        token = self.play_token
        self.render_hear = hear
        plans, missing = self.hear_plan()
        self.set_status("Preparing the drum track and the other parts…" if plans else "Preparing the drum track…")
        events = view["events"]
        threading.Thread(
            target=self.render_worker,
            args=(token, generation, events, view["bar_ms"][0], view["bar_ms"][-1], self.speed(), plans, missing, self.hear_gain()),
            daemon=True,
        ).start()

    def section_span(self, key: str) -> tuple[int, int, bool, str]:
        if key == "all":
            return 1, len(self.view["hits"]), False, "the drum track"
        start, end = self.view["divisions"][key]
        return start, end, key in chart.LOOP_KEYS, dict(chart.DIVISION_ORDER)[key]

    def render_worker(
        self,
        token: int,
        generation: int,
        events: list,
        start_ms: int,
        end_ms: int,
        speed: float = 1.0,
        plans: list | None = None,
        missing: list | None = None,
        gain: float = 0.0,
    ) -> None:
        strings: list = []
        heard: list[str] = []
        problems = list(missing or [])
        for plan in plans or []:
            try:
                notes = self.resolve_hear(plan)
            except Exception as exc:
                if not isinstance(exc, (OSError, ValueError, KeyError, TypeError, IndexError)):
                    log_error(type(exc), exc, exc.__traceback__)
                problems.append(f"{plan['kind']} could not be read")
                continue
            if notes:
                strings.extend(notes)
                heard.append(f"{plan['kind']} ({plan['source']})")
            else:
                problems.append(f"no {plan['kind']} notes on these bars")
        try:
            wav = render_section(events, start_ms, end_ms, speed, strings, gain)
            error = ""
        except Exception as exc:
            wav, error = b"", str(exc)
        text = (" with " + " and ".join(heard) if heard else "") + (f" ({'; '.join(problems)})" if problems else "")
        self.from_worker(lambda: self.begin_rendered(token, generation, wav, error, text))

    def begin_rendered(self, token: int, generation: int, wav: bytes, error: str, text: str = "") -> None:
        if token != self.play_token:
            return
        self.preparing = False
        if error or not wav:
            self.start_failed()
            self.set_status(error or "The preview could not be built.")
            self.refresh_transport()
            return
        if not self.view or self.view["generation"] != generation:
            return
        try:
            PREVIEWS.mkdir(parents=True, exist_ok=True)
            path = preview_path(self.view["key"], generation)
            path.write_bytes(wav)
        except Exception as exc:
            self.start_failed()
            self.set_status(f"Playback failed: {exc}")
            return
        self.rendered_generation = generation
        self.rendered_hear = self.render_hear
        self.hear_with = text
        self.prune_previews()
        self.finish_start()

    def start_failed(self) -> None:
        self.pending_start = None
        self.pending_hold = False
        self.pending_pedal = False

    def finish_start(self) -> None:
        pending = self.pending_start
        view = self.view
        if pending is None or view is None or self.rendered_generation != view["generation"]:
            return
        start_ms, label, loop = pending
        file_start = view["bar_ms"][0]
        try:
            if not self.device_open:
                open_preview(preview_path(view["key"], view["generation"]))
                self.device_open = True
            play_at((start_ms - file_start) / self.speed())
        except Exception as exc:
            self.device_open = False
            close_preview()
            self.start_failed()
            self.set_status(f"Playback failed: {exc}")
            self.refresh_transport()
            return
        self.cancel_tick()
        self.pending_start = None
        self.playing = {
            "anchor_ms": float(start_ms),
            "origin": time.perf_counter(),
            "paused": False,
            "loop": loop,
            "label": label,
            "file_start": file_start,
            "speed": self.speed(),
            "with": self.hear_with,
        }
        pedal = self.pending_pedal and self.pedal.state != "idle"
        self.pending_pedal = False
        if pedal:
            start, end = self.pedal.span(self.pedal.state)
            self.playing["pedal"] = True
            self.playing["segment"] = (view["bar_ms"][start - 1], view["bar_ms"][end])
            self.playing["bar"] = start - 1
            self.playing["bars_done"] = 0
        else:
            self.pedal.reset()
            self.pedal.set_clock(None)
        self.tick_playhead()
        if self.pending_hold:
            # A speed change while paused: come back paused at the same place.
            self.pending_hold = False
            self.pause_playback()
            if self.playing:
                # Hold the exact place, not the few milliseconds the pause took to arrive.
                self.playing["anchor_ms"] = float(start_ms)
                self.update_roll(float(start_ms))
        self.refresh_transport()
        self.update_pedal_display()

    def speed(self) -> float:
        """How fast the song plays, as a share of its own tempo."""
        if not self.view:
            return 1.0
        return min(MAX_SPEED, max(MIN_SPEED, float(self.view.get("speed", 1.0))))

    def audio_ms(self, song_ms: float, state: dict) -> float:
        """Where song time song_ms sits in the rendered audio, which is stretched by the speed."""
        return (song_ms - state["file_start"]) / state.get("speed", 1.0)

    def playhead_ms(self) -> float:
        state = self.playing
        if not state:
            return 0.0
        if state.get("paused"):
            return float(state["anchor_ms"])
        return float(state["anchor_ms"]) + (time.perf_counter() - state["origin"]) * 1000 * state.get("speed", 1.0)

    def tick_playhead(self) -> None:
        state = self.playing
        if not state or not self.view or state.get("paused"):
            return
        if state.get("pedal"):
            self.tick_pedal(state)
            return
        position = self.playhead_ms()
        loop = state.get("loop")
        song_end = self.view["bar_ms"][-1]
        if loop and position >= loop[1]:
            # Land as far into the loop as the timer was late, so every pass keeps its length.
            late = position - loop[1]
            target = float(loop[0]) + (late if late < loop[1] - loop[0] else 0.0)
            try:
                play_at(self.audio_ms(round(target), state))
            except Exception as exc:
                self.stop()
                self.set_status(f"Playback failed: {exc}")
                return
            state["anchor_ms"] = target
            state["origin"] = time.perf_counter()
            position = target
        elif position >= song_end:
            self.stop()
            self.set_status("Stopped.")
            return
        self.show_at(position, "Looping" if loop else "Playing", state["label"] + state.get("with", ""))
        wait = 40 if not loop else max(5, min(40, int((loop[1] - position) / state.get("speed", 1.0))))
        self.after_id = self.root.after(wait, self.tick_playhead)

    def tick_pedal(self, state: dict) -> None:
        """Follow the pedal path. Ranges change on a bar line, like the RC-10R."""
        bar_ms = self.view["bar_ms"]
        position = self.playhead_ms()
        _seg_start, seg_end = state["segment"]
        index = bar_index(bar_ms, position)
        upcoming = None
        crossed = seg_end
        if position >= seg_end:
            last = bar_index(bar_ms, seg_end - 1)
            state["bars_done"] += last - state["bar"] + 1
            self.pedal.set_clock(float(state["bars_done"]))
            upcoming = self.pedal.range_done()
        elif index != state["bar"]:
            state["bars_done"] += index - state["bar"]
            if self.pedal.pending:
                crossed = bar_ms[index]
                self.pedal.set_clock(float(state["bars_done"]))
                upcoming = self.pedal.bar_done()
        state["bar"] = index
        if upcoming is not None:
            late = max(0.0, position - crossed)
            if upcoming == "idle":
                self.stop()
                self.set_status("The ending finished. Press Start to go again.")
                return
            start, end = self.pedal.span(upcoming)
            target = bar_ms[start - 1] + late
            try:
                play_at(self.audio_ms(target, state))
            except Exception as exc:
                self.stop()
                self.set_status(f"Playback failed: {exc}")
                return
            state["anchor_ms"] = float(target)
            state["origin"] = time.perf_counter()
            state["segment"] = (bar_ms[start - 1], bar_ms[end])
            state["bar"] = start - 1
            state["label"] = dict(chart.DIVISION_ORDER)[upcoming]
            position = target
        self.pedal_clock(position)
        self.show_at(position, "Pedal:", state["label"])
        self.update_pedal_display(position)
        self.after_id = self.root.after(10, self.tick_playhead)

    def pedal_clock(self, position: float) -> None:
        """Tell the looper how many bars the pedal has played, fractions included."""
        state = self.playing
        if not (state and state.get("pedal")) or not self.view:
            self.pedal.set_clock(None)
            return
        bar_ms = self.view["bar_ms"]
        index = state["bar"]
        start, end = bar_ms[index], bar_ms[index + 1]
        length = max(1.0, end - start)
        part = min(0.999, max(0.0, (position - start) / length))
        self.pedal.set_clock(state["bars_done"] + part, length)

    def open_pedal(self) -> None:
        if not self.view:
            self.set_status("Pick a saved song or download a file first.")
            return
        if self.pedal_window is not None:
            self.pedal_window.lift()
            self.update_pedal_display()
            return
        controls = {
            name: (lambda name=name: self.pedal_press(name))
            for name in ("rhythm_tap", "rhythm_hold", "rhythm_double", "loop_tap", "loop_hold", "loop_double")
        }
        controls["sync"] = self.pedal_sync
        controls["clear"] = self.pedal_clear
        controls["stop"] = self.pedal_stop
        self.pedal_window = PedalWindow(self.root, controls, self.pedal_title(), self.pedal_closed)
        if ICON.is_file():
            try:
                self.pedal_window.window.iconbitmap(str(ICON))
            except tk.TclError:
                pass
        dark_titlebar(self.pedal_window.window)
        self.update_pedal_display()

    def pedal_title(self) -> str:
        if not self.view:
            return "RC-10R rehearsal"
        return f"{self.view['artist']} — {self.view['title']}"

    def pedal_closed(self) -> None:
        if self.pending_pedal or (self.playing and self.playing.get("pedal")):
            self.stop()
            self.set_status("Stopped.")
        self.pedal.stop_all()
        self.pedal_window = None

    def pedal_start(self) -> None:
        if not self.view:
            return
        try:
            if self.view["editable"]:
                self.view["divisions"] = self.current_divisions()
        except ValueError as exc:
            self.set_status(str(exc))
            return
        count = len(self.view["hits"])
        for key, label, _fill in DIVISIONS:
            start, end = self.view["divisions"][key]
            if start < 1 or end > count or end < start:
                self.set_status(f"{label} does not fit this file.")
                return
        self.stop()
        self.pedal.divisions = self.view["divisions"]
        bar_ms = self.view["bar_ms"]
        opening = self.pedal.span("intro" if self.pedal.has_intro() else "pattern1")[0]
        self.pedal.set_clock(0.0, bar_ms[opening] - bar_ms[opening - 1])
        first = self.pedal.start()
        start, _end = self.pedal.span(first)
        self.pending_pedal = True
        self.pending_start = (self.view["bar_ms"][start - 1], dict(chart.DIVISION_ORDER)[first], None)
        self.ensure_rendered()
        self.update_pedal_display()

    def pedal_press(self, name: str) -> None:
        if self.pending_pedal:
            return
        if self.playing and self.playing.get("pedal") and not self.playing.get("paused"):
            at = self.playhead_ms()
            pressed = self.pedal_window.press_at if self.pedal_window else None
            if pressed is not None:
                at -= max(0.0, time.perf_counter() - pressed) * 1000 * self.playing.get("speed", 1.0)
            self.pedal_clock(at)
        result = getattr(self.pedal, name)()
        if result == "start":
            self.pedal_start()
            return
        if result == "sync":
            self.set_status("Synced mode is on." if self.pedal.sync else "Synced mode is off.")
        self.update_pedal_display(self.playhead_ms() if self.playing else None)

    def pedal_sync(self, value: bool) -> None:
        if not self.pedal.set_sync(value):
            self.set_status("Stop the drums and the loop before changing synced mode.")
        self.update_pedal_display(self.playhead_ms() if self.playing else None)

    def pedal_clear(self) -> None:
        self.pedal.clear_tracks()
        self.pedal.note = "PHRASE CLEARED"
        self.update_pedal_display(self.playhead_ms() if self.playing else None)

    def pedal_stop(self) -> None:
        self.pedal.stop_all()
        self.stop()
        self.set_status("Stopped.")

    def update_pedal_display(self, position: float | None = None) -> None:
        window = self.pedal_window
        if window is None:
            return
        window.set_title(self.pedal_title())
        pedal = self.pedal
        state = pedal.state
        info = {
            "state": state,
            "pending": pedal.pending,
            "loop": pedal.loop,
            "track": pedal.track,
            "recorded": pedal.tracks[pedal.track],
            "note": pedal.note,
            "sync": pedal.sync,
            "range": self.pedal_ranges(),
            "waiting": pedal.waiting_text(),
            "guide": pedal.loop_guide(),
            "loop_progress": pedal.loop_progress(),
            "cue": pedal.press_now(),
            "beats": 4,
            "beat": 0,
        }
        bar_ms = self.view["bar_ms"] if self.view else []
        if state == "idle" or not self.view or position is None:
            if self.pending_pedal and self.preparing:
                info["waiting"] = "Preparing the drums…"
            bpm = None
            meter = "4/4"
            if self.view and len(bar_ms) > 1:
                first = self.view["divisions"]["intro"][0] if self.view.get("divisions") else 1
                bpm = self.bar_bpm(max(0, first - 1))
                meter = "{}/{}".format(*self.bar_meter(max(0, first - 1)))
            info["lines"] = pedal.lcd_lines(None, None, bpm, meter)
            window.show(info)
            return
        start, end = pedal.span(state)
        index = bar_index(bar_ms, position)
        beats, den = self.bar_meter(index)
        bar_start, bar_end = bar_ms[index], bar_ms[index + 1]
        beat = int((position - bar_start) / max(1.0, bar_end - bar_start) * beats) + 1
        info.update(
            beats=beats,
            beat=min(beats, max(1, beat)),
            lines=pedal.lcd_lines(index + 1 - start + 1, min(beats, max(1, beat)), self.bar_bpm(index), f"{beats}/{den}"),
            range=f"Now: {dict(chart.DIVISION_ORDER)[state]}, bars {start}–{end}.   {self.pedal_ranges()}",
        )
        window.show(info)

    def bar_meter(self, index: int) -> tuple[int, int]:
        meters = self.view.get("meters") or []
        if 0 <= index < len(meters):
            num, den = meters[index]
            return int(num), int(den)
        return 4, 4

    def bar_bpm(self, index: int) -> int | None:
        bar_ms = self.view["bar_ms"]
        if not 0 <= index < len(bar_ms) - 1:
            return None
        num, den = self.bar_meter(index)
        length = bar_ms[index + 1] - bar_ms[index]
        if length <= 0:
            return None
        return round(num * (4 / den) * 60000 / length * self.speed())

    def pedal_ranges(self) -> str:
        if not self.view:
            return ""
        divisions = self.view["divisions"]
        return "  ".join(
            f"{short} {divisions[key][0]}×{divisions[key][1] - divisions[key][0] + 1}"
            for key, short in (("intro", "I"), ("pattern1", "P1"), ("pattern2", "P2"), ("ending", "E"))
        )

    def show_at(self, position: float, word: str, label: str) -> None:
        index = bar_index(self.view["bar_ms"], position)
        start = self.view["bar_ms"][index]
        end = self.view["bar_ms"][index + 1]
        fraction = (position - start) / (end - start) if end > start else 0
        self.chart.show_playhead(index, fraction)
        self.set_status(f"{word} {label} · bar {index + 1}")

    # Drum roll under the chart

    def roll_clock(self) -> float | None:
        """Where the drum roll should be this instant: the playhead while playing, nothing when it is not moving."""
        if self.view and self.playing and not self.playing.get("paused"):
            return self.playhead_ms()
        return None

    def update_roll(self, position: float | None = None) -> None:
        """Keep the drum roll on the open song, at the playhead or, when stopped, at the selected bar."""
        roll, view = self.roll, self.view
        if view is None or len(view["bar_ms"]) < 2:
            if self.roll_refs is not None:
                self.roll_refs = None
                self.roll_tab_key = None
                roll.clear()
            if self.tab_roll_refs is not None:
                self.tab_roll_refs = None
                self.tab_roll_keys.clear()
                self.tab_roll.clear()
            return
        refs = (view["events"], view["bar_ms"], view["meters"])
        if self.roll_refs is None or any(new is not old for new, old in zip(refs, self.roll_refs)):
            self.roll_refs = refs
            self.roll_tab_key = None
            roll.set_bars(view["bar_ms"], view["meters"])
            roll.set_events("midi", view["events"])
        self.update_roll_tab()
        if position is None:
            if self.playing:
                position = self.playhead_ms()
            elif self.roll_place is not None:
                position = self.roll_place
            elif self.selection:
                position = view["bar_ms"][self.selection[0] - 1]
            else:
                position = view["bar_ms"][0]
            position = min(view["bar_ms"][-1], max(view["bar_ms"][0], float(position)))
        roll.show(position)
        self.update_tab_roll(position)

    def update_tab_roll(self, position: float) -> None:
        """Keep the guitar, bass and vocal lanes on the open song, at the same place as the drum roll."""
        view, roll = self.view, self.tab_roll
        refs = (view["bar_ms"], view["meters"])
        if self.tab_roll_refs is None or any(new is not old for new, old in zip(refs, self.tab_roll_refs)):
            self.tab_roll_refs = refs
            self.tab_roll_keys.clear()
            roll.set_bars(view["bar_ms"], view["meters"])
        self.update_tab_part()
        self.update_hear_label()
        roll.show(position)

    def move_roll(self, delta_ms: float) -> None:
        """Slide the drum roll and the part lanes by delta_ms. Playback follows when it is running."""
        view = self.view
        if view is None or len(view["bar_ms"]) < 2 or not delta_ms:
            return
        if self.playing and self.playing.get("pedal"):
            return
        bar_ms = view["bar_ms"]
        if self.playing:
            position = self.playhead_ms()
        elif self.roll_place is not None:
            position = self.roll_place
        elif self.selection:
            position = bar_ms[self.selection[0] - 1]
        else:
            position = bar_ms[0]
        loop = self.playing.get("loop") if self.playing else None
        low, high = (loop[0], loop[1]) if loop else (bar_ms[0], bar_ms[-1])
        position = min(high, max(low, float(position) + delta_ms))
        if high - low > 1:
            position = min(high - 1, max(low, position))
        if self.playing:
            self.seek_playback(position)
            return
        self.roll_place = position
        self.roll.show(position)
        self.tab_roll.show(position)

    def seek_playback(self, position: float) -> None:
        """Jump playback to a song time, staying paused when it was paused."""
        state = self.playing
        view = self.view
        if not state or view is None:
            return
        try:
            play_at(self.audio_ms(position, state))
            if state.get("paused"):
                pause_preview()
        except Exception as exc:
            self.set_status(f"Playback failed: {exc}")
            return
        state["anchor_ms"] = float(position)
        state["origin"] = time.perf_counter()
        self.roll.show(position)
        self.tab_roll.show(position)
        word = "Paused" if state.get("paused") else ("Looping" if state.get("loop") else "Playing")
        self.show_at(position, word, state["label"] + state.get("with", ""))

    def update_tab_part(self) -> None:
        """Fill each lane that is showing."""
        for kind in self.tab_roll.shown_kinds():
            self.update_lane(kind)

    def update_lane(self, kind: str) -> None:
        """One lane: the MIDI's own track or a Songsterr part, drawn as a tab or as a melody."""
        view, tab, lane = self.view, self.tab, self.tab_roll.lanes[kind]
        part_kind = SONGSTERR_KIND.get(kind, kind)
        mine = [track for track in view["kept"] if track.kind == kind]
        parts = sorted((part for part in tab.parts if part.kind == part_kind), key=lambda part: -part.views) if tab else []
        names = [part.name for part in parts]
        midi_entries = [(("midi", index), f"MIDI · {track.name}") for index, track in enumerate(mine)]
        tab_entries = [(part.index, part.name if names.count(part.name) == 1 else f"{part.name} ({part.index})") for part in parts]
        # Guitar and bass open on the Songsterr tab. The MIDI track stays in the list.
        entries = tab_entries + midi_entries if kind in ("guitar", "bass") else midi_entries + tab_entries
        notes = None
        track = None
        message = ""
        key: tuple
        if not entries:
            message = (
                "The tab appears when Songsterr has matched this song."
                if tab is None
                else f"Songsterr has no {kind} part for this song."
            )
            key = ("note", message)
        else:
            choices = tuple(entries)
            if choices != self.tab_roll_choices.get(kind):
                self.tab_roll_choices[kind] = choices
                lane.set_choices(entries, lane.part_index())
            chosen = lane.part_index()
            if chosen not in [entry[0] for entry in entries]:
                chosen = entries[0][0]
            if isinstance(chosen, tuple):
                track = mine[chosen[1]]
                key = ("midi", id(track), id(view["bar_ms"]))
            else:
                entry = self.tab_parts.get((tab.song_id, chosen))
                if entry is None:
                    self.fetch_tab_part(tab, chosen)
                    entry = self.tab_parts[(tab.song_id, chosen)]
                if entry["state"] == "ready":
                    notes = entry["notes"]
                    key = ("part", id(notes), view["tab_shift"], view["tab_half"], id(view["bar_ms"]))
                elif entry["state"] == "loading":
                    message = "Reading Songsterr's part…"
                    key = ("note", message)
                else:
                    message = f"Songsterr's part could not be read ({entry['error']})."
                    key = ("note", message)
        if key == self.tab_roll_keys.get(kind):
            return
        self.tab_roll_keys[kind] = key
        if track is not None:
            convert = chart.tick_to_ms(view["tempos"], view["ppq"])
            lane.set_melody(string_synth.from_kept([track], convert), message="This MIDI track has no notes.", midi_numbers=True)
            return
        if notes is None:
            lane.set_part([], message=message)
            return
        mapped = tab_roll.map_notes(notes, view["bar_ms"], view["tab_shift"], view["tab_half"])
        if not mapped:
            message = "Songsterr's part has no notes that land on this song's bars."
        # The part's own markers name its sections; a part with none borrows the song's.
        song_sections = (
            [(index, songsterr.clean_marker(bar["marker"])) for index, bar in enumerate(tab.bars) if bar.get("marker")]
            if tab else []
        )
        marks = tab_roll.map_marks(notes, view["bar_ms"], view["tab_shift"], view["tab_half"], song_sections)
        if kind == "vocal":
            lane.set_melody(
                string_synth.from_tab(mapped, notes.tuning, "vocal"), message=message,
                shift=view["tab_shift"], half=view["tab_half"], marks=marks,
            )
            return
        lane.set_part(
            mapped, notes.strings, notes.tuning, message=message, shift=view["tab_shift"], half=view["tab_half"],
            marks=marks,
        )

    def fetch_tab_part(self, tab: songsterr.Tab, index: int) -> None:
        """Read one guitar or bass part once. The notes stay in memory only."""
        key = (tab.song_id, index)
        self.tab_parts[key] = {"state": "loading", "notes": None, "error": ""}
        while len(self.tab_parts) > 12:
            del self.tab_parts[next(iter(self.tab_parts))]

        def work() -> None:
            notes, error = None, ""
            try:
                notes = songsterr.part_to_notes(songsterr.fetch_part(tab, index))
            except Exception as exc:
                if not isinstance(exc, (OSError, ValueError, KeyError, TypeError, IndexError)):
                    log_error(type(exc), exc, exc.__traceback__)
                error = str(exc) or type(exc).__name__
            self.from_worker(lambda: self.finish_tab_part(key, notes, error))

        threading.Thread(target=work, daemon=True).start()

    def finish_tab_part(self, key: tuple[int, int], notes: songsterr.TabNotes | None, error: str) -> None:
        if key not in self.tab_parts:
            return
        self.tab_parts[key] = {"state": "ready" if notes and notes.notes else "error", "notes": notes, "error": error or "no notes"}
        self.tab_roll_keys.clear()
        self.update_roll()

    def on_tab_roll_switch(self) -> None:
        """A lane was shown or hidden, or another part was picked. A failed read gets another try.

        If that lane is being heard, the mix is built again and playback carries on from here,
        the same way switching Hear on does — so lead/rhythm changes keep playing.
        """
        for key in [key for key, entry in self.tab_parts.items() if entry["state"] == "error"]:
            del self.tab_parts[key]
        self.tab_roll_keys.clear()
        self.update_roll()
        self.on_hear_changed()

    def update_roll_tab(self) -> None:
        """Songsterr's drums on the roll, lined up the way the chart has them."""
        view, tab, roll = self.view, self.tab, self.roll
        if not self.show_roll.get() or self.roll_source.get() != "tab":
            return
        if tab is None or (tab.best_part("drums") is None and tab.drum_track is None):
            note = "Songsterr: no drum part to show." if tab is not None else "Songsterr drums appear when a tab matches."
            key = ("note", note)
            events: list | None = []
            name = ""
        else:
            entry = self.roll_tabs.get(tab.song_id)
            if entry is None:
                self.fetch_roll_tab(tab)
                entry = self.roll_tabs[tab.song_id]
            if entry["state"] == "ready":
                drums = entry["drums"]
                key = ("tab", id(drums), view["tab_shift"], view["tab_half"], id(view["bar_ms"]))
                note, name, events = "", drums.part_name, None
            else:
                note = "Reading Songsterr's drums…" if entry["state"] == "loading" else f"Songsterr's drums could not be read ({entry['error']})."
                key, name, events = ("note", note), "", []
        if key == self.roll_tab_key:
            return
        self.roll_tab_key = key
        if events is None:
            drums = self.roll_tabs[tab.song_id]["drums"]
            events = drum_roll.tab_events(drums.ticks, drums.bounds, view["bar_ms"], view["tab_shift"], view["tab_half"])
            if not events:
                note = "Songsterr's drum part has no notes that land on this song's bars."
        roll.set_events("tab", events, name=name, note=note, shift=view["tab_shift"], half=view["tab_half"])

    def fetch_roll_tab(self, tab: songsterr.Tab) -> None:
        """Read the tab's drum notes once per song. They stay in memory only."""
        song_id = tab.song_id
        self.roll_tabs[song_id] = {"state": "loading", "drums": None, "error": ""}
        while len(self.roll_tabs) > 8:
            del self.roll_tabs[next(iter(self.roll_tabs))]

        def work() -> None:
            drums, error = None, ""
            try:
                _meta, track = songsterr.drum_part(tab)
                drums = songsterr.drums_to_midi(track, 480)
            except Exception as exc:
                if not isinstance(exc, (OSError, ValueError, KeyError, TypeError)):
                    log_error(type(exc), exc, exc.__traceback__)
                error = str(exc) or type(exc).__name__
            self.from_worker(lambda: self.finish_roll_tab(song_id, drums, error))

        threading.Thread(target=work, daemon=True).start()

    def finish_roll_tab(self, song_id: int, drums: songsterr.TabDrums | None, error: str) -> None:
        if song_id not in self.roll_tabs:
            return
        self.roll_tabs[song_id] = {"state": "ready" if drums else "error", "drums": drums, "error": error or "no notes"}
        self.roll_tab_key = None
        self.update_roll()

    def on_roll_switch(self) -> None:
        """The roll or its Songsterr rows were switched on or off. A failed read gets another try."""
        for song_id in [key for key, entry in self.roll_tabs.items() if entry["state"] == "error"]:
            del self.roll_tabs[song_id]
        self.roll_tab_key = None
        self.update_roll()

    def typing_focus(self) -> bool:
        widget = self.root.focus_get()
        return widget is not None and widget.winfo_class() in {"Entry", "TEntry", "Text"}

    def on_space(self, _event: tk.Event) -> str | None:
        if self.typing_focus():
            return None
        self.toggle_play()
        return "break"

    def toggle_play(self) -> None:
        """Play, pause or resume. Space and the Play button between the line-up arrows both come here."""
        if self.preparing:
            return
        if self.playing and self.playing.get("paused"):
            self.resume_playback()
        elif self.playing:
            self.pause_playback()
        else:
            self.play("all")

    # Playback speed, set as a tempo

    def base_bpm(self) -> int | None:
        """The song's own tempo at its first bar."""
        if not self.view:
            return None
        bar_ms = self.view["bar_ms"]
        num, den = self.bar_meter(0)
        length = bar_ms[1] - bar_ms[0] if len(bar_ms) > 1 else 0
        if length <= 0:
            return None
        return max(1, round(num * (4 / den) * 60000 / length))

    def refresh_speed(self, keep_text: bool = False) -> None:
        """Show the playback tempo, and enable the tempo controls when there is a song to play.

        keep_text leaves the box alone while someone is typing in it.
        """
        base = self.base_bpm()
        ready = bool(self.view) and base is not None
        speed = self.speed()
        state = "normal" if ready else "disabled"
        for widget in (self.bpm_down, self.bpm_up, self.bpm_entry, *self.speed_presets.values()):
            widget.configure(state=state)
        self.bpm_reset.configure(state="normal" if ready and abs(speed - 1.0) > 0.001 else "disabled")
        if not ready:
            self.bpm_text.set("")
            self.bpm_note["text"] = ""
            return
        if not keep_text:
            self.bpm_text.set(str(round(base * speed)))
        self.bpm_note["text"] = "" if abs(speed - 1.0) <= 0.001 else f"{round(speed * 100)}%"

    def rebuild_audio(self) -> tuple[tuple | None, bool]:
        """Work out how to carry on after the audio has to be built again: (resume, was playing).

        resume is (song ms, label, loop, held paused), or None when there is nothing to carry on.
        """
        state = self.playing
        resume = None
        if state and not state.get("pedal"):
            resume = (self.playhead_ms(), state["label"], state.get("loop"), bool(state.get("paused")))
        was_playing = bool(state)
        if state is None and self.preparing:
            # Still building the audio the old way: build it again the new way.
            was_playing = True
            if self.pending_start is not None and not self.pending_pedal:
                start, label, loop = self.pending_start
                resume = (start, label, loop, False)
        return resume, was_playing

    # Hearing the guitar and bass

    def hear_kinds(self) -> list[str]:
        return self.tab_roll.hearing()

    def hear_gain(self) -> float:
        return 0.7 * max(0, min(100, int(self.tab_roll.hear_volume.get()))) / 100

    def hear_key(self) -> tuple | None:
        """What is mixed in with the drums, so audio built a different way is built again. None for drums only."""
        kinds = self.hear_kinds()
        view = self.view
        if not kinds or view is None or self.hear_gain() <= 0:
            return None
        chosen = tuple(self.chosen_part(kind) for kind in kinds)
        return (
            tuple(kinds), round(self.hear_gain(), 3), id(view["kept"]), view["tab_shift"], view["tab_half"],
            self.tab.song_id if self.tab else None, chosen,
        )

    def chosen_part(self, kind: str) -> int | tuple | None:
        """The part picked on a kind's lane, or None when the lane is hidden and nothing was picked."""
        lane = self.tab_roll.lanes[kind]
        return lane.part_index() if self.tab_roll.shown[kind].get() else None

    def hear_choice(self, kind: str) -> dict | None:
        """Where one kind of part comes from: the part picked on its lane, else the MIDI, else Songsterr."""
        view, tab = self.view, self.tab
        if view is None:
            return None
        part_kind = SONGSTERR_KIND.get(kind, kind)
        mine = [track for track in view["kept"] if track.kind == kind]
        parts = [part for part in tab.parts if part.kind == part_kind] if tab else []
        chosen = self.chosen_part(kind)
        if isinstance(chosen, tuple):
            if chosen[1] < len(mine):
                return {"source": "MIDI", "tracks": [mine[chosen[1]]]}
        elif chosen is not None:
            part = next((item for item in parts if item.index == chosen), None)
            if part is not None:
                return {"source": "Songsterr", "part": part}
        if mine:
            return {"source": "MIDI", "tracks": mine}
        part = tab.best_part(part_kind) if tab else None
        if part is not None:
            return {"source": "Songsterr", "part": part}
        return None

    def hear_plan(self) -> tuple[list[dict], list[str]]:
        """What to mix in, by kind: the MIDI's own tracks or a Songsterr part. And what is missing."""
        view = self.view
        plans: list[dict] = []
        missing: list[str] = []
        if view is None or self.hear_key() is None:
            return plans, missing
        for kind in self.hear_kinds():
            choice = self.hear_choice(kind)
            if choice is None:
                missing.append(f"no {kind} in the MIDI or on Songsterr")
            elif choice["source"] == "MIDI":
                convert = chart.tick_to_ms(view["tempos"], view["ppq"])
                plans.append({"kind": kind, "source": "MIDI", "notes": string_synth.from_kept(choice["tracks"], convert)})
            else:
                plans.append({
                    "kind": kind, "source": "Songsterr", "tab": self.tab, "index": choice["part"].index,
                    "bars": list(view["bar_ms"]), "shift": view["tab_shift"], "half": view["tab_half"],
                })
        return plans, missing

    def tab_part_notes(self, tab: songsterr.Tab, index: int) -> songsterr.TabNotes:
        """A Songsterr part's notes, from memory or read now. Call from a worker thread."""
        key = (tab.song_id, index)
        entry = self.tab_parts.get(key)
        notes = entry["notes"] if entry and entry["state"] == "ready" else None
        if notes is None:
            notes = songsterr.part_to_notes(songsterr.fetch_part(tab, index))
            self.tab_parts[key] = {"state": "ready", "notes": notes, "error": ""}
        return notes

    def resolve_hear(self, plan: dict) -> list[tuple]:
        """The notes for one plan, as string_synth notes. Reads the Songsterr part if it is not in memory yet."""
        if "notes" in plan:
            return plan["notes"]
        notes = self.tab_part_notes(plan["tab"], plan["index"])
        mapped = tab_roll.map_notes(notes, plan["bars"], plan["shift"], plan["half"])
        return string_synth.from_tab(mapped, notes.tuning, plan["kind"])

    def update_hear_label(self) -> None:
        """Say, beside each lane that is being heard, where its sound comes from."""
        hearing = self.hear_kinds()
        for kind, lane in self.tab_roll.lanes.items():
            choice = self.hear_choice(kind) if kind in hearing else None
            text = "" if kind not in hearing else (choice["source"] if choice else "none")
            if lane.hear_note["text"] != text:
                lane.hear_note["text"] = text

    def on_hear_changed(self) -> None:
        """Guitar or bass was switched on or off, or the volume moved. Playing carries on from the same place."""
        self.update_hear_label()
        view = self.view
        if not view:
            return
        in_use = self.render_hear if self.preparing else self.rendered_hear
        if self.hear_key() == in_use:
            return
        resume, was_playing = self.rebuild_audio()
        if resume is None:
            return
        view["generation"] = view.get("generation", 1) + 1
        self.stop(drop_audio=True)
        self.refresh_transport()
        self.update_pedal_display()
        position, label, loop, held = resume
        self.pending_start = (position, label, loop)
        self.pending_hold = held
        self.ensure_rendered()

    def set_speed(self, speed: float, *, resume: bool = True) -> None:
        """Change the playback speed.

        When resume is True (typed BPM or Reset), playing carries on from the same place
        at the new tempo after the audio is built again. When False (− / +), playback
        stops and the number updates immediately; press Play to hear the new tempo.
        """
        view = self.view
        if not view:
            return
        speed = min(MAX_SPEED, max(MIN_SPEED, speed))
        if abs(speed - self.speed()) < 0.0005:
            self.refresh_speed()
            return
        hold_at: float | None = None
        resume_info = None
        was_playing = bool(self.playing) or bool(self.preparing)
        if resume:
            resume_info, was_playing = self.rebuild_audio()
        elif self.playing and not self.playing.get("pedal"):
            hold_at = self.playhead_ms()
        elif self.preparing and self.pending_start is not None and not self.pending_pedal:
            hold_at = float(self.pending_start[0])
        view["speed"] = speed
        # The drum audio is rendered at the speed, so the old file is out of date.
        view["generation"] = view.get("generation", 1) + 1
        if was_playing:
            self.stop(drop_audio=True)
        else:
            self.rendered_generation = None
        self.refresh_speed()
        self.refresh_transport()
        self.update_pedal_display()
        base = self.base_bpm()
        tempo = f"Playback tempo {round(base * speed)} BPM ({round(speed * 100)}%)." if base else "Playback speed changed."
        if resume and resume_info is not None:
            position, label, loop, held = resume_info
            self.pending_start = (position, label, loop)
            self.pending_hold = held
            self.ensure_rendered()
            self.set_status(tempo)
        elif resume and was_playing:
            self.set_status("Stopped. The pedal rehearsal restarts at the new tempo when you press Start.")
        else:
            if hold_at is not None and len(view["bar_ms"]) > 1:
                self.update_roll(hold_at)
                index = bar_index(view["bar_ms"], hold_at)
                start = view["bar_ms"][index]
                end = view["bar_ms"][index + 1]
                fraction = (hold_at - start) / (end - start) if end > start else 0
                self.chart.show_playhead(index, fraction)
            self.set_status(tempo + (" Press Play to hear it." if was_playing or hold_at is not None else ""))

    def on_bpm_entered(self, _event: tk.Event | None = None) -> None:
        base = self.base_bpm()
        if not self.view or not base:
            return
        text = self.bpm_text.get().strip().lower().removesuffix("bpm").strip()
        try:
            bpm = float(text)
            if not 0 < bpm < 10_000:
                raise ValueError
        except ValueError:
            self.set_status("Type a tempo in beats per minute, like 90.")
            self.refresh_speed()
            return
        low, high = round(base * MIN_SPEED), round(base * MAX_SPEED)
        if not low <= bpm <= high:
            self.set_status(f"That song plays between {low} and {high} BPM here. Using {low if bpm < low else high}.")
        self.set_speed(bpm / base)
        self.refresh_speed()

    def nudge_bpm(self, step: int) -> None:
        """Step the tempo by one BPM. Stops playback so − / + stay responsive; press Play to hear it."""
        base = self.base_bpm()
        if not self.view or not base:
            return
        self.set_speed((round(base * self.speed()) + step) / base, resume=False)

    def reset_bpm(self) -> None:
        self.set_speed(1.0)

    def on_pause_button(self) -> None:
        if self.playing and self.playing.get("paused"):
            self.resume_playback()
        elif self.playing:
            self.pause_playback()

    def pause_playback(self) -> None:
        state = self.playing
        if not state or state.get("paused"):
            return
        position = self.playhead_ms()
        try:
            pause_preview()
        except Exception as exc:
            self.set_status(f"Playback failed: {exc}")
            return
        state["anchor_ms"] = position
        state["paused"] = True
        self.cancel_tick()
        self.show_at(position, "Paused", state["label"])
        self.refresh_transport()

    def resume_playback(self) -> None:
        state = self.playing
        if not state or not state.get("paused"):
            return
        try:
            resume_preview()
        except Exception as exc:
            self.set_status(f"Playback failed: {exc}")
            return
        state["paused"] = False
        state["origin"] = time.perf_counter()
        self.tick_playhead()
        self.refresh_transport()

    def on_stop(self) -> None:
        self.stop()
        self.set_status("Stopped.")

    def request_songsterr(self, artist: str, title: str) -> None:
        if not title.strip() and not artist.strip():
            return
        self.songsterr_token += 1
        token = self.songsterr_token
        self.link_tab = None
        self.songsterr_search = songsterr.search_url(artist, title)
        if self.view is not None:
            self.tab = None
            self.set_tab_info("Songsterr: reading the tab…")
            self.refresh_tab_panel(keep_info=True)
        threading.Thread(target=self.songsterr_worker, args=(token, artist, title), daemon=True).start()

    def songsterr_worker(self, token: int, artist: str, title: str) -> None:
        tab, error = lookup_songsterr(artist, title)
        self.songsterr_queue.put((token, tab, error))

    def show_songsterr(self, token: int, tab: songsterr.Tab | None, error: str) -> None:
        if token != self.songsterr_token:
            return
        self.link_tab = tab
        if self.view is None:
            return
        same_song = tab is not None and songsterr.same_title(tab.title, self.view["title"])
        if tab is None or not tab.bars:
            self.tab = None
            self.view["tab_parts"] = []
            reason = error or (tab.error if tab else "") or "Songsterr has no tab data for this song."
            self.set_tab_info(f"Songsterr: {reason}", f"Songsterr: {reason} The chart keeps the drum-based section names.")
            self.refresh_tab_panel(keep_info=True)
            self.redraw_chart()
            return
        if not same_song:
            self.tab = None
            self.view["tab_parts"] = []
            self.set_tab_info(
                f"Songsterr: closest tab is {tab.artist} — {tab.title}, not this song.",
                f"Songsterr: the closest tab is {tab.artist} — {tab.title}, which is not this song. "
                "Songsterr › Search Songsterr for this song finds it by hand; Edit › Song name… tries another name.",
            )
            self.refresh_tab_panel(keep_info=True)
            self.redraw_chart()
            return
        self.tab = tab
        shift, score, sure, half = songsterr.fit(tab.bar_hits(), self.view["hits"])
        self.view["tab_score"] = score
        self.view["tab_sure"] = sure
        self.place_tab(shift, half)
        self.refresh_tab_panel()
        self.redraw_chart()

    def place_tab(self, shift: int, half: bool) -> None:
        view = self.view
        view["tab_shift"] = shift
        view["tab_half"] = half
        view["tab_parts"] = songsterr.place(self.tab.sections, shift, len(view["hits"]), half) if self.tab else []

    def refresh_tab_panel(self, keep_info: bool = False) -> None:
        view = self.view
        tab = self.tab
        self.update_roll()
        ready = view is not None and tab is not None
        has_sections = ready and bool(tab.sections)
        for widget in (self.shift_down, self.shift_up, self.shift_auto):
            widget.configure(state="normal" if ready else "disabled")
        for widget in (self.chart_shift_down, self.chart_shift_up):
            widget.configure(state="normal" if ready else "disabled")
        self.tab_parts_check.configure(state="normal" if has_sections else "disabled")
        self.use_tab_button.configure(state="normal" if has_sections else "disabled")
        self.match_tempo_button.configure(state="normal" if ready and tab.bars else "disabled")
        has_drums = ready and not self.busy and tab.best_part("drums") is not None
        self.tab_drums_button.configure(state="normal" if has_drums else "disabled")
        can_add = (
            ready and not self.busy and view["editable"]
            and any(tab.best_part(SONGSTERR_KIND.get(kind, kind)) is not None for kind in keep_tracks.KINDS)
        )
        self.tab_parts_button.configure(state="normal" if can_add else "disabled")
        if not ready:
            self.shift_label["text"] = ""
            self.chart_shift_label["text"] = "Songsterr line-up"
            if not keep_info:
                self.set_tab_info("Songsterr: pick a song.")
            return
        shift = view["tab_shift"]
        half = view["tab_half"]
        if shift >= 0:
            line = f"Songsterr bar 1 = MIDI bar {1 + shift}"
        else:
            line = f"MIDI bar 1 = Songsterr bar {1 - shift * (2 if half else 1)}"
        self.shift_label["text"] = line
        self.chart_shift_label["text"] = line
        midi_ms = view["bar_ms"][-1] - view["bar_ms"][0]
        tab_ms = tab.seconds() * 1000
        bpm = tab.first_bpm()
        midi_bpm = round(60_000_000 / view["tempos"][0][1]) if view["tempos"] else None
        facts = [f"{tab.count} bars", brief_meters(tab.meter_text())]
        if bpm:
            facts.insert(1, f"{bpm:g} BPM")
        facts.append(song_length(tab_ms))
        lines = [f"Songsterr: {' · '.join(facts)}.  This MIDI: {len(view['hits'])} bars · {view['tempo']} · {song_length(midi_ms)}."]
        drift = (midi_ms - tab_ms) / 1000
        if bpm and midi_bpm and abs(bpm - midi_bpm) >= 1:
            way = "faster" if midi_bpm > bpm else "slower"
            lines.append(f"The MIDI starts {abs(midi_bpm - bpm):g} BPM {way} than the tab.")
        if abs(drift) >= 2:
            lines.append(f"It runs {abs(drift):.0f} s {'longer' if drift > 0 else 'shorter'} overall, so it drifts against the recording.")
        if half:
            lines.append("The MIDI is written in half time: two tab bars make one MIDI bar.")
        if not view["tab_sure"]:
            lines.append("The drum match is weak. Check the line-up by ear and use the ◀ ▶ arrows to move it.")
        if not tab.sections:
            lines.append("This tab has no section names, so the chart keeps the drum-based names.")
        # The line-up itself is shown beside the ◀ ▶ arrows. "Lines up well" is not claimed here:
        # the drum match can be a few bars off and still look good, so only a weak match is flagged.
        short = [
            f"Songsterr: {tab.count} bars",
            f"{bpm:g} BPM" if bpm else "",
            song_length(tab_ms),
            "" if view["tab_sure"] else "weak drum match, check the line-up",
        ]
        if half:
            short.append("half time")
        self.set_tab_info("  ·  ".join(part for part in short if part), " ".join(lines))

    def on_shift(self, step: int) -> None:
        if not self.view or not self.tab:
            return
        self.remember("move the Songsterr line-up")
        self.view["tab_sure"] = False
        self.place_tab(self.view["tab_shift"] + step, self.view["tab_half"])
        self.refresh_tab_panel()
        self.redraw_chart()
        self.set_status(f"{self.shift_label['text']}. Sections moved with it.")

    def on_shift_auto(self) -> None:
        if not self.view or not self.tab:
            return
        shift, score, sure, half = songsterr.fit(self.tab.bar_hits(), self.view["hits"])
        if (shift, half) == (self.view["tab_shift"], self.view["tab_half"]):
            self.view["tab_sure"] = sure
            self.refresh_tab_panel()
            self.set_status("The line-up already matches the drums.")
            return
        self.remember("line up Songsterr")
        self.view["tab_score"] = score
        self.view["tab_sure"] = sure
        self.place_tab(shift, half)
        self.refresh_tab_panel()
        self.redraw_chart()
        self.set_status(f"{self.shift_label['text']}.")

    def on_match_tempo(self) -> None:
        view, tab = self.view, self.tab
        if not view or not tab or not tab.bars:
            return
        lengths = midi_export.tab_bar_lengths(tab.bars, tab.tempos)
        tempos, matched = midi_export.retime_to_tab(
            view["ppq"], view["bounds"], view["tempos"], lengths, view["tab_shift"], view["tab_half"]
        )
        if not matched:
            self.set_status("No MIDI bar lines up with a Songsterr bar at this line-up. Move it with − or + first.")
            return
        changes = len(view["tempos"])
        warning = ""
        if not view["tab_sure"]:
            warning = "\n\nThe drum match is weak, so check the line-up (− / +) first or the timing will follow the wrong bars."
        if changes > 1:
            warning += f"\n\nThis MIDI has {changes} tempo changes. They are replaced by Songsterr's timing wherever the tab covers the song."
        if not messagebox.askyesno(
            "Match Songsterr tempo",
            f"Give each MIDI bar the length of its Songsterr bar? {matched} of {len(view['hits'])} bars line up with the tab. "
            "The notes stay the same; only the timing changes."
            f"{warning}\n\nUndo brings the old timing back. Save MIDI writes the result.",
            parent=self.root,
        ):
            return
        before = view["bar_ms"][-1] - view["bar_ms"][0]
        self.remember("match Songsterr tempo")
        self.stop(drop_audio=True)
        view["tempos"] = tempos
        self.edited("")
        self.refresh_tab_panel()
        after = view["bar_ms"][-1] - view["bar_ms"][0]
        self.set_status(
            f"Matched Songsterr's timing on {matched} bars. The song went from {song_length(before)} to {song_length(after)}. "
            "Use Save MIDI to keep it."
        )

    def on_add_tab_parts(self) -> None:
        """Put Songsterr's guitar, bass and vocal into this MIDI, on its bars, so Save MIDI keeps them."""
        view, tab = self.view, self.tab
        if not view or not tab or self.busy:
            return
        have = {track.kind for track in view["kept"]}
        wanted = []
        for kind in keep_tracks.KINDS:
            part = tab.best_part(SONGSTERR_KIND.get(kind, kind))
            if kind not in have and part is not None:
                wanted.append((kind, part))
        if not wanted:
            self.set_status("Nothing to add. This MIDI already has the parts Songsterr has, or Songsterr has none of them.")
            return
        names = ", ".join(f"{kind} ({part.name})" for kind, part in wanted)
        shift, half = view["tab_shift"], view["tab_half"]
        if not messagebox.askyesno(
            "Add Songsterr's parts",
            f"Add Songsterr's {names} to this MIDI?\n\n"
            f"They are placed on the MIDI's bars the way the line-up has them ({self.shift_label['text'] or 'check the line-up first'}). "
            "The drums are not touched, and parts the MIDI already has are left alone.\n\n"
            "Undo takes them out. Save MIDI writes them into the file.",
            parent=self.root,
        ):
            return
        key, ppq, bounds = view["key"], view["ppq"], list(view["bounds"])
        taken = {track.channel for track in view["kept"]}
        channels = {}
        for kind, _part in wanted:
            channel = next(number for number in range(16) if number != keep_tracks.DRUM_CHANNEL and number not in taken)
            taken.add(channel)
            channels[kind] = channel
        self.set_busy(True)
        self.refresh_tab_panel(keep_info=True)
        self.set_status("Reading Songsterr's parts…")

        def work() -> None:
            built, failed = [], []
            for kind, part in wanted:
                try:
                    notes = self.tab_part_notes(tab, part.index)
                    track = keep_tracks.place_tab(notes, bounds, ppq, channels[kind], notes.program, kind, shift, half)
                except Exception as exc:
                    if not isinstance(exc, (OSError, ValueError, KeyError, TypeError, IndexError)):
                        log_error(type(exc), exc, exc.__traceback__)
                    track = None
                if track is None:
                    failed.append(kind)
                else:
                    built.append(track)
            self.from_worker(lambda: self.finish_add_tab_parts(key, built, failed))

        threading.Thread(target=work, daemon=True).start()

    def finish_add_tab_parts(self, key: str, built: list, failed: list[str]) -> None:
        self.set_busy(False)
        view = self.view
        if view is not None and self.tab is not None:
            self.refresh_tab_panel(keep_info=True)
        if view is None or view["key"] != key:
            self.set_status("Songsterr's parts arrived after you changed songs. Open the song again and retry.")
            return
        problem = f" Could not add {', '.join(failed)}: read error or no notes on these bars." if failed else ""
        if not built:
            self.set_status("Nothing was added." + problem)
            return
        self.remember("add Songsterr parts")
        view["kept"] = list(view["kept"]) + built
        view["generation"] = view.get("generation", 1) + 1
        self.tab_roll_keys.clear()
        self.tab_roll_choices.clear()
        self.update_roll()
        self.refresh_tab_panel(keep_info=True)
        self.set_status(
            f"Added Songsterr's {keep_tracks.summary(built)} to this MIDI.{problem} Save MIDI writes them into the file. Undo takes them out."
        )

    def on_use_tab_drums(self) -> None:
        view, tab = self.view, self.tab
        if not view or not tab or self.busy:
            return
        part = tab.best_part("drums")
        if part is None:
            self.set_status("Songsterr has no drum part for this song.")
            return
        if not messagebox.askyesno(
            "Use Songsterr's drums",
            f"Replace every note in this MIDI with Songsterr's {part.name} part?\n\n"
            + (
                "This MIDI's guitar, bass and vocal go too, since they would no longer sit on the bars. "
                "Songsterr's come in their place.\n\n"
                if view["kept"]
                else ""
            )
            + f"The song becomes the tab's {tab.count} bars (it has {len(view['hits'])} now), with the tab's meters and tempo, "
            "and the ranges are set from its sections.\n\n"
            "Undo brings this MIDI's drums back. Save MIDI writes the result.",
            parent=self.root,
        ):
            return
        key, ppq = view["key"], view["ppq"]
        self.set_busy(True)
        self.refresh_tab_panel(keep_info=True)
        self.set_status("Reading Songsterr's drum part…")

        def work() -> None:
            try:
                _meta, track = songsterr.drum_part(tab)
                drums, error = songsterr.drums_to_midi(track, ppq), ""
                kept = tab_kept(tab, drums, ppq)
            except Exception as exc:
                # Whatever goes wrong here, the finder must come back from "busy".
                if not isinstance(exc, (OSError, ValueError, KeyError, TypeError)):
                    log_error(type(exc), exc, exc.__traceback__)
                drums, kept, error = None, [], f"Songsterr's drum part could not be read ({exc})."
            self.from_worker(lambda: self.finish_tab_drums(key, tab, drums, error, kept))

        threading.Thread(target=work, daemon=True).start()

    def finish_tab_drums(
        self,
        key: str,
        tab: songsterr.Tab,
        drums: songsterr.TabDrums | None,
        error: str,
        kept: list | None = None,
    ) -> None:
        self.set_busy(False)
        view = self.view
        if view is not None and self.tab is not None:
            self.refresh_tab_panel(keep_info=True)
        if drums is None:
            self.set_status(error)
            return
        if view is None or view["key"] != key:
            self.set_status("Songsterr's drums arrived after you changed songs. Open the song again and retry.")
            return
        count = len(drums.bounds) - 1
        if not drums.ticks:
            self.set_status("Songsterr's drum part has no notes.")
            return
        sections = tab.sections if tab.count == count and tab.sections else drums.sections
        self.remember("use Songsterr's drums")
        self.stop(drop_audio=True)
        self.pedal.reset()
        view["ticks"] = drums.ticks
        # The MIDI's own guitar and bass would no longer sit on the bars, so Songsterr's take their place.
        view["kept"] = list(kept or [])
        view["bounds"] = drums.bounds
        view["tempos"] = midi_export.clean_tempos(drums.tempos)
        view["meters"] = drums.meters
        view["parts"] = suggest_sections.song_parts([tuple(item) for item in drums.ticks], drums.bounds)
        view["tab_parts"] = list(sections)
        view["tab_shift"] = 0
        view["tab_half"] = False
        view["tab_sure"] = True
        view["tab_score"] = 1.0
        view["bars_changed"] = True
        notes: list[str] = []
        try:
            view["divisions"], notes = songsterr.divisions_from_sections(sections, count)
            self.show_tab_parts.set(True)
        except ValueError:
            for name, (start, end) in view["divisions"].items():
                start = min(max(1, start), count)
                view["divisions"][name] = [start, min(max(start, end), count)]
            notes.append("The tab has no sections, so the ranges were only trimmed to fit. Check them.")
        self._loading = True
        self.loop_on.set(False)
        self.loop_start.set("")
        self.loop_bars.set("")
        self._loading = False
        self.selection = None
        self.chart.show_selection(None, None)
        changed = []
        if drums.moved:
            changed.append(f"{sum(drums.moved.values())} Guitar Pro drum sounds were moved to the nearest standard drum")
        if drums.dropped:
            changed.append(f"{sum(drums.dropped.values())} notes with no drum sound were left out")
        extra = (" " + ". ".join(changed) + ".") if changed else ""
        if view["kept"]:
            extra += f" Songsterr's {keep_tracks.summary(view['kept'])} came with it."
        self.edited(
            f"Switched to Songsterr's {drums.part_name}: {count} bars, {len(drums.ticks)} hits.{extra} "
            + " ".join(notes)
            + " Undo brings the old drums back. Use Save MIDI to keep it."
        )
        self.refresh_tab_panel()

    def build_menus(self) -> None:
        self._menus: list[tk.Menu] = []

        def make() -> tk.Menu:
            menu = tk.Menu(
                self.root,
                tearoff=False,
                bg=FIELD,
                fg=TEXT,
                activebackground=ACCENT,
                activeforeground=ACCENT_INK,
                disabledforeground=DISABLED_TEXT,
                selectcolor=TEXT,
                relief="flat",
                bd=1,
                font=UI_FONT,
            )
            self._menus.append(menu)
            return menu

        self.entries: dict[str, MenuEntry] = {}

        def add(menu: tk.Menu, key: str, label: str, command, accelerator: str = "", prefix: str = "") -> MenuEntry:
            menu.add_command(label=label, command=command, accelerator=accelerator)
            entry = MenuEntry([(menu, menu.index("end"))], prefix)
            self.entries[key] = entry
            return entry

        file = self.file_menu = make()
        add(file, "open", "Open MIDI…", self.open_midi_file, "Ctrl+O")
        add(file, "save", "Save MIDI for RC-10R…", self.open_export, "Ctrl+S")
        add(file, "copy", "Copy ranges", self.copy_ranges)
        add(file, "add", "Add to song list…", self.on_add)
        file.add_separator()
        add(file, "source", "Source MIDI folder…", self.choose_source_folder)
        add(file, "show_source", "Show source folder", lambda: self.show_folder(self.source_folder()))
        add(file, "final", "Final MIDI folder…", self.choose_output_folder)
        add(file, "show_final", "Show final folder", lambda: self.show_folder(self.output_folder()))
        add(file, "refresh", "Refresh song list", self.refresh_sources, "F5")
        file.add_separator()
        add(file, "quit", "Quit", self.on_quit, "Ctrl+Q")

        self.bars_menu = make()
        bars_cascade = make()
        places: dict[str, list[tuple[tk.Menu, int]]] = {}
        for menu in (self.bars_menu, bars_cascade):
            for key, label, _fill in DIVISIONS:
                menu.add_command(label=f"Set as {label}", command=lambda key=key: self.on_assign(key))
                places.setdefault(key, []).append((menu, menu.index("end")))
            menu.add_separator()
            menu.add_command(label="Delete bars", accelerator="Del", command=self.on_delete_bars)
            places.setdefault("delete", []).append((menu, menu.index("end")))
            menu.add_command(label="Blank bars (keep their time)", command=self.on_blank_bars)
            places.setdefault("blank", []).append((menu, menu.index("end")))
        self.assign_buttons = [MenuEntry(places[key]) for key, _label, _fill in DIVISIONS]
        self.delete_button = MenuEntry(places["delete"])
        self.blank_button = MenuEntry(places["blank"])

        edit = self.edit_menu = make()
        self.undo_button = add(edit, "undo", "Undo", self.on_undo, "Ctrl+Z")
        self.redo_button = add(edit, "redo", "Redo", self.on_redo, "Ctrl+Y")
        edit.add_separator()
        edit.add_cascade(label="Selected bars", menu=bars_cascade)
        edit.add_separator()
        add(edit, "rename", "Song name…", self.rename_song)

        view = self.view_menu = make()
        add(view, "zoom_in", "Zoom in", lambda: self.on_zoom(1), "Ctrl++")
        add(view, "zoom_out", "Zoom out", lambda: self.on_zoom(-1), "Ctrl+−")
        view.add_separator()
        view.add_checkbutton(label="Show Songsterr sections", variable=self.show_tab_parts, command=self.redraw_chart)
        self.tab_parts_check = MenuEntry([(view, view.index("end"))])
        view.add_separator()
        add(view, "bigger", "Bigger text", lambda: self.step_text_scale(10))
        add(view, "smaller", "Smaller text", lambda: self.step_text_scale(-10))
        add(view, "normal", "Normal text size", lambda: self.step_text_scale(0))
        view.add_separator()
        view.add_command(label="Color scheme", state="disabled")
        for name in ("Ink", "Dusk", "Paper"):
            view.add_radiobutton(label=name, variable=self.theme_var, value=name, command=self.on_theme)
        view.add_separator()
        add(view, "colors", "Customize colors…", self.customize_colors)

        tab = self.songsterr_menu = make()
        for kind in songsterr.PART_KINDS:
            add(tab, f"part_{kind}", f"Open the {PART_NOUNS[kind]} tab", lambda kind=kind: self.open_songsterr(kind))
        self.parts_menu = make()
        tab.add_cascade(label="Open another part", menu=self.parts_menu)
        self.parts_cascade = MenuEntry([(tab, tab.index("end"))])
        add(tab, "search", "Search Songsterr for this song", self.search_songsterr)
        tab.add_separator()
        self.shift_label = add(tab, "shift_label", "Line-up: —", lambda: None, prefix="Line-up: ")
        self.shift_label.configure(state="disabled")
        self.shift_down = add(tab, "shift_down", "Move the tab one bar earlier", lambda: self.on_shift(-1))
        self.shift_up = add(tab, "shift_up", "Move the tab one bar later", lambda: self.on_shift(1))
        self.shift_auto = add(tab, "shift_auto", "Line up automatically", self.on_shift_auto)
        tab.add_separator()
        self.use_tab_button = add(tab, "use_tab", "Use Songsterr sections", self.on_use_tab)
        self.match_tempo_button = add(tab, "match", "Match Songsterr tempo…", self.on_match_tempo)
        self.tab_drums_button = add(tab, "tab_drums", "Use Songsterr's drums for the whole song…", self.on_use_tab_drums)
        self.tab_parts_button = add(tab, "tab_parts_add", "Add Songsterr's guitar, bass and vocal to this MIDI…", self.on_add_tab_parts)

        self.help_menu = make()
        add(self.help_menu, "tips", "Chart and keyboard tips", self.show_tips)

        for menu in (file, edit, view, tab, self.bars_menu, bars_cascade):
            menu.configure(postcommand=self.refresh_menu)
        keys = {
            "<Control-o>": self.open_midi_file,
            "<Control-s>": self.open_export,
            "<Control-q>": self.on_quit,
            "<F5>": self.refresh_sources,
            "<Control-plus>": lambda: self.on_zoom(1),
            "<Control-equal>": lambda: self.on_zoom(1),
            "<Control-minus>": lambda: self.on_zoom(-1),
        }
        for sequence, command in keys.items():
            self.root.bind_all(sequence, lambda _event, command=command: (command(), "break")[1])
        for sequence, command in (("<Control-z>", self.on_undo), ("<Control-y>", self.on_redo)):
            self.root.bind_all(sequence, lambda _event, command=command: None if self.typing_focus() else (command(), "break")[1])

    def refresh_menu(self) -> None:
        def enable(key: str, on: bool) -> None:
            self.entries[key].configure(state="normal" if on else "disabled")

        view = self.view
        enable("save", bool(view))
        enable("copy", bool(view))
        enable("add", bool(view and view["editable"] and not self.busy))
        enable("rename", bool(view))
        enable("zoom_in", bool(view) and self.chart.can_zoom(1))
        enable("zoom_out", bool(view) and self.chart.can_zoom(-1))
        enable("search", bool(self.songsterr_search))
        tab = self.link_tab
        for kind in songsterr.PART_KINDS:
            noun = PART_NOUNS[kind]
            part = tab.best_part(kind) if tab else None
            if part is not None:
                self.entries[f"part_{kind}"].configure(state="normal", text=f"Open the {noun} tab · {part.name}")
            elif tab is not None:
                self.entries[f"part_{kind}"].configure(state="disabled", text=f"No {noun} tab on Songsterr")
            else:
                self.entries[f"part_{kind}"].configure(state="disabled", text=f"Open the {noun} tab")
        self.parts_menu.delete(0, "end")
        for part in tab.parts if tab else []:
            self.parts_menu.add_command(label=part.name, command=lambda index=part.index: self.open_songsterr_part(index))
        self.parts_cascade.configure(state="normal" if tab and tab.parts else "disabled")
        self.entries["source"].configure(text=f"Source MIDI folder…   ({short_path(self.source_folder())})")
        self.entries["final"].configure(text=f"Final MIDI folder…   ({short_path(self.output_folder())})")

    def on_text_scale(self) -> None:
        value = int(round(self.text_scale.get() / 5) * 5)
        if value != self.text_scale.get():
            self.text_scale.set(value)
        if value == self._applied_scale:
            return
        self._applied_scale = value
        scale = value / 100
        scale_fonts(self.root, scale)
        self.scale_label["text"] = f"{value}%"
        self.settings["textScale"] = scale
        if self._scale_job is not None:
            self.root.after_cancel(self._scale_job)
        self._scale_job = self.root.after(150, lambda: self.chart.set_scale(scale))

    def on_theme(self) -> None:
        """Switch the color scheme and redraw what is already on screen."""
        self.apply_scheme()

    def apply_scheme(self) -> None:
        """Paint the chosen scheme, including any colors saved for it."""
        if not hasattr(self, "body"):
            return
        name = install_theme(self.theme_var.get(), theme.saved_overrides(self.settings, self.theme_var.get()))
        self.theme_name = name
        self.theme_var.set(name)
        self.settings["theme"] = name
        apply_theme(self.root)
        applied = self._applied_scale if self._applied_scale is not None else int(self.text_scale.get())
        scale_fonts(self.root, applied / 100)
        dark_titlebar(self.root, page_is_dark())
        self.recolor()
        refresh = getattr(self, "_refresh_colors", None)
        if refresh:
            refresh()

    def recolor(self) -> None:
        """Repaint widgets that were given a color when they were created."""
        self.root.configure(bg=INK)
        self.body.configure(bg=LINE)
        self.right_area.canvas.configure(bg=INK)
        self.neck_dock.canvas.configure(bg=INK)
        self.cover_holder.configure(bg=FIELD, highlightbackground=LINE)
        self.cover_label.configure(bg=FIELD, fg=MUTED)
        for menu in self._menus:
            menu.configure(
                bg=FIELD, fg=TEXT, activebackground=ACCENT, activeforeground=ACCENT_INK,
                disabledforeground=DISABLED_TEXT, selectcolor=TEXT,
            )
        self.chart.canvas.configure(bg=preview_ui.CHART_BG)
        if self.chart._hits:
            drawn = self.chart
            drawn.draw(
                drawn._hits, drawn._divisions, drawn._parts, drawn._lanes,
                drawn._crashes, drawn._meters, drawn._times,
            )
        self.roll.canvas.configure(bg=drum_roll.CHART_BG)
        self.roll._dirty = True
        self.roll.redraw()
        for lane in self.tab_roll.lanes.values():
            lane.canvas.configure(bg=tab_roll.CHART_BG)
            lane._dirty = True
            lane.redraw()
        self.fingerboard.canvas.configure(bg=tab_roll.CHART_BG)
        self.fingerboard.reset()
        self.guitarboard.canvas.configure(bg=tab_roll.CHART_BG)
        self.guitarboard.reset()
        self.bassboard.canvas.configure(bg=tab_roll.CHART_BG)
        self.bassboard.reset()
        self.tab_roll.sync_board()

    def customize_colors(self) -> None:
        """A dialog of the colors that can be changed for the current scheme."""
        existing = getattr(self, "_color_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.lift()
                    return
            except tk.TclError:
                pass
        dialog = tk.Toplevel(self.root)
        self._color_dialog = dialog
        dialog.title("Customize colors")
        dialog.configure(bg=INK)
        dialog.transient(self.root)
        dialog.resizable(False, True)
        dialog.minsize(420, 360)
        dark_titlebar(dialog, page_is_dark())
        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1)
        ttk.Label(frame, text="Customize colors", style="Song.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            frame,
            text="Saved for this scheme. Pick a swatch to change it.",
            style="Muted.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(2, 10))

        canvas = tk.Canvas(frame, bg=INK, highlightthickness=0, width=400, height=420, bd=0)
        bar = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview, style="Dark.Vertical.TScrollbar")
        canvas.configure(yscrollcommand=bar.set)
        canvas.grid(row=2, column=0, sticky="nsew")
        bar.grid(row=2, column=1, sticky="ns")
        inner = ttk.Frame(canvas)
        window = canvas.create_window(0, 0, window=inner, anchor="nw")
        inner.columnconfigure(0, weight=1)

        swatches: dict[str, tk.Label] = {}

        def paint(slot: str) -> None:
            color = theme.slot_value(slot)
            ink = "#14110e" if drum_roll.luminance(color) > 0.55 else "#f7f4ee"
            swatches[slot].configure(bg=color, fg=ink, text=color)

        def refresh() -> None:
            try:
                if not dialog.winfo_exists():
                    self._refresh_colors = None
                    return
            except tk.TclError:
                self._refresh_colors = None
                return
            dialog.configure(bg=INK)
            canvas.configure(bg=INK)
            dark_titlebar(dialog, page_is_dark())
            for slot in swatches:
                paint(slot)

        self._refresh_colors = refresh

        def choose(slot: str, label: str) -> None:
            _rgb, picked = colorchooser.askcolor(color=theme.slot_value(slot), parent=dialog, title=label)
            if not picked:
                return
            self.set_scheme_color(slot, picked)

        row = 0
        for group, slots in theme.SLOTS:
            ttk.Label(inner, text=group, style="Section.TLabel").grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 2))
            row += 1
            for slot, label, _bucket, _attr in slots:
                ttk.Label(inner, text=label).grid(row=row, column=0, sticky="w", padx=(8, 12), pady=2)
                swatch = tk.Label(inner, text="", width=10, font=SMALL_FONT, cursor="hand2", relief="flat")
                swatch.grid(row=row, column=1, sticky="e", pady=2)
                swatch.bind("<Button-1>", lambda _event, slot=slot, label=label: choose(slot, label))
                swatches[slot] = swatch
                paint(slot)
                row += 1

        def fit(_event: tk.Event | None = None) -> None:
            region = canvas.bbox("all")
            if region:
                canvas.configure(scrollregion=region)
            width = canvas.winfo_width()
            canvas.itemconfigure(window, width=width if width > 20 else 400)

        inner.bind("<Configure>", fit)
        canvas.bind("<Configure>", fit)

        buttons = ttk.Frame(frame)
        buttons.grid(row=3, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Reset this scheme", command=self.reset_scheme_colors).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="Close", command=dialog.destroy).pack(side="left")

        def forget(event: tk.Event) -> None:
            if event.widget is not dialog:
                return
            if getattr(self, "_refresh_colors", None) is refresh:
                self._refresh_colors = None

        def wheel(event: tk.Event) -> str:
            canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
            return "break"

        def bind_wheel(widget: tk.Misc) -> None:
            widget.bind("<MouseWheel>", wheel)
            for child in widget.winfo_children():
                bind_wheel(child)

        bind_wheel(dialog)
        dialog.bind("<Destroy>", forget)
        dialog.update_idletasks()
        fit()

    def set_scheme_color(self, slot: str, value: str) -> None:
        """Remember one color for the current scheme and repaint."""
        chosen = theme.normalize_hex(value)
        if chosen is None or slot not in theme.SLOT_INDEX:
            return
        stored = self.settings.get("colorOverrides")
        if not isinstance(stored, dict):
            stored = {}
            self.settings["colorOverrides"] = stored
        current = stored.get(self.theme_name)
        if not isinstance(current, dict):
            current = {}
            stored[self.theme_name] = current
        if chosen == theme.base_color(self.theme_name, slot).lower():
            current.pop(slot, None)
            if not current:
                stored.pop(self.theme_name, None)
        else:
            current[slot] = chosen
        self.apply_scheme()

    def reset_scheme_colors(self) -> None:
        """Drop the saved colors for the current scheme and use its own again."""
        stored = self.settings.get("colorOverrides")
        if isinstance(stored, dict):
            stored.pop(self.theme_name, None)
        self.apply_scheme()

    def step_text_scale(self, step: int) -> None:
        low, high = TEXT_SCALES
        value = 100 if step == 0 else max(low, min(high, self.text_scale.get() + step))
        self.text_scale.set(value)
        self.on_text_scale()

    def on_wheel(self, event: tk.Event):
        """The wheel moves the page up and down. Shift or Ctrl zooms instead."""
        return self._wheel(self._under_pointer(event), event.delta, bool(event.state & 0x0005))

    def on_zoom_wheel(self, event: tk.Event):
        """Shift+wheel or Ctrl+wheel zooms in toward the pointer, and out the other way."""
        return self._wheel(self._under_pointer(event), event.delta, True)

    def _wheel(self, widget: tk.Misc | None, delta: int, shift: bool):
        """Scroll the page, or zoom when shift is held. 'break' when this handled the wheel."""
        if shift:
            if not self.right_area.contains(widget):
                return
            direction = 1 if delta > 0 else -1
            # Over a roll, zooming in shows less time. Over the chart, the bars get bigger.
            if self._inside(widget, self.roll) or self._inside(widget, self.tab_roll) or self._inside(widget, self.fingerboard) or self._inside(widget, self.guitarboard) or self._inside(widget, self.bassboard):
                self.roll.zoom(-direction)
            else:
                self.on_zoom(direction)
            return "break"
        if self._inside(widget, self.neck_dock):
            self.neck_dock.scroll(-1 if delta > 0 else 1)
            return "break"
        if self.right_area.contains(widget):
            self.right_area.scroll(-1 if delta > 0 else 1)
            return "break"

    def _under_pointer(self, event: tk.Event):
        try:
            return self.root.winfo_containing(event.x_root, event.y_root)
        except tk.TclError:
            return None

    def _inside(self, widget: tk.Misc | None, ancestor: tk.Misc) -> bool:
        return widget is not None and str(widget).startswith(str(ancestor))

    def show_tips(self) -> None:
        messagebox.showinfo(
            "Chart and keyboard tips",
            "Chart\n"
            "• Click a bar to select it. Shift+drag selects a range. Drag the chart sideways to move along it.\n"
            "• Play or Space starts from the selected bar. Double-click a bar to play from it.\n"
            "• Below the bars: click to clear the selection. Right-drag adds silent bars.\n"
            "• The mouse wheel scrolls the page up and down. Shift + wheel zooms in; the other way zooms out.\n"
            "• Drag a drum roll or a guitar, bass or vocal lane sideways to move through the song.\n"
            "• Fretboard on a guitar or bass lane shows that neck. It stays hidden until the button "
            "is on. A single note is marked with its fret. A chord is marked with finger numbers, "
            "the 1st finger on the lowest fret, and the chord's name. Notes that sit on one fret, "
            "such as a drop-tuning power chord, are a 1st-finger barre. A string turns the part's "
            "color while it is sounding and stays grey the rest of the time. The notes at the nut are the "
            "open strings from the tab, so another tuning is labeled the same way as the lane. "
            "Cello on that lane switches its picture to the cello neck. Guitar on a vocal lane "
            "rewrites that melody as guitar tab, in standard tuning, and shows it on the guitar "
            "fretboard. Hearing stays the vocal. The necks stay on screen "
            "while the page scrolls. The wheel over a neck moves it when it is taller than the window.\n"
            "• Cello on a guitar, bass or vocal lane rewrites that part on the four cello strings, "
            "in 1st through 4th position. The fingers sit a half step apart: on the A string, "
            "1st position is B, C, C# and D, with one step below the 1st finger and one step "
            "above the 4th (shown as 4+). On the A string, 2nd position starts on C#, 3rd on D, and "
            "4th on E, the note your 1st finger plays when the thumb meets the heel. The note name "
            "and finger are what you play, and 2nd, 3rd or 4th is written above the note. The "
            "fingerboard shows the neck through 4th position, and the chart narrows to make room "
            "for it. The body begins where it does on a cello, partway through 4th position, around "
            "F#. That is the landmark for the position. The 4th finger, G, is already over the body. "
            "An open dot shows the next fingering. When that note is in a new position, it says so: "
            "to 1st, to 2nd, to 3rd, or to 4th. "
            "It says when the part was shifted "
            "by octaves to fit. The octave box can put it back as written, or one or two octaves "
            "either way. That changes the fingering on screen, not the part you hear.\n\n"
            "Keys\n"
            "• Space plays and pauses.\n"
            "• Left and Right move the loop; Shift resizes it.\n"
            "• Delete removes the selected bars.\n"
            "• Ctrl+Z and Ctrl+Y undo and redo.\n\n"
            "Ranges\n"
            "• Type start × length into Rhythm Converter.\n"
            "• The intro and ending play once. Patterns and fills loop.",
            parent=self.root,
        )

    def ask_fields(self, title: str, fields: list[tuple[str, str]], note: str = "") -> list[str] | None:
        """A small dialog with one entry per field. None if cancelled."""
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.configure(bg=INK)
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dark_titlebar(dialog, page_is_dark())
        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill="both", expand=True)
        if note:
            ttk.Label(frame, text=note, style="Muted.TLabel", wraplength=400, justify="left").pack(anchor="w", pady=(0, 10))
        entries = []
        for label, value in fields:
            ttk.Label(frame, text=label, style="Section.TLabel").pack(anchor="w")
            entry = ttk.Entry(frame, width=44)
            entry.insert(0, value)
            entry.pack(fill="x", pady=(2, 8))
            entries.append(entry)
        result: list[str] = []

        def done(_event: object = None) -> None:
            result.extend(entry.get().strip() for entry in entries)
            dialog.destroy()

        row = ttk.Frame(frame)
        row.pack(anchor="e", pady=(4, 0))
        ttk.Button(row, text="Cancel", command=dialog.destroy).pack(side="right")
        ttk.Button(row, text="OK", style="Accent.TButton", command=done).pack(side="right", padx=(0, 8))
        dialog.bind("<Return>", done)
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        entries[0].focus_set()
        entries[0].select_range(0, "end")
        dialog.grab_set()
        self.root.wait_window(dialog)
        return result or None

    def rename_song(self) -> None:
        view = self.view
        if not view:
            return
        answer = self.ask_fields(
            "Song name",
            [("Artist", view["artist"]), ("Song title", view["title"])],
            "Used to find the Songsterr tab and the album cover.",
        )
        if not answer or not answer[1]:
            return
        artist, title = answer[0] or "Unknown", answer[1]
        if (artist, title) == (view["artist"], view["title"]):
            return
        view["artist"], view["title"] = artist, title
        self.heading["text"] = f"{artist} — {title}"
        for entry, value in ((self.artist, artist), (self.title, title)):
            entry.delete(0, "end")
            entry.insert(0, value)
        self.request_songsterr(artist, title)
        self.load_cover(artist, title)
        self.set_status(f"Renamed to {artist} — {title}; looking up Songsterr again.")

    def set_tab_info(self, text: str, full: str = "") -> None:
        self.tab_info["text"] = text
        self.tab_tip["text"] = full if full and full != text else ""

    def source_folder(self) -> Path:
        chosen = self.settings.get("sourceFolder")
        if chosen:
            return Path(chosen)
        return chart.drum_root(self.catalog or load_catalog(chart.ensure_song_list()))

    def output_folder(self) -> Path:
        chosen = self.settings.get("finalFolder")
        return Path(chosen) if chosen else EXPORTS

    def choose_folder(self, key: str, title: str, current: Path) -> Path | None:
        chosen = filedialog.askdirectory(
            parent=self.root, title=title, initialdir=str(current if current.is_dir() else ROOT), mustexist=True
        )
        if not chosen:
            return None
        self.settings[key] = str(Path(chosen))
        try:
            save_settings(self.settings)
        except OSError as exc:
            self.set_status(f"The folder is set for now, but it could not be remembered: {exc}")
        return Path(chosen)

    def choose_source_folder(self) -> None:
        folder = self.choose_folder("sourceFolder", "Folder with your source drum MIDIs", self.source_folder())
        if folder:
            self.refresh_sources()
            count = len(self.file_by_iid)
            self.set_status(f"Source folder: {folder}. {count} file{'s' if count != 1 else ''} not in the song list yet. Click one to parse it.")

    def choose_output_folder(self) -> None:
        folder = self.choose_folder("finalFolder", "Folder for finished RC-10R MIDIs", self.output_folder())
        if folder:
            self.set_status(f"Save MIDI now saves into {folder}.")

    def show_folder(self, folder: Path) -> None:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(folder)
        except OSError as exc:
            self.set_status(f"Could not open {folder}: {exc}")

    def refresh_sources(self) -> None:
        folder = self.source_folder()
        self.source_files = scan_midi(folder) if folder.is_dir() else []
        self.reload_songs()
        if not folder.is_dir():
            self.set_status(f"The source folder is missing: {folder}. Set it under File.")

    def poll_sources(self) -> None:
        try:
            while True:
                folder, files = self.scan_queue.get_nowait()
                if folder == str(self.source_folder()) and files != self.source_files:
                    added = len(set(files) - set(self.source_files))
                    self.source_files = files
                    self.reload_songs()
                    if added:
                        self.set_status(f"Found {added} new MIDI file{'s' if added != 1 else ''} in the source folder.")
        except queue.Empty:
            pass
        if not self.scanning:
            self.scanning = True
            folder = self.source_folder()

            def work() -> None:
                try:
                    files = scan_midi(folder) if folder.is_dir() else []
                except OSError:
                    files = self.source_files
                self.scan_queue.put((str(folder), files))
                self.scanning = False

            threading.Thread(target=work, daemon=True).start()
        self.root.after(SCAN_MS, self.poll_sources)

    def on_quit(self) -> None:
        unsaved = self.unsaved_songs()
        if unsaved and not messagebox.askyesno(
            "Quit",
            f"{unsaved} song{'s have' if unsaved != 1 else ' has'} edits that are not saved as a MIDI file. Quit anyway?",
            parent=self.root,
        ):
            return
        try:
            self.stop()
        except Exception:
            pass
        if self.pedal_window:
            try:
                self.pedal_window.close()
            except Exception:
                pass
        if self.root.state() == "normal":
            self.settings["geometry"] = self.root.geometry()
        try:
            save_settings(self.settings)
        except OSError:
            pass
        clear_previews()
        self.root.destroy()

    def open_midi_file(self) -> None:
        start = self.source_folder()
        chosen = filedialog.askopenfilename(
            parent=self.root,
            title="Open a MIDI file",
            initialdir=str(start if start.is_dir() else ROOT),
            filetypes=[("MIDI files", "*.mid *.midi *.kar"), ("All files", "*.*")],
        )
        if chosen:
            self.saved_list.selection_set(())
            self.open_source(Path(chosen))

    def open_source(self, path: Path) -> None:
        artist, title = guess_artist_title(path)
        artist = source_artist(path, self.source_folder(), {artist_key(song["artist"]): song["artist"] for song in self.songs})
        if artist == "Other files":
            artist = ""
        self.results.selection_clear(0, "end")
        session = self.sessions.get(session_key(path, True))
        if session is not None and session["stamp"] == file_stamp(path):
            self.show_file(path, artist, title, {}, editable=True, summary="")
        else:
            self.set_status(f"Parsing {path.name}…")
            self.root.update_idletasks()
            try:
                midi = chart.parse_midi(path)
                _hits, _meters, boundaries = chart.build_measures(midi)
                idea = suggest_sections.suggest(midi["events"], boundaries)
            except Exception as exc:
                messagebox.showerror("Open MIDI", f"{path.name} could not be read as a drum MIDI.\n\n{exc}", parent=self.root)
                self.set_status(f"Could not parse {path.name}.")
                return
            self.show_file(path, artist or "Unknown", title, idea.divisions, editable=True, summary=idea.summary, midi=midi)
            self.set_status(f"Parsed {path.name}. If Songsterr finds the wrong tab, fix the name under Edit › Song name….")
        self.artist.delete(0, "end")
        self.artist.insert(0, self.view["artist"] if self.view["artist"] != "Unknown" else "")
        self.title.delete(0, "end")
        self.title.insert(0, self.view["title"])

    def on_use_tab(self) -> None:
        view = self.view
        if not view or not self.tab or not view.get("tab_parts"):
            self.set_status("Songsterr has no sections to use for this song.")
            return
        try:
            divisions, notes = songsterr.divisions_from_sections(view["tab_parts"], len(view["hits"]))
        except ValueError as exc:
            self.set_status(str(exc))
            return
        if divisions == view["divisions"]:
            self.set_status("The ranges already match Songsterr's sections. " + " ".join(notes))
            return
        self.remember("use Songsterr sections")
        view["divisions"] = divisions
        self.show_tab_parts.set(True)
        self.stop()
        self.pedal.reset()
        self.sync_entries()
        self.redraw_chart()
        self.refresh_transport()
        self.update_pedal_display()
        self.set_status("Set from Songsterr. " + " ".join(notes) + " Undo puts the old ranges back.")

    def open_songsterr(self, kind: str = "drums") -> None:
        part = self.link_tab.best_part(kind) if self.link_tab else None
        if part is not None:
            self.open_songsterr_part(part.index)
        else:
            self.search_songsterr()

    def open_songsterr_part(self, index: int) -> None:
        if self.link_tab is not None:
            os.startfile(self.link_tab.part_url(index))

    def search_songsterr(self) -> None:
        if self.songsterr_search:
            os.startfile(self.songsterr_search)

    def on_zoom(self, direction: int) -> None:
        if not self.view or not self.chart.can_zoom(direction):
            return
        self.chart.zoom(direction)
        self.refresh_zoom()

    def refresh_zoom(self) -> None:
        self.refresh_menu()

    def refresh_transport(self) -> None:
        if self.playing and self.playing.get("paused"):
            self.pause_button.configure(text="Resume", state="normal")
        elif self.playing:
            self.pause_button.configure(text="Pause", state="normal")
        else:
            self.pause_button.configure(text="Pause", state="disabled")
        # The button between the line-up arrows: Play when stopped or paused, Pause while playing.
        playing_now = bool(self.playing) and not self.playing.get("paused")
        self.chart_play.configure(text="Pause" if playing_now else "Play", state="normal" if self.view else "disabled")
        self.refresh_speed(keep_text=self.root.focus_get() is self.bpm_entry)
        self.update_roll()
        chosen = "normal" if self.selection and self.view else "disabled"
        if self.selection and self.view:
            start, end = self.selection
            self.bars_button["text"] = (f"Bar {start}" if start == end else f"Bars {start}–{end}") + "  ▾"
        else:
            self.bars_button["text"] = "Selected bars  ▾"
        self.delete_button.configure(state=chosen)
        self.blank_button.configure(state=chosen)
        for button in self.assign_buttons:
            button.configure(state=chosen)
        self.export_button.configure(state="normal" if self.view else "disabled")
        self.refresh_history()

    def cancel_tick(self) -> None:
        if self.after_id:
            self.root.after_cancel(self.after_id)
            self.after_id = None

    def stop(self, drop_audio: bool = False) -> None:
        self.roll_place = None
        self.play_token += 1
        self.preparing = False
        self.playing = None
        self.pending_start = None
        self.pending_hold = False
        self.pending_pedal = False
        self.cancel_tick()
        close_preview()
        self.device_open = False
        winsound.PlaySound(None, winsound.SND_PURGE)
        self.chart.hide_playhead()
        self.pedal.reset()
        self.pedal.set_clock(None)
        self.update_pedal_display()
        if drop_audio:
            self.rendered_generation = None
        self.refresh_transport()

    def on_add(self) -> None:
        if not self.view or not self.view["editable"]:
            return
        try:
            divisions = self.current_divisions()
        except ValueError as exc:
            self.set_status(str(exc))
            return
        self.view["divisions"] = divisions
        artist = self.view["artist"]
        title = self.view["title"]
        typed = "\n".join(typing_lines(divisions))
        if self.view.get("bars_changed") and not messagebox.askyesno(
            "Bar edits are not in the file",
            "You deleted, blanked, or added bars. Add to song list keeps the original MIDI, so these ranges "
            "would point at the original bars.\n\n"
            "To keep the edits, use Save MIDI for RC-10R instead. Add the original file anyway?",
        ):
            self.set_status("Not added.")
            return
        if not messagebox.askyesno(
            "Add to song list", f"Add {artist} — {title} with these ranges?\n\n{typed}", parent=self.root
        ):
            self.set_status("Not added.")
            return
        self.set_busy(True)
        self.set_status("Adding to the song list…")
        note = ""
        path = self.view["path"]
        threading.Thread(
            target=self.add_worker,
            args=(path, artist, title, divisions, note),
            daemon=True,
        ).start()

    def add_worker(self, path: Path, artist: str, title: str, divisions: dict, note: str) -> None:
        try:
            report, song = add_to_list(path, artist, title, divisions, note)
            error = ""
        except Exception as exc:
            report, error, song = "", str(exc), ""
        self.from_worker(lambda: self.finish_add(report, error, song))

    def finish_add(self, report: str, error: str, song: str) -> None:
        self.set_busy(False)
        if error:
            self.set_status(error)
            return
        self.reload_songs()
        saved = next((item for item in self.songs if item["id"] == song), None)
        if saved is not None:
            self.forget_session(chart.drum_root(self.catalog) / saved["file"])
        iid = self.song_iids.get(song)
        if iid:
            self.saved_list.selection_set(iid)
            self.saved_list.focus(iid)
            self.saved_list.see(iid)
            self.on_saved()
        self.set_status(report.splitlines()[0] + "  Type the ranges into Rhythm Converter.")

    def copy_ranges(self) -> None:
        if not self.view:
            return
        try:
            divisions = self.current_divisions() if self.view["editable"] else self.view["divisions"]
        except ValueError as exc:
            self.set_status(str(exc))
            return
        lines = typing_lines(divisions)
        kit = self.view.get("kit")
        if kit:
            lines.insert(0, f"RC-10R kit: {kit}")
        text = "\n".join(lines)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.set_status("Ranges copied.")

    def export_data(self, mode: str, with_parts: bool = True) -> tuple[bytes, dict[str, list[int]], int]:
        """The MIDI to save. The guitar, bass and vocal ride along as extra tracks unless with_parts is off."""
        view = self.view
        name = f"{view['artist']} - {view['title']} drums"
        kept = view.get("kept") or []
        if mode == "parts":
            ranges: list = []
            events, tempos, bounds, meters, divisions = midi_export.pedal_parts(
                view["ticks"], view["tempos"], view["bounds"], view["meters"], view["divisions"], ranges
            )
            kept = keep_tracks.copy_ranges(kept, ranges)
        else:
            events, tempos, bounds, meters = view["ticks"], view["tempos"], view["bounds"], view["meters"]
            divisions = {key: list(span) for key, span in view["divisions"].items()}
        data = midi_export.build(
            view["ppq"], events, tempos, bounds, meters, name, extra=kept if with_parts else None
        )
        return data, divisions, len(bounds) - 1

    def open_export(self) -> None:
        view = self.view
        if not view:
            self.set_status("Pick a saved song or download a file first.")
            return
        try:
            if view["editable"]:
                view["divisions"] = self.current_divisions()
        except ValueError as exc:
            self.set_status(str(exc))
            return
        count = len(view["hits"])
        for key, label, _fill in DIVISIONS:
            start, end = view["divisions"][key]
            if start < 1 or end > count or end < start:
                self.set_status(f"{label} does not fit this file. Fix it before saving.")
                return
        dialog = tk.Toplevel(self.root)
        dialog.title("Save MIDI for the RC-10R")
        dialog.configure(bg=INK)
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dark_titlebar(dialog, page_is_dark())
        frame = ttk.Frame(dialog, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Save MIDI for the RC-10R", style="Song.TLabel").pack(anchor="w")
        kept = view.get("kept") or []
        ttk.Label(
            frame,
            text="This writes the drums on channel 10 with your edits (bars and timing). "
            "Open it in Rhythm Converter and type the ranges below.",
            style="Muted.TLabel",
            wraplength=520,
            justify="left",
        ).pack(anchor="w", pady=(4, 12))
        mode = tk.StringVar(value="song")
        ttk.Radiobutton(frame, text="The whole song, with your edits", variable=mode, value="song").pack(anchor="w")
        ttk.Radiobutton(
            frame, text="Only the pedal parts, back to back (a shorter file)", variable=mode, value="parts"
        ).pack(anchor="w", pady=(4, 0))
        with_parts = tk.BooleanVar(master=dialog, value=True)
        if kept:
            names = ", ".join(track.name for track in kept)
            ttk.Checkbutton(
                frame,
                text=f"Keep the {keep_tracks.summary(kept)} track{'s' if len(kept) > 1 else ''} for later",
                variable=with_parts,
            ).pack(anchor="w", pady=(10, 0))
            ttk.Label(
                frame,
                text=f"{names}. They follow your bar edits and sit after the drums, which makes it a type 1 file. "
                "Turn this off for a plain type 0 drum file.",
                style="Muted.TLabel",
                wraplength=520,
                justify="left",
            ).pack(anchor="w", padx=(22, 0))
        preview = ttk.Label(frame, text="", font=REPORT_FONT, justify="left")
        preview.pack(anchor="w", pady=(12, 0))

        source = Path(view["path"])
        locked = chart.is_locked(view.get("song_id") or "", self.catalog or {}) and view.get("bars_changed")
        keep = tk.StringVar(value="keep")
        ttk.Label(frame, text="The original file", style="Section.TLabel").pack(anchor="w", pady=(16, 0))
        ttk.Label(frame, text=str(source), style="Muted.TLabel", wraplength=520, justify="left").pack(anchor="w")
        keep_button = ttk.Radiobutton(frame, text="Keep it, and save the edited copy somewhere else", variable=keep, value="keep")
        keep_button.pack(anchor="w", pady=(6, 0))
        replace_button = ttk.Radiobutton(
            frame,
            text="Replace it with the edited file (the old one goes to the Recycle Bin)",
            variable=keep,
            value="replace",
        )
        replace_button.pack(anchor="w", pady=(4, 0))
        replace_note = ttk.Label(frame, text="", style="Muted.TLabel", wraplength=520, justify="left")
        replace_note.pack(anchor="w", pady=(4, 0))

        def refresh(*_args: object) -> None:
            _data, divisions, bars = self.export_data(mode.get(), with_parts.get())
            preview["text"] = f"{bars} bars\n" + "\n".join(typing_lines(divisions))
            reason = ""
            if mode.get() == "parts":
                reason = "Only the whole song can replace the original."
            elif not source.is_file():
                reason = "The original file is missing."
            elif locked:
                reason = "This song's ranges are locked, and your bar edits would move them. Keep the original instead."
            if reason:
                keep.set("keep")
                replace_button.state(["disabled"])
            else:
                replace_button.state(["!disabled"])
                if view.get("song_id") and view.get("bars_changed"):
                    reason = "Your bar edits move bar numbers, so the saved ranges for this song may need fixing afterwards."
            replace_note["text"] = reason

        mode.trace_add("write", refresh)
        refresh()
        self._export_vars = (mode, with_parts, keep)
        row = ttk.Frame(frame)
        row.pack(anchor="e", pady=(16, 0))

        def save() -> None:
            choice = mode.get()
            data, divisions, _bars = self.export_data(choice, with_parts.get())
            final = self.output_folder()
            try:
                final.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                messagebox.showerror("Save MIDI", f"The final MIDI folder could not be made.\n\n{exc}", parent=dialog)
                return
            suffix = "RC-10R pedal parts" if choice == "parts" else "RC-10R"
            filename = safe_name(f"{view['artist']} - {view['title']} ({suffix}).mid", "drums.mid")
            if keep.get() == "replace":
                if not messagebox.askyesno(
                    "Replace the original",
                    f"Replace {source.name} with the edited drums"
                    + (f" and the {keep_tracks.summary(kept)} parts" if kept and with_parts.get() else "")
                    + "?\n\nThe old file goes to the Recycle Bin, so you can still restore it."
                    + (f" The {keep_tracks.summary(kept)} in it are not in the new file." if kept and not with_parts.get() else ""),
                    parent=dialog,
                ):
                    return
                path = source
                notes_path = final / Path(filename).with_suffix(".txt").name
                try:
                    to_recycle_bin(source)
                except OSError as exc:
                    messagebox.showerror("Replace the original", str(exc), parent=dialog)
                    return
            else:
                chosen = filedialog.asksaveasfilename(
                    parent=dialog,
                    initialdir=str(final),
                    initialfile=filename,
                    defaultextension=".mid",
                    filetypes=[("MIDI file", "*.mid")],
                )
                if not chosen:
                    return
                path = Path(chosen)
                notes_path = path.with_suffix(".txt")
            try:
                midi_export.write(path, data)
                lines = typing_lines(divisions)
                notes = [f"{view['artist']} — {view['title']}", f"RC-10R kit: {view.get('kit') or '?'}", f"Tempo: {view['tempo']}", ""]
                notes_path.write_text("\n".join(notes + lines) + "\n", encoding="utf-8")
            except OSError as exc:
                messagebox.showerror("Save MIDI", f"The file could not be saved.\n\n{exc}", parent=dialog)
                return
            dialog.destroy()
            self.dirty = False
            typed = "\n".join(typing_lines(divisions))
            if path == source:
                self.set_status(f"Replaced {path.name} with the edited drums. The old file is in the Recycle Bin. Ranges are in {notes_path}.")
            else:
                self.set_status(f"Saved {path}. The ranges are in {notes_path.name} next to it.")
            if not RHYTHM_CONVERTER.is_file():
                messagebox.showinfo("Saved", f"Saved {path.name}.\n\nIn Rhythm Converter, open it and type:\n{typed}")
                subprocess.Popen(["explorer", "/select,", str(path)])
                return
            if messagebox.askyesno(
                "Saved",
                f"Saved {path.name}.\n\nIn Rhythm Converter, open this file and type:\n{typed}\n\n"
                "Open Rhythm Converter and show the file now?",
            ):
                os.startfile(str(RHYTHM_CONVERTER))
                subprocess.Popen(["explorer", "/select,", str(path)])

        ttk.Button(row, text="Cancel", command=dialog.destroy).pack(side="right")
        ttk.Button(row, text="Save…", style="Accent.TButton", command=save).pack(side="right", padx=(0, 8))
        dialog.grab_set()

    def run(self) -> None:
        self.root.mainloop()


def shift_span(start: int, end: int, cut_start: int, cut_end: int) -> tuple[int, int] | None:
    """Move a bar span after bars cut_start through cut_end are removed."""
    if end < cut_start:
        return start, end
    count = cut_end - cut_start + 1
    if start > cut_end:
        return start - count, end - count
    if start >= cut_start and end <= cut_end:
        return None
    if start < cut_start and end > cut_end:
        return start, end - count
    if start < cut_start:
        return start, cut_start - 1
    return cut_start, end - count


def place_span(start: int, end: int, cut_start: int, cut_end: int, new_length: int) -> tuple[int, int]:
    shifted = shift_span(start, end, cut_start, cut_end)
    if shifted is None or new_length < 1:
        bar = min(max(new_length, 1), max(1, cut_start))
        return bar, bar
    left, right = shifted
    left = min(max(1, left), new_length)
    right = min(max(left, right), new_length)
    return left, right


def remove_bars(
    hits: list[int],
    bar_ms: list[int],
    events: list,
    divisions: dict,
    parts: list,
    cut_start: int,
    cut_end: int,
) -> tuple[list[int], list[int], list, dict, list]:
    """Drop bars cut_start through cut_end and close the gap. Bars are numbered from 1."""
    if cut_end < cut_start:
        cut_start, cut_end = cut_end, cut_start
    gap = bar_ms[cut_end] - bar_ms[cut_start - 1]
    cut_a = bar_ms[cut_start - 1]
    cut_b = bar_ms[cut_end]
    new_hits = hits[: cut_start - 1] + hits[cut_end:]
    new_bar_ms = list(bar_ms[:cut_start]) + [tick - gap for tick in bar_ms[cut_end + 1 :]]
    new_events = []
    for ms, note, velocity in events:
        if cut_a <= ms < cut_b:
            continue
        if ms >= cut_b:
            ms -= gap
        new_events.append([ms, note, velocity])
    new_length = len(new_hits)
    new_divisions = {
        key: list(place_span(span[0], span[1], cut_start, cut_end, new_length))
        for key, span in divisions.items()
    }
    new_parts = []
    for start, end, name in parts:
        shifted = shift_span(start, end, cut_start, cut_end)
        if shifted is None:
            continue
        left, right = shifted
        if right < 1 or left > new_length:
            continue
        left = min(max(1, left), new_length)
        right = min(max(left, right), new_length)
        new_parts.append((left, right, name))
    return new_hits, new_bar_ms, new_events, new_divisions, new_parts


def silence_bars(
    hits: list[int],
    bar_ms: list[int],
    events: list,
    cut_start: int,
    cut_end: int,
) -> tuple[list[int], list]:
    """Clear the hits in bars cut_start through cut_end. Bar times stay put."""
    if cut_end < cut_start:
        cut_start, cut_end = cut_end, cut_start
    cut_a = bar_ms[cut_start - 1]
    cut_b = bar_ms[cut_end]
    new_hits = list(hits)
    for index in range(cut_start - 1, cut_end):
        new_hits[index] = 0
    new_events = [event for event in events if not (cut_a <= event[0] < cut_b)]
    return new_hits, new_events


def insert_bars(
    hits: list[int],
    bar_ms: list[int],
    events: list,
    divisions: dict,
    parts: list,
    at: int,
    count: int,
) -> tuple[list[int], list[int], list, dict, list]:
    """Insert silent bars at bar `at`. Later notes move later by the same amount of time."""
    if count < 1:
        return hits, bar_ms, events, divisions, parts
    at = max(1, min(at, len(hits) + 1))
    if at <= len(hits):
        duration = bar_ms[at] - bar_ms[at - 1]
    else:
        duration = bar_ms[-1] - bar_ms[-2]
    duration = max(int(duration), 1)
    gap = duration * count
    anchor = bar_ms[at - 1] if at <= len(hits) else bar_ms[-1]
    if at <= len(hits):
        new_hits = hits[: at - 1] + [0] * count + hits[at - 1 :]
        new_bar_ms = (
            list(bar_ms[:at])
            + [anchor + duration * step for step in range(1, count)]
            + [ms + gap for ms in bar_ms[at - 1 :]]
        )
    else:
        new_hits = list(hits) + [0] * count
        new_bar_ms = list(bar_ms) + [anchor + duration * step for step in range(1, count + 1)]
    new_events = []
    for ms, note, velocity in events:
        if ms >= anchor:
            ms += gap
        new_events.append([ms, note, velocity])
    new_length = len(new_hits)

    def move_span(start: int, end: int) -> tuple[int, int]:
        if end < at:
            left, right = start, end
        elif start >= at:
            left, right = start + count, end + count
        else:
            left, right = start, end + count
        left = min(max(1, left), new_length)
        right = min(max(left, right), new_length)
        return left, right

    new_divisions = {key: list(move_span(span[0], span[1])) for key, span in divisions.items()}
    new_parts = []
    for start, end, name in parts:
        left, right = move_span(start, end)
        new_parts.append((left, right, name))
    return new_hits, new_bar_ms, new_events, new_divisions, new_parts


def bar_index(bar_ms: list[int], position: float) -> int:
    index = 0
    for cursor in range(len(bar_ms) - 1):
        if bar_ms[cursor + 1] <= position:
            index = cursor + 1
        else:
            break
    if index >= len(bar_ms) - 1:
        index = max(0, len(bar_ms) - 2)
    return index


if __name__ == "__main__":
    Finder().run()
