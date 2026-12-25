# -*- coding: utf-8 -*-
"""Тесты вспомогательных функций веб-панели: журнал и резервная копия конфига."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not hasattr(os, "getuid"):  # alarm.py вызывает os.getuid() при импорте
    os.getuid = lambda: 0

import webpanel  # noqa: E402


class PanelHelpersTest(unittest.TestCase):
    def test_logs_journalctl(self):
        fake = mock.Mock(returncode=0, stdout="line1\nline2\nline3\n")
        with mock.patch.object(webpanel.subprocess, "run", return_value=fake):
            lines, source = webpanel._service_logs(2)
        self.assertEqual(source, "journalctl")
        self.assertEqual(lines, ["line2", "line3"])

    def test_logs_fallback_log_file(self):
        folder = tempfile.mkdtemp(prefix="chayok_logs_")
        with open(os.path.join(folder, "log.txt"), "w", encoding="utf-8") as handle:
            handle.write("a\nb\nc\n")
        fake = mock.Mock(returncode=1, stdout="")
        with mock.patch.object(webpanel.subprocess, "run", return_value=fake), \
                mock.patch.object(webpanel, "BASE_DIR", folder):
            lines, source = webpanel._service_logs(2)
        self.assertEqual(source, "log.txt")
        self.assertEqual(lines, ["b", "c"])

    def test_logs_missing_everything(self):
        folder = tempfile.mkdtemp(prefix="chayok_logs_empty_")
        fake = mock.Mock(returncode=1, stdout="")
        with mock.patch.object(webpanel.subprocess, "run", return_value=fake), \
                mock.patch.object(webpanel, "BASE_DIR", folder):
            lines, source = webpanel._service_logs(50)
        self.assertEqual(lines, [])
        self.assertEqual(source, "")

    def test_config_backup_body(self):
        body, name = webpanel._config_backup_body()
        parsed = json.loads(body)
        self.assertIsInstance(parsed, dict)
        self.assertTrue(name.startswith("chayok-config-"))
        self.assertTrue(name.endswith(".json"))
        self.assertIn("llm", parsed)

    def test_silence_defaults(self):
        import config
        voice = config.DEFAULT["voice_input"]
        self.assertGreater(voice["silence_level"], 0)
        self.assertGreater(voice["silence_seconds"], 0)
        self.assertGreater(voice["max_listen_seconds"], voice["silence_seconds"])

    def test_manifest_pwa(self):
        manifest = webpanel._manifest()
        self.assertEqual(manifest["short_name"], "ЧайОК")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["start_url"], "/")
        sizes = {icon["sizes"] for icon in manifest["icons"]}
        self.assertEqual(sizes, {"192x192", "512x512"})
        with_token = webpanel._manifest("abc+-")
        self.assertEqual(with_token["start_url"], "/?token=abc%2B-")

    def test_page_has_pwa_and_radio_ui(self):
        page = webpanel.PAGE
        self.assertIn('rel="manifest"', page)
        self.assertIn("/manifest.webmanifest", page)
        self.assertIn("apple-touch-icon", page)
        self.assertIn('id="radio_search"', page)
        self.assertIn('id="radio_favorites"', page)
        self.assertIn("chayok_token", page)
        self.assertIn('src="/logo.png?', page)
        self.assertIn('id="login"', page)
        self.assertIn("submitLogin", page)
        self.assertIn("id=\"manifest_link\"", page)
        self.assertIn('id="alarms_list"', page)
        self.assertIn("addAlarm", page)
        self.assertIn('id="sc_m_say"', page)
        self.assertIn('id="sc_n_say"', page)
        self.assertIn('id="tg_token"', page)
        self.assertIn("loadTelegram", page)


if __name__ == "__main__":
    unittest.main()
