# -*- coding: utf-8 -*-
"""Тесты сценариев «доброе утро» / «спокойной ночи»."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config  # noqa: E402
import scenarios  # noqa: E402


class ScenariosTest(unittest.TestCase):
    def test_defaults_contain_scenarios_and_telegram(self):
        self.assertIn("scenarios", config.DEFAULT)
        self.assertIn("telegram", config.DEFAULT)
        self.assertIn("morning", config.DEFAULT["scenarios"])
        self.assertIn("night", config.DEFAULT["scenarios"])

    def test_detect_morning_and_night(self):
        self.assertEqual(scenarios.detect("доброе утро"), "morning")
        self.assertEqual(scenarios.detect("ЧайОК, с добрым утром!"), "morning")
        self.assertEqual(scenarios.detect("спокойной ночи"), "night")
        self.assertEqual(scenarios.detect("доброй ночи"), "night")
        self.assertIsNone(scenarios.detect("включи радио"))

    def test_disabled_scenario_not_detected(self):
        data = {"morning": {"enabled": False, "phrases": ["доброе утро"]}}
        with mock.patch.object(config, "get", return_value=data):
            self.assertIsNone(scenarios.detect("доброе утро"))
            self.assertEqual(scenarios.detect("спокойной ночи"), "night")

    def test_get_morning_defaults(self):
        morning = scenarios.get("morning")
        self.assertTrue(morning["weather"])
        self.assertEqual(morning["brightness"], 100)
        self.assertEqual(morning["radio_station"], "")


if __name__ == "__main__":
    unittest.main()