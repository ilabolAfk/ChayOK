# -*- coding: utf-8 -*-
"""Тесты Telegram-бота: токен, команды, привязка чата, уведомления."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if not hasattr(os, "getuid"):
    os.getuid = lambda: 0

import telegram_bot  # noqa: E402


class TelegramTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="chayok_tg_")
        self.token_file = os.path.join(self.folder, "telegram.txt")
        self.path_patch = mock.patch.object(telegram_bot, "token_path", return_value=self.token_file)
        self.path_patch.start()

    def tearDown(self):
        self.path_patch.stop()

    def test_save_load_mask_token(self):
        self.assertEqual(telegram_bot.load_token(), "")
        telegram_bot.save_token(" 123456:ABCdefGHIjkl \n")
        self.assertEqual(telegram_bot.load_token(), "123456:ABCdefGHIjkl")
        self.assertTrue(telegram_bot.masked_token("123456:ABCdefGHIjkl").startswith("123456"))
        self.assertNotIn("ABCdefGHI", telegram_bot.masked_token("123456:ABCdefGHIjkl"))

    def test_commands_routing(self):
        with mock.patch.object(telegram_bot, "build_status_text", return_value="STATUS"):
            self.assertEqual(telegram_bot.handle_command("/status"), "STATUS")
        with mock.patch.object(telegram_bot, "build_temp_text", return_value="TEMP"):
            self.assertEqual(telegram_bot.handle_command("/temp@chayok_bot"), "TEMP")
        with mock.patch.object(telegram_bot, "build_logs_text", return_value="LOGS") as logs:
            self.assertEqual(telegram_bot.handle_command("/logs 5"), "LOGS")
        logs.assert_called_with(5)
        self.assertIn("/status", telegram_bot.handle_command("/start"))
        self.assertIn("Не знаю", telegram_bot.handle_command("/unknown"))

    def test_bind_chat_and_ignore_foreign(self):
        update = {"update_id": 1, "message": {"chat": {"id": 111}, "text": "/start"}}
        with mock.patch.object(telegram_bot, "get_chat_id", return_value=""), \
                mock.patch.object(telegram_bot, "set_chat_id") as setter:
            result = telegram_bot.handle_update(update)
        setter.assert_called_once_with("111")
        self.assertEqual(result[0], "111")
        self.assertIn("привязан", result[1])
        foreign = {"update_id": 2, "message": {"chat": {"id": 222}, "text": "/temp"}}
        with mock.patch.object(telegram_bot, "get_chat_id", return_value="111"):
            self.assertIsNone(telegram_bot.handle_update(foreign))
        with mock.patch.object(telegram_bot, "get_chat_id", return_value="111"), \
                mock.patch.object(telegram_bot, "build_temp_text", return_value="T"):
            self.assertEqual(telegram_bot.handle_update(
                {"message": {"chat": {"id": 111}, "text": "/temp"}}), ("111", "T"))

    def test_temp_text_and_logs(self):
        with mock.patch.object(telegram_bot.health, "read_temp", return_value=57.5), \
                mock.patch.object(telegram_bot, "_throttled", return_value="0x0"), \
                mock.patch.object(telegram_bot, "_loadavg", return_value=1.2), \
                mock.patch.object(telegram_bot.health, "disk_info",
                                  return_value={"disk_percent": 16.5, "disk_free_mb": 90000}), \
                mock.patch.object(telegram_bot.health, "uptime_seconds", return_value=3720):
            text = telegram_bot.build_temp_text()
        self.assertIn("57.5", text)
        self.assertIn("нет", text)
        self.assertIn("Диск", text)
        with mock.patch.object(telegram_bot, "service_logs", return_value="a\nb"):
            self.assertIn("a\nb", telegram_bot.build_logs_text(10))

    def test_notify_text(self):
        with mock.patch.object(telegram_bot.config, "get", return_value=True), \
                mock.patch.object(telegram_bot, "get_chat_id", return_value="111"), \
                mock.patch.object(telegram_bot, "load_token", return_value="tok"), \
                mock.patch.object(telegram_bot, "send_message", return_value=True) as send:
            self.assertTrue(telegram_bot.notify_text("Тема", "Текст"))
        send.assert_called_once()
        self.assertIn("Текст", send.call_args[0][1])


if __name__ == "__main__":
    unittest.main()