#!/usr/bin/env python3
"""Самодиагностика ЧайОК: микрофон, звук, сеть, модель, питание, железо.

Возвращает список проверок (имя, в порядке ли, человеческий текст).
Запуск вручную: python3 diag.py
"""

import os
import shutil
import socket
import subprocess
import time

import requests

BASE = "/home/pi/ChayOK"
LLM_URL = "http://127.0.0.1:8080/v1/models"


def _run(cmd, timeout=5):
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return result.returncode, (result.stdout or result.stderr).strip()
    except Exception as exc:
        return 1, str(exc)


def _read(path):
    try:
        with open(path) as handle:
            return handle.read().strip()
    except Exception:
        return ""


def check_mic():
    code, out = _run(["arecord", "-l"])
    if code != 0 or "card" not in out:
        return False, "микрофон не найден"
    code, out = _run(["amixer", "-c", "1", "sget", "Mic"])
    gain = ""
    for line in out.splitlines():
        if "Capture" in line and "%" in line:
            gain = line.strip().split("[")[1].split("]")[0]
    return True, f"микрофон на месте, усиление {gain or 'неизвестно'}"


def check_speaker():
    code, out = _run(["amixer", "-c", "0", "sget", "PCM"])
    if code != 0:
        return True, "динамик: проверка микшера недоступна"
    return True, "динамик отвечает"


def check_network():
    started = time.time()
    try:
        socket.gethostbyname("open-meteo.com")
        requests.get("https://api.open-meteo.com/v1/forecast?latitude=55.75&longitude=37.62"
                     "&current=temperature_2m", timeout=6)
        return True, f"сеть есть, ответ за {time.time() - started:.1f} с"
    except Exception as exc:
        return False, f"сети нет: {exc}"


def check_llm():
    started = time.time()
    try:
        response = requests.get(LLM_URL, timeout=6)
        if response.status_code != 200:
            return False, f"модель ответила кодом {response.status_code}"
        return True, f"модель отвечает за {time.time() - started:.1f} с"
    except Exception as exc:
        return False, f"модель недоступна: {exc}"


def check_thermal():
    raw = _read("/sys/class/thermal/thermal_zone0/temp")
    temp = f"{int(raw) / 1000:.1f} °C" if raw.isdigit() else "неизвестно"
    code, out = _run(["vcgencmd", "get_throttled"])
    value = 0
    if "=" in out:
        try:
            value = int(out.split("=")[-1], 16)
        except ValueError:
            value = 0
    # младшие 4 бита — троттлинг сейчас; старшие — «когда-то было»
    now = value & 0xF
    text = f"температура {temp}"
    if now:
        return False, text + f", троттлинг сейчас (0x{value:x})"
    if value & 0xF0000:
        return True, text + " (перегрев был раньше, сейчас норма)"
    return True, text


def check_battery(provider=None):
    if provider is None:
        return True, "заряд не проверялся"
    try:
        level = provider()
    except Exception as exc:
        return False, f"заряд не прочитать: {exc}"
    return True, f"заряд {level}%" if level is not None else "заряд не измеряется"


def check_memory():
    info = {}
    for line in _read("/proc/meminfo").splitlines():
        parts = line.replace(":", "").split()
        if len(parts) >= 2:
            info[parts[0]] = int(parts[1])
    total = info.get("MemTotal", 0)
    available = info.get("MemAvailable", 0)
    if not total:
        return False, "память не читается"
    used = 100 * (total - available) / total
    return used < 92, f"память занята на {used:.0f}%"


def check_disk():
    usage = shutil.disk_usage(BASE)
    free_gb = usage.free / 1024 ** 3
    return free_gb > 1, f"свободно {free_gb:.1f} ГБ"


def run_checks(battery_provider=None):
    checks = (
        ("Микрофон", check_mic),
        ("Динамик", check_speaker),
        ("Сеть", check_network),
        ("Модель", check_llm),
        ("Питание", lambda: check_battery(battery_provider)),
        ("Температура", check_thermal),
        ("Память", check_memory),
        ("Диск", check_disk),
    )
    results = []
    for name, func in checks:
        try:
            ok, text = func()
        except Exception as exc:
            ok, text = False, str(exc)
        results.append((name, ok, text))
    return results


def summary(results):
    bad = [name for name, ok, _ in results if not ok]
    if bad:
        return "Проблемы: " + ", ".join(bad) + ". Подробности на экране."
    return "Всё в порядке. Подробности на экране."


def report_text(results):
    lines = []
    for name, ok, text in results:
        lines.append(f"{'OK ' if ok else '!! '}{name}: {text}")
    return "\n".join(lines)


def spoken(results):
    """Короткая фраза для голоса: без OK и двоеточий."""
    bad = [(name, text) for name, ok, text in results if not ok]
    if bad:
        return "Проблемы: " + "; ".join(f"{name.lower()} — {text}" for name, text in bad) + "."
    names = ", ".join(name.lower() for name, _, _ in results)
    return f"Всё в порядке: {names}."


if __name__ == "__main__":
    checks = run_checks()
    print(report_text(checks))
    print(summary(checks))
