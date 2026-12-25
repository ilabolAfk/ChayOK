# -*- coding: utf-8 -*-
"""Тесты QR-ссылки на панель и матрицы QR."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import qr_utils  # noqa: E402


class QrTest(unittest.TestCase):
    def test_panel_url(self):
        self.assertEqual(qr_utils.panel_url("192.168.1.138:8000", ""),
                         "http://192.168.1.138:8000/")
        self.assertEqual(qr_utils.panel_url("192.168.1.138:8000", "abc+1/="),
                         "http://192.168.1.138:8000/?token=abc%2B1%2F%3D")
        self.assertEqual(qr_utils.panel_url("", ""), "http://127.0.0.1:8000/")

    def test_qr_matrix(self):
        matrix = qr_utils.qr_matrix("http://192.168.1.138:8000/?token=test")
        if matrix is None:
            self.skipTest("qrcode не установлен")
        self.assertGreater(len(matrix), 20)
        self.assertEqual(len(matrix), len(matrix[0]))
        self.assertTrue(any(any(row) for row in matrix))
        self.assertTrue(matrix[0][0] is False)


if __name__ == "__main__":
    unittest.main()