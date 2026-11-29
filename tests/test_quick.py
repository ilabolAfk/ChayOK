# -*- coding: utf-8 -*-
"""Юнит-тесты быстрых ответов. Радио/таймер/громкость подменяются заглушками,
чтобы тест шёл и на Windows."""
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


class QuickTest(unittest.TestCase):
    def setUp(self):
        _state.update({"radio": False, "timer": "", "volume": 45})

    def test_time(self):
        answer = quick.process_quick_command("который час")
        self.assertTrue(answer.startswith("Сейчас"))
        self.assertTrue(answer.endswith("."))

    def test_date(self):
        self.assertIn("Сегодня", quick.process_quick_command("какое сегодня число"))

    def test_radio_state(self):
        self.assertEqual(quick.process_quick_command("что играет"), "Радио выключено.")
        _state["radio"] = True
        self.assertEqual(quick.process_quick_command("что играет"),
                         "Играет Европа Плюс.")

    def test_timer_and_volume(self):
        self.assertEqual(quick.process_quick_command("таймер"), "Таймер не запущен.")
        _state["timer"] = "Таймер: 4 мин"
        self.assertEqual(quick.process_quick_command("что с таймером"), "Таймер: 4 мин")
        self.assertIn("45", quick.process_quick_command("какая громкость"))

    def test_small_talk(self):
        self.assertIn(quick.process_quick_command("спасибо"), quick.THANKS_ANSWERS)
        self.assertIn(quick.process_quick_command("как дела"), quick.HOW_ARE_YOU_ANSWERS)
        self.assertIn(quick.process_quick_command("как ты себя чувствуешь"),
                      quick.FEELING_ANSWERS)
        self.assertIsNotNone(quick.process_quick_command("привет"))

    def test_everyday_formulations(self):
        phrases = (
            "привет", "здравствуйте", "добрый вечер", "как поживаешь",
            "как настроение", "как самочувствие", "ты в порядке",
            "как тебя зовут", "что ты умеешь", "ты человек",
            "до свидания", "ты молодец",
        )
        for phrase in phrases:
            answer = quick.process_quick_command(phrase)
            self.assertIsNotNone(answer, phrase)
            self.assertTrue(answer.endswith((".", "!", "?")), phrase)

    def test_extended_everyday(self):
        phrases = (
            "какой сегодня день", "какое завтра число",
            "сколько дней до нового года", "какое сейчас время года",
            "где ты живешь", "какая у тебя модель", "тебе нужен интернет",
            "какая версия", "кто тебя создал", "какой у тебя экран",
            "сколько у тебя памяти", "сколько радиостанций",
            "расскажи анекдот", "расскажи стих", "спой песню",
            "ты спишь", "что тебе снится", "мне скучно",
            "я тебя люблю", "ты глупый", "помощь", "как тебя разбудить",
        )
        for phrase in phrases:
            answer = quick.process_quick_command(phrase)
            self.assertIsNotNone(answer, phrase)
            self.assertIsInstance(answer, str, phrase)

    def test_free_questions_go_to_model(self):
        for phrase in ("расскажи про космос", "что такое время",
                       "почему небо синее", "сколько времени нужно на дорогу",
                       "как дела с погодой", "привет как дела с утра",
                       "расскажи про историю чая", "что такое осень",
                       "как работает интернет", "почему идет дождь"):
            self.assertIsNone(quick.process_quick_command(phrase), phrase)


if __name__ == "__main__":
    unittest.main()
