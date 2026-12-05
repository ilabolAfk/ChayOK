# -*- coding: utf-8 -*-
"""Тесты разбивки ответа на фразы для потоковой озвучки."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from speech_split import take_speech_chunk  # noqa: E402


class SpeechSplitTest(unittest.TestCase):
    def collect(self, text, **kwargs):
        chunks = []
        buffer = text
        while True:
            chunk, buffer = take_speech_chunk(buffer, **kwargs)
            if not chunk:
                break
            chunks.append(chunk)
        return chunks, buffer

    def test_two_sentences(self):
        chunks, rest = self.collect("Чай полезен. Он бодрит.")
        self.assertEqual(chunks, ["Чай полезен.", "Он бодрит."])
        self.assertEqual(rest, "")

    def test_short_text_waits(self):
        chunks, rest = self.collect("Коротко, но не слишком")
        self.assertEqual(chunks, [])
        self.assertEqual(rest, "Коротко, но не слишком")

    def test_long_sentence_splits_by_comma(self):
        text = ("Чай полезен для улучшения расслабления и поддержания хорошего "
                "настроения, особенно в вечерние часы")
        chunks, rest = self.collect(text)
        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0].endswith(","))
        self.assertEqual(rest, "особенно в вечерние часы")

    def test_skips_too_early_comma(self):
        text = "Раз, два, три, четыре, пять, шесть, семь, восемь, девять, десять, одиннадцать"
        chunks, rest = self.collect(text)
        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0].startswith("Раз, два"))
        self.assertEqual(rest, "одиннадцать")

    def test_no_punctuation_waits(self):
        text = "а" * 120
        chunks, rest = self.collect(text)
        self.assertEqual(chunks, [])
        self.assertEqual(rest, text)

    def test_question_and_ellipsis(self):
        chunks, _ = self.collect("Как дела? Хорошо… Отлично!")
        self.assertEqual(chunks, ["Как дела?", "Хорошо…", "Отлично!"])

    def test_custom_thresholds(self):
        chunks, _ = self.collect("Раз, два, три, четыре", soft_split_chars=10,
                                 soft_min_chars=3)
        self.assertEqual(chunks, ["Раз, два,"])

    def test_decimal_is_not_split(self):
        chunks, rest = self.collect("Температура 36.6 градуса — это норма, если мерить утром")
        self.assertTrue(chunks == [] or not chunks[0].startswith("Температура 36."))
        self.assertIn("36.6", rest)


if __name__ == "__main__":
    unittest.main()
