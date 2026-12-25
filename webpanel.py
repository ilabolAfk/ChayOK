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
import health
import radio as radio_mod
import radio_catalog
import telegram_bot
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
ICONS_DIR = os.path.join(BASE_DIR, "icons")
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


def _manifest(token=""):
    """PWA-манифест панели: установка на домашний экран телефона."""
    start_url = "/"
    if token:
        start_url = "/?token=" + urllib.parse.quote(str(token), safe="")
    return {
        "name": "ЧайОК",
        "short_name": "ЧайОК",
        "description": "Голосовой помощник ЧайОК — панель управления",
        "lang": "ru",
        "start_url": start_url,
        "scope": "/",
        "display": "standalone",
        "background_color": "#070d10",
        "theme_color": "#22c39a",
        "icons": [
            {"src": "/icons/icon-192.png", "sizes": "192x192",
             "type": "image/png", "purpose": "any maskable"},
            {"src": "/icons/icon-512.png", "sizes": "512x512",
             "type": "image/png", "purpose": "any maskable"},
        ],
    }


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
            "favorites": [s["name"] for s in radio_mod.player.favorites()],
        },
        "alarm": alarm_data,
        "alarms": alarm.load_alarms(),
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
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>ЧайОК</title>
<meta name="theme-color" content="#22c39a">
<link rel="manifest" id="manifest_link" href="/manifest.webmanifest">
<link rel="icon" type="image/png" href="/icons/icon-192.png">
<link rel="apple-touch-icon" href="/icons/icon-192.png">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="ЧайОК">
<style>
:root {
  color-scheme: dark;
  --bg: #0a1113;
  --surface-1: #101b1e;
  --surface-2: #142328;
  --surface-3: #1a2d33;
  --input: #0b1416;
  --border: #1f3237;
  --border-strong: #2a4349;
  --text: #e7efed;
  --text-2: #a9bcba;
  --muted: #859896;
  --accent: #2ec7a1;
  --accent-ink: #042019;
  --accent-soft: rgba(46, 199, 161, .12);
  --danger: #e06c64;
  --danger-soft: #2a1717;
  --warn: #d9a441;
  --radius: 14px;
  --radius-sm: 10px;
  --shadow: 0 1px 2px rgba(0, 0, 0, .35);
}

* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }

body {
  margin: 0;
  padding: 22px 16px calc(32px + env(safe-area-inset-bottom));
  font: 15px/1.5 ui-sans-serif, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  color: var(--text);
  background: var(--bg);
  min-height: 100dvh;
}

main, .hero { max-width: 1080px; margin-inline: auto; }

h1, h2, p { margin: 0; }
h1 { font-size: 28px; line-height: 1.15; font-weight: 700; text-wrap: balance; }
h1 span { color: var(--accent); }
h2 { font-size: 20px; line-height: 1.25; font-weight: 650; text-wrap: balance; }

.hero {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  margin-bottom: 20px;
}
.brand { display: flex; align-items: center; gap: 12px; min-width: 0; }
.logo-frame {
  position: relative;
  width: 64px;
  aspect-ratio: 536 / 438;
  overflow: hidden;
  background: transparent;
  flex: none;
}
.logo-frame img {
  position: absolute;
  display: block;
  width: 358.209%;
  height: auto;
  max-width: none;
  left: -107.463%;
  top: -78.995%;
}
.sub { color: var(--text-2); font-size: 13px; margin-top: 2px; overflow-wrap: anywhere; }
.badge {
  display: inline-flex; align-items: center; gap: 8px; flex: none;
  background: var(--surface-1);
  border: 1px solid var(--border);
  color: var(--text-2);
  border-radius: 999px; padding: 6px 12px; font-size: 12px; font-weight: 500;
}
.badge i { width: 7px; height: 7px; border-radius: 50%; background: var(--accent); }

.grid-main {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  align-items: start;
}
.span-2 { grid-column: 1 / -1; }

.card {
  background: var(--surface-1);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 18px;
  box-shadow: var(--shadow);
  min-width: 0;
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 12px;
  margin-bottom: 14px;
}
.card-title { font-size: 13px; font-weight: 600; color: var(--text-2); }
.card-note { font-size: 12.5px; color: var(--muted); margin-top: 8px; }
.card-radio { border-color: var(--border-strong); }

.station-name {
  font-size: 28px; line-height: 1.2; font-weight: 700; color: var(--text);
  overflow-wrap: anywhere; text-wrap: balance; font-variant-numeric: tabular-nums;
}
.station-name.is-off { color: var(--text-2); font-size: 22px; font-weight: 600; }
.radio-now { padding: 4px 0 14px; }
.transport { margin-bottom: 10px; }
.radio-pick { margin-bottom: 2px; }
.radio-pick select { flex: 1; min-width: 0; width: auto; }
.radio-columns {
  display: grid;
  grid-template-columns: minmax(0, 1.05fr) minmax(0, .95fr);
  gap: 16px;
  margin-top: 14px;
}

.row { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; }
.field { flex: 1; min-width: 140px; }

