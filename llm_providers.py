# -*- coding: utf-8 -*-
"""Провайдеры LLM: локальный llama.cpp, Ollama, облачные OpenAI-совместимые.

Модуль без зависимостей от pygame/Vosk, чтобы его гоняли тесты и на Windows.
main.py строит список провайдеров из config.json и вызывает ask_streaming().
"""

import json
import os
import threading
import time
import uuid

try:
    import requests
except ImportError:  # в CI и на машинах без requests модуль всё равно импортируется
    requests = None

# Российский корень НУЦ Минцифры: без него Python не доверяет сертификату Сбера.
GIGACHAT_CA = "/home/pi/ChayOK/certs/russian_trusted_bundle.pem"
GIGACHAT_OAUTH = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
GIGACHAT_API = "https://api.giga.chat/v1"


def _secret(provider):
    """Ключ из переменной окружения или локального файла secrets/*.txt.

    В config.json ключей не держим: он может уехать в git или на чужой экран.
    """
    env_name = provider.get("api_key_env")
    if env_name and os.environ.get(env_name):
        return os.environ[env_name].strip()
    ref = provider.get("api_key_file") or provider.get("api_key") or ""
    ref = str(ref).strip()
    if not ref:
        return ""
    if os.path.isabs(ref):
        path = ref
    else:
        base = provider.get("base_dir") or os.getcwd()
        path = os.path.join(base, ref)
        if not os.path.exists(path):
            path = os.path.join(base, "secrets", os.path.basename(ref))
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _verify(provider):
    """Путь к CA-сертификату или True (системные корни)."""
    if provider.get("verify") is False:
        return False
    ca = provider.get("ca_cert") or ""
    if ca:
        return ca if os.path.exists(ca) else True
    if provider.get("kind") == "gigachat" and os.path.exists(GIGACHAT_CA):
        return GIGACHAT_CA
    return True


def _chat_url(provider):
    if provider.get("kind") == "gigachat":
        url = provider.get("url") or (GIGACHAT_API + "/chat/completions")
        return url
    return provider["url"]


def build_payload(provider, messages, chatml):
    """Тело запроса под конкретный тип провайдера."""
    kind = provider["kind"]
    max_tokens = provider.get("max_tokens", 200)
    if kind == "completion":
        return {
            "prompt": chatml(messages),
            "n_predict": max_tokens,
            "temperature": 0.3,
            "top_p": 0.9,
            "repeat_penalty": 1.15,
            # "\n\n" в стопах обрывал ответ на первом пустом переводе строки
            "stop": ["<|im_end|>", "<|im_start|>"],
            "stream": True,
        }
    if kind == "ollama":
        return {
            "model": provider["model"],
            "messages": messages,
            "stream": True,
            "options": {"num_predict": max_tokens, "temperature": 0.5},
        }
    payload = {
        "messages": messages,
        "stream": True,
        "max_tokens": max_tokens,
        "temperature": 0.3,
    }
    model = provider.get("model")
    if model:
        payload["model"] = model
    elif kind != "openai":
        payload["model"] = "GigaChat"
    return payload


def build_headers(provider, token=None):
    """Заголовки: Bearer-ключ или токен GigaChat."""
    headers = {"Content-Type": "application/json"}
    if provider.get("kind") == "gigachat":
        headers["Authorization"] = f"Bearer {token or ''}"
        headers["Accept"] = "application/json"
        return headers
    key = _secret(provider)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    for name, value in (provider.get("headers") or {}).items():
        headers[name] = str(value)
    return headers


class TokenCache:
    """Access token GigaChat живёт 30 минут; обновляем заранее."""

    def __init__(self, provider):
        self.provider = provider
        self.token = ""
        self.expires = 0.0
        self.lock = threading.Lock()

    def get(self):
        with self.lock:
            if self.token and time.time() < self.expires - 60:
                return self.token
            auth_key = _secret(self.provider)
            if not auth_key:
                raise RuntimeError("нет ключа GigaChat (secrets/gigachat.txt)")
            r = requests.post(
                self.provider.get("oauth_url") or GIGACHAT_OAUTH,
                headers={
                    "Authorization": f"Basic {auth_key}",
                    "RqUID": str(uuid.uuid4()),
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                data={"scope": self.provider.get("scope") or "GIGACHAT_API_PERS"},
                timeout=15,
                verify=_verify(self.provider),
            )
            if r.status_code != 200:
                raise RuntimeError(f"oauth HTTP {r.status_code}: {r.text[:200]}")
            data = r.json()
            self.token = data["access_token"]
            raw = float(data.get("expires_at") or 0)
            # expires_at в миллисекундах, но на всякий случай понимаем и секунды
            self.expires = raw / 1000.0 if raw > 1e11 else (raw or time.time() + 1800)
            return self.token


_TOKENS = {}


def _token_for(provider):
    key = _chat_url(provider)
    cache = _TOKENS.get(key)
    if cache is None:
        cache = _TOKENS[key] = TokenCache(provider)
    return cache.get()


def iter_tokens(response, kind):
    """Отдаёт (кусок текста, признак_обрыва_по_лимиту) из SSE или NDJSON."""
    hit_limit = False
    for raw in response.iter_lines():
        if not raw:
            continue
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        if line.startswith("data:"):
            line = line[5:].strip()
        if not line or line == "[DONE]":
            continue
        try:
            chunk = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "error" in chunk:
            raise RuntimeError(str(chunk["error"])[:200])
        # модель упёрлась в лимит токенов — ответ оборван
        if chunk.get("stopped_limit") or chunk.get("done_reason") == "length":
            hit_limit = True
        if kind == "completion":
            piece = chunk.get("content") or ""
        elif kind in ("openai", "gigachat"):
            choices = chunk.get("choices") or []
            piece = ""
            if choices:
                if choices[0].get("finish_reason") == "length":
                    hit_limit = True
                piece = (choices[0].get("delta") or {}).get("content") or ""
        else:
            piece = (chunk.get("message") or {}).get("content") or ""
        if piece:
            yield piece, hit_limit
            hit_limit = False
    if hit_limit:
        yield "", True


def order_providers(providers, backend=""):
    """Выбранный бэкенд — первым, остальные включённые остаются резервом."""
    items = list(providers or [])
    enabled = [p for p in items if p.get("enabled", True) is not False]
    backend = str(backend or "").strip().lower()
    if not backend or backend == "auto":
        return enabled
    chosen = [p for p in items if str(p.get("id", "")).strip().lower() == backend]
    rest = [p for p in enabled if str(p.get("id", "")).strip().lower() != backend]
    return chosen + rest


def ask_streaming(provider, messages, timeout, chatml):
    """POST к провайдеру с потоком. Возвращает response или None."""
    kind = provider["kind"]
    payload = build_payload(provider, messages, chatml)
    try:
        token = _token_for(provider) if kind == "gigachat" else None
        headers = build_headers(provider, token)
        return requests.post(_chat_url(provider), json=payload, headers=headers,
                              stream=True, timeout=timeout, verify=_verify(provider))
    except Exception as exc:
        print(f"[LLM] {provider.get('name', kind)} недоступен: {exc}")
        return None
