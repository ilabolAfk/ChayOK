"""Единый конфиг ЧайОК: config.json поверх значений по умолчанию.

Всё, что раньше было зашито в main.py (голос, модель LLM, погода, порог тишины,
веб-панель), читается отсюда. Файл правится из веб-панели.
"""

import copy
import json
import os
import threading

BASE_DIR = "/home/pi/ChayOK"
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

DEFAULT = {
    "voice": {
        "model": "/home/pi/piper/ru_RU-ruslan-medium.onnx",
        "piper": "/home/pi/piper/piper",
        "length_scale": 1.05,
        "sentence_silence": 0.35,
        "volume": 0.9,
    },
    "llm": {
        "system_prompt": (
            "Ты — ЧайОК. Отвечай по-русски, одно-два предложения, без списков. "
            "Даты называй словами."
        ),
        "history_limit": 1,
        "timeout_connect": 5,
        "timeout_read": 180,
        "backend": "auto",
        "providers": [
            {
                "id": "local",
                "kind": "completion",
                "url": "http://127.0.0.1:8080/completion",
                "name": "Bonsai (Pi, llama.cpp)",
                "max_tokens": 45,
            },
            {
                "id": "gigachat",
                "kind": "gigachat",
                "url": "https://api.giga.chat/v1/chat/completions",
                "oauth_url": "https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
                "scope": "GIGACHAT_API_PERS",
                "model": "GigaChat-2",
                "name": "GigaChat (������, ��)",
                "max_tokens": 120,
                "api_key_file": "secrets/gigachat.txt",
                "ca_cert": "/home/pi/ChayOK/certs/russian_trusted_bundle.pem",
                "enabled": False,
            },
            {
                "id": "vercel",
                "kind": "openai",
                "url": "https://ai-gateway.vercel.sh/v1/chat/completions",
                "model": "google/gemini-2.5-flash-lite",
                "name": "Vercel AI Gateway",
                "max_tokens": 120,
                "api_key_file": "secrets/vercel.txt",
                "enabled": False,
            },
            {
                "id": "ollama",
                "kind": "ollama",
                "url": "http://192.168.1.108:11434/api/chat",
                "model": "qwen2.5:7b-instruct",
                "name": "������ (��)",
                "max_tokens": 220,
            },
        ],
    },
    "audio": {
        "rate": 16000,
        "channels": 1,
        "chunk": 4000,
        "mic_device": "",
        "spk_device": "",
        "gain": 1.0,
        "agc_target": 20000,
        "agc_max": 6.0,
        "noise_gate": 200,
    },
    "voice_input": {
        "wake_words": ["чайок", "чаек", "чаёк", "чай ок"],
        "command_silence": 2.5,
        "silence_level": 0.03,
        "silence_seconds": 1.0,
        "max_listen_seconds": 12.0,
        "followup_seconds": 5,
    },
    "weather": {
        "city": "Москва",
        "latitude": 55.7558,
        "longitude": 37.6173,
        "timezone": "Europe/Moscow",
    },
    "radio": {
        "duck_factor": 0.2,
    },
    "screen": {
        "width": 800,
        "height": 480,
        "idle_after": 30,
        "holiday": "auto",
    },
    "esp": {
        "enabled": True,
        "port": "/dev/serial0",
        "baud": 115200,
        "retry_seconds": 30,
        "verbose": False,
        "simulate": False,
    },
    "web": {
        "enabled": True,
        "host": "0.0.0.0",
        "port": 8000,
        "password": "",
    },
    "health": {
        "temp_alert": 75,
        "disk_alert_percent": 90,
        "check_interval": 30,
        "heartbeat_timeout": 30,
    },
    "scenarios": {
        "morning": {
            "enabled": True,
            "phrases": ["доброе утро", "с добрым утром"],
            "say": "Доброе утро!",
            "weather": True,
            "alarms": True,
            "reminders": True,
            "radio": True,
            "radio_station": "",
            "brightness": 100,
        },
        "night": {
            "enabled": True,
            "phrases": ["спокойной ночи", "доброй ночи", "пора спать"],
            "say": "Спокойной ночи!",
            "stop_radio": True,
            "stop_timers": True,
            "screen_off": True,
        },
    },
    "telegram": {
        "enabled": True,
        "token_file": "secrets/telegram.txt",
        "chat_id": "",
        "poll_timeout": 25,
        "log_lines": 20,
    },
    "ui": {
        "accent": "#00B4FF",
    },
}

_cache = None
_lock = threading.Lock()
LOAD_ERROR = None


def _merge(base, overrides):
    result = copy.deepcopy(base)
    for key, value in (overrides or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def load():
    """Читает config.json; отсутствующие ключи берутся из DEFAULT."""
    global _cache, LOAD_ERROR
    data = {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        LOAD_ERROR = None
    except FileNotFoundError:
        LOAD_ERROR = None
    except Exception as e:
        LOAD_ERROR = str(e)
        print("config.json:", e)
    with _lock:
        _cache = _merge(DEFAULT, data)
    return _cache


def reload():
    return load()


def get(*keys, default=None):
    if _cache is None:
        load()
    node = _cache
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return copy.deepcopy(node)


def save(new_values):
    """Сохраняет конфиг (полная замена), возвращает итоговые значения."""
    if not isinstance(new_values, dict):
        raise ValueError("конфиг должен быть объектом JSON")
    merged = _merge(DEFAULT, new_values)
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_FILE)
    return reload()


def as_dict():
    if _cache is None:
        load()
    return copy.deepcopy(_cache)