button {
  min-height: 42px;
  padding: 0 14px;
  background: var(--surface-2);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  font: inherit;
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color .15s ease, transform .1s ease;
}
button:hover { border-color: var(--border-strong); background: var(--surface-3); }
button:active { transform: translateY(1px); }
button:focus-visible, input:focus-visible, select:focus-visible, textarea:focus-visible, summary:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
button.primary {
  background: var(--accent);
  color: var(--accent-ink);
  border-color: transparent;
  font-weight: 650;
}
button.primary:hover { background: #38d4ad; }
button.alt { background: transparent; color: var(--text-2); }
button.alt:hover { background: var(--surface-2); color: var(--text); }
button.red { background: var(--danger-soft); border-color: #4a2624; color: #ffb3ad; }
button.red:hover { border-color: var(--danger); background: #321b1a; }

label { display: block; font-size: 12.5px; font-weight: 500; color: var(--text-2); margin: 12px 0 6px; }
.card > label:first-of-type, .group-body .card > label:first-of-type { margin-top: 0; }

input, select, textarea {
  width: 100%;
  min-height: 42px;
  padding: 9px 12px;
  background: var(--input);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  font: inherit;
  font-size: 14px;
}
textarea { min-height: 112px; resize: vertical; line-height: 1.5; }
input::placeholder { color: var(--muted); opacity: 1; }
input[type="file"] { display: none; }

.status { font-size: 13px; color: var(--text-2); }
.muted { color: var(--muted); }
.ok { color: var(--accent); }
.big { font-size: 24px; font-weight: 650; font-variant-numeric: tabular-nums; }
.empty { display: block; padding: 10px 12px; background: var(--input); border: 1px dashed var(--border); border-radius: var(--radius-sm); color: var(--muted); font-size: 13px; }

.metrics-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.metric {
  background: var(--surface-2);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 12px;
  min-width: 0;
}
.mhead { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; font-size: 12px; color: var(--text-2); }
.mhead span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mhead b { font-size: 18px; color: var(--text); font-weight: 600; font-variant-numeric: tabular-nums; white-space: nowrap; }
.spark { display: block; width: 100%; height: 36px; margin-top: 6px; }
.spark polyline { fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }

.vol-row { align-items: center; }
.value-display { font-size: 24px; font-weight: 650; min-width: 76px; text-align: center; font-variant-numeric: tabular-nums; }

.form-row { margin-top: 12px; align-items: flex-end; }
.form-row .field { min-width: 120px; }
.form-row button { flex: none; }

.chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.chips button { min-height: 36px; padding: 0 12px; font-size: 13px; text-align: left; }
.chips button.alt { background: var(--surface-2); color: var(--text); }
.chips button.alt:hover { border-color: var(--accent); }
#radio_state { min-height: 19px; margin-top: 12px; }

.accents { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 8px; }
.accents button { width: 44px; height: 44px; min-height: 0; border-radius: 50%; padding: 0; min-width: 0; border: 2px solid transparent; }
.accents button.active { border-color: #fff; }

.device-grid { display: grid; grid-template-columns: minmax(0, .8fr) minmax(0, 1.2fr); gap: 20px; }
.level { height: 8px; background: var(--input); border: 1px solid var(--border); border-radius: 99px; overflow: hidden; margin-top: 10px; }
.level > div { height: 100%; width: 0; background: var(--accent); }

#timers_list > div, #rem_list > div, #alarms_list > div {
  display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px;
  padding: 9px 0; border-bottom: 1px solid var(--border);
}
#timers_list > div:last-child, #rem_list > div:last-child, #alarms_list > div:last-child { border-bottom: 0; }
#timers_list > div span, #rem_list > div span { flex: 1; min-width: 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
#alarms_list .alarm-time { font-size: 18px; font-weight: 650; min-width: 56px; font-variant-numeric: tabular-nums; }
#alarms_list .alarm-meta { flex: 1; min-width: 130px; color: var(--text-2); font-size: 13px; }
.day-chip {
  display: inline-flex; align-items: center; gap: 5px; margin: 0;
  padding: 6px 9px; border: 1px solid var(--border); border-radius: 8px;
  background: var(--input); color: var(--text-2); font-size: 12.5px; cursor: pointer;
}
.day-chip input, .check input { width: auto; min-height: 0; margin: 0; padding: 0; accent-color: var(--accent); }
.check { display: inline-flex; align-items: center; gap: 7px; margin: 0; font-size: 13px; color: var(--text-2); cursor: pointer; }
.card > .check { display: flex; margin-top: 9px; }

.settings { margin-top: 26px; }
.section-head { display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }

details.group {
  background: var(--surface-1);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  margin-bottom: 10px;
  overflow: hidden;
}
details.group > summary {
  display: flex; justify-content: space-between; align-items: center; gap: 12px;
  padding: 15px 18px;
  font-size: 15px; font-weight: 600; cursor: pointer; list-style: none;
}
details.group > summary::-webkit-details-marker { display: none; }
details.group > summary::after { content: "+"; color: var(--muted); font-size: 20px; font-weight: 400; line-height: 1; }
details.group[open] > summary::after { content: "−"; }
details.group[open] > summary { border-bottom: 1px solid var(--border); }
.group-body { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 16px; padding: 16px; }
.group-body .card { background: var(--surface-2); border-color: transparent; box-shadow: none; margin: 0; }

pre {
  background: var(--input);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 10px 12px;
  font: 12px/1.5 ui-monospace, SFMono-Regular, Consolas, monospace;
  max-height: 220px;
  overflow: auto;
  margin: 10px 0 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.login {
  position: fixed;
  inset: 0;
  z-index: 20;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  background: rgba(6, 12, 14, .94);
}
.login[hidden] { display: none; }
.login-card {
  width: 100%;
  max-width: 360px;
  background: var(--surface-1);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  padding: 20px;
  box-shadow: 0 8px 24px rgba(0, 0, 0, .4);
}
.login-card h2 { font-size: 18px; margin-bottom: 6px; }
.login-card .status { margin-bottom: 4px; }

.save-bar {
  position: sticky;
  bottom: calc(8px + env(safe-area-inset-bottom));
  z-index: 10;
  display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
  margin-top: 18px;
  padding: 12px 14px;
  background: var(--surface-2);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  box-shadow: 0 8px 24px rgba(0, 0, 0, .35);
}
.save-bar .status { flex: 1; min-width: 160px; }

@media (max-width: 720px) {
  .grid-main { grid-template-columns: minmax(0, 1fr); }
  .span-2 { grid-column: auto; }
  .radio-columns { grid-template-columns: minmax(0, 1fr); }
  .metrics-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .device-grid { grid-template-columns: minmax(0, 1fr); }
}

@media (max-width: 560px) {
  body { padding: 16px 12px calc(24px + env(safe-area-inset-bottom)); }
  h1 { font-size: 24px; }
  h2 { font-size: 18px; }
  .hero { align-items: flex-start; flex-direction: column; gap: 10px; }
  .station-name { font-size: 24px; }
  .card { padding: 16px; }
  .transport button { flex: 1 1 auto; }
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition: none !important; scroll-behavior: auto !important; }
}
</style>
</head>
<body>
<header class="hero">
  <div class="brand">
    <span class="logo-frame"><img src="/logo.png?v=2" alt=""></span>
    <div>
      <h1>Чай<span>ОК</span></h1>
      <div class="sub" id="sub">подключаюсь…</div>
    </div>
  </div>
  <div class="badge"><i></i>локальный помощник</div>
</header>

<main>
<div class="grid-main">

  <section class="card card-radio span-2" aria-label="Радио">
    <div class="card-head">
      <span class="card-title">Радио</span>
      <span class="status" id="timer"></span>
    </div>
    <div class="radio-now">
      <div class="station-name" id="station">—</div>
    </div>
    <div class="row transport">
      <button class="primary" onclick="api('radio',{action:'start'}).then(refresh)">Включить</button>
      <button onclick="api('radio',{action:'next'}).then(refresh)">Следующая</button>
      <button class="alt" onclick="api('radio',{action:'stop'}).then(refresh)">Выключить</button>
      <button class="alt" onclick="addFavorite()">★ В избранное</button>
    </div>
    <div class="row radio-pick">
      <select id="stations" aria-label="Станция из списка"></select>
      <button onclick="playSelected()">Играть</button>
    </div>
    <div class="radio-columns">
      <div>
        <label for="radio_search">Каталог станций</label>
        <div class="row">
          <input id="radio_search" placeholder="джаз, новости, рекорд…" autocomplete="off"
                 style="flex:1;min-width:0" onkeydown="if(event.key==='Enter'){searchRadio();}">
          <button onclick="searchRadio()">Найти</button>
        </div>
        <div class="chips" id="radio_results"></div>
      </div>
      <div>
        <label>Избранное</label>
        <div class="chips" id="radio_favorites"></div>
      </div>
    </div>
    <div class="status" id="radio_state" role="status"></div>
  </section>

  <section class="card span-2" aria-label="Железо">
    <div class="card-head">
      <span class="card-title">Железо</span>
      <span class="status" id="hw_extra">—</span>
    </div>
    <div class="metrics-grid">
      <div class="metric"><div class="mhead"><span>ЦП</span><b id="m_cpu">—</b></div>
        <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none"><polyline id="p_cpu" points=""/></svg></div>
      <div class="metric"><div class="mhead"><span>ОЗУ</span><b id="m_ram">—</b></div>
        <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none"><polyline id="p_ram" points=""/></svg></div>
      <div class="metric"><div class="mhead"><span>Температура</span><b id="m_temp">—</b></div>
        <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none"><polyline id="p_temp" points=""/></svg></div>
      <div class="metric"><div class="mhead"><span>Видеоядро</span><b id="m_gpu">—</b></div>
        <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none"><polyline id="p_gpu" points=""/></svg></div>
    </div>
  </section>

  <section class="card" aria-label="Громкость">
    <div class="card-head"><span class="card-title">Громкость</span></div>
    <div class="row vol-row">
      <button class="alt" onclick="api('volume',{step:-10}).then(refresh)" aria-label="Тише на 10 процентов">−</button>
      <div class="value-display" id="volume">—</div>
      <button class="alt" onclick="api('volume',{step:10}).then(refresh)" aria-label="Громче на 10 процентов">+</button>
      <button class="alt" onclick="api('volume',{value:100}).then(refresh)">На всю</button>
    </div>
  </section>

  <section class="card" aria-label="Таймер">
    <div class="card-head"><span class="card-title">Таймер</span></div>
    <div class="row">
      <button onclick="api('timer',{action:'start',minutes:5}).then(loadTimers)">5 мин</button>
      <button onclick="api('timer',{action:'start',minutes:15}).then(loadTimers)">15 мин</button>
      <button class="alt" onclick="api('timer',{action:'stop'}).then(loadTimers)">Стоп</button>
    </div>
  </section>

  <section class="card" aria-label="Будильники">
    <div class="card-head"><span class="card-title">Будильники</span></div>
    <div id="alarms_list"></div>
    <div class="row form-row">
      <div class="field" style="max-width:140px"><label for="alarm_time">Время</label>
        <input id="alarm_time" type="time" step="60" value="07:00"></div>
      <div class="field" style="max-width:150px"><label for="alarm_level">Уровень</label>
        <select id="alarm_level">
          <option value="мягкий">мягкий</option>
          <option value="средний">средний</option>
          <option value="жёсткий">жёсткий</option>
        </select></div>
      <div class="field" style="min-width:220px"><label>Дни</label>
        <div class="row" id="alarm_days" style="gap:6px">
          <label class="day-chip"><input type="checkbox" value="0">Пн</label>
          <label class="day-chip"><input type="checkbox" value="1">Вт</label>
          <label class="day-chip"><input type="checkbox" value="2">Ср</label>
          <label class="day-chip"><input type="checkbox" value="3">Чт</label>
          <label class="day-chip"><input type="checkbox" value="4">Пт</label>
          <label class="day-chip"><input type="checkbox" value="5">Сб</label>
          <label class="day-chip"><input type="checkbox" value="6">Вс</label>
        </div></div>
    </div>
    <div class="row" style="margin-top:10px;align-items:center">
      <label class="check"><input type="checkbox" id="alarm_gentle"> Плавное пробуждение</label>
      <button onclick="addAlarm()">Добавить</button>
      <button class="alt" onclick="setAlarmDays([0,1,2,3,4])">Будни</button>
      <button class="alt" onclick="setAlarmDays([5,6])">Выходные</button>
      <button class="alt" onclick="setAlarmDays([])">Каждый день</button>
    </div>
  </section>

  <section class="card" aria-label="Таймеры">
    <div class="card-head"><span class="card-title">Таймеры</span></div>
    <div id="timers_list"></div>
    <div class="row form-row">
      <div class="field"><label for="t_min">Минут</label>
        <input id="t_min" type="number" min="1" max="1440" value="5"></div>
      <div class="field"><label for="t_name">Имя</label>
        <input id="t_name" placeholder="паста"></div>
      <button onclick="addTimer()">Поставить</button>
    </div>
  </section>

  <section class="card" aria-label="Напоминания">
    <div class="card-head"><span class="card-title">Напоминания</span></div>
    <div id="rem_list"></div>
    <div class="row form-row">
      <div class="field"><label for="r_text">Текст</label>
        <input id="r_text" placeholder="позвонить маме"></div>
      <div class="field" style="max-width:120px"><label for="r_min">Через, мин</label>
        <input id="r_min" type="number" min="1" max="1440" value="10"></div>
      <button onclick="addReminder()">Напомнить</button>
    </div>
  </section>

  <section class="card span-2" aria-label="Устройство">
    <div class="card-head"><span class="card-title">Устройство</span></div>
    <div class="device-grid">
      <div>
        <label>Акцентный цвет</label>
        <div class="row accents" id="accent_row"></div>
      </div>
      <div>
        <div class="row" style="justify-content:space-between;align-items:center">
          <label style="margin:0">Микрофон</label>
          <div class="row">
            <button onclick="calibrateMic()">Калибровать алиасы</button>
            <button class="alt" onclick="resetDevice()">Вернуть как было</button>
          </div>
        </div>
        <div class="level" aria-hidden="true"><div id="level_fill"></div></div>
        <div class="status" id="calib_state" style="margin-top:8px">микрофон не готов</div>
      </div>
    </div>
  </section>

</div>

<section class="settings" aria-label="Настройки">
  <div class="section-head">
    <h2>Настройки</h2>
    <div class="status">После изменений нажмите «Сохранить настройки» и перезапустите ЧайОК.</div>
  </div>

  <details class="group">
    <summary>Голос, слух и ответы</summary>
    <div class="group-body">
      <div class="card">
        <div class="card-head"><span class="card-title">Голос</span></div>
        <label for="v_model">Модель (голос)</label>
        <select id="v_model"></select>
        <div class="row">
          <div class="field"><label for="v_len">Темп речи</label>
            <input id="v_len" type="number" step="0.01" min="0.7" max="1.5"></div>
          <div class="field"><label for="v_sil">Пауза между фразами, с</label>
            <input id="v_sil" type="number" step="0.05" min="0" max="1.5"></div>
        </div>
        <label for="v_prompt">Характер и правила ответов</label>
        <textarea id="v_prompt"></textarea>
      </div>

      <div class="card">
        <div class="card-head"><span class="card-title">Слух</span></div>
        <label for="v_wake">Слова-активаторы (через запятую)</label>
        <input id="v_wake">
        <div class="row">
          <div class="field"><label for="v_silence">Тишина до конца команды, с</label>
            <input id="v_silence" type="number" step="0.1" min="0.5" max="10"></div>
          <div class="field"><label for="v_follow">Окно продолжения, с</label>
            <input id="v_follow" type="number" step="1" min="0" max="30"></div>
        </div>
        <div class="row">
          <div class="field"><label for="v_quiet">Затишье в микрофоне, с</label>
            <input id="v_quiet" type="number" step="0.1" min="0.3" max="5"></div>
          <div class="field"><label for="v_maxlisten">Максимум слушания, с</label>
            <input id="v_maxlisten" type="number" step="1" min="3" max="60"></div>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><span class="card-title">Ответы</span></div>
        <div class="row">
          <div class="field"><label for="v_hist">Реплик в памяти</label>
            <input id="v_hist" type="number" step="1" min="0" max="20"></div>
          <div class="field"><label for="v_read">Ждать ответ, с</label>
            <input id="v_read" type="number" step="10" min="10" max="600"></div>
        </div>
        <label for="v_backend">Нейросеть для ответов</label>
        <select id="v_backend" onchange="toggleBackend()"></select>
        <div id="v_gc_row" style="display:none">
          <label for="v_gc_key">Ключ авторизации GigaChat (developers.sber.ru)</label>
          <input id="v_gc_key" type="password" autocomplete="off" placeholder="вставьте ключ авторизации">
        </div>
      </div>
    </div>
  </details>

  <details class="group">
    <summary>Сценарии: доброе утро и спокойной ночи</summary>
    <div class="group-body">
      <div class="card">
        <div class="card-head"><span class="card-title">Доброе утро</span></div>
        <label for="sc_m_say">Фраза-ответ</label>
        <input id="sc_m_say" placeholder="Доброе утро!">
        <label class="check"><input type="checkbox" id="sc_m_weather"> Погода</label>
        <label class="check"><input type="checkbox" id="sc_m_alarms"> Будильники</label>
        <label class="check"><input type="checkbox" id="sc_m_reminders"> Напоминания</label>
        <label class="check"><input type="checkbox" id="sc_m_radio"> Включить радио</label>
        <label for="sc_m_station">Станция для утра</label>
        <select id="sc_m_station"><option value="">текущая / первая</option></select>
        <label for="sc_m_brightness">Яркость экрана, % (0 — не менять)</label>
        <input id="sc_m_brightness" type="number" min="0" max="100" step="5">
        <p class="card-note">Скажите: «ЧайОК, доброе утро».</p>
      </div>
      <div class="card">
        <div class="card-head"><span class="card-title">Спокойной ночи</span></div>
        <label for="sc_n_say">Фраза-ответ</label>
        <input id="sc_n_say" placeholder="Спокойной ночи!">
        <label class="check"><input type="checkbox" id="sc_n_radio"> Выключить радио</label>
        <label class="check"><input type="checkbox" id="sc_n_timers"> Выключить таймеры</label>
        <label class="check"><input type="checkbox" id="sc_n_screen"> Погасить экран</label>
        <p class="card-note">Скажите: «ЧайОК, спокойной ночи».</p>
      </div>
    </div>
  </details>

  <details class="group">
    <summary>Экран, погода и обои</summary>
    <div class="group-body">
      <div class="card">
        <div class="card-head"><span class="card-title">Погода</span></div>
        <label for="v_city">Город (для ответа)</label>
        <input id="v_city">
        <div class="row">
          <div class="field"><label for="v_lat">Широта</label>
            <input id="v_lat" type="number" step="0.0001"></div>
          <div class="field"><label for="v_lon">Долгота</label>
            <input id="v_lon" type="number" step="0.0001"></div>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><span class="card-title">Экран</span></div>
        <label for="v_debug">Отладочная строка под часами</label>
        <select id="v_debug">
          <option value="1">показывать</option>
          <option value="0">скрыть</option>
        </select>
        <label for="v_holiday">Новогодняя гирлянда и снег</label>
        <select id="v_holiday">
          <option value="auto">по календарю (декабрь — 5 января)</option>
          <option value="on">включить</option>
          <option value="off">выключить</option>
        </select>
        <label for="v_bgimg">Подложка под текстом ответа</label>
        <div class="row">
          <div class="field"><select id="v_bgimg" aria-label="Картинка подложки"></select></div>
          <div class="field"><label for="v_bgalpha">Видимость, %</label>
            <input id="v_bgalpha" type="number" min="0" max="100" step="5"></div>
        </div>
        <div class="row" style="margin-top:10px;align-items:center">
          <input id="bg_file" type="file" accept="image/png,image/jpeg,image/webp">
          <button onclick="document.getElementById('bg_file').click()">Загрузить свою</button>
          <span id="bg_state" class="status"></span>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><span class="card-title">Обои экрана</span></div>
        <div class="row">
          <div class="field"><label for="v_wall_target">Экран</label>
            <select id="v_wall_target">
              <option value="main">Основной</option>
              <option value="radio">Радио</option>
              <option value="idle">Часы</option>
            </select></div>
          <div class="field"><label for="v_wall_image">Картинка из wallpapers</label>
            <select id="v_wall_image"></select></div>
        </div>
        <div class="row" style="margin-top:10px;align-items:center">
          <input id="wall_file" type="file" accept="image/png,image/jpeg,image/webp">
          <button onclick="document.getElementById('wall_file').click()">Загрузить и поставить</button>
          <button onclick="applyWallpaper()">Поставить выбранную</button>
          <button class="red" onclick="resetWallpaper()">Сбросить</button>
          <span id="wall_state" class="status"></span>
        </div>
      </div>
    </div>
  </details>

  <details class="group">
    <summary>Панель, журнал и обновление</summary>
    <div class="group-body">
      <div class="card">
        <div class="card-head"><span class="card-title">Панель</span></div>
        <div class="row">
          <div class="field"><label for="v_port">Порт</label>
            <input id="v_port" type="number" min="1024" max="65535"></div>
          <div class="field"><label for="v_pw">Пароль (пусто — без пароля)</label>
            <input id="v_pw" type="password" autocomplete="new-password"></div>
        </div>
        <div class="card-note">Токен запоминается в браузере после открытия ссылки с ?token=…</div>
      </div>

      <div class="card">
        <div class="card-head"><span class="card-title">Telegram-бот</span></div>
        <p class="status">Команды в чате: /status, /temp, /logs. Токен — от @BotFather; после сохранения напишите боту /start.</p>
        <label for="tg_token">Токен бота</label>
        <input id="tg_token" type="password" autocomplete="off" placeholder="123456:ABC…">
        <div class="row" style="margin-top:10px;align-items:center">
          <button onclick="saveTelegram()">Сохранить токен</button>
          <button class="alt" onclick="unbindTelegram()">Отвязать чат</button>
        </div>
        <div class="status" id="tg_state" style="margin-top:8px"></div>
      </div>

      <div class="card">
        <div class="card-head"><span class="card-title">Обновление</span></div>
        <div class="row">
          <button onclick="runUpdate()">Обновить из GitHub</button>
        </div>
        <pre id="upd_log">—</pre>
      </div>

      <div class="card">
        <div class="card-head">
          <span class="card-title">Журнал</span>
          <span class="status" id="logs_state">—</span>
        </div>
        <div class="row">
          <button onclick="loadLogs()">Обновить журнал</button>
          <button class="alt" id="logs_auto" onclick="toggleLogsAuto()">Автообновление: выкл</button>
        </div>
        <pre id="logs_box">—</pre>
      </div>

      <div class="card">
        <div class="card-head"><span class="card-title">Резервная копия настроек</span></div>
        <div class="row" style="align-items:center">
          <button onclick="downloadConfig()">Скачать config.json</button>
          <input id="cfg_restore_file" type="file" accept="application/json,.json">
          <button class="alt" onclick="document.getElementById('cfg_restore_file').click()">Восстановить из файла</button>
          <span id="cfg_restore_state" class="status"></span>
        </div>
        <div class="card-note">В копии все настройки (ключи из secrets/ не входят). После восстановления нажмите «Перезапустить ЧайОК».</div>
      </div>
    </div>
  </details>

  <div class="save-bar">
    <button class="primary" onclick="saveSettings()">Сохранить настройки</button>
    <button class="red" onclick="restartApp()">Перезапустить ЧайОК</button>
    <span class="status" id="cfg_state" role="status"></span>
  </div>
</section>
</main>

<div class="login" id="login" hidden>
  <form class="login-card" onsubmit="return submitLogin(event)">
    <h2>Вход в панель</h2>
    <p class="status">Введите пароль панели — тот же, что в ссылке после <code>?token=</code>.</p>
    <label for="login_token">Пароль</label>
    <input id="login_token" type="password" autocomplete="current-password" required>
    <div class="row" style="margin-top:12px">
      <button class="primary" type="submit">Войти</button>
    </div>
    <div class="status" id="login_error" role="alert" style="margin-top:10px"></div>
  </form>
</div>

<script>let token = new URLSearchParams(location.search).get('token')
  || localStorage.getItem('chayok_token') || '';
if (token) localStorage.setItem('chayok_token', token);
const manifestLink = document.getElementById('manifest_link');
if (token && manifestLink) {
  manifestLink.href = '/manifest.webmanifest?token=' + encodeURIComponent(token);
}
let cfg = null;
let radioResults = [];

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function showLogin(message) {
  const box = document.getElementById('login');
  if (!box) return;
  if (!box.hidden) {
    if (message) document.getElementById('login_error').textContent = message;
    return;
  }
  box.hidden = false;
  document.getElementById('login_error').textContent = message || '';
  setTimeout(() => document.getElementById('login_token').focus(), 50);
}

function submitLogin(event) {
  event.preventDefault();
  const value = document.getElementById('login_token').value.trim();
  if (!value) return false;
  localStorage.setItem('chayok_token', value);
  location.reload();
  return false;
}

async function api(path, body) {
  const res = await fetch('/api/' + path, {
    method: body ? 'POST' : 'GET',
    headers: {'Content-Type': 'application/json', 'X-Token': token},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401) {
    showLogin(token ? 'Пароль не подошёл. Введите пароль панели.' : 'Введите пароль панели.');
    return null;
  }
  if (!res.ok) { alert('Ошибка: ' + res.status); return null; }
  return res.json();
}

function set(id, value) { document.getElementById(id).value = value; }
function val(id) { return document.getElementById(id).value; }
function num(id, fallback) { const v = parseFloat(val(id)); return isNaN(v) ? fallback : v; }

async function refresh() {
  const s = await api('status');
  if (!s) return;
  const stationEl = document.getElementById('station');
  stationEl.textContent = s.radio.active ? s.radio.station : 'Не играет';
  stationEl.classList.toggle('is-off', !s.radio.active);
  document.getElementById('volume').textContent = s.volume + '%';
  document.getElementById('timer').textContent = s.timer.text || '';
  const statusText = s.app_status || 'работает';
  const statusRu = {
    'Ready': 'Готов слушать', 'Listening...': 'Слушаю…',
    'Thinking...': 'Думаю…', 'Speaking...': 'Говорю…', 'Запускаю…': 'Запускаюсь…',
  };
  document.getElementById('sub').textContent = statusRu[statusText] || statusText;
  const sel = document.getElementById('stations');
  if (!sel.dataset.filled && s.radio.stations.length) {
    sel.innerHTML = s.radio.stations.map((n,i) => `<option value="${i}">${esc(n)}</option>`).join('');
    sel.dataset.filled = '1';
    sel.value = s.radio.index;
  }
  const favBox = document.getElementById('radio_favorites');
  const favs = s.radio.favorites || [];
  const favKey = JSON.stringify(favs);
  if (favBox.dataset.key !== favKey) {
    favBox.innerHTML = favs.length
      ? favs.map((n,i) => `<button class="alt" onclick="playFavorite(${i})">★ ${esc(n)}</button>`).join('')
      : '<span class="empty">Пока пусто. Включите станцию и нажмите «★ В избранное».</span>';
    favBox.dataset.key = favKey;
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
  const sc = cfg.scenarios || {};
  const sm = sc.morning || {};
  const sn = sc.night || {};
  set('sc_m_say', sm.say || '');
  document.getElementById('sc_m_weather').checked = sm.weather !== false;
  document.getElementById('sc_m_alarms').checked = sm.alarms !== false;
  document.getElementById('sc_m_reminders').checked = sm.reminders !== false;
  document.getElementById('sc_m_radio').checked = sm.radio !== false;
  set('sc_m_brightness', sm.brightness != null ? sm.brightness : 100);
  set('sc_n_say', sn.say || '');
  document.getElementById('sc_n_radio').checked = sn.stop_radio !== false;
  document.getElementById('sc_n_timers').checked = sn.stop_timers !== false;
  document.getElementById('sc_n_screen').checked = sn.screen_off !== false;
  await loadMorningStations(sm.radio_station || '');
  await loadTelegram();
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
  updated.scenarios = updated.scenarios || {};
  updated.scenarios.morning = Object.assign({}, updated.scenarios.morning, {
    say: val('sc_m_say').trim(),
    weather: document.getElementById('sc_m_weather').checked,
    alarms: document.getElementById('sc_m_alarms').checked,
    reminders: document.getElementById('sc_m_reminders').checked,
    radio: document.getElementById('sc_m_radio').checked,
    radio_station: val('sc_m_station'),
    brightness: Math.round(num('sc_m_brightness', 100)),
  });
  updated.scenarios.night = Object.assign({}, updated.scenarios.night, {
    say: val('sc_n_say').trim(),
    stop_radio: document.getElementById('sc_n_radio').checked,
    stop_timers: document.getElementById('sc_n_timers').checked,
    screen_off: document.getElementById('sc_n_screen').checked,
  });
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

async function searchRadio() {
  const q = document.getElementById('radio_search').value.trim();
  const box = document.getElementById('radio_results');
  const state = document.getElementById('radio_state');
  if (!q) { box.innerHTML = ''; state.textContent = ''; return; }
  state.textContent = 'ищу «' + q + '»…';
  const data = await api('radio/search?q=' + encodeURIComponent(q));
  if (!data) { state.textContent = 'ошибка поиска'; return; }
  radioResults = data.stations || [];
  box.innerHTML = radioResults.map((s,i) => {
    const hint = [s.tags, s.country].filter(Boolean).join(' · ');
    return `<button title="${esc(hint)}" onclick="playCatalog(${i})">▶ ${esc(s.name)}</button>`;
  }).join('');
  state.textContent = radioResults.length
    ? 'найдено: ' + radioResults.length : 'ничего не нашлось';
}

async function playCatalog(index) {
  const data = await api('radio', {action: 'catalog_play', query: document.getElementById('radio_search').value.trim(), index});
  document.getElementById('radio_state').textContent = data ? data.result : 'не вышло';
  refresh();
}

async function playFavorite(index) {
  const data = await api('radio', {action: 'favorite_play', index});
  document.getElementById('radio_state').textContent = data ? data.result : 'не вышло';
  refresh();
}

async function addFavorite() {
  const data = await api('radio', {action: 'favorite_add'});
  document.getElementById('radio_state').textContent = data ? data.result : 'не вышло';
  refresh();
}

let alarms = [];
const DAY_NAMES = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс'];

function formatDays(days) {
  const list = (days || []).slice().sort((a, b) => a - b);
  if (!list.length) return 'ежедневно';
  const key = list.join(',');
  if (key === '0,1,2,3,4') return 'будни';
  if (key === '5,6') return 'выходные';
  return list.map(d => DAY_NAMES[d]).join(', ');
}

async function loadAlarms() {
  const data = await api('alarms');
  if (!data) return;
  alarms = data.alarms || [];
  const box = document.getElementById('alarms_list');
  if (!box) return;
  if (!alarms.length) {
    box.innerHTML = '<div class="empty">Будильников нет — добавьте время и дни в форме ниже.</div>';
    return;
  }
  box.innerHTML = alarms.map(a => {
    const hh = String(a.hour).padStart(2, '0');
    const mm = String(a.minute).padStart(2, '0');
    const meta = `${esc(formatDays(a.days))} · ${esc(a.level)}${a.gentle ? ' · плавно' : ''}`;
    return `<div><span class="alarm-time">${hh}:${mm}</span>`
      + `<span class="alarm-meta">${meta}</span>`
      + `<button class="alt" onclick="toggleAlarm(${a.id}, ${!a.enabled})">${a.enabled ? 'Выкл' : 'Вкл'}</button>`
      + `<button class="red" onclick="deleteAlarm(${a.id})">Удалить</button></div>`;
  }).join('');
}

function setAlarmDays(days) {
  document.querySelectorAll('#alarm_days input').forEach(cb => {
    cb.checked = days.includes(Number(cb.value));
  });
}

async function addAlarm() {
  const t = (document.getElementById('alarm_time').value || '07:00').split(':');
  const days = [...document.querySelectorAll('#alarm_days input:checked')].map(cb => Number(cb.value));
  const res = await api('alarm', {
    action: 'add', hour: Number(t[0]), minute: Number(t[1]),
    level: document.getElementById('alarm_level').value, days,
    gentle: document.getElementById('alarm_gentle').checked, enabled: true,
  });
  if (res && res.alarm) {
    setAlarmDays([]);
    document.getElementById('alarm_gentle').checked = false;
    loadAlarms();
  }
}

async function toggleAlarm(id, enabled) {
  await api('alarm', {action: 'update', id, enabled});
  loadAlarms();
}

async function deleteAlarm(id) {
  if (!confirm('Удалить будильник?')) return;
  await api('alarm', {action: 'delete', id});
  loadAlarms();
}

async function loadMorningStations(selected) {
  const s = await api('status');
  const sel = document.getElementById('sc_m_station');
  if (!sel || !s) return;
  const names = (s.radio && s.radio.stations) || [];
  sel.innerHTML = '<option value="">текущая / первая</option>'
    + names.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
  sel.value = selected || '';
}

async function loadTelegram() {
  const d = await api('telegram');
  const state = document.getElementById('tg_state');
  if (!d || !state) return;
  const inp = document.getElementById('tg_token');
  if (inp) {
    inp.placeholder = d.has_token ? ('токен сохранён (' + d.masked + ')') : '123456:ABC…';
  }
  let text;
  if (!d.has_token) text = 'токен не задан';
  else {
    const who = d.username ? ' @' + d.username : '';
    text = d.chat_id ? ('чат ' + d.chat_id + ' подключён' + who) : ('токен сохранён' + who + ' — ожидаю /start в боте');
    if (!d.running && !d.last_error) text += ' · запуск…';
  }
  if (d.last_error) text += ' · ошибка: ' + d.last_error;
  state.textContent = text;
}

async function saveTelegram() {
  const value = val('tg_token').trim();
  if (!value) return;
  const res = await api('telegram', {token: value});
  if (res) { set('tg_token', ''); loadTelegram(); }
}

async function unbindTelegram() {
  await api('telegram', {action: 'unbind'});
  loadTelegram();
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
  box.innerHTML = timers || '<div class="empty">Активных таймеров нет — добавьте минуты и имя в форме ниже.</div>';

  const now = Date.now() / 1000;
  const items = (data.reminders || []).map(item => {
    const left = Math.max(0, Math.round(item.due - now));
    const minutes = Math.floor(left / 60);
    const seconds = String(left % 60).padStart(2, '0');
    return `<div class="row" style="align-items:center;margin:4px 0">`
      + `<span style="flex:1">${item.text} — через ${minutes}:${seconds}</span>`
      + `<button class="red" onclick="cancelReminder(${item.id})">Убрать</button></div>`;
  }).join('');
  rem.innerHTML = items || '<div class="empty">Напоминаний нет — добавьте текст и минуты в форме ниже.</div>';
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

if (!token) showLogin('Введите пароль панели.');
loadVoices().then(loadSettings);
loadDevice();
refresh();
loadTimers();
loadAlarms();
setInterval(refresh, 3000);
setInterval(loadDevice, 1000);
setInterval(loadTimers, 3000);
setInterval(loadAlarms, 5000);

const HW_LEN = 60;
const HW = {cpu: [], ram: [], temp: [], gpu: []};
const HW_RANGE = {cpu: [0, 100], ram: [0, 100], temp: [30, 85], gpu: [0, 700]};
const HW_COLOR = {cpu: '#2ec7a1', ram: '#2ec7a1', temp: '#2ec7a1', gpu: '#2ec7a1'};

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
  if (res.status === 401) { showLogin('Введите пароль панели.'); return; }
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

    def _png(self, path, cache="public, max-age=86400"):
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError:
            self._send(404, "not found", "text/plain")
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/healthz":
            snap = health.snapshot()
            self._json(snap, 200 if snap.get("ok") else 503)
            return
        if path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html")
            return
        if path == "/manifest.webmanifest":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            token = query.get("token", [""])[0]
            self._send(200, json.dumps(_manifest(token), ensure_ascii=False).encode("utf-8"),
                       "application/manifest+json")
            return
        if path == "/logo.png":
            self._png(os.path.join(BASE_DIR, "logo.png"), cache="no-cache")
            return
        if path.startswith("/icons/"):
            name = os.path.basename(path)
            if name in ("icon-192.png", "icon-512.png"):
                self._png(os.path.join(ICONS_DIR, name))
            else:
                self._send(404, "not found", "text/plain")
            return
        if not _authorized(self):
            self._send(401, "нужен пароль: ?token=...", "text/plain")
            return
        if path == "/api/status":
            self._json(_status())
            return
        if path == "/api/alarms":
            self._json({"alarms": alarm.load_alarms()})
            return
        if path == "/api/telegram":
            self._json(telegram_bot.status())
            return
        if path == "/api/radio/search":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            q = (query.get("q", [""])[0] or "").strip()
            try:
                stations = radio_catalog.search(q, limit=10) if q else []
            except Exception as e:
                self._json({"query": q, "stations": [], "error": str(e)})
                return
            self._json({"query": q, "stations": [
                {"name": s["name"], "tags": s.get("tags", ""), "country": s.get("country", "")}
                for s in stations
            ]})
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
                elif action == "prev":
                    name = radio_mod.player.prev_station()
                    self._json({"result": f"Станция: {name}" if name else "не вышло"})
                elif action == "catalog_play":
                    q = str(data.get("query", "")).strip()
                    try:
                        index = int(data.get("index") or 0)
                    except (TypeError, ValueError):
                        index = 0
                    results = radio_catalog.search(q, limit=8) if q else []
                    if not results or not (0 <= index < len(results)):
                        self._json({"result": "ничего не нашлось"})
                    else:
                        name = radio_mod.player.play_playlist(results, index)
                        self._json({"result": f"Включаю {name}" if name else "не вышло"})
                elif action == "favorite_add":
                    if not radio_mod.player.active():
                        self._json({"result": "сейчас ничего не играет"})
                    else:
                        name = radio_mod.player.add_favorite()
                        self._json({"result": f"В избранном: {name}" if name
                                    else "не получилось добавить"})
                elif action == "favorite_remove":
                    station = None
                    if "index" in data:
                        favs = radio_mod.player.favorites()
                        try:
                            idx = int(data.get("index"))
                            if 0 <= idx < len(favs):
                                station = favs[idx]
                        except (TypeError, ValueError):
                            pass
                    name = radio_mod.player.remove_favorite(station)
                    self._json({"result": f"Убрал из избранного: {name}" if name
                                else "в избранном этого нет"})
                elif action == "favorite_play":
                    try:
                        index = int(data.get("index"))
                    except (TypeError, ValueError):
                        index = None
                    name = radio_mod.player.play_favorite(index)
                    self._json({"result": f"Включаю {name}" if name else "в избранном пусто"})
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
                action = data.get("action")
                if action == "add":
                    try:
                        hour = int(data.get("hour", 7))
                        minute = int(data.get("minute", 0))
                    except (TypeError, ValueError):
                        self._json({"error": "нужно время"}, 400)
                        return
                    item = alarm.add_alarm(
                        hour, minute, data.get("level", "мягкий"),
                        days=data.get("days") or [], enabled=bool(data.get("enabled", True)),
                        sound=data.get("sound"), gentle=bool(data.get("gentle", False)),
                    )
                    self._json({"result": "добавлен", "alarm": item})
                    return
                if action == "update":
                    fields = {key: data.get(key) for key in
                              ("hour", "minute", "level", "sound", "enabled", "days", "gentle")
                              if key in data}
                    item = alarm.update_alarm(data.get("id"), **fields)
                    self._json({"result": "сохранён" if item else "не найден", "alarm": item})
                    return
                if action == "delete":
                    deleted = alarm.delete_alarm(data.get("id"))
                    self._json({"result": "удалён" if deleted else "не найден"})
                    return
                if action == "stop":
                    self._json({"result": alarm.stop_alarm()})
                    return
                current = alarm.load_alarm()
                self._json(alarm.save_alarm(
                    int(data.get("hour", current["hour"])),
                    int(data.get("minute", current["minute"])),
                    data.get("level", current.get("level", "средний")),
                    enabled=bool(data.get("enabled", True)),
                    sound=data.get("sound", current.get("sound")),
                ))
                return

            if path == "/api/telegram":
                if data.get("action") == "unbind":
                    telegram_bot.unbind_chat()
                else:
                    token_value = str(data.get("token", "")).strip()
                    if token_value:
                        telegram_bot.save_token(token_value)
                        telegram_bot.reset_session()
                self._json(telegram_bot.status())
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
