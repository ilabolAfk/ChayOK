# -*- coding: utf-8 -*-
"""Тесты напоминаний: добавление, список, срабатывание, отмена, файл."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TEMP_DIR = tempfile.mkdtemp(prefix="reminders_")
os.environ["CHAYOK_REMINDERS"] = os.path.join(TEMP_DIR, "reminders.json")

import reminders  # noqa: E402


class RemindersTest(unittest.TestCase):
    def setUp(self):
        reminders._items = []
        reminders._loaded = True
        if os.path.exists(reminders.FILE):
            os.remove(reminders.FILE)

    def tearDown(self):
        reminders._items = []
        if os.path.exists(reminders.FILE):
            os.remove(reminders.FILE)

    def test_add_and_list(self):
        reminders.add("позвонить маме", 600)
        items = reminders.items()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["text"], "позвонить маме")
        self.assertGreater(items[0]["due"], 0)

    def test_describe(self):
        reminders.add("позвонить маме", 600)
        text = reminders.describe()
        self.assertIn("позвонить маме", text)
        self.assertIn("мин", text)

    def test_describe_empty(self):
        self.assertEqual(reminders.describe(), "Напоминаний нет")

    def test_take_due_only_ready(self):
        reminders.add("рано", 600)
        item = reminders.add("пора", 600)
        reminders._items[-1]["due"] = 0
        due = reminders.take_due()
        self.assertEqual([entry["text"] for entry in due], ["пора"])
        self.assertEqual([entry["text"] for entry in reminders.items()], ["рано"])

    def test_cancel_one(self):
        reminders.add("первое", 60)
        second = reminders.add("второе", 120)
        self.assertTrue(reminders.cancel(second["id"]))
        self.assertEqual([entry["text"] for entry in reminders.items()], ["первое"])

    def test_cancel_all(self):
        reminders.add("первое", 60)
        reminders.add("второе", 120)
        self.assertTrue(reminders.cancel())
        self.assertEqual(reminders.items(), [])

    def test_saved_to_file(self):
        reminders.add("позвонить маме", 60)
        with open(reminders.FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(data[0]["text"], "позвонить маме")

    def test_ids_unique(self):
        first = reminders.add("раз", 60)
        second = reminders.add("два", 60)
        self.assertNotEqual(first["id"], second["id"])


if __name__ == "__main__":
    unittest.main()
