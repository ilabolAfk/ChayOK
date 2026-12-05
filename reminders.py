"""Напоминания с текстом: «напомни через 10 минут позвонить маме».

Хранятся в ChayOK/reminders.json. Проверка срока — в основном цикле
через take_due(): он отдаёт то, что пора произнести, и убирает из списка.
"""

import itertools
import json
import os
import threading
import time

FILE = os.environ.get("CHAYOK_REMINDERS",
                      "/home/pi/ChayOK/reminders.json")
_lock = threading.Lock()
_items = []
_loaded = False
_seq = itertools.count(1)


def _load():
    global _items, _loaded
    if _loaded:
        return
    try:
        with open(FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, list):
            _items = [item for item in data if isinstance(item, dict)]
    except FileNotFoundError:
        _items = []
    except Exception as exc:
        print(f"[напоминания] {exc}")
        _items = []
    _loaded = True
    for item in _items:
        item["id"] = int(item.get("id") or next(_seq))
        _seq = itertools.count(max(next(_seq), item["id"] + 1))


def _save():
    try:
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        tmp = FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(_items, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, FILE)
    except Exception as exc:
        print(f"[напоминания] не сохранить: {exc}")


def add(text, seconds, name=""):
    _load()
    seconds = max(1, int(seconds))
    item = {
        "id": next(_seq),
        "text": text.strip(),
        "name": name.strip(),
        "due": time.time() + seconds,
        "created": time.time(),
    }
    with _lock:
        _items.append(item)
        _save()
    return item


def items():
    _load()
    with _lock:
        return sorted((dict(item) for item in _items), key=lambda item: item["due"])


def cancel(item_id=None):
    _load()
    global _items
    with _lock:
        before = len(_items)
        if item_id is None:
            _items = []
        else:
            _items = [item for item in _items if item["id"] != item_id]
        changed = len(_items) != before
        _save()
    return changed


def take_due():
    """Отдаёт созревшие напоминания и убирает их из списка."""
    _load()
    now = time.time()
    global _items
    with _lock:
        due = [dict(item) for item in _items if item["due"] <= now]
        if due:
            ids = {item["id"] for item in due}
            _items = [item for item in _items if item["id"] not in ids]
            _save()
    return due


def describe():
    _load()
    if not _items:
        return "Напоминаний нет"
    parts = []
    now = time.time()
    for item in sorted(_items, key=lambda entry: entry["due"]):
        left = max(0, int(item["due"] - now))
        hours, rest = divmod(left, 3600)
        minutes = rest // 60
        when = (f"через {hours} ч {minutes} мин" if hours
                else f"через {max(1, minutes)} мин")
        parts.append(f"{when}: {item['text']}")
    return "Напоминания — " + "; ".join(parts)
