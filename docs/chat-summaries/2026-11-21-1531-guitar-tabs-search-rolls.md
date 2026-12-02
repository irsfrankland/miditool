# Guitar tabs, Songsterr search, and piano-roll behaviour

- Saved: 2026-11-21T15:31:00-07:00
- Source: current chat (transcript b0c17c48-c58b-40da-9970-0bb7f8f9917f)
- Project: C:\Users\irsfr\OneDrive\Desktop\MidiTool\miditool

## Goal

Turn the finder toward learning guitar parts from Songsterr tabs, while drum-track search stays the way a song gets into the tool. Then adjust the song list, playback speed, the bar chart, and how the piano rolls are navigated and which part they open on.

## Outcome

Guitar and bass lanes draw Songsterr-style tabs (bends, slides, vibrato, sections, rests) and open on that tab when the MIDI also has a guitar or bass track. Find online can search Songsterr for drum, guitar, or bass tabs, and refuses a download when the tab has no drums. The favorite star sits to the right of the artist name, artists start collapsed, and 90/75/50/25% speed buttons sit by the BPM box. The K/S/T/C rows under the bar chart are gone. Piano rolls move through the song by click-drag; the wheel scrolls the page. Nothing from this stretch is committed, pushed, or built into an exe.

## Decisions and constraints

- Primary use is learning guitar parts. Finding drum tracks is still how a song starts.
- Do not commit or push unless asked. Do not rebuild the exe unless asked.
- Songsterr note data stays in memory except when the user saves or downloads a MIDI.
- A guitar or bass Songsterr hit with no drum part cannot be turned into a MIDI. Warn and do not download it.
- Songs that have drums are listed first and marked "with drums".
- Favorite star is to the right of the artist name. Only the star toggles a favorite; the name still selects or expands the row.
- Artists start collapsed. A group opened by hand stays open across redraws. Search opens matches; clearing the search collapses those groups again.
- 90%, 75%, 50%, and 25% are shares of the song's own tempo and keep playing from the same place, like typing a BPM.
- Piano rolls: drag sideways to move through the song (drag right = earlier). The wheel does not zoom them and does not move through the song. The wheel scrolls the page up and down when the page is taller than the window. − / + still zoom the time window.
- The bar chart is unchanged: wheel pans it left and right; Shift+wheel zooms it.
- Guitar and bass lanes default to the Songsterr tab (most-viewed part). The MIDI track remains in the part menu as "MIDI · …". Vocal still opens on the MIDI vocal when the file has one.
- While a lane is showing, Hear follows the part on screen. While it is hidden, Hear still prefers the MIDI track, then Songsterr.

## Work done

- Tab notation (19 Nov, finished in this chat): `scripts/songsterr.py` notes are 7-tuples `(bar, start, length, string, fret, flags, detail)` plus `marks` and `sections`. Flags include dead, ghost, tie, slide (in/out/to next), hammer, bend, vibrato, harmonic, trill, tap, let ring, palm mute, accent, staccato. `scripts/tab_roll.py` draws those, a strip for section names and written notes, palm-mute / let-ring brackets, and rests from silent gaps of at least about half a beat. `Finder.update_lane` passes `tab_roll.map_marks` (part markers, else song section names). `keep_tracks.py` and `string_synth.py` tolerate the longer tuples. Effects are not stored in the MIDI. Tests: `tests/test_tab_notation.py`; `tests/test_tab_roll.py` updated for the new tuple shape.
- Favorite star: artist row text is `"{name}  {star}"`. `on_song_tree_press` hit-tests the star with `_FONTS[UI_FONT].measure`, not a fixed left-edge width.
- Song list: `fill_song_tree` remembers artists the user opened (`_song_tree_searched`) instead of treating every closed row as the default.
- Speed buttons: `SPEED_PRESETS = (0.9, 0.75, 0.5, 0.25)` in `scripts/find_drum_midi.py`, buttons next to Reset, enabled with the other BPM controls.
- Songsterr search: `songsterr.search_tabs(query, kind=)` keeps songs with that part; guitar/bass sort songs with drums first. Finder dropdown `SONGSTERR_SEARCH_KINDS` ("Drum tabs", "Guitar tabs", "Bass tabs") beside the Songsterr checkbox. Hits carry `note` ("  ·  with drums" / "  ·  NO DRUMS"). `on_download` warns and returns when `hit.tab.drum_track is None`. Tests: `tests/test_find_tabs.py`.
- Bar chart: K/S/T/C lane drawing removed from `scripts/preview_ui.py` (`LANE_HEIGHT` / `lane_font` gone). `bar_lanes` still runs so crash dots above the bars still work. Axis sits under the bars.
- Roll navigation: `SlidingRoll.bind_drag` in `scripts/drum_roll.py` (also used by tab lanes). Drag calls `Finder.move_roll` / `seek_playback`. No `<MouseWheel>` bind on the roll canvases, so `Finder.on_wheel` can scroll `ScrollArea` when `showing` is true. Drag is ignored while following Chrome or while the pedal looper owns playback. `roll_place` keeps a stopped scroll until a bar is selected, the song changes, or playback stops.
- Default part: in `update_lane`, guitar and bass list Songsterr parts before MIDI entries. Vocal stays MIDI-first.

