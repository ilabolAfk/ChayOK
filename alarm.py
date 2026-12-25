#!/usr/bin/env python3
"""
Модуль будильников для ЧайОК.
Несколько будильников, дни недели (0=пн … 6=вс, пусто = каждый день),
уровни «мягкий / средний / жёсткий», плавное пробуждение (тихо → громче).

Звук по умолчанию — sounds/melody1.mp3.
Проигрывание: pw-play → mpg123 → cvlc → ffplay (что есть в системе).
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime

import audio_guard
import esp_panel
import volume as volume_mod

try:
    import radio as radio_mod
except Exception:  # модуль радио может отсутствовать при отдельном запуске
    radio_mod = None

BASE_DIR = "/home/pi/ChayOK"
ALARM_FILE = os.path.join(BASE_DIR, "alarm.json")
SOUNDS_DIR = os.path.join(BASE_DIR, "sounds")

PIPER_PATH = "/home/pi/piper/piper"
PIPER_MODEL = "/home/pi/piper/ru_RU-ruslan-medium.onnx"

try:
    os.makedirs(SOUNDS_DIR, exist_ok=True)
except OSError:
    pass
os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())

DEFAULT_SOUND = "melody1.mp3"
REPEAT_INTERVAL = 300  # 5 минут между повторами
DAY_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]

LEVELS = {
    "мягкий": {
        "level": 1,
        "sound": DEFAULT_SOUND,
        "volume": 0.55,
        "voice": "Доброе утро! Пора вставать.",
        "label": "Мягкий",
    },
    "средний": {
        "level": 2,
        "sound": "melody2.mp3",
        "volume": 0.75,
        "voice": "Подъём! Хватит спать!",
        "label": "Средний",
    },
    "жёсткий": {
        "level": 3,
        "sound": "melody3.mp3",
        "volume": 0.95,
        "voice": "ПРОСНИСЬ! ВСТАВАЙ!",
        "label": "Жёсткий",
    },
}

alarm_stop = False
_ringing_id = None
_current_process = None
_process_lock = threading.Lock()
_write_lock = threading.Lock()


# ========================================
# НАСТРОЙКИ (несколько будильников)
# ========================================


def _normalize_days(days):
    result = []
    for day in days or []:
        try:
            value = int(day)
        except (TypeError, ValueError):
            continue
        if 0 <= value <= 6 and value not in result:
            result.append(value)
    return sorted(result)


def _normalize_alarm(item, index=0):
    level = item.get("level", "средний")
    if level not in LEVELS:
        level = "средний"
    try:
        hour = int(item.get("hour", 7)) % 24
    except (TypeError, ValueError):
        hour = 7
    try:
        minute = int(item.get("minute", 0)) % 60
    except (TypeError, ValueError):
        minute = 0
    try:
        alarm_id = int(item.get("id") or index + 1)
    except (TypeError, ValueError):
        alarm_id = index + 1
    return {
        "id": alarm_id,
        "hour": hour,
        "minute": minute,
        "level": level,
        "sound": item.get("sound") or LEVELS[level]["sound"],
        "enabled": bool(item.get("enabled", True)),
        "days": _normalize_days(item.get("days")),
        "gentle": bool(item.get("gentle", False)),
    }


def load_alarms():
    """Все будильники; старый одиночный alarm.json читается как один будильник."""
    try:
        with open(ALARM_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    if isinstance(data, dict) and isinstance(data.get("alarms"), list):
        raw = data["alarms"]
    elif isinstance(data, dict) and "hour" in data:
        raw = [data]
    else:
        raw = []
    alarms = []
    used_ids = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        alarm = _normalize_alarm(item, index)
        while alarm["id"] in used_ids:
            alarm["id"] += 1
        used_ids.add(alarm["id"])
        alarms.append(alarm)
    return alarms


def save_alarms(alarms):
    normalized = []
    used = set()
    for index, item in enumerate(alarms or []):
        if not isinstance(item, dict):
            continue
        alarm = _normalize_alarm(item, index)
        while alarm["id"] in used:
            alarm["id"] += 1
        used.add(alarm["id"])
        normalized.append(alarm)
    with _write_lock:
        tmp = ALARM_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"alarms": normalized}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, ALARM_FILE)
    return normalized


def _next_id(alarms):
    return max([alarm.get("id", 0) for alarm in alarms] + [0]) + 1


def load_alarm():
    """Совместимость: первый включённый (или первый) будильник."""
    alarms = load_alarms()
    enabled = [alarm for alarm in alarms if alarm.get("enabled")]
    chosen = enabled[0] if enabled else (alarms[0] if alarms else None)
    if chosen:
        data = dict(chosen)
        data["enabled"] = bool(chosen.get("enabled"))
        return data
    return {"enabled": False, "hour": 7, "minute": 0, "level": "мягкий",
            "sound": DEFAULT_SOUND, "days": [], "gentle": False, "id": 0}


def save_alarm(hour, minute, level="мягкий", enabled=True, sound=None):
    """Совместимость со старым API: правит первый будильник или создаёт его."""
    if level not in LEVELS:
        level = "средний"
    alarms = load_alarms()
    if alarms:
        target = alarms[0]
        target.update({
            "hour": int(hour), "minute": int(minute), "level": level,
            "sound": sound or LEVELS[level]["sound"], "enabled": bool(enabled),
        })
    else:
        alarms.append({
            "id": 1, "hour": int(hour), "minute": int(minute), "level": level,
            "sound": sound or LEVELS[level]["sound"], "enabled": bool(enabled),
            "days": [], "gentle": False,
        })
    saved = save_alarms(alarms)
    return saved[0]


def add_alarm(hour, minute, level="мягкий", days=None, enabled=True,
              sound=None, gentle=False):
    if level not in LEVELS:
        level = "средний"
    alarms = load_alarms()
    alarm = _normalize_alarm({
        "id": _next_id(alarms), "hour": int(hour), "minute": int(minute),
        "level": level, "sound": sound or LEVELS[level]["sound"],
        "enabled": bool(enabled), "days": _normalize_days(days),
        "gentle": bool(gentle),
    })
    alarms.append(alarm)
    save_alarms(alarms)
    return alarm


def update_alarm(alarm_id, **fields):
    alarms = load_alarms()
    target = next((alarm for alarm in alarms if alarm["id"] == int(alarm_id)), None)
    if target is None:
        return None
    for key in ("hour", "minute", "level", "sound", "enabled", "days", "gentle"):
        if key in fields and fields[key] is not None:
            target[key] = fields[key]
    if target.get("level") not in LEVELS:
        target["level"] = "средний"
    if fields.get("sound") is None and not target.get("sound"):
        target["sound"] = LEVELS[target["level"]]["sound"]
    save_alarms(alarms)
    return _normalize_alarm(target)


def delete_alarm(alarm_id):
    alarms = load_alarms()
    left = [alarm for alarm in alarms if alarm["id"] != int(alarm_id)]
    if len(left) == len(alarms):
        return False
    save_alarms(left)
    return True


def format_days(days):
    days = _normalize_days(days)
    if not days:
        return "ежедневно"
    if days == [0, 1, 2, 3, 4]:
        return "будни"
    if days == [5, 6]:
        return "выходные"
    return ", ".join(DAY_SHORT[day] for day in days)


def format_alarm(alarm):
    text = (f"{alarm['hour']:02d}:{alarm['minute']:02d} · {format_days(alarm.get('days'))} · "
            f"{alarm.get('level', 'средний')}")
    if alarm.get("gentle"):
        text += " · плавно"
    if not alarm.get("enabled", True):
        text += " · выкл"
    return text


def describe_alarms():
    alarms = load_alarms()
    if not alarms:
        return "Будильники не установлены"
    parts = [format_alarm(alarm) for alarm in alarms]
    return "Будильники: " + "; ".join(parts)


# ========================================
# ВОСПРОИЗВЕДЕНИЕ
# ========================================


def _player_commands(path, volume):
    """Порядок важен: pw-play играет на тот же sink, что и озвучка.

    ffplay идёт последним — на этой плате он через SDL цепляется за встроенную
    звуковуху (bcm2835) и висит без звука.
    """
    volume = max(0.0, min(1.0, float(volume)))
    commands = []
    if shutil.which("pw-play"):
        commands.append((["pw-play", f"--volume={volume:.2f}", path], {}))
    if shutil.which("mpg123"):
        commands.append((["mpg123", "-q", "-f", str(int(32768 * volume)), path], {}))
    if shutil.which("cvlc"):
        commands.append((["cvlc", "--play-and-exit", "--quiet", "--intf", "dummy", path], {}))
    if shutil.which("ffplay"):
        commands.append((
            ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet",
             "-volume", str(int(volume * 100)), path],
            {"SDL_AUDIODRIVER": "pulse"},
        ))
    return commands


def _spawn(path, volume):
    """Запускает первый рабочий плеер, возвращает процесс или None."""
    for cmd, extra_env in _player_commands(path, volume):
        env = dict(os.environ)
        env.update(extra_env)
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=env)
        except Exception:
            continue
        time.sleep(0.6)
        if proc.poll() is None or proc.returncode == 0:
            return proc
    print(f"Не удалось воспроизвести: {path}")
    return None


def _guard(proc):
    """Пока звук играет, микрофон глухой (ЧайОК не слышит сам себя)."""
    if proc is None:
        return
    audio_guard.audio_playing.set()

    def _watch():
        try:
            proc.wait()
        except Exception:
            pass
        finally:
            audio_guard.audio_playing.clear()

    threading.Thread(target=_watch, daemon=True).start()


def play_sound(sound_file, volume=0.75, wait=False):
    global _current_process
    sound_path = sound_file
    if not os.path.isabs(sound_path):
        sound_path = os.path.join(SOUNDS_DIR, sound_file)
    if not os.path.exists(sound_path):
        print(f"Файл не найден: {sound_path}")
        esp_panel.report(esp_panel.NODE_ALARM, esp_panel.STATE_NOT_FOUND)
        return False

    if volume_mod.system_controlled():
        level = max(0.0, min(1.0, float(volume)))
    else:
        level = max(0.0, min(1.0, float(volume) * volume_mod.load()))
    with _process_lock:
        _kill_process()
        _current_process = _spawn(sound_path, level)
        proc = _current_process
    if proc is None:
        esp_panel.report(esp_panel.NODE_ALARM, esp_panel.STATE_DEVICE)
        return False
    esp_panel.clear(esp_panel.NODE_ALARM)
    _guard(proc)
    if wait:
        try:
            proc.wait()
        except Exception:
            pass
    return True


def _kill_process():
    global _current_process
    proc = _current_process
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
    except Exception:
        pass
    _current_process = None


def speak(text, volume=0.9):
    """Озвучка фразы будильника (Piper, текст через stdin)."""
    global _current_process
    if not text or not os.path.exists(PIPER_PATH):
        return
    temp_file = None
    level = max(0.0, min(1.0, float(volume))) * max(0.0, min(1.0, volume_mod.load()))
    try:
        fd, temp_file = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        res = subprocess.run(
            [PIPER_PATH, "--model", PIPER_MODEL, "--output_file", temp_file,
             "--length_scale", "1.05", "--sentence_silence", "0.35"],
            input=text.encode("utf-8"),
            capture_output=True,
            timeout=60,
        )
        if res.returncode == 0:
            with _process_lock:
                _kill_process()
                _current_process = _spawn(temp_file, level)
                proc = _current_process
            if proc is not None:
                _guard(proc)
                try:
                    proc.wait(timeout=60)
                except Exception:
                    pass
            if proc is not None:
                try:
                    proc.wait(timeout=60)
                except Exception:
                    pass
    except Exception as e:
        print(f"Ошибка озвучки будильника: {e}")
    finally:
        if temp_file and os.path.exists(temp_file):
            try:
                os.unlink(temp_file)
            except Exception:
                pass


def stop_alarm(alarm_id=None):
    global alarm_stop, _ringing_id
    alarm_stop = True
    with _process_lock:
        _kill_process()
    target = alarm_id if alarm_id is not None else _ringing_id
    alarms = load_alarms()
    changed = False
    for alarm in alarms:
        if target is not None:
            if alarm["id"] == int(target) and alarm.get("enabled"):
                alarm["enabled"] = False
                changed = True
        elif alarm.get("enabled"):
            alarm["enabled"] = False
            changed = True
    if changed:
        save_alarms(alarms)
    _ringing_id = None
    print("Будильник остановлен")
    return "Будильник выключен"


# ========================================
# ЗВОНОК
# ========================================


def _gentle_factor(repeat_count):
    """Плавное пробуждение: с каждым повтором громче (0.35 → 1.0)."""
    return min(1.0, 0.35 + 0.15 * max(0, repeat_count - 1))


def alarm_loop(level, ui_callback=None, sound=None, gentle=False, alarm_id=None):
    global alarm_stop, _ringing_id
    alarm_stop = False
    _ringing_id = alarm_id

    config = LEVELS.get(level, LEVELS["средний"])
    sound = sound or config["sound"]
    volume = config["volume"]

    # будильник важнее музыки
    if radio_mod is not None:
        try:
            radio_mod.player.stop()
        except Exception:
            pass

    print(f"БУДИЛЬНИК: {config['label']}, звук {sound}" + (", плавный" if gentle else ""))

    if ui_callback:
        ui_callback(level, config["label"])

    repeat_count = 0
    try:
        while not alarm_stop:
            repeat_count += 1
            factor = _gentle_factor(repeat_count) if gentle else 1.0
            print(f"Повтор {repeat_count} (громкость {factor:.2f})")

            if level == "жёсткий" and repeat_count >= 3:
                for _ in range(20):
                    if alarm_stop:
                        break
                    play_sound("melody4.mp3", volume=1.0)
                    time.sleep(1)
                if not alarm_stop:
                    speak("ВСТАВАЙ НЕМЕДЛЕННО!", volume=0.95)
                    play_sound("melody3.mp3", volume=1.0)
            else:
                speak(config["voice"], volume=0.9 * factor)
                if alarm_stop:
                    break
                play_sound(sound, volume=volume * factor)

            for _ in range(REPEAT_INTERVAL):
                if alarm_stop:
                    break
                time.sleep(1)
    finally:
        if _ringing_id == alarm_id:
            _ringing_id = None
        print("Будильник остановлен")


# ========================================
# ПРОВЕРКА ВРЕМЕНИ
# ========================================


def due_alarms(alarms, now, fired):
    """Список будильников, которым пора звонить; ключи добавляются в fired."""
    due = []
    day_key = now.date().isoformat()
    for alarm in alarms:
        if not alarm.get("enabled"):
            continue
        if alarm.get("hour") != now.hour or alarm.get("minute") != now.minute:
            continue
        days = alarm.get("days") or []
        if days and now.weekday() not in days:
            continue
        key = (day_key, alarm["id"], alarm["hour"], alarm["minute"])
        if key in fired:
            continue
        fired.add(key)
        due.append(alarm)
    # чистим ключи прошлых дней
    stale = [key for key in fired if key[0] != day_key]
    for key in stale:
        fired.discard(key)
    return due


def alarm_checker(ui_callback=None):
    """Постоянный сторож: проверяет все будильники раз в 5 секунд."""
    fired = set()
    while True:
        try:
            now = datetime.now()
            for alarm in due_alarms(load_alarms(), now, fired):
                threading.Thread(
                    target=alarm_loop,
                    args=(alarm.get("level", "средний"), ui_callback,
                          alarm.get("sound"), alarm.get("gentle", False), alarm["id"]),
                    daemon=True,
                ).start()
        except Exception as exc:
            print(f"[alarm] ошибка проверки: {exc}")
        time.sleep(5)


# ========================================
# ГОЛОСОВЫЕ КОМАНДЫ
# ========================================

_WEEKDAY_STEMS = (
    (0, ("понедельник", "по понедельникам")),
    (1, ("вторник", "по вторникам")),
    (2, ("сред",)),
    (3, ("четверг",)),
    (4, ("пятниц",)),
    (5, ("суббот",)),
    (6, ("воскресень",)),
)


def _parse_days(command):
    if "будн" in command:
        return [0, 1, 2, 3, 4]
    if "выходн" in command:
        return [5, 6]
    days = []
    for code, stems in _WEEKDAY_STEMS:
        if any(stem in command for stem in stems):
            if code not in days:
                days.append(code)
    return sorted(days)


def process_alarm_command(command):
    command = command.lower().strip()
    if not any(trigger in command for trigger in ("будильник", "будил", "разбуди")) \
            and command not in ("стоп", "хватит"):
        return None

    if "удали" in command:
        numbers = re.findall(r"\d+", command)
        alarms = load_alarms()
        target = None
        if numbers:
            hour = int(numbers[0]) % 24
            minute = int(numbers[1]) % 60 if len(numbers) > 1 else 0
            target = next((alarm for alarm in alarms
                           if alarm["hour"] == hour and alarm["minute"] == minute), None)
        if target is None and len(alarms) == 1:
            target = alarms[0]
        if target is None:
            return "Не нашёл такой будильник"
        delete_alarm(target["id"])
        return f"Удалил будильник на {target['hour']:02d}:{target['minute']:02d}"

    if any(word in command for word in ("выключи", "отключи", "убери")) or command in ("стоп", "хватит"):
        return stop_alarm()

    if any(word in command for word in ("статус", "какие", "список", "когда")):
        return describe_alarms()

    numbers = re.findall(r"\d+", command)
    if not numbers:
        return "Скажи время, например: разбуди в 7 30 на будни"

    hour = int(numbers[0])
    minute = int(numbers[1]) if len(numbers) > 1 else 0

    # «без пяти семь», «половина седьмого» и т.п. не разбираем — только числа
    if "вечера" in command and hour < 12:
        hour += 12
    if hour < 12 and ("утра" in command) and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return "Некорректное время"

    level = "мягкий"
    for name in LEVELS:
        if name in command:
            level = name
            break

    sound = None
    match = re.search(r"мелоди\w*\s*(\d)", command)
    if match:
        candidate = f"melody{match.group(1)}.mp3"
        if os.path.exists(os.path.join(SOUNDS_DIR, candidate)):
            sound = candidate

    days = _parse_days(command)
    gentle = any(word in command for word in ("плавн", "плавно", "плавное"))
    data = add_alarm(hour, minute, level, days=days, enabled=True,
                     sound=sound, gentle=gentle)
    suffix = ", плавное пробуждение" if gentle else ""
    return (f"Будильник на {data['hour']:02d}:{data['minute']:02d}, "
            f"{format_days(days)}, уровень {level}, звук {data['sound']}{suffix}")