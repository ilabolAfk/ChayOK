# -*- coding: utf-8 -*-
"""Тесты здоровья: sd_notify, heartbeat, snapshot, алерты, аварийный запуск."""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not hasattr(os, "getuid"):
    os.getuid = lambda: 0

import health  # noqa: E402


class HealthTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="chayok_health_")
        self.hb = os.path.join(self.folder, "chayok.heartbeat")
        self.state = os.path.join(self.folder, "run_state.json")
        self.thermal = os.path.join(self.folder, "temp")
        with open(self.thermal, "w", encoding="utf-8") as f:
            f.write("55000\n")
        self.patches = [
            mock.patch.object(health, "HEARTBEAT_FILE", self.hb),
            mock.patch.object(health, "STATE_FILE", self.state),
            mock.patch.object(health, "THERMAL_FILE", self.thermal),
            mock.patch.object(health, "_last_beat", 0.0),
            mock.patch.object(health, "_last_watchdog", 0.0),
            mock.patch.object(health, "_started", None),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def test_sd_notify(self):
        fake = mock.MagicMock()
        with mock.patch.dict(os.environ, {"NOTIFY_SOCKET": "@chayok-test"}, clear=False), \
                mock.patch.object(health.socket, "AF_UNIX", 1, create=True), \
                mock.patch.object(health.socket, "socket", return_value=fake):
            self.assertTrue(health.sd_notify("READY=1"))
        fake.connect.assert_called_once_with("\0chayok-test")
        fake.sendall.assert_called_once_with(b"READY=1")
        fake.close.assert_called_once()

    def test_sd_notify_without_socket(self):
        env = {k: v for k, v in os.environ.items() if k != "NOTIFY_SOCKET"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(health.sd_notify("WATCHDOG=1"))

    def test_beat_and_age(self):
        health.beat(force=True)
        age = health.heartbeat_age()
        self.assertIsNotNone(age)
        self.assertLess(age, 2)

    def test_snapshot_ok_and_stale(self):
        health.beat(force=True)
        snap = health.snapshot()
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["temp"], 55.0)
        self.assertIn("disk_percent", snap)
        with open(self.hb, "w", encoding="utf-8") as f:
            f.write(str(time.time() - 120))
        snap = health.snapshot()
        self.assertFalse(snap["ok"])
        self.assertGreater(snap["heartbeat_age"], 100)

    def test_snapshot_without_heartbeat(self):
        snap = health.snapshot()
        self.assertFalse(snap["ok"])
        self.assertIsNone(snap["heartbeat_age"])

    def test_temp_alert_and_recovery(self):
        events_sent = []
        def notify(subject, body="", **kwargs):
            events_sent.append(subject)
        state = {}
        disk = {"disk_percent": 50.0, "disk_free_mb": 1000}
        with mock.patch.object(health, "disk_info", return_value=disk):
            self.assertEqual(health.check_once(state, notify, temp=80.0), ["temp_high"])
            self.assertEqual(len(events_sent), 1)
            self.assertEqual(health.check_once(state, notify, temp=81.0), [])
            self.assertEqual(health.check_once(state, notify, temp=70.0), ["temp_ok"])
            self.assertEqual(len(events_sent), 2)
            self.assertFalse(state["temp_high"])

    def test_disk_alert_and_recovery(self):
        events_sent = []
        def notify(subject, body="", **kwargs):
            events_sent.append(subject)
        state = {"temp_high": False}
        with mock.patch.object(health, "read_temp", return_value=50.0), \
                mock.patch.object(health, "disk_info",
                                  return_value={"disk_percent": 95.0, "disk_free_mb": 100}):
            self.assertEqual(health.check_once(state, notify), ["disk_high"])
            self.assertEqual(health.check_once(state, notify), [])
        with mock.patch.object(health, "read_temp", return_value=50.0), \
                mock.patch.object(health, "disk_info",
                                  return_value={"disk_percent": 80.0, "disk_free_mb": 5000}):
            self.assertEqual(health.check_once(state, notify), ["disk_ok"])
        self.assertEqual(len(events_sent), 2)

    def test_mark_running_detects_clean_and_crash(self):
        self.assertIsNone(health.mark_running())
        health.mark_clean()
        previous = health.mark_running()
        self.assertTrue(previous["clean"])
        previous = health.mark_running()  # без mark_clean — прошлый запуск аварийный
        self.assertFalse(previous["clean"])


if __name__ == "__main__":
    unittest.main()