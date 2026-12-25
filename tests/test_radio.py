# -*- coding: utf-8 -*-
"""Тесты радио: избранное, очередь (каталог/избранное), переключение."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not hasattr(os, "getuid"):
    os.getuid = lambda: 0

if "radio" in sys.modules and not hasattr(sys.modules["radio"], "FAVORITES_FILE"):
    del sys.modules["radio"]
if "volume" in sys.modules and not hasattr(sys.modules["volume"], "load"):
    del sys.modules["volume"]

import radio  # noqa: E402  (см. ниже: test_quick подменяет модули заглушками)


class RadioFavoritesTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="chayok_radio_")
        self.fav_file = os.path.join(self.folder, "radio_favorites.json")
        self.patcher = mock.patch.object(radio, "FAVORITES_FILE", self.fav_file)
        self.patcher.start()
        def fake_run(player_self, station):
            player_self.current = dict(station)
            return station["name"]

        self.run_patcher = mock.patch.object(radio.Radio, "_run_locked", new=fake_run)
        self.run_patcher.start()
        self.player = radio.Radio()

    def tearDown(self):
        self.run_patcher.stop()
        self.patcher.stop()

    def test_add_remove_favorite_persists(self):
        station = {"name": "Jazz FM", "url": "https://jazz.example/s", "tags": "jazz"}
        self.assertEqual(self.player.add_favorite(station), "Jazz FM")
        self.assertEqual(self.player.add_favorite(station), "Jazz FM")
        self.assertEqual(len(self.player.favorites()), 1)
        with open(self.fav_file, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["stations"][0]["url"], station["url"])
        self.assertEqual(self.player.remove_favorite(station), "Jazz FM")
        self.assertEqual(self.player.favorites(), [])
        self.assertIsNone(self.player.remove_favorite(station))

    def test_play_playlist_and_cycle(self):
        stations = [
            {"name": "One", "url": "http://one/s"},
            {"name": "Two", "url": "http://two/s"},
        ]
        self.assertEqual(self.player.play_playlist(stations, 1), "Two")
        self.assertEqual(self.player.current_station()["name"], "Two")
        self.assertEqual(self.player.next_station(), "One")
        self.assertEqual(self.player.prev_station(), "Two")

    def test_play_favorite_and_remove_current(self):
        f1 = {"name": "Fav A", "url": "http://a/s"}
        f2 = {"name": "Fav B", "url": "http://b/s"}
        self.player.add_favorite(f1)
        self.player.add_favorite(f2)
        self.assertEqual(self.player.play_favorite(0), "Fav A")
        self.assertEqual(self.player.current_station()["name"], "Fav A")
        self.assertEqual(self.player.remove_favorite(), "Fav A")
        self.assertEqual([s["name"] for s in self.player.favorites()], ["Fav B"])

    def test_save_load_favorites_roundtrip(self):
        items = [{"name": "X", "url": "http://x/s"}]
        self.assertTrue(radio.save_favorites(items))
        self.assertEqual(radio.load_favorites(), items)

    def test_timer_mute_overrides_duck_and_unmute_restores(self):
        p = self.player
        p.proc = mock.Mock()
        p.proc.poll.return_value = None
        p._apply_volume = mock.Mock()
        with mock.patch.object(radio.volume, "system_controlled", return_value=False), \
                mock.patch.object(radio.volume, "load", return_value=0.6):
            p.duck()
            p._apply_volume.assert_called_with(radio.DUCK_FACTOR)
            p.mute()
            p._apply_volume.assert_called_with(0.0)
            p.unmute()
            p._apply_volume.assert_called_with(radio.DUCK_FACTOR)
            p.restore()
            p._apply_volume.assert_called_with(0.6)
            p.mute()
            p._apply_volume.assert_called_with(0.0)
            p.unmute()
            p._apply_volume.assert_called_with(0.6)
            self.assertFalse(p.muted)
            self.assertFalse(p.ducked)

    def test_mute_while_inactive_is_noop(self):
        p = self.player
        p.proc = None
        p._apply_volume = mock.Mock()
        p.mute()
        self.assertFalse(p.muted)
        p._apply_volume.assert_not_called()


if __name__ == "__main__":
    unittest.main()