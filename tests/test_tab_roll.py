"""The guitar and bass tab under the drum roll."""

from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest import mock

import tests.support  # noqa: F401  (puts scripts/ on the path)

import songsterr
import tab_roll
from tests.support import band_midi
from tests.test_gui import MIDI_HITS, GuiCase


def notes_of(items, bars=4, tuning=(64, 59, 55, 50, 45, 40)):
    return SimpleNamespace(notes=items, bars=bars, tuning=list(tuning), strings=len(tuning), kind="guitar")


BARS = [0, 2000, 4000, 6000, 8000, 10000]


class Mapping(unittest.TestCase):
    def test_notes_land_on_the_bar_the_line_up_names(self):
        notes = notes_of([(0, 0.0, 0.5, 1, 3, ""), (1, 0.5, 0.25, 0, 5, "")])
        out = tab_roll.map_notes(notes, BARS, 0, False)
        self.assertEqual(out, [(0, 1000, 1, 3, "", None), (3000, 500, 0, 5, "", None)])

    def test_a_shift_moves_every_note_a_bar(self):
        notes = notes_of([(0, 0.0, 0.5, 1, 3, "")])
        self.assertEqual(tab_roll.map_notes(notes, BARS, 2, False)[0][0], 4000)
        self.assertEqual(tab_roll.map_notes(notes, BARS, -1, False), [])

    def test_half_time_puts_two_tab_bars_in_one_midi_bar(self):
        notes = notes_of([(0, 0.0, 0.5, 1, 3, ""), (1, 0.0, 0.5, 1, 3, ""), (2, 0.0, 0.5, 1, 3, "")])
        out = tab_roll.map_notes(notes, BARS, 0, True)
        self.assertEqual([item[0] for item in out], [0, 1000, 2000])
        self.assertEqual(out[0][1], 500)

    def test_bars_that_run_past_the_song_are_left_out(self):
        notes = notes_of([(9, 0.0, 0.5, 1, 3, "")])
        self.assertEqual(tab_roll.map_notes(notes, BARS, 0, False), [])
        self.assertEqual(tab_roll.map_notes(notes, [0], 0, False), [])

    def test_the_result_is_in_time_order(self):
        notes = notes_of([(1, 0.0, 0.1, 0, 1, ""), (0, 0.5, 0.1, 1, 2, ""), (0, 0.5, 0.1, 0, 3, "")])
        times = [(item[0], item[2]) for item in tab_roll.map_notes(notes, BARS, 0, False)]
        self.assertEqual(times, sorted(times))


class Writing(unittest.TestCase):
    def test_fret_text(self):
        self.assertEqual(tab_roll.fret_text(5, ""), "5")
        self.assertEqual(tab_roll.fret_text(5, "d"), "x")
        self.assertEqual(tab_roll.fret_text(5, "g"), "(5)")
        self.assertEqual(tab_roll.fret_text(12, "s"), "12")
        self.assertEqual(tab_roll.fret_text(7, "hb"), "7")
        self.assertEqual(tab_roll.fret_text(7, "o"), "<7>")
        self.assertEqual(tab_roll.fret_text(0, "p"), "0")

    def test_bend_labels(self):
        self.assertEqual(tab_roll.bend_label(100), "full")
        self.assertEqual(tab_roll.bend_label(50), "1/2")
        self.assertEqual(tab_roll.bend_label(150), "1 1/2")
        self.assertEqual(tab_roll.bend_label(100.0), "full")

    def test_effect_details_survive_the_mapping(self):
        detail = {"bend": ((0, 0), (30, 100))}
        notes = notes_of([(0, 0.0, 0.5, 1, 3, "b", detail)])
        self.assertEqual(tab_roll.map_notes(notes, BARS, 0, False)[0][4:], ("b", detail))

    def test_marks_land_on_their_bar_and_sections_fall_back(self):
        notes = notes_of([])
        notes.sections = [(1, "Solo")]
        notes.marks = [(0, 0.5, "let ring")]
        out = tab_roll.map_marks(notes, BARS, 0, False)
        self.assertEqual(out, [(1000, "let ring", "note"), (2000, "Solo", "section")])
        bare = notes_of([])
        self.assertEqual(tab_roll.map_marks(bare, BARS, 0, False, [(2, "Chorus 1")]), [(4000, "Chorus 1", "section")])

    def test_rests_are_the_silent_gaps(self):
        mapped = [(2000, 500, 0, 3, "", None), (3000, 1000, 0, 3, "", None)]
        rests = tab_roll.map_rests(mapped, BARS)
        self.assertEqual([(a, b) for a, b, _ in rests], [(0, 2000), (2500, 3000), (4000, 10000)])
        self.assertEqual(tab_roll.map_rests([], BARS), [])

    def test_a_tiny_gap_is_not_a_rest(self):
        mapped = [(0, 900, 0, 3, "", None), (1000, 1000, 0, 3, "", None)]
        self.assertEqual([r[:2] for r in tab_roll.map_rests(mapped, BARS) if r[0] < 2000], [])

    def test_runs_join_neighbouring_beats(self):
        mapped = [(0, 200, 0, 1, "p", None), (250, 200, 0, 1, "p", None), (2000, 200, 0, 1, "p", None),
                  (2300, 200, 0, 1, "", None)]
        self.assertEqual(tab_roll.runs_of(mapped, "p"), [(0, 450), (2000, 2200)])

    def test_open_string_names(self):
        self.assertEqual([tab_roll.open_string_name(p) for p in (64, 59, 55, 50, 45, 40)], ["E", "B", "G", "D", "A", "E"])
        self.assertEqual(tab_roll.open_string_name(30), "F#")


