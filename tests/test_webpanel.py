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


if __name__ == "__main__":
    unittest.main()
