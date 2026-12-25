"""Telegram-бот ЧайОК: /status, /temp, /logs и пересылка уведомлений.

Токен — в secrets/telegram.txt (права 600), привязка чата — в
config.json (telegram.chat_id). Первый /start от любого чата привязывает
этот чат; остальные игнорируются.
"""

import json
import os
import re
import subprocess
import threading
import time

import requests

import alarm
import config
import health
import radio as radio_mod
import timer as timer_mod
import volume

BASE_DIR = "/home/pi/ChayOK"
API_BASE = "https://api.telegram.org/bot{token}/{method}"

_state = {
    "running": False,
    "username": "",
    "last_error": "",
    "last_poll": 0.0,
}
_offset = 0
_token_seen = None
_lock = threading.Lock()


def token_path():
    rel = config.get("telegram", "token_file", default="secrets/telegram.txt") or "secrets/telegram.txt"
    rel = str(rel)
    return rel if os.path.isabs(rel) else os.path.join(BASE_DIR, rel)


def load_token():
    try:
        with open(token_path(), "r", encoding="utf-8") as f:
            return re.sub(r"\s+", "", f.read())
    except OSError:
        return ""


def save_token(token):
    token = re.sub(r"\s+", "", str(token or ""))
    path = token_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(token)
        os.chmod(path, 0o600)
    except OSError as exc:
        _state["last_error"] = str(exc)
    return token


def masked_token(token):
    if not token:
        return ""
    if len(token) <= 12:
        return "••••"
    return token[:6] + "…" + token[-4:]


def get_chat_id():
    return str(config.get("telegram", "chat_id", default="") or "").strip()


def set_chat_id(chat_id):
    cfg = config.as_dict()
    cfg.setdefault("telegram", {})["chat_id"] = str(chat_id or "").strip()
    config.save(cfg)


def unbind_chat():
    set_chat_id("")


def reset_session():
    """Сбросить состояние после смены токена (вызывается из панели)."""
    global _token_seen, _offset
    _token_seen = None
    _offset = 0
    _state["username"] = ""
    _state["last_error"] = ""


def status():
    token = load_token()
    return {
        "has_token": bool(token),
        "masked": masked_token(token),
        "chat_id": get_chat_id(),
        "running": bool(_state["running"]),
        "username": _state["username"],
        "last_error": _state["last_error"],
        "last_poll": _state["last_poll"],
    }


def _post(token, method, payload=None, timeout=35):
    url = API_BASE.format(token=token, method=method)
    resp = requests.post(url, json=payload or {}, timeout=timeout)
    try:
        data = resp.json()
    except ValueError:
        raise RuntimeError(f"HTTP {resp.status_code}: не JSON")
    if not data.get("ok"):
        raise RuntimeError(str(data.get("description") or f"HTTP {resp.status_code}"))
    return data.get("result")


def _throttled():
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True,
                             text=True, timeout=2).stdout.strip()
        return out.split("=")[-1] if "=" in out else out
    except Exception:
        return ""


def _loadavg():
    try:
        return os.getloadavg()[0]
    except OSError:
        return None


def service_logs(lines=20):
    try:
        lines = max(1, min(int(lines), 80))
    except (TypeError, ValueError):
        lines = 20
    try:
        out = subprocess.run(
            ["journalctl", "-u", "chayok", "-n", str(lines), "--no-pager", "-o", "short-iso"],
            capture_output=True, text=True, timeout=6)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    try:
        with open(os.path.join(BASE_DIR, "log.txt"), "r", encoding="utf-8", errors="replace") as f:
            return "\n".join(f.read().splitlines()[-lines:]).strip()
    except OSError:
        return ""


def build_status_text():
    lines = []
    if radio_mod.player.active():
        lines.append(f"Радио: {radio_mod.player.station_name()}")
    else:
        lines.append("Радио: выключено")
    timer_text = timer_mod.describe() or ""
    lines.append("Таймер: " + (timer_text or "нет"))
    lines.append(f"Громкость: {volume.percent()}%")
    alarms = alarm.describe_alarms()
    lines.append(alarms)
    temp = health.read_temp()
    if temp is not None:
        lines.append(f"Температура: {temp} °C")
    return "\n".join(lines)


def build_temp_text():
    temp = health.read_temp()
    lines = []
    if temp is None:
        lines.append("Температура: недоступна")
    else:
        lines.append(f"Температура: {temp} °C")
    throttled = _throttled()
    if throttled:
        lines.append("Троттлинг: " + ("нет" if throttled == "0x0" else throttled))
    load = _loadavg()
    if load is not None:
        lines.append(f"Нагрузка: {load:.2f}")
    disk = health.disk_info()
    if disk:
        lines.append(f"Диск: занято {disk.get('disk_percent')}%, "
                     f"свободно {round(disk.get('disk_free_mb', 0) / 1024)} ГБ")
    uptime = health.uptime_seconds()
    if uptime:
        lines.append(f"Аптайм: {int(uptime // 3600)} ч {int(uptime % 3600 // 60)} мин")
    return "\n".join(lines)