class CelloPlacement(unittest.TestCase):
    def test_first_position_uses_the_open_string_and_the_matching_finger(self):
        self.assertEqual(tab_roll.place_cello(57), (0, "0", 0))  # open A, not a stopped note on D
        self.assertEqual(tab_roll.place_cello(50), (1, "0", 0))  # open D, not 4th finger on G
        self.assertEqual(tab_roll.place_cello(43), (2, "0", 0))
        self.assertEqual(tab_roll.place_cello(36), (3, "0", 0))
        # 1st position homes on the A string are a half step apart: B, C, C#, D.
        self.assertEqual(tab_roll.place_cello(59), (0, "1", 1))  # B, 1st finger
        self.assertEqual(tab_roll.place_cello(60), (0, "2", 1))  # C, 2nd finger
        self.assertEqual(tab_roll.place_cello(61), (0, "3", 1))  # C#, 3rd finger
        self.assertEqual(tab_roll.place_cello(62), (0, "4", 1))  # D, 4th finger
        self.assertEqual(tab_roll.place_cello(58), (0, "♭1", 1))  # Bb, one step below B
        self.assertEqual(tab_roll.place_cello(63), (0, "4+", 1))  # D#, one step above D
        self.assertEqual(tab_roll.place_cello(64), (0, "4", 2))  # E is the 4th finger in 2nd position
        self.assertEqual(tab_roll.place_cello(44), (2, "♭1", 1))  # Ab just above open G
        self.assertEqual(tab_roll.cello_text(62), (0, "D 4", 1))
        self.assertEqual(tab_roll.cello_mark(0), "")
        self.assertEqual(tab_roll.cello_mark(1), "")

    def test_second_third_and_fourth_position_cover_above_first(self):
        self.assertEqual(tab_roll.cello_text(65), (0, "F 4+", 2))  # F is one step above 2nd position's 4th finger
        self.assertEqual(tab_roll.place_cello(66), (0, "4+", 3))  # F# is one step above 3rd position
        self.assertEqual(tab_roll.place_cello(67), (0, "4", 4))  # G is the 4th finger in 4th position
        self.assertEqual(tab_roll.place_cello(68), (0, "4+", 4))  # G#, one step above that
        self.assertEqual(tab_roll.cello_spot(57), (0, 0, "0", 0, "A"))  # open A, at the nut
        self.assertEqual(tab_roll.cello_spot(62)[:4], (0, 5, "4", 1))  # D, 4th finger, 1st position
        self.assertEqual(tab_roll.cello_spot(64)[:4], (0, 7, "4", 2))  # E, 4th finger in 2nd
        self.assertEqual(tab_roll.cello_spot(65)[:4], (0, 8, "4+", 2))
        self.assertEqual(tab_roll.cello_spot(67)[:4], (0, 10, "4", 4))  # G, 4th finger in 4th
        self.assertEqual(tab_roll.cello_spot(70), (0, 13, "", None, "A#"))  # above 4th, still on the board
        self.assertEqual(tab_roll.cello_spot(57 + 40)[1], tab_roll.CELLO_BOARD)  # past the bridge end
        self.assertEqual(tab_roll.cello_mark(None, 13), "thumb")
        self.assertEqual(tab_roll.cello_mark(None), "shift")
        self.assertEqual(tab_roll.cello_mark(2), "2nd")
        self.assertEqual(tab_roll.cello_mark(3), "3rd")
        self.assertEqual(tab_roll.cello_mark(4), "4th")
        # 1st fingers: B, C#, D, E. The body edge is lower, around the 3rd finger of 4th, not at either 4th finger.
        frames = tab_roll.CELLO_FRAMES
        def finger_semis(position: int, finger: str) -> int:
            return next(semis for semis, name in frames[position - 1].items() if name == finger)
        edge = tab_roll.Fingerboard.HEEL
        self.assertEqual([finger_semis(position, "1") for position in (1, 2, 3, 4)], [2, 4, 5, 7])
        self.assertLess(finger_semis(1, "4"), edge)  # D, the 4th finger in 1st, is still on the neck
        self.assertLess(finger_semis(4, "1"), edge)  # E, where 4th position is found, is above the top edge
        self.assertGreater(finger_semis(4, "4"), edge)  # G, the 4th finger in 4th, is over the body
        self.assertLess(abs(edge - finger_semis(4, "3")), abs(edge - finger_semis(4, "4")))
        self.assertEqual(tab_roll.Fingerboard.VIEW, tab_roll.CELLO_REACH)

    def test_a_pitch_past_fourth_position_stays_visible_on_the_nearest_string(self):
        self.assertEqual(tab_roll.place_cello(30), (3, "", None))
        self.assertIsNone(tab_roll.place_cello(69)[2])  # A, the octave, is past 4th position
        self.assertIsNone(tab_roll.place_cello(70)[2])  # A#, thumb territory
        self.assertEqual(tab_roll.cello_text(70), (0, "A#", None))
        self.assertEqual(tab_roll.cello_mark(None), "shift")

    def test_the_octave_shift_fits_the_most_notes_and_prefers_downward(self):
        self.assertEqual(tab_roll.octave_shift([62, 62]), 0)
        self.assertEqual(tab_roll.octave_shift([65, 66]), 0)  # F and F# are within 4th position, so they stay
        self.assertEqual(tab_roll.octave_shift([67]), 0)  # G is the 4th finger in 4th position
        self.assertEqual(tab_roll.octave_shift([69]), -12)  # A is the octave, past 4th position
        self.assertEqual(tab_roll.octave_shift([69, 70, 71, 72, 73]), -12)
        self.assertEqual(tab_roll.octave_shift([33]), 12)
        self.assertEqual(tab_roll.octave_shift([]), 0)
        self.assertEqual(tab_roll.cello_caption(0), "1st–4th position")
        self.assertEqual(tab_roll.cello_caption(0, False), "as written")
        self.assertEqual(tab_roll.cello_caption(-12), "1 octave lower")
        self.assertEqual(tab_roll.cello_caption(-24), "2 octaves lower")
        self.assertEqual(tab_roll.cello_caption(12), "1 octave higher")


