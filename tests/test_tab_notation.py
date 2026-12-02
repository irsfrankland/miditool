"""Songsterr-style tab notation: how effects are read, and that the lane draws them."""

from __future__ import annotations

import unittest

import tests.support  # noqa: F401  (puts scripts/ on the path)
import songsterr
import tab_roll
from tests.test_tab_roll import LaneCase


def one_note_bar(note: dict, beat: dict | None = None, marker=None, rest_first: bool = False) -> dict:
    beats = [{"duration": [1, 4], "notes": [dict({"string": 1, "fret": 5}, **note)], **(beat or {})}]
    if rest_first:
        beats.insert(0, {"duration": [1, 4], "rest": True, "notes": []})
    measure = {"signature": [4, 4], "voices": [{"beats": beats}]}
    if marker is not None:
        measure["marker"] = marker
    return measure


def part(*measures: dict) -> dict:
    return {"name": "Lead Guitar", "instrumentId": 29, "strings": 6, "tuning": [64, 59, 55, 50, 45, 40], "measures": list(measures)}


class Reading(unittest.TestCase):
    def read(self, note: dict, beat: dict | None = None):
        return songsterr.part_to_notes(part(one_note_bar(note, beat))).notes[0]

    def test_a_plain_note_has_no_flags_or_detail(self):
        item = self.read({})
        self.assertEqual((item[5], item[6]), ("", None))

    def test_bends_keep_their_shape(self):
        item = self.read({"bend": {"points": [{"position": 0, "tone": 0}, {"position": 30, "tone": 100}, {"position": 60, "tone": 100}]}})
        self.assertIn("b", item[5])
        self.assertEqual(item[6]["bend"], ((0, 0.0), (30, 100.0), (60, 100.0)))

    def test_a_bend_with_only_a_tone_goes_straight_up(self):
        item = self.read({"bend": {"tone": 50}})
        self.assertEqual(item[6]["bend"][-1], (60, 50.0))

    def test_vibrato_slides_and_the_rest(self):
        self.assertIn("v", self.read({"leftHandVibrato": "slight"})[5])
        self.assertIn("V", self.read({"leftHandVibrato": "wide"})[5])
        self.assertIn("s", self.read({"slide": "shift"})[5])
        self.assertIn("su", self.read({"slide": "upwards"})[5])
        self.assertIn("sw", self.read({"slide": "downwards"})[5])
        self.assertIn("si", self.read({"slide": "below"})[5])
        self.assertIn("h", self.read({"hp": True})[5])
        self.assertIn("o", self.read({"harmonic": "natural"})[5])
        self.assertIn("a", self.read({"accentuated": True})[5])
        self.assertIn("c", self.read({"staccato": True})[5])
        self.assertIn("p", self.read({}, {"palmMute": True})[5])
        self.assertIn("r", self.read({}, {"letRing": True})[5])
        self.assertIn("k", self.read({}, {"tapping": True})[5])

    def test_a_trill_remembers_its_other_fret(self):
        item = self.read({"trill": {"auxiliaryFret": 7}})
        self.assertIn("z", item[5])
        self.assertEqual(item[6]["trill"], 7)

    def test_markers_and_written_notes(self):
        notes = songsterr.part_to_notes(part(
            one_note_bar({}),
            one_note_bar({}, {"text": "  let   ring "}, marker={"text": "Guitar Solo - 0:21"}),
            one_note_bar({}, marker="Chorus 1"),
        ))
        self.assertEqual(notes.sections, [(1, "Guitar Solo"), (2, "Chorus 1")])
        self.assertEqual(notes.marks, [(1, 0.0, "let ring")])

    def test_clean_marker(self):
        self.assertEqual(songsterr.clean_marker("Intro - 0:00"), "Intro")
        self.assertEqual(songsterr.clean_marker("Verse 1 - 16 bars"), "Verse 1")
        self.assertEqual(songsterr.clean_marker("Chorus 2"), "Chorus 2")
        self.assertEqual(songsterr.marker_text({"text": " Hi "}), "Hi")
        self.assertEqual(songsterr.marker_text(None), "")

    def test_bad_bend_data_is_ignored(self):
        item = self.read({"bend": {"points": [{"position": "x"}, {"tone": 5}]}})
        self.assertIn("b", item[5])


class Drawing(LaneCase):
    def play_with_effects(self):
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        base = lane.notes[0][0]
        step = 400
        bend = {"bend": ((0, 0.0), (30, 100.0), (60, 100.0))}
        notes = [
            (base, 350, 1, 7, "b", bend),
            (base + step, 350, 1, 7, "V", None),
            (base + step * 2, 350, 2, 5, "su", None),
            (base + step * 3, 350, 2, 7, "sw", None),
            (base + step * 4, 350, 3, 5, "s", None),
            (base + step * 5, 350, 3, 9, "hp", None),
            (base + step * 6, 350, 3, 9, "z", {"trill": 11}),
            (base + step * 7, 350, 4, 3, "kac", None),
            (base + step * 8, 350, 4, 0, "po", {"harmonic": "natural"}),
            (base + step * 9, 350, 0, 3, "d", None),
            (base + step * 10, 350, 0, 3, "g", None),
        ]
        marks = [(base, "Guitar Solo", "section"), (base + step, "let ring", "note")]
        lane.set_part(notes, 6, lane.tuning, shift=0, half=False, marks=marks)
        app.root.update()
        return app, lane

    def test_every_effect_draws_without_errors(self):
        app, lane = self.play_with_effects()
        self.pump(0.4)
        canvas = lane.canvas
        self.assertEqual(lane.strip_rows[0], "marks")
        self.assertIn("Guitar Solo", self.texts())
        self.assertIn("let ring", self.texts())
        self.assertIn("full", self.texts())
        self.assertIn("P.M.", self.texts())
        self.assertGreater(len(canvas.find_withtag("scroll")), 20)
        lane.cello.set(True)
        lane._cello_toggled()
        self.pump(0.3)
        self.assertIn("Guitar Solo", self.texts())
        self.assertNotIn("P.M.", self.texts())
        self.assertEqual(lane.lines(), 4)
        self.assertEqual(int(lane.canvas["height"]), lane.full_height())
        self.assertNoErrors()

    def test_the_lane_is_as_tall_as_it_says(self):
        app, lane = self.play_with_effects()
        self.pump(0.3)
        self.assertEqual(int(lane.canvas.cget("height")), lane.full_height())
        self.assertGreater(lane.full_height(), tab_roll.HEADER_H + lane.lines() * tab_roll.TAB_ROW_H)

    def test_a_part_with_nothing_written_has_no_strip(self):
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        lane.set_part([(1000, 300, 1, 3, "", None)], 6, lane.tuning)
        app.root.update()
        self.assertEqual(lane.strip_rows, [])
        self.assertEqual(lane.full_height(), tab_roll.HEADER_H + lane.lines() * tab_roll.TAB_ROW_H + 4)

    def test_rests_are_drawn_between_the_notes(self):
        app, lane = self.play_with_effects()
        self.pump(0.3)
        self.assertTrue(lane.rests)
        self.assertNoErrors()

    def test_five_tuples_still_draw(self):
        app = self.show_tab()
        lane = app.tab_roll.lanes["guitar"]
        self.assertTrue(self.pump(5, lambda: bool(lane.notes)))
        lane.set_part([(1000, 300, 1, 3, "")], 6, lane.tuning)
        app.root.update()
        self.pump(0.2)
        self.assertNoErrors()


if __name__ == "__main__":
    unittest.main()
