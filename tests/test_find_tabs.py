"""Searching Songsterr for guitar and bass tabs as well as drum tabs."""

from __future__ import annotations

import unittest
from unittest import mock

import tests.support  # noqa: F401  (puts scripts/ on the path)
import find_drum_midi as finder
import songsterr
from tests.test_gui import GuiCase


def song(song_id: int, title: str, kinds: list[str], artist: str = "Band") -> dict:
    tracks = []
    for kind in kinds:
        if kind == "drums":
            tracks.append({"instrument": "Drums", "instrumentId": 1024, "name": "Drums", "views": 5, "hash": "drums_0"})
        else:
            tracks.append({"instrument": kind.title(), "instrumentId": 29, "name": f"Lead {kind}", "views": 9, "hash": f"{kind}_0"})
    return {"songId": song_id, "artist": artist, "title": title, "tracks": tracks}


RESULTS = [
    song(1, "Tune", ["guitar", "bass"]),
    song(2, "Tune", ["guitar", "bass", "drums"]),
    song(3, "Tune", ["bass", "drums"]),
    song(4, "Tune", ["drums"]),
    {**song(5, "Junk", ["guitar", "drums"]), "isJunk": True},
]


class Searching(unittest.TestCase):
    def search(self, kind):
        with mock.patch.object(songsterr, "_json", return_value=RESULTS):
            return songsterr.search_tabs("tune", kind=kind)

    def test_drum_search_is_unchanged(self):
        self.assertEqual([tab.song_id for tab in self.search("drums")], [2, 3, 4])

    def test_guitar_search_lists_songs_with_drums_first(self):
        tabs = self.search("guitar")
        self.assertEqual([tab.song_id for tab in tabs], [2, 1])
        self.assertIsNotNone(tabs[0].drum_track)
        self.assertIsNone(tabs[1].drum_track)

    def test_bass_search_keeps_songs_with_a_bass_part(self):
        self.assertEqual([tab.song_id for tab in self.search("bass")], [2, 3, 1])

    def test_the_limit_still_applies(self):
        with mock.patch.object(songsterr, "_json", return_value=RESULTS):
            self.assertEqual(len(songsterr.search_tabs("tune", limit=1, kind="bass")), 1)

    def test_hits_say_whether_there_are_drums(self):
        with mock.patch.object(songsterr, "_json", return_value=RESULTS):
            hits = finder.search_songsterr("tune", "guitar")
        self.assertEqual([hit.note for hit in hits], ["  ·  with drums", "  ·  NO DRUMS"])
        self.assertIn("Lead guitar", hits[0].title)
        self.assertIn("t0", hits[1].page_url)  # a tab with no drums opens on its guitar
        with mock.patch.object(songsterr, "_json", return_value=RESULTS):
            drum_hits = finder.search_songsterr("tune")
        self.assertEqual({hit.note for hit in drum_hits}, {""})

    def test_search_passes_the_kind_on_and_keeps_drums_first_among_equals(self):
        with mock.patch.object(songsterr, "_json", return_value=RESULTS):
            hits, _note = finder.search("Band", "Tune", ["Songsterr"], "guitar")
        self.assertEqual([hit.tab.song_id for hit in hits], [2, 1])


class InTheFinder(GuiCase):
    def test_the_box_offers_drum_guitar_and_bass_tabs(self):
        app = self.app
        self.assertEqual(list(app.songsterr_kind_box["values"]), ["Drum tabs", "Guitar tabs", "Bass tabs"])
        self.assertEqual(app.songsterr_search_kind(), "drums")
        app.songsterr_kind.set("Guitar tabs")
        self.assertEqual(app.songsterr_search_kind(), "guitar")
        app.songsterr_kind.set("Bass tabs")
        self.assertEqual(app.songsterr_search_kind(), "bass")
        self.assertNoErrors()

    def test_the_search_asks_for_the_chosen_kind(self):
        app = self.app
        app.use_midifind.set(False)
        app.use_midiworld.set(False)
        app.songsterr_kind.set("Guitar tabs")
        app.title.insert(0, "Tune")
        calls = []

        def fake(artist, song_title, sites, kind="drums"):
            calls.append((sites, kind))
            return [], ""

        with mock.patch.object(finder, "search", fake):
            app.on_search()
            self.assertTrue(self.pump(5, lambda: bool(calls)))
        self.assertEqual(calls, [(["Songsterr"], "guitar")])
        self.assertNoErrors()

    def test_results_show_the_drum_note_and_a_tab_without_drums_is_refused(self):
        app = self.app
        with mock.patch.object(songsterr, "_json", return_value=RESULTS):
            hits = finder.search_songsterr("tune", "guitar")
        app.show_hits(hits, "", "")
        rows = [app.results.get(index) for index in range(app.results.size())]
        self.assertTrue(rows[0].endswith("with drums"))
        self.assertTrue(rows[1].endswith("NO DRUMS"))
        app.results.selection_set(1)
        started = []
        with mock.patch.object(finder.threading, "Thread", lambda *a, **k: started.append(k) or mock.Mock()):
            app.on_download()
        self.assertEqual(started, [])
        self.assertTrue(any(kind == "warning" and "no drum part" in message for kind, message in self.dialogs))
        self.assertFalse(any(kind == "ask" for kind, _ in self.dialogs))
        self.assertNoErrors()

    def test_a_tab_with_drums_still_downloads(self):
        app = self.app
        with mock.patch.object(songsterr, "_json", return_value=RESULTS):
            hits = finder.search_songsterr("tune", "guitar")
        app.show_hits(hits, "", "")
        app.results.selection_set(0)
        started = []
        with mock.patch.object(finder.threading, "Thread", lambda *a, **k: started.append(k) or mock.Mock()):
            app.on_download()
        self.assertEqual(len(started), 1)
        self.assertFalse(any(kind == "warning" for kind, _ in self.dialogs))


if __name__ == "__main__":
    unittest.main()