class GuitarFingering(unittest.TestCase):
    def test_a_single_note_is_not_given_a_finger(self):
        self.assertEqual(tab_roll.guitar_fingers([(0, 7)]), {})
        self.assertEqual(tab_roll.place_guitar(64), (0, 0))  # open high E
        self.assertEqual(tab_roll.place_guitar(67), (0, 3))  # G, 3rd fret on the high E
        self.assertIsNone(tab_roll.place_guitar(40 - 1))

    def test_open_chords_use_the_usual_fingers(self):
        # E major: index on G, middle on A, ring on D.
        e_major = tab_roll.guitar_fingers([(0, 0), (1, 0), (2, 1), (3, 2), (4, 2), (5, 0)])
        self.assertEqual(e_major[(2, 1)], "1")
        self.assertEqual(e_major[(4, 2)], "2")
        self.assertEqual(e_major[(3, 2)], "3")
        self.assertEqual(e_major[(0, 0)], "0")
        # G: index on the A string, middle on the low E, ring on the high E.
        g_major = tab_roll.guitar_fingers([(0, 3), (1, 0), (2, 0), (3, 0), (4, 2), (5, 3)])
        self.assertEqual(g_major[(4, 2)], "1")
        self.assertEqual(g_major[(5, 3)], "2")
        self.assertEqual(g_major[(0, 3)], "3")
        # C uses three frets. A is one fret, so the 1st finger bars it.
        c_major = tab_roll.guitar_fingers([(1, 1), (3, 2), (4, 3)])
        self.assertEqual((c_major[(1, 1)], c_major[(3, 2)], c_major[(4, 3)]), ("1", "2", "3"))
        a_major = tab_roll.guitar_fingers([(1, 2), (2, 2), (3, 2)])
        self.assertEqual(a_major, {(1, 2): "1", (2, 2): "1", (3, 2): "1"})
        # A two-fret power chord is index and ring.
        self.assertEqual(tab_roll.guitar_fingers([(4, 5), (3, 7)]), {(4, 5): "1", (3, 7): "3"})

    def test_a_chord_is_named_from_the_notes_sounding_together(self):
        self.assertEqual(tab_roll.chord_name([64]), "")
        self.assertEqual(tab_roll.chord_name([40, 47, 52, 56, 59, 64]), "E")
        self.assertEqual(tab_roll.chord_name([43, 47, 50, 55, 59, 67]), "G")
        self.assertEqual(tab_roll.chord_name([45, 52, 57, 60, 64]), "Am")
        self.assertEqual(tab_roll.chord_name([41, 48, 53, 57, 60, 65]), "F")
        self.assertEqual(tab_roll.chord_name([50, 57]), "D5")
        self.assertEqual(tab_roll.chord_name([47, 50, 55]), "G/B")
        self.assertEqual(tab_roll.chord_name([60, 61]), "")
        self.assertEqual(tab_roll.guitar_strings([64, 59, 55, 50, 45, 38]), (64, 59, 55, 50, 45, 38))
        self.assertEqual(tab_roll.guitar_strings([40]), tab_roll.GUITAR_TUNING)

    def test_a_coming_note_in_a_new_position_is_called_a_shift(self):
        self.assertEqual(tab_roll.cello_shift_word({1}, 2), "to 2nd")
        self.assertEqual(tab_roll.cello_shift_word({1}, 1), "")
        self.assertEqual(tab_roll.cello_shift_word(set(), 1), "to 1st")
        self.assertEqual(tab_roll.cello_shift_word({2}, 0), "")
        self.assertEqual(tab_roll.cello_shift_word({4}, None), "")

    def test_a_barre_uses_the_first_finger_across_the_lowest_fret(self):
        f_major = tab_roll.guitar_fingers([(0, 1), (1, 1), (2, 2), (3, 3), (4, 3), (5, 1)])
        self.assertEqual(f_major[(5, 1)], "1")
        self.assertEqual(f_major[(1, 1)], "1")
        self.assertEqual(f_major[(0, 1)], "1")
        self.assertEqual(f_major[(2, 2)], "2")
        self.assertEqual(f_major[(4, 3)], "3")
        self.assertEqual(f_major[(3, 3)], "4")
        # Drop D: the power chord is one fret on the low strings, so one finger bars it.
        drop = tab_roll.guitar_fingers([(5, 5), (4, 5), (3, 5)])
        self.assertEqual(drop, {(5, 5): "1", (4, 5): "1", (3, 5): "1"})
        self.assertEqual(tab_roll.guitar_fingers([(5, 7), (4, 7)]), {(5, 7): "1", (4, 7): "1"})


class LaneCase(GuiCase):
    def show_tab(self, kind="guitar", *more):
        """Open the song and switch on the lane (and any more); returns the app."""
        self.open_song()
        app = self.app
        app.root.deiconify()
        app.root.geometry("1500x1300+0+0")
        self.pump(0.4)
        for each in (kind, *more):
            app.tab_roll.show_kind(each)
        return app

    def texts(self, kind="guitar"):
        canvas = self.app.tab_roll.lanes[kind].canvas
        return [canvas.itemcget(item, "text") for item in canvas.find_all() if canvas.type(item) == "text"]

    def board_spots(self, board):
        """Dot centers, and the midpoint of each short tick on a string."""
        canvas = board.canvas
        centers, ticks = [], []
        for item in canvas.find_all():
            kind = canvas.type(item)
            if kind == "oval" and "note" in canvas.gettags(item):
                x1, y1, x2, y2 = canvas.coords(item)
                centers.append(((x1 + x2) / 2, (y1 + y2) / 2))
            elif kind == "line":
                coords = canvas.coords(item)
                if len(coords) == 4 and abs(coords[1] - coords[3]) < 0.5 and abs(coords[2] - coords[0]) < 40:
                    ticks.append(((coords[0] + coords[2]) / 2, coords[1]))
        return centers, ticks

    def string_widths(self, board):
        """String line widths from the player's left, the lowest string, to the right."""
        canvas = board.canvas
        strings = []
        for item in canvas.find_all():
            if canvas.type(item) != "line":
                continue
            coords = canvas.coords(item)
            if len(coords) != 4 or abs(coords[3] - coords[1]) < 100:
                continue
            strings.append((coords[0], float(canvas.itemcget(item, "width"))))
        strings.sort()
        return [width for _x, width in strings]


