# -*- coding: utf-8 -*-
"""Тесты нескольких таймеров: имена, отмена, список, описание."""

import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# соседние тесты (test_quick) подменяют timer/alarm заглушками — здесь нужен настоящий
sys.modules.pop("timer", None)
sys.modules.pop("alarm", None)
sys.modules.pop("radio", None)
sys.modules.pop("volume", None)

# alarm тянет железо и плеер — для таймеров достаточно заглушки
fake_alarm = types.SimpleNamespace(
    play_sound=lambda *args, **kwargs: False,
    _kill_process=lambda: None,
    _current_process=None,
)
sys.modules["alarm"] = fake_alarm

import timer  # noqa: E402


class TimerTest(unittest.TestCase):
    def tearDown(self):
        timer.stop(silent=True)
        time.sleep(0.05)

    def test_start_with_name(self):
        timer.start(60, "паста", name="паста")
        items = timer.list_timers()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "паста")
        self.assertGreaterEqual(items[0]["left"], 59)

    def test_label_is_not_name(self):
        timer.start(60, "таймер на 5 минут")
        self.assertEqual(timer.list_timers()[0]["name"], "")

    def test_several_timers_and_describe(self):
        timer.start(300, name="паста")
        timer.start(60, name="чай")
        names = [item["name"] for item in timer.list_timers()]
        self.assertEqual(sorted(names), ["паста", "чай"])
        self.assertTrue(timer.describe().startswith("чай"))

    def test_describe_without_name(self):
        timer.start(120)
        text = timer.describe()
        self.assertTrue(text.startswith("Таймер "))
        self.assertIn(":", text)

    def test_cancel_by_name(self):
        timer.start(60, name="паста")
        timer.start(90, name="чай")
        self.assertTrue(timer.cancel(name="паста"))
        self.assertEqual([item["name"] for item in timer.list_timers()], ["чай"])

    def test_cancel_by_id(self):
        first = timer.start(60, name="паста")
        timer.start(90, name="чай")
        self.assertTrue(timer.cancel(first))
        self.assertEqual([item["name"] for item in timer.list_timers()], ["чай"])

    def test_cancel_missing(self):
        timer.start(60, name="паста")
        self.assertFalse(timer.cancel(name="суп"))

    def test_stop_clears_all(self):
        timer.start(60)
        timer.start(120)
        timer.stop(silent=True)
        self.assertEqual(timer.list_timers(), [])
        self.assertFalse(timer.is_running())
        self.assertIsNone(timer.remaining())

    def test_minimum_second(self):
        timer.start(0)
        self.assertGreaterEqual(timer.list_timers()[0]["seconds"], 1)

    def test_empty_describe(self):
        self.assertEqual(timer.describe(), "")


if __name__ == "__main__":
    unittest.main()