def build_logs_text(lines=None):
    if lines is None:
        lines = int(config.get("telegram", "log_lines", default=20) or 20)
    text = service_logs(lines)
    if not text:
        return "Журнал пуст или недоступен."
    if len(text) > 3900:
        text = text[-3900:]
    return "Последние строки журнала:\n" + text


def help_text():
    return ("ЧайОК на связи.\n"
            "Команды:\n"
            "/status — радио, таймер, будильники, температура\n"
            "/temp — температура, нагрузка и диск Pi\n"
            "/logs — последние строки журнала\n"
            "/help — эта справка")


def handle_command(text):
    text = (text or "").strip()
    low = text.lower()
    parts = low.split(maxsplit=1)
    cmd = parts[0].split("@")[0] if parts else ""
    arg = parts[1].strip() if len(parts) > 1 else ""
    if cmd in ("/start", "/help") or low in ("помощь", "help"):
        return help_text()
    if cmd == "/status" or low == "статус":
        return build_status_text()
    if cmd == "/temp" or low.startswith("температура"):
        return build_temp_text()
    if cmd == "/logs" or low.startswith("логи") or low == "журнал":
        match = re.search(r"\d+", arg or text)
        lines = int(match.group(0)) if match else None
        return build_logs_text(lines)
    return "Не знаю такую команду.\n\n" + help_text()


def handle_update(update):
    """Обрабатывает одно обновление; возвращает (chat_id, текст) или None."""
    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    chat_id = str(chat.get("id", "")).strip()
    text = message.get("text", "")
    if not chat_id or not text:
        return None
    bound = get_chat_id()
    if not bound:
        set_chat_id(chat_id)
        return chat_id, "Чат привязан к ЧайОК.\n\n" + help_text()
    if chat_id != bound:
        return None
    return chat_id, handle_command(text)


def send_message(chat_id, text, token=None):
    """Отправляет текст (длинный режет на части до 4000 символов)."""
    token = token or load_token()
    if not token or not chat_id:
        return False
    text = str(text or "")
    chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
    for chunk in chunks:
        _post(token, "sendMessage", {"chat_id": chat_id, "text": chunk,
                                     "disable_web_page_preview": True}, timeout=15)
    return True


def notify_text(subject, body=""):
    """Пересылка уведомлений из notifier в привязанный чат."""
    if not config.get("telegram", "enabled", default=True):
        return False
    chat_id = get_chat_id()
    if not chat_id:
        return False
    token = load_token()
    if not token:
        return False
    message = str(subject or "").strip()
    body = str(body or "").strip()
    if body:
        message += "\n\n" + body
    try:
        return send_message(chat_id, message, token)
    except Exception as exc:
        _state["last_error"] = str(exc)
        return False


def poll_once(token):
    global _offset
    timeout = int(config.get("telegram", "poll_timeout", default=25) or 25)
    payload = {"timeout": timeout}
    if _offset:
        payload["offset"] = _offset + 1
    url = API_BASE.format(token=token, method="getUpdates")
    resp = requests.post(url, json=payload, timeout=timeout + 10)
    try:
        data = resp.json()
    except ValueError:
        raise RuntimeError(f"HTTP {resp.status_code}: не JSON")
    if not data.get("ok"):
        raise RuntimeError(str(data.get("description") or f"HTTP {resp.status_code}"))
    for update in data.get("result", []) or []:
        try:
            _offset = max(_offset, int(update.get("update_id", 0)))
        except (TypeError, ValueError):
            pass
        handled = handle_update(update)
        if handled:
            chat_id, reply = handled
            try:
                send_message(chat_id, reply, token)
            except Exception as exc:
                _state["last_error"] = str(exc)
    _state["last_poll"] = time.time()
    _state["last_error"] = ""


def _loop():
    global _token_seen, _offset
    delay = 2.0
    while True:
        if not config.get("telegram", "enabled", default=True):
            _state["running"] = False
            time.sleep(10)
            continue
        token = load_token()
        if not token:
            _state["running"] = False
            _state["last_error"] = ""
            time.sleep(5)
            continue
        if token != _token_seen:
            _token_seen = token
            _offset = 0
            _state["username"] = ""
            try:
                me = _post(token, "getMe", {}, timeout=10) or {}
                _state["username"] = str(me.get("username") or "")
            except Exception as exc:
                _state["last_error"] = str(exc)
        _state["running"] = True
        try:
            poll_once(token)
            delay = 2.0
        except Exception as exc:
            _state["last_error"] = str(exc)
            delay = min(30.0, max(5.0, delay * 2))
            time.sleep(delay)
            continue


def start():
    threading.Thread(target=_loop, daemon=True).start()