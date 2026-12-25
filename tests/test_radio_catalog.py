# -*- coding: utf-8 -*-
"""Тесты каталога Radio-browser: жанры, поиск, кэш и зеркала."""

import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not hasattr(os, "getuid"):
    os.getuid = lambda: 0

import radio_catalog  # noqa: E402


class _Resp:
    def __init__(self, payload):
        self._data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class RadioCatalogTest(unittest.TestCase):
    def setUp(self):
        radio_catalog.clear_cache()

    def tearDown(self):
        radio_catalog.clear_cache()

    def test_find_genre(self):
        self.assertEqual(radio_catalog.find_genre("джаз")[0], ["jazz"])
        self.assertEqual(radio_catalog.find_genre("включи новости")[0], ["news"])
        self.assertEqual(radio_catalog.find_genre("классическую музыку")[0], ["classical"])
        self.assertEqual(radio_catalog.find_genre("поп")[0], ["pop"])
        self.assertEqual(radio_catalog.find_genre("хип-хоп")[0], ["hip hop", "hip-hop"])
        self.assertEqual(radio_catalog.find_genre("просто текст")[0], None)

    def test_parse_station(self):
        good = {"name": "  Radio   Record ", "url_resolved": "https://example.org/stream",
                "tags": "electronic", "country": "RU"}
        parsed = radio_catalog._parse_station(good)
        self.assertEqual(parsed["name"], "Radio Record")
        self.assertEqual(parsed["url"], "https://example.org/stream")
        self.assertEqual(parsed["source"], "radio-browser")
        self.assertIsNone(radio_catalog._parse_station({"name": "bad", "url": "ftp://x"}))
        self.assertIsNone(radio_catalog._parse_station({"name": "", "url": "http://x"}))
        self.assertIsNone(radio_catalog._parse_station("not a dict"))

    def test_search_by_tag_uses_country_and_cache(self):
        calls = []

        def fake_fetch(mirror, params):
            calls.append(dict(params))
            return [{"name": "Jazz Radio", "url_resolved": "https://jazz.example/s",
                     "tags": "jazz", "country": "RU"}]

        with mock.patch.object(radio_catalog, "_fetch", side_effect=fake_fetch):
            first = radio_catalog.search("джаз", limit=5)
            second = radio_catalog.search("джаз", limit=5)
        self.assertEqual(first[0]["name"], "Jazz Radio")
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["tag"], "jazz")
        self.assertEqual(calls[0]["countrycode"], "RU")
        self.assertEqual(calls[0]["limit"], 5)

    def test_search_by_name_for_unknown_query(self):
        calls = []

        def fake_fetch(mirror, params):
            calls.append(dict(params))
            return [{"name": "Record", "url": "http://record.example/s"}]

        with mock.patch.object(radio_catalog, "_fetch", side_effect=fake_fetch):
            result = radio_catalog.search("рекорд")
        self.assertEqual(result[0]["url"], "http://record.example/s")
        self.assertEqual(calls[0]["name"], "рекорд")
        self.assertNotIn("tag", calls[0])

    def test_search_empty_query(self):
        with mock.patch.object(radio_catalog, "_fetch") as fetch:
            self.assertEqual(radio_catalog.search("  "), [])
        fetch.assert_not_called()

    def test_mirror_fallback(self):
        seen = []

        def fake_fetch(mirror, params):
            seen.append(mirror)
            if len(seen) == 1:
                raise OSError("mirror down")
            return [{"name": "News FM", "url": "http://news.example/s"}]

        with mock.patch.object(radio_catalog, "_fetch", side_effect=fake_fetch):
            stations = radio_catalog.search("новости")
        self.assertEqual(stations[0]["name"], "News FM")
        self.assertEqual(len(seen), 2)

    def test_http_fetch_without_network(self):
        payload = [{"name": "X", "url_resolved": "https://x.example/s"}]
        with mock.patch.object(radio_catalog.urllib.request, "urlopen",
                               return_value=_Resp(payload)) as opener:
            data = radio_catalog._fetch("https://all.api.radio-browser.info", {"tag": "jazz"})
        self.assertEqual(data[0]["name"], "X")
        req = opener.call_args[0][0]
        self.assertIn("tag=jazz", req.full_url)
        self.assertIn("ChayOK", req.get_header("User-agent"))


if __name__ == "__main__":
    unittest.main()