# -*- coding: utf-8 -*-
"""Тесты кэша озвучки: путь по md5, копирование, обрезка старых файлов."""

import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import speech_cache  # noqa: E402


class SpeechCacheTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="phrases_")
        self.src_dir = tempfile.mkdtemp(prefix="source_")
        self.source = os.path.join(self.src_dir, "source.wav")
        with open(self.source, "wb") as handle:
            handle.write(b"RIFF-test")

    def tearDown(self):
        for folder in (self.dir, self.src_dir):
            for name in os.listdir(folder):
                os.remove(os.path.join(folder, name))
            os.rmdir(folder)

    def test_path_is_deterministic(self):
        first = speech_cache.cache_path(self.dir, "Привет")
        second = speech_cache.cache_path(self.dir, "Привет")
        other = speech_cache.cache_path(self.dir, "Пока")
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)
        self.assertTrue(first.endswith(".wav"))

    def test_store_copies_file(self):
        target, removed = speech_cache.store(self.dir, "Привет", self.source)
        self.assertTrue(os.path.exists(target))
        self.assertEqual(removed, 0)
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), b"RIFF-test")

    def test_store_keeps_existing_copy(self):
        target, _ = speech_cache.store(self.dir, "Привет", self.source)
        with open(self.source, "wb") as handle:
            handle.write(b"OTHER")
        again, _ = speech_cache.store(self.dir, "Привет", self.source)
        self.assertEqual(target, again)
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), b"RIFF-test")

    def test_prune_keeps_newest(self):
        for index in range(5):
            name = os.path.join(self.dir, f"old{index}.wav")
            with open(name, "wb") as handle:
                handle.write(b"x")
            stamp = time.time() - (10 - index)
            os.utime(name, (stamp, stamp))
        speech_cache.store(self.dir, "Новая фраза", self.source, limit=3)
        remaining = sorted(os.listdir(self.dir))
        wavs = [name for name in remaining if name.startswith("old")]
        self.assertEqual(len(wavs), 2)
        self.assertEqual(wavs, ["old3.wav", "old4.wav"])

    def test_has(self):
        self.assertFalse(speech_cache.has(self.dir, "Привет"))
        speech_cache.store(self.dir, "Привет", self.source)
        self.assertTrue(speech_cache.has(self.dir, "Привет"))


if __name__ == "__main__":
    unittest.main()
