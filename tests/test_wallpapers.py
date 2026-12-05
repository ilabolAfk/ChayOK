# -*- coding: utf-8 -*-
"""Тесты выбора своих обоев из настроек."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wallpapers import custom_wallpaper  # noqa: E402


class WallpaperTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="walls_")
        self.inside = os.path.join(self.dir, "main_green.jpg")
        with open(self.inside, "wb") as handle:
            handle.write(b"img")

    def tearDown(self):
        for name in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, name))
        os.rmdir(self.dir)

    def test_empty_setting(self):
        self.assertIsNone(custom_wallpaper({"wallpaper_main": ""}, self.dir,
                                           "wallpaper_main"))
        self.assertIsNone(custom_wallpaper({}, self.dir, "wallpaper_main"))
        self.assertIsNone(custom_wallpaper(None, self.dir, "wallpaper_main"))

    def test_found_in_directory(self):
        path = custom_wallpaper({"wallpaper_main": "main_green.jpg"}, self.dir,
                                "wallpaper_main")
        self.assertEqual(path, self.inside)

    def test_missing_file(self):
        self.assertIsNone(custom_wallpaper({"wallpaper_main": "нет.jpg"}, self.dir,
                                           "wallpaper_main"))

    def test_absolute_path(self):
        path = custom_wallpaper({"wallpaper_idle": self.inside}, self.dir, "wallpaper_idle")
        self.assertEqual(path, self.inside)

    def test_whitespace_value(self):
        self.assertIsNone(custom_wallpaper({"wallpaper_radio": "   "}, self.dir,
                                           "wallpaper_radio"))


if __name__ == "__main__":
    unittest.main()
