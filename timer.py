"""Несколько таймеров с именами. По сроку — звонок melody1, пока не остановят.

Совместимость со старым API сохранена: start(seconds, label), stop(),
is_running(), is_ringing(), remaining(), describe().
"""

import itertools
import threading
import time

import alarm

_lock = threading.Lock()
_stop = threading.Event()
_thread = None
_timers = []
_seq = itertools.count(1)
_LAST = {}


def _snapshot():
    with _lock:
        return [dict(timer) for timer in _timers]


def _find(timer_id):
    for timer in _timers:
        if timer["id"] == timer_id:
            return timer
    return None


def _ensure_thread():
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_run, daemon=True)
    _thread.start()


def start(seconds, label="", name=""):
    """Ставит ещё один таймер и возвращает его id."""
    seconds = max(1, int(seconds))
    timer = {
        "id": next(_seq),
        "name": (name or "").strip(),
        "target": time.time() + seconds,
        "seconds": seconds,
        "ringing": False,
    }
    with _lock:
        _timers.append(timer)
    _LAST["id"] = timer["id"]
    _ensure_thread()
    return timer["id"]


def list_timers():
    now = time.time()
    return [
        {
            "id": timer["id"],
            "name": timer["name"],
            "left": max(0, int(round(timer["target"] - now))),
            "seconds": timer["seconds"],
            "ringing": timer["ringing"],
        }
        for timer in _snapshot()
    ]


def cancel(timer_id=None, name=None):
    global _timers
    with _lock:
        before = len(_timers)
        if timer_id is not None:
            _timers = [timer for timer in _timers if timer["id"] != timer_id]
        elif name:
            key = name.strip().lower()
            _timers = [timer for timer in _timers
                       if key and key not in timer["name"].lower()]
        else:
            _timers = []
        left = len(_timers)
    if left == 0:
        _stop.set()
        try:
            alarm._kill_process()
        except Exception:
            pass
    return before != left


def stop(silent=False):
    """Гасит все таймеры и звонок."""
    global _timers
    with _lock:
        was = bool(_timers)
        _timers = []
    _stop.set()
    try:
        alarm._kill_process()
    except Exception:
        pass
    if silent:
        return None
    return "Таймеры выключены" if was else "Таймеров нет"


def is_running():
    return any(not timer["ringing"] for timer in _snapshot())


def is_ringing():
    return any(timer["ringing"] for timer in _snapshot())


def remaining():
    lefts = [timer["target"] - time.time() for timer in _snapshot()]
    if not lefts:
        return None
    return max(0, int(round(min(lefts))))


def describe():
    """Короткая строка для экрана: ближайший таймер или «время вышло»."""
    timers = _snapshot()
    if any(timer["ringing"] for timer in timers):
        return "Таймер: время вышло"
    if not timers:
        return ""
    timer = min(timers, key=lambda item: item["target"])
    left = max(0, int(round(timer["target"] - time.time())))
    minutes, seconds = divmod(left, 60)
    if minutes >= 60:
        hours, minutes = divmod(minutes, 60)
        body = f"{hours}:{minutes:02d}:{seconds:02d}"
    else:
        body = f"{minutes:02d}:{seconds:02d}"
    name = (timer.get("name") or "").strip()
    if name:
        short = name if len(name) <= 18 else name[:17] + "…"
        return f"{short} {body}"
    more = len(timers) - 1
    suffix = f" +{more}" if more > 0 else ""
    return f"Таймер {body}{suffix}"


def _run():
    while not _stop.is_set():
        due = None
        with _lock:
            for timer in _timers:
                if not timer["ringing"] and timer["target"] <= time.time():
                    timer["ringing"] = True
                    due = dict(timer)
                    break
        if due is None:
            _stop.wait(0.5)
            continue

        print(f"ТАЙМЕР: время вышло ({due['name'] or due['id']})")
        while not _stop.is_set():
            with _lock:
                if _find(due["id"]) is None:
                    break
            if not alarm.play_sound("melody1.mp3", volume=0.95):
                _stop.wait(2)
                continue
            while not _stop.is_set():
                proc = alarm._current_process
                if proc is None or proc.poll() is not None:
                    break
                _stop.wait(0.2)

        with _lock:
            if _find(due["id"]) is not None:
                _find(due["id"])["ringing"] = False
