# -*- coding: utf-8 -*-
"""Тесты нескольких будильников: миграция, CRUD, дни недели, голосовые команды."""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not hasattr(os, "getuid"):
    os.getuid = lambda: 0

if "alarm" in sys.modules and not hasattr(sys.modules["alarm"], "ALARM_FILE"):
    del sys.modules["alarm"]

import alarm  # noqa: E402


class MultiAlarmTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="chayok_alarm_")
        self.path = os.path.join(self.folder, "alarm.json")
        self.patcher = mock.patch.object(alarm, "ALARM_FILE", self.path)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()

    def test_migrates_legacy_single_alarm(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"enabled": True, "hour": 9, "minute": 30,
                       "level": "средний", "sound": "melody2.mp3"}, f)
        items = alarm.load_alarms()
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]["hour"], items[0]["minute"]), (9, 30))
        self.assertEqual(items[0]["days"], [])
        self.assertFalse(items[0]["gentle"])
        legacy = alarm.load_alarm()
        self.assertTrue(legacy["enabled"])
        self.assertEqual(legacy["hour"], 9)

    def test_add_update_delete(self):
        first = alarm.add_alarm(7, 0, "мягкий", days=[0, 1, 2, 3, 4], gentle=True)
        second = alarm.add_alarm(9, 30, "жёсткий", days=[5, 6])
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(len(alarm.load_alarms()), 2)
        updated = alarm.update_alarm(first["id"], enabled=False, hour=6)
        self.assertFalse(updated["enabled"])
        self.assertEqual(updated["hour"], 6)
        self.assertTrue(alarm.delete_alarm(second["id"]))
        self.assertEqual(len(alarm.load_alarms()), 1)
        self.assertFalse(alarm.delete_alarm(999))

    def test_format_days(self):
        self.assertEqual(alarm.format_days([]), "ежедневно")
        self.assertEqual(alarm.format_days([0, 1, 2, 3, 4]), "будни")
        self.assertEqual(alarm.format_days([5, 6]), "выходные")
        self.assertEqual(alarm.format_days([0, 2]), "пн, ср")

    def test_due_alarms_weekdays(self):
        items = [
            alarm._normalize_alarm({"id": 1, "hour": 7, "minute": 30, "enabled": True,
                                    "days": [0, 1, 2, 3, 4]}),
            alarm._normalize_alarm({"id": 2, "hour": 10, "minute": 0, "enabled": True,
                                    "days": []}),
            alarm._normalize_alarm({"id": 3, "hour": 7, "minute": 30, "enabled": False,
                                    "days": []}),
        ]
        fired = set()
        monday = datetime(2026, 12, 28, 7, 30)   # понедельник
        due = alarm.due_alarms(items, monday, fired)
        self.assertEqual([a["id"] for a in due], [1])
        self.assertEqual(alarm.due_alarms(items, monday, fired), [])
        saturday = datetime(2026, 12, 26, 7, 30)
        fired2 = set()
        self.assertEqual(alarm.due_alarms(items, saturday, fired2), [])
        sunday_ten = datetime(2026, 12, 27, 10, 0)
        self.assertEqual([a["id"] for a in alarm.due_alarms(items, sunday_ten, fired2)], [2])

    def test_voice_commands(self):
        reply = alarm.process_alarm_command("разбуди в 7 30 на будни плавное пробуждение")
        self.assertIn("07:30", reply)
        self.assertIn("будни", reply)
        items = alarm.load_alarms()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["days"], [0, 1, 2, 3, 4])
        self.assertTrue(items[0]["gentle"])
        listing = alarm.process_alarm_command("какие будильники")
        self.assertIn("07:30", listing)
        deleted = alarm.process_alarm_command("удали будильник на 7 30")
        self.assertIn("Удалил", deleted)
        self.assertEqual(alarm.load_alarms(), [])

    def test_legacy_save_alarm_updates_first(self):
        saved = alarm.save_alarm(8, 15, "средний", enabled=True)
        self.assertEqual(saved["hour"], 8)
        self.assertEqual(len(alarm.load_alarms()), 1)


if __name__ == "__main__":
    unittest.main()