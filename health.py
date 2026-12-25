"""Здоровье ЧайОК: heartbeat, systemd watchdog, температура, диск и алерты.

- heartbeat-файл обновляет основной цикл main.py;
- /healthz считает приложение живым, пока heartbeat свежий;
- sd_notify отправляет READY=1 и WATCHDOG=1 в systemd (если задан NOTIFY_SOCKET);
- check_once() следит за температурой и диском и шлёт письма через notifier;
- mark_running()/mark_clean() ловят аварийное завершение (watchdog, OOM, kill).
"""

import json
import os
import shutil
import socket
import threading
import time

import config

BASE_DIR = "/home/pi/ChayOK"
HEARTBEAT_FILE = "/tmp/chayok.heartbeat"
STATE_FILE = os.path.join(BASE_DIR, "run_state.json")
THERMAL_FILE = "/sys/class/thermal/thermal_zone0/temp"
PROC_UPTIME = "/proc/uptime"

BEAT_INTERVAL = 2.0
WATCHDOG_INTERVAL = 5.0
DEFAULT_TEMP_ALERT = 75.0
DEFAULT_DISK_ALERT = 90.0
DEFAULT_CHECK_INTERVAL = 30.0
DEFAULT_HEARTBEAT_TIMEOUT = 30.0
TEMP_RECOVER_DELTA = 3.0
DISK_RECOVER_DELTA = 5.0

_last_beat = 0.0
_last_watchdog = 0.0
_started = None


def _cfg(key, default):
    try:
        value = config.get("health", key, default=default)
    except Exception:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------- systemd ----------

def sd_notify(state):
    """Отправляет строку в systemd через NOTIFY_SOCKET (если он есть)."""
    addr = os.environ.get("NOTIFY_SOCKET", "")
    if not addr:
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    af_unix = getattr(socket, "AF_UNIX", None)
    if af_unix is None:
        return False
    sock = socket.socket(af_unix, socket.SOCK_DGRAM)
    try:
        sock.connect(addr)
        sock.sendall(state.encode("utf-8"))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def notify_ready():
    return sd_notify("READY=1")


def watchdog_ping(force=False):
    global _last_watchdog
    now = time.time()
    if not force and _last_watchdog and now - _last_watchdog < WATCHDOG_INTERVAL:
        return False
    _last_watchdog = now
    return sd_notify("WATCHDOG=1")


# ---------- heartbeat ----------

def beat(force=False):
    """Отметка жизни основного цикла (не чаще раза в 2 секунды)."""
    global _last_beat
    now = time.time()
    if not force and _last_beat and now - _last_beat < BEAT_INTERVAL:
        return
    _last_beat = now
    try:
        with open(HEARTBEAT_FILE, "w", encoding="utf-8") as f:
            f.write(str(now))
    except OSError:
        pass


def heartbeat_age(now=None):
    now = time.time() if now is None else now
    try:
        with open(HEARTBEAT_FILE, "r", encoding="utf-8") as f:
            stamp = float(f.read().strip())
    except (OSError, ValueError):
        return None
    return max(0.0, now - stamp)


# ---------- датчики ----------

def read_temp():
    try:
        with open(THERMAL_FILE, "r", encoding="utf-8") as f:
            return round(int(f.read().strip()) / 1000.0, 1)
    except (OSError, ValueError):
        return None


def disk_info(path="/"):
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return {}
    if not usage.total:
        return {}
    return {
        "disk_total_mb": round(usage.total / 1048576),
        "disk_used_mb": round(usage.used / 1048576),
        "disk_free_mb": round(usage.free / 1048576),
        "disk_percent": round(100.0 * usage.used / usage.total, 1),
    }


def uptime_seconds():
    try:
        with open(PROC_UPTIME, "r", encoding="utf-8") as f:
            return round(float(f.read().split()[0]), 1)
    except (OSError, ValueError, IndexError):
        return None


