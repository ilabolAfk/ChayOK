"""Сценарии «Доброе утро» и «Спокойной ночи».

Набор действий задаётся в config.json (раздел scenarios) и правится из
веб-панели; здесь только разбор фраз и слияние с умолчаниями.
"""

import copy
import re

import config

FALLBACK = {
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
}


def normalize(text):
    text = (text or "").lower().replace("ё", "е")
    text = re.sub(r"[^а-яa-z0-9 ]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _merge(base, overrides):
    result = copy.deepcopy(base)
    for key, value in (overrides or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def get_settings():
    raw = config.get("scenarios", default={}) or {}
    return _merge(FALLBACK, raw if isinstance(raw, dict) else {})


def get(name):
    return dict(get_settings().get(name, {}))


def detect(command):
    """Возвращает имя сценария (morning/night) по фразе или None."""
    norm = normalize(command)
    if not norm:
        return None
    padded = " " + norm + " "
    for name in ("morning", "night"):
        cfg = get(name)
        if not cfg.get("enabled", True):
            continue
        for phrase in cfg.get("phrases") or []:
            p = normalize(phrase)
            if p and " " + p + " " in padded:
                return name
    return None