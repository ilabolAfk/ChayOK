# -*- coding: utf-8 -*-
"""Тесты провайдеров LLM: порядок бэкендов, тело запроса, разбор потока."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import llm_providers  # noqa: E402


class FakeResponse:
    def __init__(self, lines):
        self.lines = lines

    def iter_lines(self):
        return iter(self.lines)


def chatml(messages):
    return "|".join(f"{m['role']}:{m['content']}" for m in messages)


class ProvidersTest(unittest.TestCase):
    def test_order_local_first(self):
        providers = [
            {"id": "local", "kind": "completion"},
            {"id": "gigachat", "kind": "gigachat"},
        ]
        self.assertEqual([p["id"] for p in llm_providers.order_providers(providers, "")],
                         ["local", "gigachat"])
        self.assertEqual([p["id"] for p in llm_providers.order_providers(providers, "gigachat")],
                         ["gigachat", "local"])

    def test_disabled_skipped(self):
        providers = [
            {"id": "local", "kind": "completion"},
            {"id": "gigachat", "kind": "gigachat", "enabled": False},
        ]
        self.assertEqual([p["id"] for p in llm_providers.order_providers(providers, "")],
                         ["local"])

    def test_chosen_backend_wins_even_if_disabled(self):
        providers = [
            {"id": "local", "kind": "completion"},
            {"id": "gigachat", "kind": "gigachat", "enabled": False},
        ]
        picked = llm_providers.order_providers(providers, "gigachat")
        self.assertEqual(picked[0]["id"], "gigachat")
        self.assertEqual([p["id"] for p in picked], ["gigachat", "local"])

    def test_gigachat_payload(self):
        provider = {"kind": "gigachat", "model": "GigaChat-2", "max_tokens": 80}
        payload = llm_providers.build_payload(
            provider, [{"role": "user", "content": "привет"}], chatml)
        self.assertEqual(payload["model"], "GigaChat-2")
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["max_tokens"], 80)
        self.assertEqual(payload["messages"][0]["content"], "привет")

    def test_openai_payload_has_model(self):
        provider = {"kind": "openai", "model": "google/gemini-flash-lite", "max_tokens": 50}
        payload = llm_providers.build_payload(provider, [], chatml)
        self.assertEqual(payload["model"], "google/gemini-flash-lite")

    def test_local_completion_payload(self):
        provider = {"kind": "completion", "max_tokens": 45}
        payload = llm_providers.build_payload(
            provider, [{"role": "user", "content": "ку"}], chatml)
        self.assertEqual(payload["n_predict"], 45)
        self.assertNotIn("messages", payload)

    def test_stream_openai_like(self):
        lines = [
            b'data: {"choices":[{"delta":{"content":"\xd0\x9f\xd1\x80\xd0\xb8"}}]}',
            b"",
            b'data: {"choices":[{"delta":{"content":"\xd0\xb2\xd0\xb5\xd1\x82"},"finish_reason":"stop"}]}',
            b"data: [DONE]",
        ]
        pieces = [p for p, _ in llm_providers.iter_tokens(FakeResponse(lines), "gigachat")]
        self.assertEqual("".join(pieces), "Привет")

    def test_stream_limit_detected(self):
        lines = [b'data: {"choices":[{"delta":{"content":"ab"},"finish_reason":"length"}]}']
        out = list(llm_providers.iter_tokens(FakeResponse(lines), "openai"))
        self.assertTrue(any(piece == "ab" for piece, _ in out))
        self.assertTrue(any(hit for _, hit in out))

    def test_stream_error_raises(self):
        lines = [b'data: {"error":"quota"}']
        with self.assertRaises(RuntimeError):
            list(llm_providers.iter_tokens(FakeResponse(lines), "gigachat"))

    def test_key_from_file(self):
        folder = tempfile.mkdtemp(prefix="secrets_")
        path = os.path.join(folder, "gigachat.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("  abc123  \n")
        provider = {"kind": "gigachat", "api_key_file": path}
        self.assertEqual(llm_providers._secret(provider), "abc123")

    def test_headers_gigachat(self):
        headers = llm_providers.build_headers({"kind": "gigachat"}, "tok")
        self.assertEqual(headers["Authorization"], "Bearer tok")


if __name__ == "__main__":
    unittest.main()
