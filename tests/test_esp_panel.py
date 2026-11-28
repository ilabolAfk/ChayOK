# -*- coding: utf-8 -*-
"""Тесты клиента экрана ESP32. Плата не нужна: транспорт подменяется."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import esp_panel  # noqa: E402


class FakeSerial:
    def __init__(self, *args, **kwargs):
        self.written = []
        self.open = True

    def reset_input_buffer(self):
        pass

    def write(self, data):
        self.written.append(data.decode("ascii").strip())

    def flush(self):
        pass

    def readline(self):
        if not self.written:
            return b""
        return f"OK {self.written[-1][1:]}\n".encode("ascii")

    def close(self):
        self.open = False


class EspPanelTest(unittest.TestCase):
    def panel(self):
        return esp_panel.EspPanel(enabled=False, serial_factory=FakeSerial)

    def test_code_is_node_plus_state(self):
        panel = self.panel()
        panel.report(esp_panel.NODE_LLM, esp_panel.STATE_NO_ANSWER)
        self.assertEqual(panel.status()["want"], "22")

    def test_latest_error_wins(self):
        panel = self.panel()
        panel.report(esp_panel.NODE_LLM, esp_panel.STATE_NO_ANSWER)
        panel.report(esp_panel.NODE_VOICE, esp_panel.STATE_DEVICE)
        self.assertEqual(panel.status()["want"], "34")

    def test_clear_returns_to_previous_error(self):
        panel = self.panel()
        panel.report(esp_panel.NODE_LLM, esp_panel.STATE_NO_ANSWER)
        panel.report(esp_panel.NODE_VOICE, esp_panel.STATE_DEVICE)
        panel.report(esp_panel.NODE_VOICE, esp_panel.STATE_OK)
        self.assertEqual(panel.status()["want"], "22")
        panel.clear(esp_panel.NODE_LLM)
        self.assertEqual(panel.status()["want"], "00")

    def test_ok_clears_everything(self):
        panel = self.panel()
        panel.report(esp_panel.NODE_MIC, esp_panel.STATE_NOT_FOUND)
        panel.report(esp_panel.NODE_WEB, esp_panel.STATE_NOT_RUNNING)
        panel.ok()
        self.assertEqual(panel.status()["want"], "00")
        self.assertEqual(panel.status()["errors"], {})

    def test_invalid_codes(self):
        panel = self.panel()
        with self.assertRaises(ValueError):
            panel.report(10, 0)
        with self.assertRaises(ValueError):
            panel.report(0, 10)
        with self.assertRaises(ValueError):
            panel.code("2")
        with self.assertRaises(ValueError):
            panel.code("ab")

    def test_sends_code_and_waits_for_ack(self):
        panel = esp_panel.EspPanel(enabled=True, retry=1, serial_factory=FakeSerial)
        panel.start()
        try:
            panel.report(esp_panel.NODE_LLM, esp_panel.STATE_NO_ANSWER)
            self.assertTrue(panel.flush(2.0))
            self.assertEqual(panel.status()["sent"], "22")
            self.assertTrue(panel.status()["connected"])
            self.assertEqual(panel._ser.written, ["C22"])
        finally:
            panel.close()


if __name__ == "__main__":
    unittest.main()
