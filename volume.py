"""Общий уровень громкости ЧайОК (0.0 … 1.0) с сохранением в volume.json."""

import json
import os
import subprocess

BASE_DIR = "/home/pi/ChayOK"
VOLUME_FILE = os.path.join(BASE_DIR, "volume.json")
DEFAULT = 0.7

_cache = None
_system_ok = None


def _clamp(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return DEFAULT
    return max(0.0, min(1.0, value))


def apply_system(percent=None):
    """Меняет громкость системного выхода, а не только потока."""
    global _system_ok
    if percent is None:
        percent = int(round(load() * 100))
    percent = max(0, min(100, int(percent)))
    commands = (
        ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{percent}%"],
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{percent / 100:.2f}"],
        ["amixer", "-q", "sset", "Master", f"{percent}%"],
    )
    for cmd in commands:
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=3)
        except Exception:
            continue
        if result.returncode == 0:
            _system_ok = True
            return True
    _system_ok = False
    return False


def system_controlled():
    return bool(_system_ok)


def load():
    global _cache
    if _cache is None:
        try:
            with open(VOLUME_FILE, "r", encoding="utf-8") as f:
                _cache = _clamp(json.load(f).get("level", DEFAULT))
        except Exception:
            _cache = DEFAULT
    return _cache


def save(value):
    global _cache
    _cache = _clamp(value)
    try:
        with open(VOLUME_FILE, "w", encoding="utf-8") as f:
            json.dump({"level": round(_cache, 2)}, f, indent=2)
    except Exception as e:
        print("volume.json:", e)
    apply_system(int(round(_cache * 100)))
    return _cache


def set_level(value):
    return save(value)


def adjust(delta):
    return save(load() + delta)


def percent():
    return int(round(load() * 100))


def describe():
    return f"Громкость {percent()} процентов"
