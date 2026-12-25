"""Веб-панель ЧайОК: статус, радио, будильник, таймер, громкость и настройки.

Без внешних зависимостей — стандартная библиотека. Открывается с телефона
в домашней сети: http://<ip>:8000
"""

import base64
import glob
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import alarm
import config
import radio as radio_mod
import timer as timer_mod
import reminders
import volume

_status_provider = None
_restart_callback = None
_device_provider = None
_accent_callback = None
_calibrate_callback = None
_reset_callback = None
PIPER_DIR = "/home/pi/piper"
BASE_DIR = "/home/pi/ChayOK"
UPDATE_LOG = "/tmp/chayok_update.log"
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def _password():
    return str(config.get("web", "password", default="") or "")


def _llm_key_state():
    """Есть ли ключ GigaChat: сам ключ в браузер не отдаём."""
    path = os.path.join(BASE_DIR, "secrets", "gigachat.txt")
    key = ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            key = f.read().strip()
    except OSError:
        pass
    masked = ""
    if key:
        masked = key[:4] + "…" + key[-4:] if len(key) > 10 else "••••"
    return {"has_key": bool(key), "masked": masked}


def _service_logs(lines=80):
    """Последние строки журнала chayok: journalctl, иначе локальный log.txt."""
    try:
        lines = max(1, min(int(lines), 400))
    except (TypeError, ValueError):
        lines = 80
    try:
        out = subprocess.run(
            ["journalctl", "-u", "chayok", "-n", str(lines), "--no-pager", "-o", "short-iso"],
            capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.splitlines()[-lines:], "journalctl"
    except Exception:
        pass
    log_file = os.path.join(BASE_DIR, "log.txt")
    try:
        with open(log_file, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read().splitlines()[-lines:], "log.txt"
    except OSError:
        return [], ""


def _config_backup_body():
    """Текст резервной копии config.json и имя файла для скачивания."""
    body = json.dumps(config.as_dict(), ensure_ascii=False, indent=2)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return body, f"chayok-config-{stamp}.json"


def _authorized(handler):
    password = _password()
    if not password:
        return True
    if handler.headers.get("X-Token", "") == password:
        return True
    query = urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query)
    return query.get("token", [""])[0] == password


def _status():
    alarm_data = alarm.load_alarm()
    result = {
        "ok": True,
        "radio": {
            "active": radio_mod.player.active(),
            "station": radio_mod.player.station_name(),
            "index": radio_mod.player.index,
            "stations": [s["name"] for s in radio_mod.player.stations],
        },
        "alarm": alarm_data,
        "timer": {
            "running": timer_mod.is_running(),
            "ringing": timer_mod.is_ringing(),
            "text": timer_mod.describe(),
        },
        "volume": volume.percent(),
    }
    if _status_provider:
        try:
            result.update(_status_provider() or {})
        except Exception as e:
            result["status_error"] = str(e)
    return result


_prev_cpu = None


def _cpu_percent():
    """Загрузка ЦП по дельте /proc/stat между запросами."""
    global _prev_cpu
    try:
        with open("/proc/stat") as handle:
            parts = [int(x) for x in handle.readline().split()[1:9]]
    except Exception:
        return 0.0
    idle = parts[3] + parts[4]
    total = sum(parts)
    prev, _prev_cpu = _prev_cpu, (idle, total)
    if not prev:
        return 0.0
    d_idle, d_total = idle - prev[0], total - prev[1]
    return round(100.0 * (1 - d_idle / d_total), 1) if d_total > 0 else 0.0


def _mem_percent():
    info = {}
    try:
        with open("/proc/meminfo") as handle:
            for line in handle:
                key, *rest = line.replace(":", "").split()
                if rest:
                    info[key] = int(rest[0])
    except Exception:
        return 0.0
    total = info.get("MemTotal", 0)
    if not total:
        return 0.0
    used = total - info.get("MemAvailable", info.get("MemFree", 0))
    return round(100.0 * used / total, 1)


def _vcgencmd(*args):
    try:
        out = subprocess.run(["vcgencmd", *args], capture_output=True, text=True,
                             timeout=2).stdout.strip()
    except Exception:
        return None
    return out.split("=")[-1] if "=" in out else out


def _metrics():
    """ЦП, ОЗУ, температура и частота видеоядра — без внешних зависимостей."""
    result = {"cpu": _cpu_percent(), "ram": _mem_percent(), "temp": None,
              "gpu_mhz": None, "volts": None, "load": None}
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as handle:
            result["temp"] = round(int(handle.read().strip()) / 1000, 1)
    except Exception:
        pass
    gpu = _vcgencmd("measure_clock", "v3d")
    if gpu and gpu.isdigit():
        result["gpu_mhz"] = round(int(gpu) / 1_000_000)
    volts = _vcgencmd("measure_volts", "core")
    if volts:
        try:
            result["volts"] = float(volts.rstrip("V"))
        except ValueError:
            pass
    try:
        result["load"] = round(os.getloadavg()[0], 2)
    except Exception:
        pass
    return result


PAGE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<title>ЧайОК</title>
<style>
/* ЧайОК — тёмная тема для панели */
:root {
  color-scheme: dark;
  --bg: #070d10;
  --bg-glow: #0d1a1a;
  --card: #0f191c;
  --card-hi: #16252a;
  --line: #1e3236;
  --text: #e6f0ee;
  --dim: #7f9797;
  --accent: #22c39a;
  --accent-2: #2fb6d9;
  --warn: #e0a63c;
  --danger: #d3564f;
  --radius: 16px;
}

* { box-sizing: border-box; }

body {
  margin: 0;
  padding: 24px 20px 48px;
  font: 15px/1.5 "Segoe UI", Roboto, sans-serif;
  color: var(--text);
  background:
    radial-gradient(1200px 600px at 15% -10%, rgba(34, 195, 154, .16), transparent 60%),
    radial-gradient(900px 500px at 95% 0%, rgba(47, 182, 217, .12), transparent 55%),
    var(--bg);
  min-height: 100vh;
  max-width: 1180px;
  margin-inline: auto;
}

h1 {
  font-size: 30px;
  letter-spacing: .5px;
  margin: 0;
  font-weight: 700;
}

h1 span { color: var(--accent); }
.sub { color: var(--dim); font-size: 13px; margin-bottom: 20px; }

.card {
  background: linear-gradient(180deg, var(--card-hi), var(--card) 40%);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  padding: 18px;
  margin-bottom: 16px;
  box-shadow: 0 12px 30px rgba(0, 0, 0, .35);
}

.card > .status:first-child {
  text-transform: uppercase;
  letter-spacing: 1.4px;
  font-size: 11px;
  font-weight: 600;
  color: var(--accent);
  margin-bottom: 12px;
}

.row { display: flex; gap: 10px; flex-wrap: wrap; align-items: flex-end; }

button {
  background: linear-gradient(180deg, #1f3a40, #16282d);
  color: var(--text);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 11px 16px;
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  transition: transform .12s ease, background .18s ease, border-color .18s ease;
}

button:hover { border-color: var(--accent); background: #1b3136; }
button:active { transform: translateY(1px) scale(.99); }

button.primary {
  background: linear-gradient(180deg, #2fd6a8, #14a281);
  color: #04231b;
  border-color: transparent;
  font-weight: 700;
}

button.alt { background: #142126; }
button.red { background: #3a1c1b; border-color: #5c2a27; color: #ffb0ab; }

.hero { display: flex; justify-content: space-between; align-items: center; gap: 16px; }
.badge {
  display: inline-flex; align-items: center; gap: 8px;
  background: rgba(34, 195, 154, .12);
  border: 1px solid rgba(34, 195, 154, .35);
  color: #8ff0d4; border-radius: 999px; padding: 6px 14px; font-size: 12px;
}
.badge i {
  width: 8px; height: 8px; border-radius: 50%; background: var(--accent);
  box-shadow: 0 0 10px var(--accent);
}

.big { font-size: 28px; font-weight: 700; }
.status { font-size: 13px; color: var(--dim); }
.ok { color: #7ee0a5; }

label { font-size: 12px; color: var(--dim); display: block; margin: 12px 0 6px; }

input, select, textarea {
  background: #0a1417;
  color: var(--text);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 11px 12px;
  font-size: 14px;
  width: 100%;
  outline: none;
  transition: border-color .18s ease, box-shadow .18s ease;
}

input:focus, select:focus, textarea:focus {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px rgba(34, 195, 154, .15);
}

textarea { min-height: 120px; resize: vertical; }
.field { flex: 1; min-width: 150px; }

.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; }

.metric {
  background: #0a1417;
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 12px;
  min-width: 0;
}

.mhead {
  display: flex; justify-content: space-between; align-items: baseline; gap: 8px;
  font-size: 12px; color: var(--dim);
}

.mhead span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mhead b { font-size: 18px; color: var(--text); font-weight: 700; }

.spark { display: block; width: 100%; height: 44px; margin-top: 6px; }
.spark polyline { fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }

.accents { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 6px; }
.accents button {
  width: 44px; height: 44px; border-radius: 50%; padding: 0; min-width: 0;
  border: 2px solid transparent;
}
.accents button.active { border-color: #fff; box-shadow: 0 0 0 3px rgba(34, 195, 154, .35); }

.level {
  height: 10px; background: #0a1417; border: 1px solid var(--line);
  border-radius: 99px; overflow: hidden; margin-top: 10px;
}
.level > div {
  height: 100%; width: 0;
  background: linear-gradient(90deg, var(--accent-2), var(--accent));
  transition: width .08s linear;
}

#timers_list > div, #rem_list > div {
  padding: 8px 0;
  border-bottom: 1px dashed rgba(127, 151, 151, .2);
}
#timers_list > div:last-child, #rem_list > div:last-child { border-bottom: 0; }

pre {
  background: #08100f; border: 1px solid var(--line); border-radius: 12px;
  padding: 10px; font-size: 12px; max-height: 200px; overflow: auto;
}

@media (max-width: 640px) {
  body { padding: 16px 12px 40px; }
  h1 { font-size: 24px; }
  .big { font-size: 22px; }
}
</style>
</head>
<body>
<div class="hero">
  <div>
    <h1>Чай<span>ОК</span></h1>
    <div class="sub" id="sub">подключаюсь…</div>
  </div>
  <div class="badge"><i></i>локальный помощник</div>
</div>

<div class="card">
  <div class="row" style="justify-content:space-between;align-items:baseline">
    <div class="status">Железо</div>
    <div class="status" id="hw_extra">—</div>
  </div>
  <div class="grid">
    <div class="metric"><div class="mhead"><span>ЦП</span><b id="m_cpu">—</b></div>
      <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none"><polyline id="p_cpu" points=""/></svg></div>
    <div class="metric"><div class="mhead"><span>ОЗУ</span><b id="m_ram">—</b></div>
      <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none"><polyline id="p_ram" points=""/></svg></div>
    <div class="metric"><div class="mhead"><span>Температура</span><b id="m_temp">—</b></div>
      <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none"><polyline id="p_temp" points=""/></svg></div>
    <div class="metric"><div class="mhead"><span>Видеоядро</span><b id="m_gpu">—</b></div>
      <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none"><polyline id="p_gpu" points=""/></svg></div>
  </div>
</div>

<div class="card">
  <div class="row" style="justify-content:space-between">
    <div><div class="status">Радио</div><div class="big" id="station">—</div></div>
    <div class="status" id="timer"></div>
  </div>
  <div class="row" style="margin-top:10px">
    <button onclick="api('radio',{action:'start'})">Включить</button>
    <button onclick="api('radio',{action:'next'})">Следующая</button>
    <button class="alt" onclick="api('radio',{action:'stop'})">Выключить</button>
  </div>
  <div class="row" style="margin-top:10px">
    <select id="stations"></select>
    <button onclick="playSelected()">Играть</button>
  </div>
</div>

<div class="card">
  <label>Громкость</label>
  <div class="row">
    <button class="alt" onclick="api('volume',{step:-10})">−</button>
    <div class="big" id="volume" style="min-width:70px;text-align:center">—</div>
    <button class="alt" onclick="api('volume',{step:10})">+</button>
    <button class="alt" onclick="api('volume',{value:100})">На всю</button>
  </div>
</div>

<div class="card">
  <label>Таймер</label>
  <div class="row">
    <button onclick="api('timer',{action:'start',minutes:5})">5 мин</button>
    <button onclick="api('timer',{action:'start',minutes:15})">15 мин</button>
    <button class="alt" onclick="api('timer',{action:'stop'})">Стоп</button>
  </div>
</div>

<div class="card">
  <label>Будильник</label>
  <div class="row">
    <input id="alarm_time" type="time" step="60" style="flex:1">
    <select id="alarm_level" style="flex:1">
      <option value="мягкий">мягкий</option>
      <option value="средний">средний</option>
      <option value="жёсткий">жёсткий</option>
    </select>
  </div>
  <div class="row" style="margin-top:10px">
    <button onclick="saveAlarm()">Сохранить</button>
    <button class="alt" onclick="api('alarm',{enabled:false})">Выключить</button>
  </div>
  <div class="status" id="alarm_state" style="margin-top:8px"></div>
</div>

<div class="card">
  <div class="status">Устройство</div>
  <label>Акцентный цвет</label>
  <div class="row accents" id="accent_row"></div>
  <label>Микрофон</label>
  <div class="row">
    <button onclick="calibrateMic()">Калибровать алиасы</button>
    <div class="status" id="calib_state" style="flex:1">микрофон не готов</div>
  </div>
  <div class="level"><div id="level_fill"></div></div>
  <div class="row" style="margin-top:10px">
    <button class="alt" onclick="resetDevice()">Вернуть как было</button>
  </div>
</div>

<div class="card">
  <div class="status">Голос</div>
  <label>Модель (голос)</label>
  <select id="v_model"></select>
  <div class="row">
    <div class="field"><label>Темп речи</label>
      <input id="v_len" type="number" step="0.01" min="0.7" max="1.5"></div>
    <div class="field"><label>Пауза между фразами, с</label>
      <input id="v_sil" type="number" step="0.05" min="0" max="1.5"></div>
  </div>
  <label>Характер и правила ответов</label>
  <textarea id="v_prompt"></textarea>
</div>

<div class="card">
  <div class="status">Слух</div>
  <label>Слова-активаторы (через запятую)</label>
  <input id="v_wake">
  <div class="row">
    <div class="field"><label>Тишина до конца команды, с</label>
      <input id="v_silence" type="number" step="0.1" min="0.5" max="10"></div>
    <div class="field"><label>Окно продолжения, с</label>
      <input id="v_follow" type="number" step="1" min="0" max="30"></div>
  </div>
  <div class="row">
    <div class="field"><label>Затишье в микрофоне до конца фразы, с</label>
      <input id="v_quiet" type="number" step="0.1" min="0.3" max="5"></div>
    <div class="field"><label>Максимум слушания, с</label>
      <input id="v_maxlisten" type="number" step="1" min="3" max="60"></div>
  </div>
</div>

<div class="card">
  <div class="status">Ответы</div>
  <div class="row">
    <div class="field"><label>Реплик в памяти</label>
      <input id="v_hist" type="number" step="1" min="0" max="20"></div>
    <div class="field"><label>Ждать ответ, с</label>
      <input id="v_read" type="number" step="10" min="10" max="600"></div>
  </div>
  <label style="margin-top:10px">Нейросеть для ответов</label>
  <select id="v_backend" onchange="toggleBackend()"></select>
  <div id="v_gc_row" style="display:none">
    <label>Ключ авторизации GigaChat (developers.sber.ru)</label>
    <input id="v_gc_key" type="password" autocomplete="off"
           placeholder="вставьте ключ авторизации">
  </div>
</div>

<div class="card">
  <div class="status">Погода</div>
  <label>Город (для ответа)</label>
  <input id="v_city">
  <div class="row">
    <div class="field"><label>Широта</label>
      <input id="v_lat" type="number" step="0.0001"></div>
    <div class="field"><label>Долгота</label>
      <input id="v_lon" type="number" step="0.0001"></div>
  </div>
</div>

<div class="card">
  <div class="status">Экран</div>
  <label>Отладочная строка под часами (будильник, звук, веб-панель)</label>
  <select id="v_debug">
    <option value="1">показывать</option>
    <option value="0">скрыть</option>
  </select>
  <label style="margin-top:12px">Новогодняя гирлянда и снег</label>
  <select id="v_holiday">
    <option value="auto">по календарю (декабрь — 5 января)</option>
    <option value="on">включить</option>
    <option value="off">выключить</option>
  </select>
  <label style="margin-top:12px">Подложка под текстом ответа</label>
  <div class="row">
    <div class="field"><select id="v_bgimg"></select></div>
    <div class="field"><label>Видимость, %</label>
      <input id="v_bgalpha" type="number" min="0" max="100" step="5"></div>
  </div>
  <div class="row" style="margin-top:10px;align-items:center">
    <input id="bg_file" type="file" accept="image/png,image/jpeg,image/webp" style="display:none">
    <button onclick="document.getElementById('bg_file').click()">Загрузить свою</button>
    <span id="bg_state" class="status" style="margin:0"></span>
  </div>
</div>

<div class="card">
  <div class="status">Таймеры</div>
  <div id="timers_list"></div>
  <div class="row" style="margin-top:10px">
    <div class="field"><label>Минут</label>
      <input id="t_min" type="number" min="1" max="1440" value="5"></div>
    <div class="field"><label>Имя (необязательно)</label>
      <input id="t_name" placeholder="паста"></div>
    <div class="field"><button onclick="addTimer()">Поставить</button></div>
  </div>
</div>

<div class="card">
  <div class="status">Напоминания</div>
  <div id="rem_list"></div>
  <div class="row" style="margin-top:10px">
    <div class="field"><label>Текст</label>
      <input id="r_text" placeholder="позвонить маме"></div>
    <div class="field"><label>Через, мин</label>
      <input id="r_min" type="number" min="1" max="1440" value="10"></div>
    <div class="field"><button onclick="addReminder()">Напомнить</button></div>
  </div>
</div>

<div class="card">
  <div class="status">Обои экрана</div>
  <div class="row">
    <div class="field"><label>Экран</label>
      <select id="v_wall_target">
        <option value="main">Основной</option>
        <option value="radio">Радио</option>
        <option value="idle">Часы</option>
      </select></div>
    <div class="field"><label>Картинка из wallpapers</label>
      <select id="v_wall_image"></select></div>
  </div>
  <div class="row" style="margin-top:10px;align-items:center;flex-wrap:wrap">
    <input id="wall_file" type="file" accept="image/png,image/jpeg,image/webp" style="display:none">
    <button onclick="document.getElementById('wall_file').click()">Загрузить и поставить</button>
    <button onclick="applyWallpaper()">Поставить выбранную</button>
    <button class="red" onclick="resetWallpaper()">Сбросить</button>
    <span id="wall_state" class="status" style="margin:0"></span>
  </div>
</div>

<div class="card">
  <div class="status">Панель</div>
  <div class="row">
    <div class="field"><label>Порт</label>
      <input id="v_port" type="number" min="1024" max="65535"></div>
    <div class="field"><label>Пароль (пусто — без пароля)</label>
      <input id="v_pw" type="password" autocomplete="new-password"></div>
  </div>
  <div class="row" style="margin-top:12px">
    <button onclick="saveSettings()">Сохранить настройки</button>
    <button class="red" onclick="restartApp()">Перезапустить ЧайОК</button>
  </div>
  <div class="status" id="cfg_state" style="margin-top:8px"></div>
</div>

<div class="card">
  <div class="status">Обновление</div>
  <div class="row" style="margin-top:8px">
    <button onclick="runUpdate()">Обновить из GitHub</button>
  </div>
  <pre id="upd_log" style="background:#0f1520;border:1px solid #24303f;border-radius:8px;
       padding:8px;font-size:12px;max-height:200px;overflow:auto;margin:10px 0 0"></pre>
</div>

<div class="card">
  <div class="row" style="justify-content:space-between;align-items:baseline">
    <div class="status">Журнал</div>
    <div class="status" id="logs_state">—</div>
  </div>
  <div class="row" style="margin-top:8px">
    <button onclick="loadLogs()">Обновить журнал</button>
    <button class="alt" id="logs_auto" onclick="toggleLogsAuto()">Автообновление: выкл</button>
  </div>
  <pre id="logs_box" style="max-height:260px">—</pre>
</div>

<div class="card">
  <div class="status">Резервная копия настроек</div>
  <div class="row" style="margin-top:8px;align-items:center;flex-wrap:wrap">
    <button onclick="downloadConfig()">Скачать config.json</button>
    <input id="cfg_restore_file" type="file" accept="application/json,.json" style="display:none">
    <button class="alt" onclick="document.getElementById('cfg_restore_file').click()">Восстановить из файла</button>
    <span id="cfg_restore_state" class="status" style="margin:0"></span>
  </div>
  <div class="status" style="margin-top:8px">В копии все настройки (ключи из secrets/ не входят).
    После восстановления нажмите «Перезапустить ЧайОК».</div>
</div>

<script>
const token = new URLSearchParams(location.search).get('token') || '';
let cfg = null;

async function api(path, body) {
  const res = await fetch('/api/' + path, {
    method: body ? 'POST' : 'GET',
    headers: {'Content-Type': 'application/json', 'X-Token': token},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) { alert('Ошибка: ' + res.status); return null; }
  return res.json();
}

function set(id, value) { document.getElementById(id).value = value; }
function val(id) { return document.getElementById(id).value; }
function num(id, fallback) { const v = parseFloat(val(id)); return isNaN(v) ? fallback : v; }

async function refresh() {
  const s = await api('status');
  if (!s) return;
  document.getElementById('station').textContent = s.radio.active ? s.radio.station : 'выключено';
  document.getElementById('volume').textContent = s.volume + '%';
  document.getElementById('timer').textContent = s.timer.text || '';
  document.getElementById('sub').textContent = (s.app_status || 'работает');
  const a = s.alarm;
  document.getElementById('alarm_state').textContent = a.enabled
    ? ('включён на ' + String(a.hour).padStart(2,'0') + ':' + String(a.minute).padStart(2,'0') +
       ', ' + a.level + ', ' + (a.sound || ''))
    : 'выключен';
  if (!document.getElementById('alarm_time').value) {
    document.getElementById('alarm_time').value =
      String(a.hour).padStart(2,'0') + ':' + String(a.minute).padStart(2,'0');
  }
  const sel = document.getElementById('stations');
  if (!sel.dataset.filled && s.radio.stations.length) {
    sel.innerHTML = s.radio.stations.map((n,i) => `<option value="${i}">${n}</option>`).join('');
    sel.dataset.filled = '1';
    sel.value = s.radio.index;
  }
}

async function loadVoices() {
  const data = await api('voices');
  const sel = document.getElementById('v_model');
  const list = (data && data.voices) || [];
  sel.innerHTML = list.map(p => {
    const name = p.split('/').pop().replace('.onnx','');
    return `<option value="${p}">${name}</option>`;
  }).join('');
}

async function loadImages(selected) {
  const data = await api('images');
  const sel = document.getElementById('v_bgimg');
  const list = (data && data.images) || [];
  sel.innerHTML = '<option value="">— нет —</option>' +
    list.map(n => `<option value="${n}">${n}</option>`).join('');
  sel.value = selected || '';
}

async function loadWallpapers(selected) {
  const data = await api('wallpapers');
  const sel = document.getElementById('v_wall_image');
  const list = (data && data.wallpapers) || [];
  const current = data && data.current ? data.current[document.getElementById('v_wall_target').value] : '';
  sel.innerHTML = '<option value="">— стандартные —</option>' +
    list.map(n => `<option value="${n}">${n}</option>`).join('');
  sel.value = selected || current || '';
}

function fillBackends(llm) {
  const sel = document.getElementById('v_backend');
  const list = (llm && llm.providers) || [];
  const current = (llm && llm.backend) || 'auto';
  sel.innerHTML = '<option value="auto">по порядку (локально, потом резерв)</option>' +
    list.map(p => `<option value="${p.id || p.kind}">${p.name || p.id || p.kind}</option>`).join('');
  sel.value = current;
  if (!sel.value) sel.value = 'auto';
  toggleBackend();
}

function toggleBackend() {
  const sel = document.getElementById('v_backend');
  const row = document.getElementById('v_gc_row');
  if (row) row.style.display = sel.value === 'gigachat' ? 'block' : 'none';
}

async function loadGigachatKey() {
  const data = await api('llm_key');
  const inp = document.getElementById('v_gc_key');
  if (data && inp) inp.placeholder = data.has_key
    ? 'ключ сохранён (' + data.masked + ')' : 'вставьте ключ авторизации';
  if (inp) inp.value = '';
}

async function loadSettings() {
  cfg = await api('config');
  if (!cfg) return;
  set('v_model', cfg.voice.model);
  set('v_len', cfg.voice.length_scale);
  set('v_sil', cfg.voice.sentence_silence);
  set('v_prompt', cfg.llm.system_prompt);
  set('v_hist', cfg.llm.history_limit);
  set('v_read', cfg.llm.timeout_read);
  fillBackends(cfg.llm || {});
  await loadGigachatKey();
  set('v_wake', (cfg.voice_input.wake_words || []).join(', '));
  set('v_silence', cfg.voice_input.command_silence);
  set('v_follow', cfg.voice_input.followup_seconds);
  set('v_quiet', cfg.voice_input.silence_seconds != null ? cfg.voice_input.silence_seconds : 1.0);
  set('v_maxlisten', cfg.voice_input.max_listen_seconds != null ? cfg.voice_input.max_listen_seconds : 12);
  set('v_city', cfg.weather.city);
  set('v_lat', cfg.weather.latitude);
  set('v_lon', cfg.weather.longitude);
  set('v_port', cfg.web.port);
  set('v_pw', cfg.web.password || '');
  const screen = cfg.screen || {};
  set('v_debug', screen.debug_line === false ? '0' : '1');
  set('v_holiday', screen.holiday || 'auto');
  await loadImages(screen.answer_image || '');
  await loadWallpapers();
  set('v_bgalpha', Math.round((screen.answer_alpha || 0) / 255 * 100));
  document.getElementById('cfg_state').textContent = '';
}

async function saveSettings() {
  if (!cfg) return;
  const updated = JSON.parse(JSON.stringify(cfg));
  updated.voice.model = val('v_model');
  updated.voice.length_scale = num('v_len', 1.05);
  updated.voice.sentence_silence = num('v_sil', 0.35);
  updated.llm.system_prompt = val('v_prompt');
  updated.llm.history_limit = Math.round(num('v_hist', 4));
  updated.llm.timeout_read = Math.round(num('v_read', 180));
  updated.llm.backend = val('v_backend');
  const gcKey = val('v_gc_key').trim();
  if (gcKey) {
    const keyRes = await api('llm_key', {provider: 'gigachat', key: gcKey});
    if (!keyRes) {
      document.getElementById('cfg_state').textContent = 'ключ GigaChat не сохранился';
      return;
    }
  }
  updated.voice_input.wake_words = val('v_wake').split(',')
      .map(w => w.trim().toLowerCase()).filter(w => w.length > 0);
  updated.voice_input.command_silence = num('v_silence', 2.5);
  updated.voice_input.silence_seconds = num('v_quiet', 1.0);
  updated.voice_input.max_listen_seconds = num('v_maxlisten', 12);
  updated.voice_input.followup_seconds = num('v_follow', 5);
  updated.weather.city = val('v_city');
  updated.weather.latitude = num('v_lat', 55.7558);
  updated.weather.longitude = num('v_lon', 37.6173);
  updated.web.port = Math.round(num('v_port', 8000));
  updated.web.password = val('v_pw');
  updated.screen = updated.screen || {};
  updated.screen.debug_line = val('v_debug') !== '0';
  updated.screen.holiday = val('v_holiday');
  updated.screen.answer_image = val('v_bgimg');
  updated.screen.answer_alpha = Math.round(
      Math.max(0, Math.min(100, num('v_bgalpha', 35))) * 255 / 100);

  const saved = await api('config', updated);
  if (saved) {
    cfg = saved;
    document.getElementById('cfg_state').textContent =
      'сохранено — нажмите «Перезапустить ЧайОК», чтобы применить';
  } else {
    document.getElementById('cfg_state').textContent = 'не сохранилось';
  }
}

async function playSelected() {
  await api('radio', {action: 'start', station: Number(document.getElementById('stations').value)});
  refresh();
}

async function saveAlarm() {
  const t = document.getElementById('alarm_time').value.split(':');
  await api('alarm', {
    hour: Number(t[0]), minute: Number(t[1]),
    level: document.getElementById('alarm_level').value, enabled: true,
  });
  refresh();
}

async function loadDevice() {
  try {
    const res = await fetch('/api/device', {headers: {'X-Token': token}});
    if (!res.ok) return;
    const d = await res.json();
    const row = document.getElementById('accent_row');
    if (!row.dataset.filled && d.palette) {
      row.innerHTML = d.palette.map(p =>
        `<button title="${p.name}" data-accent="${p.value}" style="background:${p.value}" onclick="setAccent('${p.value}')"></button>`
      ).join('');
      row.dataset.filled = '1';
    }
    [...row.children].forEach(b => b.classList.toggle('active',
      (b.dataset.accent || '').toLowerCase() === (d.accent || '').toLowerCase()));
    const level = Math.max(0, Math.min(1, Number(d.level) || 0));
    document.getElementById('level_fill').style.width = Math.round(level * 100) + '%';
    const state = document.getElementById('calib_state');
    if (d.calibrating) state.textContent = 'калибровка, осталось ' + d.remaining + ' с';
    else if (d.calib_result) state.textContent = d.calib_result;
    else state.textContent = level ? 'уровень микрофона ' + Math.round(level * 100) + '%'
                                   : 'микрофон не готов';
  } catch (e) {}
}

async function setAccent(value) {
  await api('accent', {value});
  loadDevice();
}

async function calibrateMic() {
  await api('calibrate', {});
  loadDevice();
}

async function resetDevice() {
  if (!confirm('Вернуть настройки устройства по умолчанию?')) return;
  await api('reset', {});
  loadDevice();
  loadSettings();
}

async function restartApp() {
  if (!confirm('Перезапустить ЧайОК?')) return;
  const res = await api('restart', {});
  document.getElementById('cfg_state').textContent = res ? 'перезапускаю…' : 'не вышло';
}

let updTimer = null;

async function runUpdate() {
  if (!confirm('Забрать обновление из GitHub и перезапустить?')) return;
  const r = await api('update', {});
  if (!r) return;
  document.getElementById('upd_log').textContent = 'запущено…';
  if (updTimer) clearInterval(updTimer);
  updTimer = setInterval(pollUpdate, 2000);
  pollUpdate();
}

async function pollUpdate() {
  const box = document.getElementById('upd_log');
  try {
    const res = await fetch('/api/update/log', {headers: {'X-Token': token}});
    if (!res.ok) throw new Error('нет ответа');
    const data = await res.json();
    box.textContent = data.log || '…';
    box.scrollTop = box.scrollHeight;
    if (!data.running && updTimer) { clearInterval(updTimer); updTimer = null; }
  } catch (e) {
    box.textContent += '\\n… панель недоступна, ждём перезапуска';
  }
}

document.getElementById('bg_file').addEventListener('change', async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  const status = document.getElementById('bg_state');
  status.textContent = 'загрузка…';
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  const saved = await api('images/upload', {name: file.name, data: btoa(binary)});
  event.target.value = '';
  if (saved && saved.name) {
    status.textContent = 'загружено: ' + saved.name;
    await loadImages(saved.name);
  } else {
    status.textContent = 'не вышло';
  }
});

document.getElementById('wall_file').addEventListener('change', async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  const status = document.getElementById('wall_state');
  status.textContent = 'загрузка…';
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  }
  const saved = await api('wallpaper', {
    target: document.getElementById('v_wall_target').value,
    name: file.name, data: btoa(binary),
  });
  event.target.value = '';
  if (saved) {
    status.textContent = 'поставлено: ' + saved.name;
    await loadWallpapers(saved.name);
  } else {
    status.textContent = 'не вышло';
  }
});

document.getElementById('v_wall_target').addEventListener('change', () => loadWallpapers());

async function applyWallpaper() {
  const status = document.getElementById('wall_state');
  const saved = await api('wallpaper', {
    target: document.getElementById('v_wall_target').value,
    name: document.getElementById('v_wall_image').value,
  });
  status.textContent = saved && saved.name ? 'поставлено: ' + saved.name : 'стандартные';
}

async function resetWallpaper() {
  const status = document.getElementById('wall_state');
  const saved = await api('wallpaper', {
    target: document.getElementById('v_wall_target').value, name: '',
  });
  status.textContent = saved ? 'вернул стандартные' : 'не вышло';
  await loadWallpapers('');
}

async function loadTimers() {
  const data = await api('timers');
  if (!data) return;
  const box = document.getElementById('timers_list');
  const rem = document.getElementById('rem_list');
  const timers = (data.timers || []).map(item => {
    const minutes = Math.floor(item.left / 60);
    const seconds = String(item.left % 60).padStart(2, '0');
    const left = String(minutes).padStart(2, '0') + ':' + seconds;
    return `<div class="row" style="align-items:center;margin:4px 0">`
      + `<span style="flex:1">${item.name || 'таймер'} — ${left}</span>`
      + `<button class="red" onclick="cancelTimer(${item.id})">Убрать</button></div>`;
  }).join('');
  box.innerHTML = timers || '<div class="status">нет активных</div>';

  const now = Date.now() / 1000;
  const items = (data.reminders || []).map(item => {
    const left = Math.max(0, Math.round(item.due - now));
    const minutes = Math.floor(left / 60);
    const seconds = String(left % 60).padStart(2, '0');
    return `<div class="row" style="align-items:center;margin:4px 0">`
      + `<span style="flex:1">${item.text} — через ${minutes}:${seconds}</span>`
      + `<button class="red" onclick="cancelReminder(${item.id})">Убрать</button></div>`;
  }).join('');
  rem.innerHTML = items || '<div class="status">нет напоминаний</div>';
}

async function addTimer() {
  await api('timer', {
    minutes: Number(document.getElementById('t_min').value || 5),
    name: document.getElementById('t_name').value,
  });
  document.getElementById('t_name').value = '';
  loadTimers();
}

async function cancelTimer(id) {
  await api('timer', {action: 'cancel', id});
  loadTimers();
}

async function addReminder() {
  const text = document.getElementById('r_text').value.trim();
  if (!text) return;
  await api('reminder', {
    text,
    minutes: Number(document.getElementById('r_min').value || 10),
  });
  document.getElementById('r_text').value = '';
  loadTimers();
}

async function cancelReminder(id) {
  await api('reminder', {action: 'cancel', id});
  loadTimers();
}

loadVoices().then(loadSettings);
loadDevice();
refresh();
loadTimers();
setInterval(refresh, 3000);
setInterval(loadDevice, 1000);
setInterval(loadTimers, 3000);

const HW_LEN = 60;
const HW = {cpu: [], ram: [], temp: [], gpu: []};
const HW_RANGE = {cpu: [0, 100], ram: [0, 100], temp: [30, 85], gpu: [0, 700]};
const HW_COLOR = {cpu: '#00b4ff', ram: '#7ee0a5', temp: '#ff8a5b', gpu: '#c084fc'};

function hwPush(arr, value) {
  arr.push(value);
  if (arr.length > HW_LEN) arr.shift();
}

function hwDraw(key) {
  const [lo, hi] = HW_RANGE[key];
  const arr = HW[key];
  const span = Math.max(arr.length - 1, 1);
  const pts = arr.map((v, i) => {
    const x = (100 * i) / span;
    const k = Math.min(1, Math.max(0, (v - lo) / (hi - lo)));
    return x.toFixed(1) + ',' + (32 - 30 * k).toFixed(1);
  }).join(' ');
  const line = document.getElementById('p_' + key);
  line.setAttribute('points', pts);
  line.setAttribute('stroke', HW_COLOR[key]);
}

async function pollHw() {
  try {
    const res = await fetch('/api/metrics', {headers: {'X-Token': token}});
    if (!res.ok) return;
    const m = await res.json();
    hwPush(HW.cpu, m.cpu);
    hwPush(HW.ram, m.ram);
    hwPush(HW.temp, m.temp == null ? 30 : m.temp);
    hwPush(HW.gpu, m.gpu_mhz == null ? 0 : m.gpu_mhz);
    ['cpu', 'ram', 'temp', 'gpu'].forEach(hwDraw);
    document.getElementById('m_cpu').textContent = m.cpu.toFixed(0) + '%';
    document.getElementById('m_ram').textContent = m.ram.toFixed(0) + '%';
    document.getElementById('m_temp').textContent = m.temp == null ? '—' : m.temp.toFixed(1) + '°';
    document.getElementById('m_gpu').textContent = m.gpu_mhz == null ? '—' : m.gpu_mhz + ' МГц';
    const parts = [];
    if (m.load != null) parts.push('load ' + m.load);
    if (m.volts != null) parts.push(m.volts.toFixed(3) + ' В');
    document.getElementById('hw_extra').textContent = parts.join(' · ') || '—';
  } catch (e) { /* панель могла уйти в перезапуск */ }
}

pollHw();
setInterval(pollHw, 2000);

let logsTimer = null;

async function loadLogs() {
  const data = await api('logs');
  if (!data) return;
  const box = document.getElementById('logs_box');
  box.textContent = (data.lines && data.lines.length) ? data.lines.join('\\n') : 'журнал пуст';
  box.scrollTop = box.scrollHeight;
  const time = new Date().toLocaleTimeString('ru-RU');
  document.getElementById('logs_state').textContent = (data.source || '—') + ' · ' + time;
}

function toggleLogsAuto() {
  const btn = document.getElementById('logs_auto');
  if (logsTimer) {
    clearInterval(logsTimer);
    logsTimer = null;
    btn.textContent = 'Автообновление: выкл';
  } else {
    loadLogs();
    logsTimer = setInterval(loadLogs, 3000);
    btn.textContent = 'Автообновление: вкл';
  }
}

async function downloadConfig() {
  const res = await fetch('/api/config/backup', {headers: {'X-Token': token}});
  if (!res.ok) { alert('Ошибка: ' + res.status); return; }
  const blob = await res.blob();
  const cd = res.headers.get('Content-Disposition') || '';
  const m = cd.match(/filename="([^"]+)"/);
  const name = m ? m[1] : 'chayok-config.json';
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  document.getElementById('cfg_restore_state').textContent = 'сохранено: ' + name;
}

document.getElementById('cfg_restore_file').addEventListener('change', async (e) => {
  const file = e.target.files[0];
  e.target.value = '';
  const state = document.getElementById('cfg_restore_state');
  if (!file) return;
  let parsed;
  try {
    parsed = JSON.parse(await file.text());
  } catch (err) {
    state.textContent = 'это не JSON';
    return;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    state.textContent = 'не похоже на config.json';
    return;
  }
  if (!confirm('Заменить текущие настройки содержимым файла?')) return;
  const saved = await api('config', parsed);
  if (!saved) { state.textContent = 'не сохранилось'; return; }
  cfg = saved;
  await loadSettings();
  state.textContent = 'восстановлено — перезапустите ЧайОК';
});

loadLogs();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "ChayOKWeb/1.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, payload, code=200):
        self._send(code, json.dumps(payload, ensure_ascii=False))

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return {}

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if not _authorized(self):
            self._send(401, "нужен пароль: ?token=...", "text/plain")
            return
        if path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html")
            return
        if path == "/api/status":
            self._json(_status())
            return
        if path == "/api/timers":
            self._json({"timers": timer_mod.list_timers(),
                        "reminders": reminders.items()})
            return
        if path == "/api/metrics":
            self._json(_metrics())
            return
        if path == "/api/config":
            self._json(config.as_dict())
            return
        if path == "/api/llm_key":
            self._json(_llm_key_state())
            return
        if path == "/api/logs":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            lines, source = _service_logs(query.get("lines", ["80"])[0])
            self._json({"lines": lines, "source": source})
            return
        if path == "/api/config/backup":
            body, name = _config_backup_body()
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/device":
            self._json(_device_provider() if _device_provider else {})
            return
        if path == "/api/voices":
            files = sorted(glob.glob(os.path.join(PIPER_DIR, "*.onnx")))
            self._json({"voices": files})
            return
        if path == "/api/images":
            images = []
            for folder in (BASE_DIR, os.path.join(BASE_DIR, "wallpapers")):
                if not os.path.isdir(folder):
                    continue
                for name in sorted(os.listdir(folder)):
                    if os.path.splitext(name)[1].lower() in IMAGE_EXTS and name not in images:
                        images.append(name)
            self._json({"images": images})
            return
        if path == "/api/wallpapers":
            folder = os.path.join(BASE_DIR, "wallpapers")
            items = []
            if os.path.isdir(folder):
                for name in sorted(os.listdir(folder)):
                    if os.path.splitext(name)[1].lower() in IMAGE_EXTS:
                        items.append(name)
            screen_cfg = config.get("screen", default={}) or {}
            self._json({
                "wallpapers": items,
                "current": {
                    "main": screen_cfg.get("wallpaper_main", ""),
                    "radio": screen_cfg.get("wallpaper_radio", ""),
                    "idle": screen_cfg.get("wallpaper_idle", ""),
                },
            })
            return
        if path == "/api/update/log":
            lines = []
            try:
                with open(UPDATE_LOG, "r", encoding="utf-8", errors="replace") as handle:
                    lines = handle.read().splitlines()[-40:]
            except FileNotFoundError:
                pass
            running = subprocess.run(["pgrep", "-f", "update.sh"],
                                     capture_output=True).returncode == 0
            self._json({"running": running, "log": "\n".join(lines)})
            return
        self._send(404, "not found", "text/plain")

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if not _authorized(self):
            self._json({"error": "unauthorized"}, 401)
            return
        data = self._body()

        try:
            if path == "/api/radio":
                action = data.get("action", "start")
                if action == "stop":
                    self._json({"result": radio_mod.player.stop()})
                elif action == "next":
                    name = radio_mod.player.next_station()
                    self._json({"result": f"Станция: {name}" if name else "не вышло"})
                else:
                    station = data.get("station")
                    name = radio_mod.player.start(station if isinstance(station, int) else None)
                    self._json({"result": f"Включаю {name}" if name else "не вышло"})
                return

            if path == "/api/timer":
                action = data.get("action", "start")
                if action == "stop":
                    self._json({"result": timer_mod.stop()})
                elif action == "cancel":
                    ok = timer_mod.cancel(int(data.get("id") or 0))
                    self._json({"result": "убрал" if ok else "нет такого"})
                else:
                    seconds = int(data.get("seconds") or int(data.get("minutes", 5)) * 60)
                    name = str(data.get("name", "")).strip()
                    timer_mod.start(seconds, "веб-панель", name=name)
                    label = f"«{name}» " if name else ""
                    self._json({"result": f"Таймер {label}на {seconds // 60} мин"
                                if seconds >= 60 else f"Таймер {label}на {seconds} с"})
                return

            if path == "/api/reminder":
                if data.get("action") == "cancel":
                    ok = reminders.cancel(int(data.get("id") or 0))
                    self._json({"result": "убрал" if ok else "нет такого"})
                    return
                text = str(data.get("text", "")).strip()
                if not text:
                    raise ValueError("нужен текст напоминания")
                seconds = int(data.get("seconds") or int(data.get("minutes", 10)) * 60)
                item = reminders.add(text, seconds)
                self._json({"result": "добавлено", "id": item["id"]})
                return

            if path == "/api/alarm":
                current = alarm.load_alarm()
                self._json(alarm.save_alarm(
                    int(data.get("hour", current["hour"])),
                    int(data.get("minute", current["minute"])),
                    data.get("level", current.get("level", "средний")),
                    enabled=bool(data.get("enabled", True)),
                    sound=data.get("sound", current.get("sound")),
                ))
                return

            if path == "/api/volume":
                if "value" in data:
                    value = float(data["value"]) / 100.0
                else:
                    value = volume.load() + float(data.get("step", 10)) / 100.0
                value = max(0.0, min(1.0, value))
                volume.save(value)
                if radio_mod.player.active():
                    radio_mod.player.set_volume(value)
                self._json({"volume": volume.percent()})
                return

            if path == "/api/accent":
                if not _accent_callback:
                    self._json({"error": "настройки устройства недоступны"}, 500)
                else:
                    self._json(_accent_callback(data.get("value", "")))
                return

            if path == "/api/calibrate":
                if not _calibrate_callback:
                    self._json({"error": "калибровка недоступна"}, 500)
                else:
                    self._json(_calibrate_callback())
                return

            if path == "/api/reset":
                if not _reset_callback:
                    self._json({"error": "сброс недоступен"}, 500)
                else:
                    self._json(_reset_callback())
                return

            if path == "/api/config":
                self._json(config.save(data))
                return

            if path == "/api/llm_key":
                provider = str(data.get("provider", "")).strip().lower()
                if provider not in ("gigachat", "vercel"):
                    raise ValueError("неизвестный провайдер")
                key = str(data.get("key", "")).strip()
                if not key or len(key) > 4000:
                    raise ValueError("пустой ключ")
                if "\n" in key or "\r" in key:
                    raise ValueError("ключ в одну строку")
                folder = os.path.join(BASE_DIR, "secrets")
                os.makedirs(folder, exist_ok=True)
                with open(os.path.join(folder, provider + ".txt"), "w", encoding="utf-8") as f:
                    f.write(key + "\n")
                self._json(_llm_key_state())
                return

            if path == "/api/images/upload":
                name = os.path.basename(str(data.get("name", ""))).strip()
                if not name or not re.fullmatch(r"[\w .\-()]{1,80}", name):
                    raise ValueError("имя файла: буквы, цифры, пробел, точка, дефис")
                if os.path.splitext(name)[1].lower() not in IMAGE_EXTS:
                    raise ValueError("нужен png, jpg или webp")
                raw = base64.b64decode(str(data.get("data", "")), validate=True)
                if not raw:
                    raise ValueError("пустой файл")
                if len(raw) > MAX_IMAGE_BYTES:
                    raise ValueError("файл больше 8 МБ")
                with open(os.path.join(BASE_DIR, name), "wb") as handle:
                    handle.write(raw)
                self._json({"result": "загружено", "name": name})
                return

            if path == "/api/wallpaper":
                target = str(data.get("target", "main"))
                if target not in ("main", "radio", "idle"):
                    raise ValueError("неизвестный экран")
                folder = os.path.join(BASE_DIR, "wallpapers")
                os.makedirs(folder, exist_ok=True)
                name = os.path.basename(str(data.get("name", ""))).strip()
                payload = data.get("data")
                if payload:
                    if not name or not re.fullmatch(r"[\w .\-()]{1,80}", name):
                        raise ValueError("имя файла: буквы, цифры, пробел, точка, дефис")
                    if os.path.splitext(name)[1].lower() not in IMAGE_EXTS:
                        raise ValueError("нужен png, jpg или webp")
                    raw = base64.b64decode(str(payload), validate=True)
                    if not raw:
                        raise ValueError("пустой файл")
                    if len(raw) > MAX_IMAGE_BYTES:
                        raise ValueError("файл больше 8 МБ")
                    stem, ext = os.path.splitext(name)
                    safe = re.sub(r"[^\w .\-()]", "_", stem).strip() or "wallpaper"
                    name = f"{target}_{safe}{ext.lower()}"
                    with open(os.path.join(folder, name), "wb") as handle:
                        handle.write(raw)
                elif name and not os.path.exists(os.path.join(folder, name)):
                    raise ValueError("такой картинки нет в wallpapers")
                cfg = config.as_dict()
                cfg.setdefault("screen", {})[f"wallpaper_{target}"] = name
                config.save(cfg)
                self._json({"result": "обои обновлены", "target": target, "name": name})
                return

            if path == "/api/update":
                log_handle = open(UPDATE_LOG, "wb")
                subprocess.Popen(["bash", os.path.join(BASE_DIR, "update.sh")],
                                 stdout=log_handle, stderr=subprocess.STDOUT,
                                 start_new_session=True)
                log_handle.close()
                self._json({"result": "обновление запущено"})
                return

            if path == "/api/restart":
                if _restart_callback:
                    _restart_callback()
                    self._json({"result": "перезапуск"})
                else:
                    self._json({"error": "перезапуск недоступен"}, 500)
                return
        except Exception as e:
            self._json({"error": str(e)}, 500)
            return

        self._send(404, "not found", "text/plain")


class _IPv6Server(ThreadingHTTPServer):
    """HTTP-сервер на :: с приёмом IPv4-подключений (dual-stack)."""

    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except Exception:
            pass
        super().server_bind()


def start(status_provider=None, restart_callback=None, device_provider=None,
          accent_callback=None, calibrate_callback=None, reset_callback=None):
    """Поднимает панель в фоновом потоке (если включена в конфиге)."""
    global _status_provider, _restart_callback, _device_provider
    global _accent_callback, _calibrate_callback, _reset_callback
    if not config.get("web", "enabled", default=True):
        print("веб-панель выключена в конфиге")
        return None

    _status_provider = status_provider
    _restart_callback = restart_callback
    _device_provider = device_provider
    _accent_callback = accent_callback
    _calibrate_callback = calibrate_callback
    _reset_callback = reset_callback

    host = config.get("web", "host", default="0.0.0.0")
    port = int(config.get("web", "port", default=8000))

    server = None
    if host in ("0.0.0.0", "", "::"):
        try:
            server = _IPv6Server(("::", port), Handler)
        except Exception as e:
            print(f"веб-панель IPv6 недоступна ({e}), пробую IPv4")
    if server is None:
        try:
            server = ThreadingHTTPServer((host, port), Handler)
        except Exception as e:
            print(f"веб-панель не поднялась на {host}:{port}: {e}")
            return None

    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("Веб-панель запущена")
    return server
