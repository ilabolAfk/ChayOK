# -*- coding: utf-8 -*-
"""Тесты новых «быстрых» ответов: умения, письма, будильник, ограничения."""

import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_state = {"radio": False, "station": "Европа Плюс", "timer": "", "volume": 45}

player = types.SimpleNamespace(
    active=lambda: _state["radio"],
    station_name=lambda: _state["station"],
)
sys.modules.setdefault("radio", types.SimpleNamespace(player=player))
sys.modules.setdefault("timer", types.SimpleNamespace(
    describe=lambda: _state["timer"], is_running=lambda: bool(_state["timer"])))
sys.modules.setdefault("volume", types.SimpleNamespace(
    percent=lambda: _state["volume"]))

import quick  # noqa: E402


class QuickSkillsTest(unittest.TestCase):
    def answer(self, text):
        result = quick.process_quick_command(text)
        self.assertIsNotNone(result, f"нет ответа на {text!r}")
        return result

    def test_email_refused(self):
        for text in ("ты умеешь отправлять письма",
                     "ты можешь написать письмо",
                     "умеешь отправить почту"):
            self.assertIn(self.answer(text), quick.EMAIL_ANSWERS)

    def test_alarm_howto(self):
        for text in ("как поставить будильник",
                     "как включить будильник",
                     "можешь поставить будильник"):
            self.assertIn(self.answer(text), quick.ALARM_HOW_ANSWERS)

    def test_radio_howto(self):
        self.assertIn(self.answer("как включить радио"), quick.RADIO_HOW_ANSWERS)
        self.assertIn(self.answer("умеешь включить радио"), quick.RADIO_HOW_ANSWERS)

    def test_timer_howto(self):
        self.assertIn(self.answer("как поставить таймер"), quick.TIMER_HOW_ANSWERS)
        self.assertIn(self.answer("можешь поставить таймер"), quick.TIMER_HOW_ANSWERS)

    def test_limits(self):
        self.assertIn(self.answer("что ты не умеешь"), quick.LIMITS_ANSWERS)

    def test_abilities(self):
        self.assertIn(self.answer("что ты умеешь"), quick.ABILITY_ANSWERS)

    def test_unknown_goes_to_model(self):
        self.assertIsNone(quick.process_quick_command("расскажи про чёрные дыры"))


if __name__ == "__main__":
    unittest.main()