Earlier in the same chat (16–17 Nov, already shipped around V0.13 in other summaries): exe v0.12, play/pause between the line-up arrows, BPM speed, shorter bar chart, drum piano roll (one of MIDI or Songsterr, not both), guitar/bass lanes, keep guitar/bass/vocal in saved MIDIs, Hear, stacked lanes with chip styling. Those behaviours are still in the tree; this stretch builds on them.

## Open

- None of the 19–21 Nov work is committed, pushed, or in a rebuilt exe. Last published release called out in the 19 Nov summary was Midi Tool V0.13.
- Vocal lanes still default to the MIDI vocal, not the Songsterr vocal.
- The bar chart wheel still pans left/right. Only the piano rolls use drag-to-seek and leave the wheel for page scroll.
- Drum roll still defaults to the MIDI drums until Songsterr is chosen.
- Full test suite was green after the Songsterr guitar/bass search and the chart-row removal. Later edits were checked with `test_tab_roll`, `test_drum_roll`, `test_hear`, and `test_vocal` only.

## Context for a future agent

Workspace: `C:\Users\irsfr\OneDrive\Desktop\MidiTool\miditool`. Python: `%LOCALAPPDATA%\Programs\Python\Python312\python.exe`. Tests: `python -m tests.run_all` (one process per module; plain `unittest discover` hits Windows' 10,000 USER-object limit). App: `scripts/find_drum_midi.py` class `Finder`.

Rolls: `scripts/drum_roll.py` (`SlidingRoll`, `DrumRoll`) and `scripts/tab_roll.py` (`TabRoll`, `TabRolls`). Guitar/bass Songsterr notes draw as tab; MIDI tracks and vocals draw as melody (`midi_numbers` for MIDI). Drag: `bind_drag` → `on_pan` → `Finder.move_roll`. Stopped position is `roll_place`. Zoom is the Window − / + buttons (`ZOOM_STEPS_MS`), shared via `roll.on_zoom = tab_roll.set_window`.

Tabs: `songsterr.part_to_notes` → `TabNotes` with `marks` and `sections`. `tab_roll.map_notes` / `map_marks` / `map_rests`. `update_lane` builds the part menu and passes marks. `SONGSTERR_SEARCH_KINDS` and `search_songsterr(query, kind)` feed Find online.

Song list: stars on the right; `fill_song_tree` collapse rules above. Speed: `SPEED_PRESETS`, `set_speed`. Chart lanes under the bars are gone; do not put them back unless asked.

Constraints: no commit/push/exe unless asked. Songsterr JSON stays in memory. A tab with no drums is not a MIDI download. Next step only if the user asks (commit, exe, vocal default, or chart-wheel behaviour).