class OnScreen(LaneCase):
    def test_it_starts_hidden_and_reads_nothing_until_shown(self):
        self.open_song()
        app = self.app
        self.assertEqual(app.tab_roll.shown_kinds(), [])
        self.assertFalse(any(lane.winfo_ismapped() for lane in app.tab_roll.lanes.values()))
        self.pump(0.5)
        self.assertEqual(app.tab_parts, {})
        self.assertNoErrors()

    def test_it_sits_between_the_drum_roll_and_the_ranges(self):
        app = self.app
        self.assertEqual(int(app.tab_roll.grid_info()["row"]), int(app.roll.grid_info()["row"]) + 1)
        self.assertEqual(app.tab_roll.master, app.roll.master)

    def test_showing_guitar_reads_the_best_part_and_draws_the_notes(self):
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)), "the guitar never reached its lane")
        self.assertEqual(len(lane.notes), len(app.tab.bars))
        self.assertEqual(lane.strings, 6)
        self.assertEqual(lane.tuning[0], 64)
        self.pump(0.3)
        texts = self.texts()
        self.assertIn("3", texts)  # the fake part plays fret 3 on the second string
        self.assertEqual(sorted(text for text in texts if text in {"E", "B", "G", "D", "A"}), ["A", "B", "D", "E", "E", "G"])
        self.assertEqual(lane.part_name.get(), "Lead Guitar")
        self.assertIn("Guitar", texts)
        self.assertNoErrors()

    def test_cello_mode_rewrites_the_guitar_on_four_strings(self):
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        self.pump(0.3)
        lane.cello.set(True)
        lane._cello_toggled()
        self.pump(0.3)
        self.assertEqual(lane.lines(), 4)
        self.assertEqual(lane.cello_shift, 0)
        self.assertEqual(lane.cello_note["text"], "1st–4th position")
        self.assertEqual(int(lane.canvas["height"]), lane.full_height())
        texts = self.texts()
        self.assertIn("D 4", texts)  # B string, 3rd fret is D, 4th finger on the cello A string
        self.assertIn("Guitar  ·  cello", texts)
        self.assertEqual(sorted(text for text in texts if text in {"A", "D", "G", "C"}), ["A", "C", "D", "G"])
        lane.cello.set(False)
        lane._cello_toggled()
        self.pump(0.2)
        self.assertIn("3", self.texts())
        self.assertEqual(lane.lines(), 6)
        self.assertEqual(lane.cello_note["text"], "")
        self.assertNoErrors()

    def test_cello_mode_lifts_the_bass_into_first_position(self):
        app = self.show_tab("bass")
        lane = app.tab_roll.lanes["bass"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        lane.cello.set(True)
        lane._cello_toggled()
        self.pump(0.3)
        self.assertEqual(lane.cello_shift, 12)
        self.assertEqual(lane.cello_note["text"], "1 octave higher")
        self.assertIn("A 1", self.texts("bass"))
        self.assertIn("Bass  ·  cello", self.texts("bass"))
        self.assertNoErrors()

    def test_cello_mode_reads_a_melody_and_drops_it_an_octave(self):
        app = self.show_tab("vocal")
        lane = app.tab_roll.lanes["vocal"]
        lane.cello.set(True)
        lane._cello_toggled()
        lane.set_melody([(0, 800, 72, 90, "vocal", "")])  # C5
        lane.draw(900)
        self.assertEqual(lane.cello_shift, -12)
        self.assertEqual(lane.cello_note["text"], "1 octave lower")
        self.assertIn("C 2", self.texts("vocal"))  # C4 is the 2nd finger in 1st position on the A string
        lane.set_melody([(0, 800, 65, 90, "vocal", "")])  # F4, one step above 2nd position
        lane.draw(900)
        self.assertEqual(lane.cello_shift, 0)
        self.assertIn("F 4+", self.texts("vocal"))
        self.assertIn("2nd", self.texts("vocal"))
        lane.set_melody([(0, 800, 67, 90, "vocal", "")])  # G4, 4th finger in 4th position
        lane.draw(900)
        self.assertEqual(lane.cello_shift, 0)
        self.assertIn("G 4", self.texts("vocal"))
        self.assertIn("4th", self.texts("vocal"))
        self.assertIn("Vocal  ·  cello", self.texts("vocal"))
        self.assertNoErrors()
        app.root.update()

    def test_guitar_mode_writes_the_vocal_as_tab_and_on_the_fretboard(self):
        app = self.show_tab("vocal")
        lane = app.tab_roll.lanes["vocal"]
        guitar = app.tab_roll.guitar
        lane.set_melody([(0, 1000, 72, 90, "vocal", ""), (1000, 1000, 67, 90, "vocal", "")])
        lane.draw(100)
        self.assertFalse(guitar.winfo_manager())
        lane.as_guitar.set(True)
        lane._guitar_toggled()
        app.root.update_idletasks()
        self.assertTrue(guitar.winfo_manager())
        self.assertFalse(app.tab_roll.board.winfo_manager())
        self.assertTrue(lane.octave_box.winfo_manager())
        self.assertEqual(lane.guitar_shift, 0)
        self.assertEqual(lane.lines(), 6)
        self.assertEqual(lane.cello_note["text"], "standard tuning")
        self.assertIn("Vocal  ·  guitar", self.texts("vocal"))
        self.assertIn("8", self.texts("vocal"))  # C5 is the 8th fret of the high E
        self.assertEqual(
            sorted(text for text in self.texts("vocal") if text in set("EBGDA")),
            ["A", "B", "D", "E", "E", "G"],
        )
        app.tab_roll.sync_board(100)
        self.assertEqual(sorted(self._marked(guitar, "fret")), ["3", "8"])  # C5 now, G4 next
        self.assertIn("C 8", self._marked(guitar, "label"))
        self.assertIn("next G 3", self._marked(guitar, "label"))
        self.assertEqual(self._marked(guitar, "open"), ["E", "B", "G", "D", "A", "E"])
        lane.set_melody([(0, 800, 96, 90, "vocal", "")])  # C7, above the neck
        lane.draw(100)
        self.assertEqual(lane.guitar_shift, -12)
        self.assertEqual(lane.cello_note["text"], "1 octave lower")
        lane.cello.set(True)
        lane._cello_toggled()
        app.root.update_idletasks()
        self.assertFalse(lane.as_guitar.get())
        self.assertFalse(guitar.winfo_manager())
        self.assertTrue(app.tab_roll.board.winfo_manager())
        lane.as_guitar.set(True)
        lane._guitar_toggled()
        app.root.update_idletasks()
        self.assertFalse(lane.cello.get())
        self.assertTrue(guitar.winfo_manager())
        self.assertFalse(app.tab_roll.board.winfo_manager())
        self.assertNoErrors()

    def _marked(self, board, tag):
        canvas = board.canvas
        return [canvas.itemcget(item, "text") for item in canvas.find_withtag(tag) if canvas.type(item) == "text"]

    def test_the_guitar_fretboard_marks_a_fret_and_a_chord_with_fingers(self):
        app = self.show_tab("guitar")
        lane = app.tab_roll.lanes["guitar"]
        tuning = [64, 59, 55, 50, 45, 40]
        lane.set_part([(0, 1000, 0, 7, "")], strings=6, tuning=tuning)
        app.tab_roll.sync_board(100)
        app.root.update_idletasks()
        guitar = app.tab_roll.guitar
        self.assertFalse(guitar.winfo_manager())
        lane.fretboard.set(True)
        lane._fretboard_toggled()
        app.root.update_idletasks()
        self.assertTrue(guitar.winfo_manager())
        self.assertFalse(app.tab_roll.board.winfo_manager())
        self.assertFalse(app.tab_roll.bass.winfo_manager())
        self.assertEqual(self._marked(guitar, "fret"), ["7"])
        self.assertEqual(self._marked(guitar, "finger"), [])
        self.assertEqual(self._marked(guitar, "open"), ["E", "B", "G", "D", "A", "E"])
        widths = self.string_widths(guitar)
        self.assertGreater(widths[0], widths[-1])  # low E on the left is thicker than the high E
        played = [guitar.canvas.itemcget(item, "fill") for item in guitar.canvas.find_withtag("played")]
        self.assertEqual(played, [tab_roll.KIND_COLORS["guitar"]])
        idle = [
            guitar.canvas.itemcget(item, "fill")
            for item in guitar.canvas.find_withtag("string")
            if "played" not in guitar.canvas.gettags(item)
        ]
        self.assertTrue(idle)
        self.assertTrue(all(fill == guitar.IDLE_STRING for fill in idle))
        self.assertIn("B 7", self._marked(guitar, "label"))
        centers = []
        for item in guitar.canvas.find_withtag("note"):
            if guitar.canvas.type(item) == "oval":
                x1, y1, x2, y2 = guitar.canvas.coords(item)
                centers.append(((x1 + x2) / 2, (y1 + y2) / 2))
        self.assertEqual(len(centers), 1)
        self.assertAlmostEqual(centers[0][1], guitar.finger_y(7), delta=1)
        self.assertAlmostEqual(centers[0][0], guitar._string_x(0, guitar._along(guitar.finger_y(7))), delta=1)
        # E major. The dots carry fingers, not the fret numbers.
        lane.set_part(
            [(0, 1000, string, fret, "") for string, fret in ((0, 0), (1, 0), (2, 1), (3, 2), (4, 2), (5, 0))],
            strings=6, tuning=tuning,
        )
        app.tab_roll.sync_board(100)
        self.assertEqual(sorted(self._marked(guitar, "finger")), ["1", "2", "3"])
        self.assertEqual(sorted(self._marked(guitar, "fret")), ["0", "0", "0"])
        self.assertEqual(self._marked(guitar, "chord"), ["E"])
        # Drop D power chord: one fret, so the 1st finger bars the three strings.
        lane.set_part(
            [(0, 1000, string, 5, "") for string in (5, 4, 3)],
            strings=6, tuning=[64, 59, 55, 50, 45, 38],
        )
        app.tab_roll.sync_board(100)
        self.assertEqual(sorted(self._marked(guitar, "finger")), ["1", "1", "1"])
        self.assertEqual(len(guitar.canvas.find_withtag("barre")), 1)
        self.assertEqual(len(guitar.canvas.find_withtag("played")), 3)
        lane.cello.set(True)
        lane._cello_toggled()
        app.root.update_idletasks()
        self.assertFalse(guitar.winfo_manager())
        self.assertTrue(app.tab_roll.board.winfo_manager())
        lane.cello.set(False)
        lane._cello_toggled()
        app.root.update_idletasks()
        self.assertTrue(guitar.winfo_manager())
        self.assertFalse(app.tab_roll.board.winfo_manager())
        self.assertNoErrors()

    def test_the_bass_fretboard_appears_when_its_button_is_on(self):
        app = self.show_tab("bass")
        lane = app.tab_roll.lanes["bass"]
        bass = app.tab_roll.bass
        tuning = [43, 38, 33, 28]
        lane.set_part([(0, 1000, 3, 0, "")], strings=4, tuning=tuning)
        app.tab_roll.sync_board(100)
        app.root.update_idletasks()
        self.assertFalse(bass.winfo_manager())
        self.assertFalse(app.tab_roll.guitar.winfo_manager())
        lane.fretboard.set(True)
        lane._fretboard_toggled()
        app.root.update_idletasks()
        self.assertTrue(bass.winfo_manager())
        self.assertEqual(self._marked(bass, "open"), ["G", "D", "A", "E"])
        widths = self.string_widths(bass)
        self.assertGreater(widths[0], widths[-1])  # low E on the left is thicker than G
        self.assertEqual(self._marked(bass, "fret"), ["0"])
        self.assertIn("E 0", self._marked(bass, "label"))
        # G at the 3rd fret of E, D at the 5th of A: a fifth.
        lane.set_part([(0, 1000, 3, 3, ""), (0, 1000, 2, 5, "")], strings=4, tuning=tuning)
        app.tab_roll.sync_board(100)
        self.assertEqual(sorted(self._marked(bass, "finger")), ["1", "3"])
        self.assertEqual(self._marked(bass, "chord"), ["G5"])
        lane.set_part([(0, 1000, 4, 0, "")], strings=5, tuning=[43, 38, 33, 28, 23])
        app.tab_roll.sync_board(100)
        self.assertEqual(self._marked(bass, "open"), ["G", "D", "A", "E", "B"])
        self.assertIn("B 0", self._marked(bass, "label"))
        lane.cello.set(True)
        lane._cello_toggled()
        app.root.update_idletasks()
        self.assertFalse(bass.winfo_manager())
        self.assertTrue(app.tab_roll.board.winfo_manager())
        lane.cello.set(False)
        lane._cello_toggled()
        app.root.update_idletasks()
        self.assertTrue(bass.winfo_manager())
        self.assertFalse(app.tab_roll.board.winfo_manager())
        self.assertNoErrors()

    def test_the_fretboard_names_open_strings_from_the_tabs_tuning(self):
        app = self.show_tab("guitar")
        lane = app.tab_roll.lanes["guitar"]
        guitar = app.tab_roll.guitar
        # Drop D: the low string is D, so its 2nd fret is E, not F#.
        lane.fretboard.set(True)
        lane._fretboard_toggled()
        lane.set_part([(0, 1000, 5, 2, "")], strings=6, tuning=[64, 59, 55, 50, 45, 38])
        app.tab_roll.sync_board(100)
        app.root.update_idletasks()
        self.assertEqual(self._marked(guitar, "open"), ["E", "B", "G", "D", "A", "D"])
        self.assertIn("E 2", self._marked(guitar, "label"))
        # Half a step down. The names match the lane, sharps included.
        lane.set_part([(0, 1000, 0, 0, "")], strings=6, tuning=[63, 58, 54, 49, 44, 39])
        app.tab_roll.sync_board(100)
        self.assertEqual(self._marked(guitar, "open"), ["D#", "A#", "F#", "C#", "G#", "D#"])
        self.assertIn("D# 0", self._marked(guitar, "label"))
        self.assertNoErrors()

    def test_the_fingerboard_marks_the_note_and_the_next_one(self):
        app = self.show_tab("vocal")
        lane = app.tab_roll.lanes["vocal"]
        board = app.tab_roll.board
        lane.cello.set(True)
        lane._cello_toggled()
        lane.set_melody([(0, 1000, 60, 90, "vocal", ""), (1000, 1000, 65, 90, "vocal", "")])
        app.tab_roll.sync_board(100)
        app.root.update_idletasks()
        self.assertTrue(board.winfo_manager())
        texts = [board.canvas.itemcget(item, "text") for item in board.canvas.find_all() if board.canvas.type(item) == "text"]
        self.assertEqual(sorted(text for text in texts if text in set("CGDA")), ["A", "C", "D", "G"])
        self.assertIn("C 2", texts)  # the note under the playhead, 2nd finger on the A string
        self.assertIn("next F 4+ to 2nd", texts)  # F is the next note, and it leaves 1st position
        self.assertIn("1st", texts)  # the hand under the playhead
        self.assertIn("2nd", texts)
        self.assertIn("4th", texts)  # the other positions stay named, so the neck map is readable
        self.assertEqual(int(board.canvas["width"]), board.WIDTH)
        self.assertEqual(int(board.canvas["height"]), board.canvas_height())
        centers, ticks = self.board_spots(board)
        self.assertEqual(len(centers), 2)  # this note and the next one
        for x, y in centers:
            self.assertTrue(any(abs(x - tx) < 1 and abs(y - ty) < 1 for tx, ty in ticks))
        app.tab_roll.sync_board(1100)
        texts = [board.canvas.itemcget(item, "text") for item in board.canvas.find_all() if board.canvas.type(item) == "text"]
        self.assertIn("F 4+ 2nd", texts)
        self.assertIn("4+", texts)  # the finger, drawn on the string
        self.assertIn("3rd", texts)  # 3rd position stays named on the board
        self.assertNotIn("next F 4+ to 2nd", texts)
        self.assertNotIn("to 2nd", texts)
        lane.cello.set(False)
        lane._cello_toggled()
        self.assertFalse(board.winfo_manager())
        self.assertFalse(lane.octave_box.winfo_manager())
        self.assertNoErrors()

    def test_the_neck_stays_while_the_page_scrolls(self):
        app = self.show_tab("guitar")
        lane = app.tab_roll.lanes["guitar"]
        lane.fretboard.set(True)
        lane._fretboard_toggled()
        app.root.geometry("1100x480+0+0")
        self.pump(0.4)
        dock = app.neck_dock
        self.assertTrue(dock.winfo_ismapped())
        self.assertTrue(app.guitarboard.winfo_ismapped())
        self.assertFalse(str(app.guitarboard).startswith(str(app.right_area.inner)))
        previous = app.right_area.before_fit
        app.right_area.before_fit = None
        try:
            app.chart_holder.configure(height=520)
            app.root.update_idletasks()
            app.right_area.fit()
            self.assertTrue(app.right_area.showing, "the page did not become tall enough to scroll")
            heading = app.heading.winfo_rooty()
            neck = app.guitarboard.winfo_rooty()
            app.right_area.canvas.yview_moveto(1)
            app.root.update_idletasks()
            self.assertLess(app.heading.winfo_rooty(), heading)
            self.assertEqual(app.guitarboard.winfo_rooty(), neck)
            page = app.right_area.canvas.yview()
            self.assertEqual(app._wheel(app.guitarboard.canvas, -120, False), "break")
            self.assertEqual(app.right_area.canvas.yview(), page)
            self.assertGreater(dock.canvas.yview()[0], 0)
        finally:
            app.right_area.before_fit = previous
        self.assertNoErrors()

    def test_the_octave_box_can_put_the_part_back_as_written_or_up_one(self):
        app = self.show_tab("vocal")
        lane = app.tab_roll.lanes["vocal"]
        lane.cello.set(True)
        lane._cello_toggled()
        lane.set_melody([(0, 800, 72, 90, "vocal", "")])  # C5, which Fit drops an octave
        lane.draw(900)
        self.assertTrue(lane.octave_box.winfo_manager())
        self.assertEqual(lane.cello_shift, -12)
        self.assertIn("C 2", self.texts("vocal"))
        lane.octave_name.set("As written")
        lane._octave_changed()
        lane.draw(900)
        self.assertEqual(lane.cello_shift, 0)
        self.assertEqual(lane.cello_note["text"], "as written")
        self.assertIn("thumb", self.texts("vocal"))  # C5 is on the fingerboard, above 4th position
        lane.octave_name.set("+1 octave")
        lane._octave_changed()
        self.assertEqual(lane.cello_shift, 12)
        self.assertEqual(lane.cello_note["text"], "1 octave higher")
        lane.octave_name.set("Fit")
        lane._octave_changed()
        self.assertEqual(lane.cello_shift, -12)
        self.assertEqual(lane.cello_note["text"], "1 octave lower")
        self.assertNoErrors()
        app.root.update()

    def test_the_fake_part_lines_up_with_the_chart(self):
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        bar_ms = app.view["bar_ms"]
        shift = app.view["tab_shift"]
        self.assertEqual(lane.notes[0][0], bar_ms[shift])
        app.on_shift(1)
        self.assertEqual(lane.notes[0][0], bar_ms[shift + 1])
        app.on_undo()
        self.assertEqual(lane.notes[0][0], bar_ms[shift])
        self.assertNoErrors()

    def test_bass_reads_the_bass(self):
        app = self.show_tab("bass")
        lane = app.tab_roll.lanes["bass"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        self.assertEqual(lane.strings, 4)
        self.assertEqual(lane.part_name.get(), "Bass")
        self.assertEqual(lane.notes[0][3], 0)
        self.assertEqual(int(lane.canvas["height"]), lane.full_height())
        self.assertNoErrors()

    def test_a_song_with_no_bass_part_says_so(self):
        self.tab.parts = [part for part in self.tab.parts if part.kind != "bass"]
        app = self.show_tab("bass")
        self.pump(0.3)
        self.assertIn("Songsterr has no bass part for this song.", self.texts("bass"))
        self.assertFalse(any(key[1] == 2 for key in app.tab_parts))
        self.assertNoErrors()

    def test_a_part_that_cannot_be_read_says_so_and_tries_again_when_toggled(self):
        self.part_error = "offline"
        app = self.show_tab()
        self.assertTrue(self.pump(5, lambda: any("could not be read" in text for text in self.texts())))
        self.part_error = ""
        app.tab_roll.show_kind("guitar", False)
        app.tab_roll.show_kind("guitar")
        self.assertTrue(self.pump(5, lambda: bool(app.tab_roll.lanes["guitar"].notes)))
        self.assertNoErrors()

    def test_the_window_is_shared_with_the_drum_roll(self):
        app = self.show_tab("guitar", "bass")
        self.pump(0.3)
        app.roll.zoom(1)
        for lane in app.tab_roll.lanes.values():
            self.assertEqual(lane.window_ms, app.roll.window_ms)
        self.assertGreater(app.roll.window_ms, 6000)
        self.assertNoErrors()

    def test_dragging_moves_through_the_song(self):
        app = self.show_tab("guitar")
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        self.assertFalse(app.roll.canvas.bind("<MouseWheel>"))
        self.assertFalse(lane.canvas.bind("<MouseWheel>"))
        start = app.roll.position
        app.roll._drag_press(SimpleNamespace(x=400))
        app.roll._drag_motion(SimpleNamespace(x=200))
        self.assertGreater(app.roll.position, start)
        self.assertEqual(lane.position, app.roll.position)
        later = app.roll.position
        app.update_roll()
        self.assertEqual(app.roll.position, later)
        lane._drag_press(SimpleNamespace(x=200))
        lane._drag_motion(SimpleNamespace(x=400))
        self.assertLess(lane.position, later)
        self.assertEqual(app.roll.position, lane.position)
        app.apply_selection(1, 1)
        self.assertEqual(app.roll.position, app.view["bar_ms"][0])
        app.playing = {
            "anchor_ms": float(start), "origin": time.perf_counter(), "paused": False,
            "loop": None, "label": "the drum track", "file_start": start, "speed": 1.0, "with": "",
        }
        lane._drag_press(SimpleNamespace(x=400))
        lane._drag_motion(SimpleNamespace(x=200))
        self.assertGreater(app.playing["anchor_ms"], start)
        app.stop()
        self.assertNoErrors()

    def test_it_follows_the_playhead_and_slides_without_redrawing(self):
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        self.pump(0.3)
        lane.show(1000)
        before = lane.redraws
        for step in range(1, 40):
            lane.show(1000 + step * 15)
            app.root.update_idletasks()
        self.assertEqual(lane.redraws, before)
        app.start_playback(3, "test", None)
        self.assertTrue(self.pump(5, lambda: app.playing is not None))
        first = lane.position
        self.pump(0.6)
        self.assertGreater(lane.position, first + 200)
        app.on_stop()
        self.assertNoErrors()

    def test_hiding_a_lane_stops_its_work(self):
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        app.tab_roll.show_kind("guitar", False)
        self.pump(0.2)
        self.assertEqual(app.tab_roll.shown_kinds(), [])
        self.assertFalse(lane.winfo_ismapped())
        redraws = lane.redraws
        app.tab_roll.show(5000)
        self.assertEqual(lane.redraws, redraws)
        self.assertNoErrors()

    def test_closing_the_song_clears_it(self):
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        with mock.patch.object(songsterr, "fetch_part", side_effect=AssertionError("should not read again")):
            app.update_roll()
        app.view = None
        app.update_roll()
        self.assertEqual(lane.notes, [])
        self.assertEqual(lane.bar_ms, [])
        self.assertNoErrors()

    def test_a_lane_opens_on_the_songsterr_tab_when_the_midi_has_one_too(self):
        self.midi_path.write_bytes(band_midi(MIDI_HITS))
        app = self.show_tab("guitar", "bass")
        guitar = app.tab_roll.lanes["guitar"]
        bass = app.tab_roll.lanes["bass"]
        self.assertTrue(self.pump(5, lambda: guitar.mode == "tab" and bass.mode == "tab" and bool(guitar.notes)))
        self.assertEqual(guitar.part_name.get(), "Lead Guitar")
        self.assertEqual(bass.part_name.get(), "Bass")
        self.assertIn("MIDI · Lead Guitar", [label for _index, label in guitar.parts])
        self.assertFalse(guitar.midi_numbers)
        self.assertNoErrors()

    def test_two_parts_of_one_kind_are_listed_best_first(self):
        self.tab.parts.append(songsterr.Part(4, "guitar", "Rhythm Guitar", 50))
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        self.assertEqual([label for _i, label in lane.parts], ["Rhythm Guitar", "Lead Guitar"])
        self.assertEqual(lane.part_name.get(), "Rhythm Guitar")
        lane.part_name.set("Lead Guitar")
        lane._part_changed()
        self.assertTrue(self.pump(5, lambda: lane.part_index() == 1))
        self.assertNoErrors()


class Stacked(LaneCase):
    """Guitar, bass and vocal at once, one under the other."""

    def setUp(self):
        super().setUp()
        self.tab.parts.append(songsterr.Part(3, "vocals", "Lead Vocals", 2))

    def test_the_lanes_stack_in_order_under_the_drum_roll(self):
        app = self.show_tab("vocal", "guitar", "bass")
        panel = app.tab_roll
        self.assertTrue(self.pump(5, lambda: all(panel.lanes[kind].notes for kind in tab_roll.KINDS)))
        self.pump(0.3)
        tops = [panel.lanes[kind].winfo_y() for kind in tab_roll.KINDS]
        self.assertEqual(tops, sorted(tops))
        self.assertEqual(len(set(tops)), 3)
        for upper, lower in zip(tab_roll.KINDS, tab_roll.KINDS[1:]):
            self.assertLessEqual(panel.lanes[upper].winfo_y() + panel.lanes[upper].winfo_height(), panel.lanes[lower].winfo_y())
        self.assertEqual([panel.lanes[kind].mode for kind in tab_roll.KINDS], ["tab", "tab", "melody"])
        self.assertNoErrors()

    def test_each_lane_comes_and_goes_on_its_own(self):
        app = self.show_tab("guitar", "bass")
        panel = app.tab_roll
        self.assertTrue(self.pump(5, lambda: panel.lanes["guitar"].notes and panel.lanes["bass"].notes))
        panel.show_kind("guitar", False)
        self.pump(0.2)
        self.assertEqual(panel.shown_kinds(), ["bass"])
        self.assertTrue(panel.lanes["bass"].winfo_ismapped())
        self.assertFalse(panel.lanes["guitar"].winfo_ismapped())
        panel.show_kind("vocal")
        self.assertTrue(self.pump(5, lambda: bool(panel.lanes["vocal"].notes)))
        self.assertEqual(panel.shown_kinds(), ["bass", "vocal"])
        self.assertNoErrors()

    def test_every_lane_moves_in_the_same_frame_as_the_drum_roll(self):
        app = self.show_tab("guitar", "bass", "vocal")
        panel = app.tab_roll
        self.assertTrue(self.pump(5, lambda: all(panel.lanes[kind].notes for kind in tab_roll.KINDS)))
        app.start_playback(3, "test", None)
        self.assertTrue(self.pump(5, lambda: app.playing is not None))
        for _ in range(12):
            self.pump(0.05)
            positions = {app.roll.position, *(panel.lanes[kind].position for kind in tab_roll.KINDS)}
            self.assertEqual(len(positions), 1, positions)
        self.assertGreater(app.roll.position, 0)
        app.on_stop()
        self.assertNoErrors()

    def test_lanes_follow_while_the_drum_roll_is_hidden(self):
        app = self.show_tab("guitar")
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        app.roll.roll_check.invoke()
        app.start_playback(3, "test", None)
        self.assertTrue(self.pump(5, lambda: app.playing is not None))
        first = lane.position
        self.pump(0.6)
        self.assertGreater(lane.position, first + 200)
        app.on_stop()
        self.assertNoErrors()

    def test_the_chips_carry_the_lane_colours(self):
        app = self.app
        for kind in tab_roll.KINDS:
            style = str(app.tab_roll.chips[kind].cget("style"))
            self.assertEqual(style, f"{tab_roll.TITLES[kind]}.Chip.TCheckbutton")
        self.assertEqual(str(app.roll.roll_check.cget("style")), "Chip.TCheckbutton")


if __name__ == "__main__":
    unittest.main()