def snapshot(now=None):
    """Сводка для /healthz: ok только при свежем heartbeat."""
    timeout = _cfg("heartbeat_timeout", DEFAULT_HEARTBEAT_TIMEOUT)
    age = heartbeat_age(now)
    ok = age is not None and age <= timeout
    result = {
        "ok": ok,
        "heartbeat_age": round(age, 1) if age is not None else None,
        "heartbeat_timeout": timeout,
        "temp": read_temp(),
        "uptime_sec": uptime_seconds(),
    }
    result.update(disk_info())
    return result


# ---------- алерты ----------

def check_once(state, notify_func=None, temp=None, disk_percent=None):
    """Проверяет пороги. state хранит, было ли уже тревожное состояние.

    Возвращает список событий: temp_high, temp_ok, disk_high, disk_ok.
    """
    if notify_func is None:
        import notifier

        notify_func = notifier.notify
    events = []
    if temp is None:
        temp = read_temp()
    temp_limit = _cfg("temp_alert", DEFAULT_TEMP_ALERT)
    if temp is not None:
        if temp >= temp_limit and not state.get("temp_high"):
            state["temp_high"] = True
            events.append("temp_high")
            print(f"[health] температура {temp} °C (порог {temp_limit})")
            notify_func(
                "ЧайОК: высокая температура",
                f"Температура процессора {temp} °C (порог {temp_limit} °C).\n"
                f"Время: {time.strftime('%d.%m.%Y %H:%M:%S')}",
                key="temp_high",
            )
        elif temp < temp_limit - TEMP_RECOVER_DELTA and state.get("temp_high"):
            state["temp_high"] = False
            events.append("temp_ok")
            print(f"[health] температура в норме: {temp} °C")
            notify_func(
                "ЧайОК: температура в норме",
                f"Температура процессора {temp} °C.\n"
                f"Время: {time.strftime('%d.%m.%Y %H:%M:%S')}",
                key="temp_ok",
            )

    if disk_percent is None:
        disk_percent = disk_info().get("disk_percent")
    disk_limit = _cfg("disk_alert_percent", DEFAULT_DISK_ALERT)
    if disk_percent is not None:
        if disk_percent >= disk_limit and not state.get("disk_high"):
            state["disk_high"] = True
            events.append("disk_high")
            info = disk_info()
            print(f"[health] диск занят на {disk_percent}%")
            notify_func(
                "ЧайОК: мало места на диске",
                f"Занято {disk_percent}% диска (порог {disk_limit}%), "
                f"свободно {info.get('disk_free_mb', '?')} МБ.\n"
                f"Время: {time.strftime('%d.%m.%Y %H:%M:%S')}",
                key="disk_high",
            )
        elif disk_percent < disk_limit - DISK_RECOVER_DELTA and state.get("disk_high"):
            state["disk_high"] = False
            events.append("disk_ok")
            notify_func(
                "ЧайОК: место на диске освободилось",
                f"Занято {disk_percent}% диска.\n"
                f"Время: {time.strftime('%d.%m.%Y %H:%M:%S')}",
                key="disk_ok",
            )
    return events


def monitor():
    state = {}
    while True:
        try:
            check_once(state)
        except Exception as e:
            print("[health] ошибка проверки:", e)
        time.sleep(max(5.0, _cfg("check_interval", DEFAULT_CHECK_INTERVAL)))


def start_monitor():
    threading.Thread(target=monitor, daemon=True).start()


# ---------- штатная/аварийная остановка ----------

def _write_state(data):
    try:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def mark_running():
    """Помечает запуск как «в работе»; возвращает запись прошлого запуска."""
    global _started
    previous = None
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            previous = json.load(f)
    except (OSError, ValueError):
        previous = None
    _started = time.time()
    _write_state({"started": _started, "clean": False})
    return previous if isinstance(previous, dict) else None


def mark_clean():
    if _started is None:
        return
    _write_state({"started": _started, "clean": True, "stopped": time.time()})