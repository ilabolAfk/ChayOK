#!/usr/bin/env python3
"""
ЧайОК — версия 2 (Pi 4, Bonsai 1.7B через llama.cpp)
Потоковая генерация, озвучка по предложениям, анекдоты и радио
"""

import datetime
import glob
import hashlib
import json
import math
import os
import queue
import random
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from array import array

import pygame
import requests
import vosk

try:
    import tkinter as tk
    from tkinter import scrolledtext, ttk
    HAS_TK = True
except ImportError:
    HAS_TK = False

try:
    import smbus2
    HAS_SMBUS = True
except ImportError:
    HAS_SMBUS = False

import alarm
import addition
import calc
import quick
import audio_guard
import notifier
import health
import radio as radio_mod
import radio_catalog
import scenarios
import timer as timer_mod
import reminders
import volume
import watchdog
import config
import webpanel
import esp_panel
import speech_cache
import speech_split
import wallpapers as wallpapers_mod
import llm_providers
import telegram_bot
import qr_utils

# ========================================
# НАСТРОЙКИ (читаются из config.json)
# ========================================

WAKE_WORDS = config.get("voice_input", "wake_words", default=["чайок"])
# Vosk слышит «ЧайОК» по-разному: «чи йоко», «чай о», «чаёк». Сравниваем без пробелов.
WAKE_COMPACT = [word.replace(" ", "").replace("ё", "е") for word in WAKE_WORDS]
WAKE_COMPACT += ["йоко", "йок", "чайко", "чийок"]
VOICE_REPLACEMENTS = config.get("voice", "replace", default={})
PROTEIN_HINTS = ("аминокислот", "полимер", "клетк", "мышц", "хрящ",
                 "углевод", "нуклеин", "фермент", "протеин")
COMMAND_SILENCE = float(config.get("voice_input", "command_silence", default=2.5))
# если распознанный текст не меняется столько секунд — заканчиваем фразу раньше
EARLY_ENDPOINT = float(config.get("voice_input", "early_endpoint", default=1.2))
EARLY_ENDPOINT_MIN_WORDS = int(config.get("voice_input", "early_endpoint_words", default=2))
# фоновый шум не должен держать «слушаю»: затишье в микрофоне тоже заканчивает фразу
SILENCE_LEVEL = float(config.get("voice_input", "silence_level", default=0.03))
SILENCE_SECONDS = float(config.get("voice_input", "silence_seconds", default=1.0))
MAX_LISTEN_SECONDS = float(config.get("voice_input", "max_listen_seconds", default=12.0))
HISTORY_LIMIT = int(config.get("llm", "history_limit", default=4))
FOLLOWUP_SECONDS = float(config.get("voice_input", "followup_seconds", default=5))

BASE_DIR = "/home/pi"
PROJECT_DIR = os.path.join(BASE_DIR, "ChayOK")
SOUNDS_DIR = os.path.join(PROJECT_DIR, "sounds")
ACTIVATION_SOUND = os.path.join(SOUNDS_DIR, "activation.wav")
THINKING_SOUND = os.path.join(SOUNDS_DIR, "thinking.wav")
RELOAD_FLAG = "/tmp/chayok_reload"
_web_address_cache = None


def get_web_address():
    """IP и порт веб-панели для подписи на экране."""
    global _web_address_cache
    if _web_address_cache is None:
        host = "127.0.0.1"
        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            probe.settimeout(0.2)
            probe.connect(("8.8.8.8", 80))
            host = probe.getsockname()[0]
            probe.close()
        except Exception:
            pass
        port = int(config.get("web", "port", default=8000))
        _web_address_cache = f"{host}:{port}"
    return _web_address_cache


def get_panel_url():
    """Полная ссылка на панель с токеном — для QR-кода."""
    password = str(config.get("web", "password", default="") or "")
    return qr_utils.panel_url(get_web_address(), password)

VOSK_MODEL_PATH = os.path.join(PROJECT_DIR, "vosk-model")
PIPER_PATH = config.get("voice", "piper", default=os.path.join(BASE_DIR, "piper/piper"))
PIPER_MODEL = config.get("voice", "model",
                         default=os.path.join(BASE_DIR, "piper/ru_RU-ruslan-medium.onnx"))
PIPER_LENGTH_SCALE = str(config.get("voice", "length_scale", default=1.05))
PIPER_SENTENCE_SILENCE = str(config.get("voice", "sentence_silence", default=0.35))
PHRASES_DIR = os.path.join(PROJECT_DIR, "phrases")
PHRASES_LIMIT = 600

# --- LLM: список провайдеров по порядку, первый доступный и отвечает ---
LLM_BACKEND = str(config.get("llm", "backend", default="") or "").strip()
LLM_PROVIDERS = llm_providers.order_providers(
    config.get("llm", "providers", default=[{
        "id": "local",
        "kind": "completion",
        "url": "http://127.0.0.1:8080/completion",
        "name": "Bonsai (Pi, llama.cpp)",
        "max_tokens": 160,
    }]),
    LLM_BACKEND)
LLM_TIMEOUT = (int(config.get("llm", "timeout_connect", default=5)),
               int(config.get("llm", "timeout_read", default=180)))
LLM_SYSTEM_PROMPT = config.get("llm", "system_prompt", default="Ты — ЧайОК.")
MAX_SENTENCES = max(1, int(config.get("llm", "max_sentences", default=2)))
# длинную фразу рвём по запятой, чтобы озвучка началась раньше
SOFT_SPLIT_CHARS = int(config.get("llm", "soft_split_chars", default=70))
SOFT_MIN_CHARS = int(config.get("llm", "soft_min_chars", default=25))

CITY = config.get("weather", "city", default="Москва")

AUDIO_RATE = int(config.get("audio", "rate", default=16000))   # Vosk обучен на 16 кГц
AUDIO_CHANNELS = int(config.get("audio", "channels", default=1))
AUDIO_CHUNK = int(config.get("audio", "chunk", default=4000))
MIC_GAIN = float(config.get("audio", "gain", default=1.0))
AGC_TARGET = float(config.get("audio", "agc_target", default=20000))
AGC_MAX = float(config.get("audio", "agc_max", default=6.0))
NOISE_GATE = int(config.get("audio", "noise_gate", default=200))
MIC_DEBUG_FLAG = "/tmp/chayok_micdebug"

MIC_DEVICE = os.environ.get("CHAYOK_MIC") or config.get("audio", "mic_device", default="")
SPK_DEVICE = os.environ.get("CHAYOK_SPK") or config.get("audio", "spk_device", default="")

SCREEN_WIDTH = int(config.get("screen", "width", default=800))
SCREEN_HEIGHT = int(config.get("screen", "height", default=480))


def _find_backlight():
    for path in glob.glob("/sys/class/backlight/*/brightness"):
        return path
    return None


BRIGHTNESS_FILE = _find_backlight()


def _read_brightness(fallback=0):
    if not BRIGHTNESS_FILE:
        return fallback
    try:
        with open(BRIGHTNESS_FILE) as handle:
            return int(handle.read().strip())
    except Exception:
        return fallback


def _max_brightness(fallback=255):
    """Полная яркость панели — а не та, что осталась от притухания."""
    if not BRIGHTNESS_FILE:
        return fallback
    try:
        with open(BRIGHTNESS_FILE.replace("brightness", "max_brightness")) as handle:
            return int(handle.read().strip())
    except Exception:
        return fallback


def set_backlight(value):
    """Меняет яркость DSI-панели: 0 — темно, max_brightness — полная."""
    if not BRIGHTNESS_FILE:
        return
    try:
        with open(BRIGHTNESS_FILE, "w") as handle:
            handle.write(str(int(value)))
    except Exception as exc:
        print(f"[backlight] {exc}", file=sys.stderr)


alarm_pending = None
is_generating = False
audio_lock = threading.Lock()
dialogue_history = []      # последние реплики для контекста
followup_until = 0.0       # до этого времени слушаем без слова-активатора
pending_followup = False   # открыть окно, как только закончим говорить

# PipeWire в пользовательской сессии — без этого pw-play не находит сокет
if "XDG_RUNTIME_DIR" not in os.environ:
    os.environ["XDG_RUNTIME_DIR"] = "/run/user/%d" % os.getuid()

# ========================================
# ЦВЕТА
# ========================================

COLORS = {
    "bg": (10, 12, 20),
    "primary": (0, 180, 255),
    "secondary": (0, 220, 180),
    "accent": (255, 200, 50),
    "salad": (120, 255, 120),
    "text": (200, 210, 230),
    "text_dim": (100, 120, 150),
    "card_bg": (20, 30, 45),
    "border": (0, 150, 200),
    "error": (255, 100, 100),
    "button": (0, 120, 200),
    "button_hover": (0, 150, 240),
}

ACCENT_DEFAULT = "#00B4FF"
ACCENT_PALETTE = (
    ("Голубой", "#00B4FF", (0, 180, 255)),
    ("Фиолетовый", "#A78BFA", (167, 139, 250)),
    ("Зелёный", "#34D399", (52, 211, 153)),
    ("Оранжевый", "#F59E0B", (245, 158, 11)),
    ("Розовый", "#FB7185", (251, 113, 133)),
)


def _hex_rgb(value, fallback=(0, 180, 255)):
    try:
        value = str(value).lstrip("#")
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return fallback


def _shade(rgb, factor):
    return tuple(max(0, min(255, int(round(channel * factor)))) for channel in rgb)


def _apply_button_colors(rgb):
    COLORS["button"] = _shade(rgb, 0.8)
    COLORS["button_hover"] = _shade(rgb, 0.9)


ACCENT_CURRENT = str(config.get("ui", "accent", default=ACCENT_DEFAULT))
COLORS["primary"] = _hex_rgb(ACCENT_CURRENT)
COLORS["border"] = COLORS["primary"]
_apply_button_colors(COLORS["primary"])


def apply_accent(value):
    """Меняет акцентный цвет интерфейса и запоминает выбор."""
    global ACCENT_CURRENT
    ACCENT_CURRENT = str(value)
    rgb = _hex_rgb(ACCENT_CURRENT)
    COLORS["primary"] = rgb
    COLORS["border"] = rgb
    _apply_button_colors(rgb)

# ========================================
# ЭКРАН
# ========================================

os.environ.setdefault("SDL_VIDEO_WINDOW_POS", "0,0")
# звук выводят pw-play/aplay, микшер pygame не нужен — иначе он засоряет лог underrun'ами
os.environ["SDL_AUDIODRIVER"] = "dummy"
pygame.init()
pygame.mixer.quit()
screen = pygame.display.set_mode((SCREEN_WIDTH, SCREEN_HEIGHT), pygame.NOFRAME)
pygame.display.set_caption("ChayOK")

FONT_DIRS = [
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/truetype/liberation",
    "/usr/share/fonts/truetype/noto",
    "/usr/share/fonts/truetype",
]


def load_font(size, bold=False):
    names = (
        ["DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "NotoSans-Bold.ttf"]
        if bold
        else ["DejaVuSans.ttf", "LiberationSans-Regular.ttf", "NotoSans-Regular.ttf"]
    )
    for directory in FONT_DIRS:
        for name in names:
            path = os.path.join(directory, name)
            if os.path.exists(path):
                try:
                    return pygame.font.Font(path, size)
                except Exception:
                    pass
    return pygame.font.Font(None, size)


font_title = load_font(52, bold=True)
font_status = load_font(32)
font_clock = load_font(40, bold=True)
font_text = load_font(24)
font_small = load_font(18)
font_tiny = load_font(14)
font_button = load_font(16)
font_idle_clock = load_font(150, bold=True)
font_idle_date = load_font(30)
font_idle_hint = load_font(18)

IDLE_AFTER = float(config.get("screen", "idle_after", default=30))

WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня",
          "июля", "августа", "сентября", "октября", "ноября", "декабря"]

_alarm_cache = {"ts": 0.0, "data": None}


def cached_alarm():
    """Настройки будильника с кэшем на 2 с — чтобы не читать файл каждый кадр."""
    now = time.time()
    if _alarm_cache["data"] is None or now - _alarm_cache["ts"] > 2:
        _alarm_cache["data"] = alarm.load_alarm()
        _alarm_cache["ts"] = now
    return _alarm_cache["data"]

# ========================================
# ВСПОМОГАТЕЛЬНЫЕ
# ========================================


def draw_rounded_rect(surface, color, rect, radius=6, border_width=0, border_color=None):
    x, y, w, h = rect
    if w <= 0 or h <= 0:
        return
    radius = max(0, min(radius, w // 2, h // 2))
    pygame.draw.rect(surface, color, (x + radius, y, w - radius * 2, h))
    pygame.draw.rect(surface, color, (x, y + radius, w, h - radius * 2))
    for cx, cy in [
        (x + radius, y + radius),
        (x + w - radius, y + radius),
        (x + radius, y + h - radius),
        (x + w - radius, y + h - radius),
    ]:
        pygame.draw.circle(surface, color, (cx, cy), radius)
    if border_width > 0 and border_color:
        pygame.draw.rect(surface, border_color, (x, y, w, h), border_width, border_radius=radius)


_qr_cache = {}


def _qr_surface(text, size):
    """QR-картинка (pygame.Surface) на светлом фоне для сканирования камерой."""
    key = (text, int(size))
    if key in _qr_cache:
        return _qr_cache[key]
    matrix = qr_utils.qr_matrix(text)
    if not matrix:
        return None
    rows = len(matrix)
    cols = max((len(row) for row in matrix), default=0)
    if not rows or not cols:
        return None
    box = max(1, int(size) // max(rows, cols))
    side = box * max(rows, cols)
    surface = pygame.Surface((side, side), pygame.SRCALPHA)
    surface.fill((244, 249, 247))
    dark = (8, 16, 20)
    for y, row in enumerate(matrix):
        for x, cell in enumerate(row):
            if cell:
                surface.fill(dark, pygame.Rect(x * box, y * box, box, box))
    _qr_cache[key] = surface
    return surface


def draw_gear(surface, center, radius, color):
    """Шестерёнка без текста — кнопка настроек."""
    cx, cy = center
    inner = max(4, radius - 4)
    for index in range(8):
        angle = index * math.pi / 4
        x1 = cx + math.cos(angle) * (inner + 1)
        y1 = cy + math.sin(angle) * (inner + 1)
        x2 = cx + math.cos(angle) * (radius + 3)
        y2 = cy + math.sin(angle) * (radius + 3)
        pygame.draw.line(surface, color, (x1, y1), (x2, y2), 4)
    pygame.draw.circle(surface, color, (cx, cy), inner, 3)
    pygame.draw.circle(surface, color, (cx, cy), 3)


SETTINGS_ICON_PATH = os.path.join(PROJECT_DIR, "settings-icon.png")
SETTINGS_ICON_SIZE = 32
_settings_icon = None
_settings_icon_failed = False


def get_settings_icon():
    global _settings_icon, _settings_icon_failed
    if _settings_icon is not None:
        return _settings_icon
    if _settings_icon_failed:
        return None
    try:
        icon = pygame.image.load(SETTINGS_ICON_PATH).convert_alpha()
        _settings_icon = pygame.transform.smoothscale(icon, (SETTINGS_ICON_SIZE, SETTINGS_ICON_SIZE))
    except Exception as exc:
        print(f"[ui] иконка настроек недоступна: {exc}", file=sys.stderr)
        _settings_icon_failed = True
        return None
    return _settings_icon


BUTTON_ICON_FILES = {
    "привет": "button-hello.png",
    "погода": "button-weather.png",
    "прогноз на неделю": "button-forecast.png",
    "__radio__": "button-radio.png",
    "__alarm_editor__": "button-alarm.png",
    "__shutdown__": "button-power.png",
}
BUTTON_ICON_SIZE = 34
_button_icons = {}


def get_button_icon(command):
    filename = BUTTON_ICON_FILES.get(command)
    if not filename:
        return None
    if command in _button_icons:
        return _button_icons[command]
    try:
        icon = pygame.image.load(os.path.join(PROJECT_DIR, filename)).convert_alpha()
        icon = pygame.transform.smoothscale(icon, (BUTTON_ICON_SIZE, BUTTON_ICON_SIZE))
    except Exception as exc:
        print(f"[ui] иконка {filename} недоступна: {exc}", file=sys.stderr)
        icon = None
    _button_icons[command] = icon
    return icon


def draw_glow_line(surface, color, start, end, width=2):
    pygame.draw.line(surface, (color[0] // 2, color[1] // 2, color[2] // 2), start, end, width + 4)
    pygame.draw.line(surface, color, start, end, width)


# ========================================
# РРљРћРќРљР ПОГОДЫ (векторно, без картинок)
# ========================================

ICON_SUN = (255, 205, 60)
ICON_CLOUD = (232, 238, 248)
ICON_CLOUD_DARK = (198, 210, 228)
ICON_RAIN = (120, 195, 255)
ICON_SNOW = (225, 245, 255)
ICON_BOLT = (255, 210, 70)


def draw_radio_waves(surface, rect, phase, energy=None):
    """Три бегущие синусоиды — волны вместо столбиков."""
    energy = volume.load() if energy is None else energy
    layers = (
        ((255, 168, 64), 0.55, 1.0),
        ((255, 104, 32), 0.38, 1.6),
        ((255, 214, 130), 0.26, 2.4),
    )
    for color, amplitude_ratio, speed in layers:
        amplitude = rect.height * amplitude_ratio * (0.75 + 0.25 * energy)
        points = []
        for x in range(rect.left, rect.right + 1, 6):
            t = (x - rect.left) / max(1, rect.width)
            y = rect.centery + math.sin(t * 6.28318 * 1.5 + phase * speed) * amplitude
            points.append((x, y))
        pygame.draw.lines(surface, color, False, points, 2)


HOLIDAY_COLORS = ((255, 92, 92), (255, 200, 80), (120, 255, 160),
                  (110, 190, 255), (225, 140, 255))
HOLIDAY_ORNAMENTS = ((232, 44, 54), (255, 204, 72), (70, 140, 255),
                     (245, 245, 250), (60, 200, 160))


def holiday_mode(now=None):
    """Новогоднее оформление: с 1 декабря по 5 января.

    screen.holiday: "auto" (по календарю), "on" (всегда), "off" (выключено).
    Переменная окружения CHAYOK_HOLIDAY=1 включает принудительно.
    """
    if os.environ.get("CHAYOK_HOLIDAY") == "1":
        return True
    setting = str(config.get("screen", "holiday", default="auto") or "auto").strip().lower()
    if setting == "on":
        return True
    if setting == "off":
        return False
    now = now or datetime.datetime.now()
    return now.month == 12 or (now.month == 1 and now.day <= 5)


def _wire_y(x):
    """Высота провода гирлянды в точке x (три провисания по ширине экрана)."""
    t = x / float(SCREEN_WIDTH)
    return 12.0 + 10.0 * math.sin(t * math.pi * 3.0) + 2.0 * math.sin(t * math.pi * 7.0)


def _holiday_garland_geometry():
    """Постоянная геометрия гирлянды: провод, лампочки и шары на нитях.

    Считается один раз: на каждый кадр остаётся только рисование.
    """
    global _GARLAND_CACHE
    if _GARLAND_CACHE is not None:
        return _GARLAND_CACHE
    points = [(x, int(round(_wire_y(x)))) for x in range(0, SCREEN_WIDTH + 1, 8)]
    lamps = []
    for index, x in enumerate(range(14, SCREEN_WIDTH - 8, 26)):
        lamps.append((x, int(round(_wire_y(x))), index % len(HOLIDAY_COLORS), index * 0.9))
    balls = []
    ball_specs = ((64, 11, 30), (300, 13, 38), (470, 10, 28), (610, 12, 36), (742, 11, 30))
    for index, (x, radius, string_len) in enumerate(ball_specs):
        color = HOLIDAY_ORNAMENTS[index % len(HOLIDAY_ORNAMENTS)]
        balls.append((x, int(round(_wire_y(x))), radius, string_len, color, index * 0.7))
    _GARLAND_CACHE = (points, lamps, balls)
    return _GARLAND_CACHE


_GARLAND_CACHE = None
_SNOW_CACHE = None
_SNOW_LAYER = None


def draw_garland_lights(surface, seconds):
    """Провод и мигающие лампочки по верхнему краю."""
    points, lamps, _balls = _holiday_garland_geometry()
    pygame.draw.lines(surface, (8, 10, 12), False, points, 4)
    pygame.draw.lines(surface, (30, 36, 40), False, points, 2)
    for x, y, color_idx, phase in lamps:
        color = HOLIDAY_COLORS[color_idx]
        twinkle = 0.5 + 0.5 * math.sin(seconds * 2.2 + phase)
        core = tuple(int(c * (0.35 + 0.65 * twinkle)) for c in color)
        glow = tuple(int(c * (0.14 + 0.26 * twinkle)) for c in color)
        pygame.draw.circle(surface, glow, (x, y), 6)
        pygame.draw.circle(surface, core, (x, y), 3)
        pygame.draw.circle(surface, (255, 255, 255), (x, y), 1)


def _draw_ornament(surface, center, radius, color):
    x, y = center
    pygame.draw.circle(surface, (10, 12, 16), (x, y + 2), radius + 3)
    pygame.draw.circle(surface, tuple(int(c * 0.5) for c in color), (x, y), radius)
    pygame.draw.circle(surface, color, (x - 1, y - 1), radius - 1)
    pygame.draw.ellipse(surface, tuple(min(255, int(c + 80)) for c in color),
                        (x - radius * 0.6, y - radius * 0.75, radius * 0.9, radius * 0.5))
    pygame.draw.circle(surface, (255, 255, 255),
                       (x - int(radius * 0.35), y - int(radius * 0.42)),
                       max(1, int(radius * 0.16)))


def draw_garland_ornaments(surface, seconds):
    """Новогодние шары на нитях под проводом: блик, тень и лёгкое покачивание."""
    _points, _lamps, balls = _holiday_garland_geometry()
    for x, wire_y, radius, string_len, color, phase in balls:
        swing = 2.0 * math.sin(seconds * 1.1 + phase)
        cx = int(x + swing)
        cy = int(wire_y + string_len + radius)
        pygame.draw.line(surface, (180, 190, 200), (x, wire_y),
                         (cx, cy - radius + 1), 1)
        pygame.draw.circle(surface, (214, 174, 78), (cx, cy - radius), 3)
        _draw_ornament(surface, (cx, cy), radius, color)


def _snow_specs():
    """Постоянные хлопья: (x, скорость, фаза, размер, крупное ли)."""
    global _SNOW_CACHE
    if _SNOW_CACHE is not None:
        return _SNOW_CACHE
    rng = random.Random(20251225)
    specs = []
    for _ in range(64):
        specs.append((rng.uniform(0, SCREEN_WIDTH), rng.uniform(10, 30),
                      rng.uniform(0, 6.28), rng.choice((1, 1, 2)), False))
    for _ in range(22):
        specs.append((rng.uniform(0, SCREEN_WIDTH), rng.uniform(30, 55),
                      rng.uniform(0, 6.28), rng.choice((2, 2, 3)), True))
    _SNOW_CACHE = specs
    return specs


def draw_snow(surface, seconds):
    """Падающий снег: позиции считаются от времени, поэтому не зависят от FPS."""
    global _SNOW_LAYER
    if _SNOW_LAYER is None:
        _SNOW_LAYER = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT), pygame.SRCALPHA)
    layer = _SNOW_LAYER
    layer.fill((0, 0, 0, 0))
    span = SCREEN_HEIGHT + 24.0
    for index, (x, speed, phase, size, big) in enumerate(_snow_specs()):
        y = (index * 37.0 + speed * seconds) % span - 12.0
        px = int((x + 6.0 * math.sin(phase + seconds * 0.8)) % SCREEN_WIDTH)
        alpha = 200 if big else 120
        pygame.draw.circle(layer, (255, 255, 255, alpha), (px, int(y)), size)
    surface.blit(layer, (0, 0))


def draw_garland(surface, seconds):
    """Новогоднее оформление: снег по фону, гирлянда с шарами сверху."""
    draw_snow(surface, seconds)
    draw_garland_lights(surface, seconds)
    draw_garland_ornaments(surface, seconds)


def weather_icon_kind(code):
    code = int(code)
    if code in (0, 1):
        return "sun"
    if code == 2:
        return "partly"
    if code == 3:
        return "cloud"
    if code in (45, 48):
        return "fog"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if code >= 95:
        return "thunder"
    return "cloud"


def _icon_sun(surface, center, radius):
    pygame.draw.circle(surface, ICON_SUN, center, radius)
    for angle in range(0, 360, 45):
        rad = math.radians(angle)
        start = (center[0] + math.cos(rad) * (radius + 4), center[1] + math.sin(rad) * (radius + 4))
        end = (center[0] + math.cos(rad) * (radius + 9), center[1] + math.sin(rad) * (radius + 9))
        pygame.draw.line(surface, ICON_SUN, start, end, 2)


def _icon_cloud(surface, x, y, width, color=ICON_CLOUD):
    pygame.draw.circle(surface, color, (int(x + width * 0.30), int(y + width * 0.34)), int(width * 0.21))
    pygame.draw.circle(surface, color, (int(x + width * 0.54), int(y + width * 0.25)), int(width * 0.26))
    pygame.draw.circle(surface, color, (int(x + width * 0.76), int(y + width * 0.37)), int(width * 0.18))
    pygame.draw.rect(surface, color,
                     (int(x + width * 0.16), int(y + width * 0.35),
                      int(width * 0.68), int(width * 0.26)),
                     border_radius=int(width * 0.12))


def draw_weather_icon(surface, kind, rect):
    x, y, w, h = rect
    if kind == "sun":
        _icon_sun(surface, (x + w // 2, y + h // 2), max(4, int(w * 0.20)))
    elif kind == "partly":
        _icon_sun(surface, (x + int(w * 0.30), y + int(h * 0.28)), max(3, int(w * 0.12)))
        _icon_cloud(surface, x + int(w * 0.18), y + int(h * 0.34), int(w * 0.78))
    elif kind == "fog":
        for index, dy in enumerate((0.30, 0.48, 0.66)):
            width = int(w * (0.80 if index != 1 else 0.62))
            pygame.draw.rect(surface, ICON_CLOUD, (x + 2, y + int(h * dy), width, 5), border_radius=3)
    elif kind == "rain":
        _icon_cloud(surface, x, y, w)
        for index in range(3):
            sx = x + int(w * (0.36 + index * 0.14))
            pygame.draw.line(surface, ICON_RAIN, (sx, y + int(h * 0.70)),
                             (sx - 4, y + int(h * 0.90)), 3)
    elif kind == "snow":
        _icon_cloud(surface, x, y, w)
        for index in range(3):
            cx = x + int(w * (0.34 + index * 0.16))
            cy = y + int(h * 0.82)
            for angle in (0, 60, 120):
                rad = math.radians(angle)
                dx, dy = math.cos(rad) * 5, math.sin(rad) * 5
                pygame.draw.line(surface, ICON_SNOW, (cx - dx, cy - dy), (cx + dx, cy + dy), 2)
    elif kind == "thunder":
        _icon_cloud(surface, x, y, int(w * 0.9), ICON_CLOUD_DARK)
        bolt = [
            (x + int(w * 0.52), y + int(h * 0.52)),
            (x + int(w * 0.38), y + int(h * 0.80)),
            (x + int(w * 0.49), y + int(h * 0.80)),
            (x + int(w * 0.42), y + int(h * 0.99)),
            (x + int(w * 0.64), y + int(h * 0.68)),
            (x + int(w * 0.52), y + int(h * 0.68)),
        ]
        pygame.draw.polygon(surface, ICON_BOLT, bolt)
    else:
        _icon_cloud(surface, x, y, w)


def commands_path():
    return os.path.join(PROJECT_DIR, "custom_commands.json")


def load_custom_commands():
    try:
        with open(commands_path(), "r", encoding="utf-8") as f:
            return json.load(f).get("commands", [])
    except Exception:
        return []


def save_custom_commands(commands):
    with open(commands_path(), "w", encoding="utf-8") as f:
        json.dump({"commands": commands}, f, ensure_ascii=False, indent=2)


def run_custom_command(command_text):
    """Выполняет первую совпавшую пользовательскую команду."""
    for cmd in custom_commands:
        if cmd.lower() in command_text:
            try:
                subprocess.Popen(
                    cmd,
                    shell=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return cmd
            except Exception as e:
                print("Ошибка запуска команды:", e)
                return None
    return None


# ========================================
# ЗАРЯД БАТАРЕИ (шина I2C открывается один раз)
# ========================================

_battery_bus = None
_battery_failed = False
_battery_history = []
_battery_smooth = {"percent": None, "state": "unknown", "pending": None}


def _smooth_battery(percent, state):
    """Сглаживает процент (скользящее среднее) и держит состояние с подтверждением."""
    prev = _battery_smooth["percent"]
    if prev is None:
        _battery_smooth["percent"] = percent
    else:
        _battery_smooth["percent"] = round(prev * 0.7 + percent * 0.3)
    _battery_smooth["percent"] = max(0, min(100, _battery_smooth["percent"]))

    old_state = _battery_smooth["state"]
    if state == "unknown":
        _battery_smooth["pending"] = None
    elif state != old_state:
        if _battery_smooth.get("pending") == state:
            _battery_smooth["state"] = state
            _battery_smooth["pending"] = None
        else:
            _battery_smooth["pending"] = state
    else:
        _battery_smooth["pending"] = None
    return _battery_smooth["percent"], _battery_smooth["state"]


def _read_battery():
    """(проценты, мВ шины, мВ шунта) или None. Шунт: + заряд, − разряд."""
    global _battery_bus, _battery_failed
    if not HAS_SMBUS or _battery_failed:
        return None
    try:
        if _battery_bus is None:
            _battery_bus = smbus2.SMBus(1)
        raw = _battery_bus.read_word_data(0x42, 0x02)
        voltage_raw = ((raw & 0xFF) << 8) | ((raw >> 8) & 0xFF)
        voltage_mv = (voltage_raw >> 3) * 4

        raw_shunt = _battery_bus.read_word_data(0x42, 0x01)
        shunt_raw = ((raw_shunt & 0xFF) << 8) | ((raw_shunt >> 8) & 0xFF)
        if shunt_raw & 0x8000:
            shunt_raw -= 0x10000
        shunt_mv = shunt_raw * 10 / 1000.0  # LSB 10 мкВ

        if voltage_mv > 8400:
            percent = 100
        elif voltage_mv < 6000:
            percent = 0
        else:
            percent = int((voltage_mv - 6000) / (8400 - 6000) * 100)
        return max(0, min(100, percent)), voltage_mv, shunt_mv
    except Exception:
        # при ошибке один раз закрываем шину и больше не дёргаем железо
        _battery_failed = True
        if _battery_bus is not None:
            try:
                _battery_bus.close()
            except Exception:
                pass
            _battery_bus = None
        return None


def get_battery_level():
    data = _read_battery()
    if not data:
        return None
    return _smooth_battery(data[0], "unknown")[0]


def get_battery_status():
    """(проценты, состояние): charging / discharging / unknown."""
    data = _read_battery()
    if not data:
        return None, "unknown"
    percent, voltage_mv, shunt_mv = data
    now = time.time()
    _battery_history.append((now, voltage_mv))
    del _battery_history[:-40]

    state = "unknown"
    if shunt_mv > 2.0:
        state = "charging"
    elif shunt_mv < -2.0:
        state = "discharging"
    else:
        # шунт молчит — смотрим наклон напряжения за последнюю минуту
        older = [item for item in _battery_history if now - item[0] >= 60]
        if older:
            delta = voltage_mv - older[0][1]
            if delta >= 8:
                state = "charging"
            elif delta <= -8:
                state = "discharging"
    return _smooth_battery(percent, state)


def draw_battery_icon(surface, right_x, y, percent, state, colors):
    """Иконка батареи: заливка по уровню, молния при зарядке."""
    width, height = 30, 15
    x = right_x - width - 4
    border = colors["text_dim"]
    if state == "charging":
        border = colors["salad"]
    elif percent <= 20:
        border = colors["error"]
    pygame.draw.rect(surface, border, pygame.Rect(x, y, width, height), 2,
                     border_radius=3)
    pygame.draw.rect(surface, border, pygame.Rect(x + width, y + 4, 3, 7),
                     border_radius=1)
    inner = int((width - 6) * max(0, min(100, percent)) / 100)
    if inner > 0:
        fill = (colors["salad"] if percent > 60
                else colors["accent"] if percent > 30 else colors["error"])
        pygame.draw.rect(surface, fill, pygame.Rect(x + 3, y + 3, inner, height - 6),
                         border_radius=1)
    if state == "charging":
        cx = x + width // 2
        bolt = [(cx + 3, y + 2), (cx - 4, y + 8), (cx - 1, y + 8),
                (cx - 3, y + height - 2), (cx + 4, y + 6), (cx + 1, y + 6)]
        pygame.draw.polygon(surface, (255, 255, 255), bolt)
    return x


# ========================================
# РЕДАКТОРЫ
# ========================================


KEYBOARD_LAYOUTS = {
    "ru": ["йцукенгшщзхъ", "фывапролджэ", "ячсмитьбю"],
    "en": ["qwertyuiop", "asdfghjkl", "zxcvbnm"],
}
KEYBOARD_DIGITS = "1234567890-.,!?"
PHONE_ROWS = (("1", "2", "3"), ("4", "5", "6"), ("7", "8", "9"), ("←", "0", "OK"))

TK_BG = "#0e151d"
TK_CARD = "#16212c"
TK_CARD_HI = "#20303f"
TK_TEXT = "#e8f0f7"
TK_DIM = "#8ea3b6"
TK_ACCENT = "#12a8d6"
TK_ACCENT_HI = "#22bdec"
TK_OK = "#18b98b"
TK_WARN = "#e0a63c"
TK_DANGER = "#d9534f"
KEY_BUTTON_COLOR = TK_ACCENT
TK_FONT = "DejaVu Sans"


def tk_prepare(root, title, size):
    """Тёмная тема вместо системного «серого» tkinter."""
    root.title(title)
    root.geometry(size)
    root.configure(bg=TK_BG)
    try:
        root.tk.call("tk", "scaling", 1.1)
    except tk.TclError:
        pass
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TButton", background=TK_CARD, foreground=TK_TEXT,
                    borderwidth=0, focusthickness=0, padding=(14, 9))
    style.map("TButton", background=[("active", TK_CARD_HI)])
    style.configure("TRadiobutton", background=TK_BG, foreground=TK_TEXT,
                    indicatorcolor=TK_CARD, focuscolor=TK_BG)
    style.map("TRadiobutton", background=[("active", TK_BG)])
    style.configure("TCombobox", fieldbackground=TK_CARD, background=TK_CARD,
                    foreground=TK_TEXT, arrowcolor=TK_TEXT, borderwidth=0)
    style.map("TCombobox", fieldbackground=[("readonly", TK_CARD)],
              foreground=[("readonly", TK_TEXT)])
    style.configure("Dark.Treeview", background=TK_CARD, fieldbackground=TK_CARD,
                    foreground=TK_TEXT, borderwidth=0, rowheight=32,
                    bordercolor=TK_BG, lightcolor=TK_BG, darkcolor=TK_BG,
                    font=(TK_FONT, 11))
    style.configure("Dark.Treeview.Heading", background=TK_CARD, foreground=TK_DIM,
                    bordercolor=TK_BG, lightcolor=TK_BG, darkcolor=TK_BG)
    style.map("Dark.Treeview",
              background=[("selected", TK_ACCENT)],
              foreground=[("selected", "#04252f")])
    style.configure("Dark.Vertical.TScrollbar", background=TK_CARD,
                    troughcolor=TK_BG, borderwidth=0, arrowcolor=TK_DIM,
                    bordercolor=TK_BG, lightcolor=TK_BG, darkcolor=TK_BG,
                    gripcount=0, arrowsize=12)
    return style


def tk_button(parent, text, command, kind="ghost", font_size=11, width=None):
    colors = {
        "accent": (TK_ACCENT, "#ffffff", TK_ACCENT_HI),
        "ok": (TK_OK, "#04140f", "#25d6a6"),
        "warn": ("#3a2f18", TK_WARN, "#4a3c1e"),
        "danger": ("#3a1f1e", "#ff9a95", "#4a2726"),
        "ghost": (TK_CARD, TK_TEXT, TK_CARD_HI),
    }
    bg, fg, active = colors.get(kind, colors["ghost"])
    bold = "bold" if kind in ("accent", "ok") else "normal"
    button = tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                       activebackground=active, activeforeground=fg,
                       relief="flat", bd=0, highlightthickness=0,
                       font=(TK_FONT, font_size, bold), cursor="hand2",
                       padx=14, pady=8)
    if width:
        button.config(width=width)
    return button


def round_keypad(parent, rows, callback, diameter=40, gap=6, width=780,
                 fill=TK_ACCENT, text_color="#ffffff"):
    """Круглые клавиши на canvas: у tkinter нет круглых кнопок."""
    line_h = diameter + gap
    canvas = tk.Canvas(parent, width=width, height=len(rows) * line_h,
                       highlightthickness=0, bg=TK_BG)
    canvas.pack()
    text_size = max(12, int(diameter * 0.34))
    for row_index, row in enumerate(rows):
        total = len(row) * (diameter + gap) - gap
        x0 = int((width - total) / 2)
        for col, label in enumerate(row):
            x = x0 + col * (diameter + gap)
            y = row_index * line_h
            oval = canvas.create_oval(x, y, x + diameter, y + diameter,
                                      fill=fill, outline="")
            text = canvas.create_text(x + diameter / 2, y + diameter / 2, text=label,
                                      fill=text_color, font=(TK_FONT, text_size, "bold"))

            def on_press(_event, item=oval):
                canvas.itemconfig(item, fill=TK_ACCENT_HI)

            def on_release(_event, item=oval, value=label):
                canvas.itemconfig(item, fill=fill)
                callback(value)

            for part in (oval, text):
                canvas.tag_bind(part, "<ButtonPress-1>", on_press)
                canvas.tag_bind(part, "<ButtonRelease-1>", on_release)
    return canvas


def phone_keypad(parent, callback, diameter=72, gap=10):
    return round_keypad(parent, PHONE_ROWS, callback, diameter=diameter, gap=gap,
                        width=3 * diameter + 2 * gap + 20)


def open_script_editor():
    if not HAS_TK:
        print("tkinter не установлен")
        return

    root = tk.Tk()
    tk_prepare(root, "Команды ЧайОК", "790x470+5+5")

    header = tk.Frame(root, bg=TK_BG)
    header.pack(fill=tk.X, padx=22, pady=(12, 4))
    tk.Label(header, text="Команды", bg=TK_BG, fg=TK_TEXT,
             font=(TK_FONT, 17, "bold")).pack(side=tk.LEFT)
    tk.Label(header, text="  по одной в строке", bg=TK_BG, fg=TK_DIM,
             font=(TK_FONT, 10)).pack(side=tk.LEFT, pady=(5, 0))

    text_area = scrolledtext.ScrolledText(root, wrap=tk.WORD, height=6,
                                          font=("DejaVu Sans Mono", 12),
                                          bg=TK_CARD, fg=TK_TEXT, insertbackground=TK_TEXT,
                                          relief="flat", bd=0, highlightthickness=0)
    text_area.pack(fill=tk.BOTH, expand=True, padx=22, pady=4)
    commands = load_custom_commands()
    text_area.insert("1.0", "\n".join(commands) if commands else "включи свет\nвыключи свет")

    def insert(ch):
        text_area.insert(tk.INSERT, ch)
        text_area.see(tk.INSERT)

    keyboard = tk.Frame(root, bg=TK_BG)
    keyboard.pack(pady=2)
    state = {"layout": "ru"}

    def press(label):
        insert(label.lower() if len(label) == 1 else label)

    def build_rows():
        for child in keyboard.winfo_children():
            child.destroy()
        rows = [KEYBOARD_DIGITS] + [row.upper() for row in KEYBOARD_LAYOUTS[state["layout"]]]
        round_keypad(keyboard, rows, press, diameter=38, gap=6)

    def toggle_layout():
        state["layout"] = "en" if state["layout"] == "ru" else "ru"
        switch_btn.config(text="РУС" if state["layout"] == "en" else "ENG")
        build_rows()

    build_rows()

    controls = tk.Frame(root, bg=TK_BG)
    controls.pack(fill=tk.X, padx=22, pady=4)
    tk_button(controls, "Пробел", lambda: insert(" "), "ghost", 10).pack(side=tk.LEFT, padx=2)
    tk_button(controls, "⌫", lambda: text_area.delete("insert-1c"), "ghost", 10).pack(
        side=tk.LEFT, padx=2)
    tk_button(controls, "⏎", lambda: insert("\n"), "ghost", 10).pack(side=tk.LEFT, padx=2)
    tk_button(controls, "Очистить", lambda: text_area.delete("1.0", tk.END), "ghost", 10).pack(
        side=tk.LEFT, padx=2)
    switch_btn = tk_button(controls, "ENG", toggle_layout, "ghost", 10)
    switch_btn.pack(side=tk.LEFT, padx=2)

    status_label = tk.Label(controls, text="", bg=TK_BG, fg=TK_OK, font=(TK_FONT, 10))
    status_label.pack(side=tk.LEFT, padx=10)
    tk_button(controls, "Закрыть", root.destroy, "danger", 10).pack(side=tk.RIGHT)
    tk_button(controls, "Сохранить", lambda: save_script(), "ok", 10).pack(
        side=tk.RIGHT, padx=6)

    def save_script():
        lines = [line.strip() for line in text_area.get("1.0", tk.END).strip().split("\n")
                 if line.strip()]
        save_custom_commands(lines)
        status_label.config(text="Сохранено")
        root.after(1500, lambda: status_label.config(text=""))
        global custom_commands
        custom_commands = load_custom_commands()

    root.mainloop()


def open_alarm_editor():
    if not HAS_TK:
        print("tkinter не установлен")
        return

    root = tk.Tk()
    tk_prepare(root, "Будильник ЧайОК", "780x470+5+5")
    current = alarm.load_alarm()
    hour_var = tk.StringVar(value=f"{int(current.get('hour', 7)):02d}")
    minute_var = tk.StringVar(value=f"{int(current.get('minute', 0)):02d}")
    level_var = tk.StringVar(value=current.get("level", "средний"))
    active = {"field": "hour"}

    header = tk.Frame(root, bg=TK_BG)
    header.pack(fill=tk.X, padx=22, pady=(14, 4))
    tk.Label(header, text="Будильник", bg=TK_BG, fg=TK_TEXT,
             font=(TK_FONT, 18, "bold")).pack(side=tk.LEFT)
    tk_button(header, "Закрыть", root.destroy, "ghost", 10).pack(side=tk.RIGHT)

    body = tk.Frame(root, bg=TK_BG)
    body.pack(fill=tk.BOTH, expand=True, padx=22, pady=4)
    left = tk.Frame(body, bg=TK_BG)
    left.pack(side=tk.LEFT, fill=tk.Y)
    right = tk.Frame(body, bg=TK_BG)
    right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(24, 0))

    time_card = tk.Frame(left, bg=TK_CARD)
    time_card.pack(fill=tk.X)
    inner = tk.Frame(time_card, bg=TK_CARD)
    inner.pack(pady=10)
    hour_label = tk.Label(inner, textvariable=hour_var, bg=TK_CARD, fg=TK_ACCENT,
                          font=(TK_FONT, 38, "bold"), width=2)
    hour_label.pack(side=tk.LEFT)
    tk.Label(inner, text=":", bg=TK_CARD, fg=TK_DIM,
             font=(TK_FONT, 32, "bold")).pack(side=tk.LEFT)
    minute_label = tk.Label(inner, textvariable=minute_var, bg=TK_CARD, fg=TK_TEXT,
                            font=(TK_FONT, 38, "bold"), width=2)
    minute_label.pack(side=tk.LEFT)

    def paint_fields():
        for name, label in (("hour", hour_label), ("minute", minute_label)):
            label.config(fg=TK_ACCENT if active["field"] == name else TK_TEXT)

    def focus_field(name):
        active["field"] = name
        paint_fields()

    hour_label.bind("<Button-1>", lambda _e: focus_field("hour"))
    minute_label.bind("<Button-1>", lambda _e: focus_field("minute"))
    paint_fields()

    tk.Label(left, text="Громкость", bg=TK_BG, fg=TK_DIM,
             font=(TK_FONT, 10)).pack(anchor="w", pady=(14, 4))
    levels = tk.Frame(left, bg=TK_BG)
    levels.pack(anchor="w")
    level_buttons = {}

    def paint_levels():
        for value, button in level_buttons.items():
            active_level = value == level_var.get()
            button.config(bg=TK_ACCENT if active_level else TK_CARD,
                          fg="#ffffff" if active_level else TK_TEXT)

    def set_level(value):
        level_var.set(value)
        paint_levels()

    for level in ("мягкий", "средний", "жёсткий"):
        button = tk_button(levels, level.capitalize(), lambda v=level: set_level(v),
                           "ghost", 10)
        button.config(padx=10, pady=6, width=8)
        button.pack(side=tk.LEFT, padx=(0, 6))
        level_buttons[level] = button
    paint_levels()

    status_label = tk.Label(left, text="", bg=TK_BG, fg=TK_DIM,
                            font=(TK_FONT, 9), anchor="w", wraplength=300, justify="left")
    status_label.pack(fill=tk.X, pady=(16, 0))

    def save_alarm_settings():
        try:
            hour, minute = int(hour_var.get() or 0), int(minute_var.get() or 0)
        except ValueError:
            status_label.config(text="Нужны цифры", fg=TK_WARN)
            return
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            status_label.config(text="Некорректное время", fg=TK_DANGER)
            return
        hour_var.set(f"{hour:02d}")
        minute_var.set(f"{minute:02d}")
        alarm.save_alarm(hour, minute, level_var.get(), enabled=True)
        status_label.config(text=f"Будильник: {hour:02d}:{minute:02d}, "
                                 f"{level_var.get()}", fg=TK_OK)

    def disable_alarm():
        data = alarm.load_alarm()
        alarm.save_alarm(data["hour"], data["minute"], data.get("level", "средний"),
                         enabled=False)
        status_label.config(text="Будильник отключён", fg=TK_DIM)

    buttons = tk.Frame(left, bg=TK_BG)
    buttons.pack(anchor="w", pady=(6, 0))
    tk_button(buttons, "Сохранить", save_alarm_settings, "ok", 10).pack(side=tk.LEFT)
    tk_button(buttons, "Отключить", disable_alarm, "ghost", 10).pack(side=tk.LEFT, padx=6)

    tk.Label(right, text="Введите время", bg=TK_BG, fg=TK_DIM,
             font=(TK_FONT, 10)).pack(anchor="w", pady=(0, 6))

    def press(label):
        if label == "OK":
            save_alarm_settings()
            return
        var = hour_var if active["field"] == "hour" else minute_var
        digits = var.get()
        if label == "←":
            digits = digits[:-1]
        else:
            if digits in ("00", "") or len(digits) >= 2:
                digits = ""
            digits += label
        var.set(digits)
        if active["field"] == "hour" and len(digits) == 2:
            active["field"] = "minute"
        paint_fields()

    phone_keypad(right, press, diameter=70, gap=10)
    root.mainloop()


# ========================================
# ПОГОДА
# ========================================


WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
CITY_COORDS = {
    "latitude": float(config.get("weather", "latitude", default=55.7558)),
    "longitude": float(config.get("weather", "longitude", default=37.6173)),
}
WEATHER_TZ = config.get("weather", "timezone", default="Europe/Moscow")

# коды WMO → по-русски
WMO_RU = {
    0: "ясно", 1: "в основном ясно", 2: "переменная облачность", 3: "пасмурно",
    45: "туман", 48: "изморозь",
    51: "слабая морось", 53: "морось", 55: "сильная морось",
    56: "ледяная морось", 57: "сильная ледяная морось",
    61: "небольшой дождь", 63: "дождь", 65: "сильный дождь",
    66: "ледяной дождь", 67: "сильный ледяной дождь",
    71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежная крупа",
    80: "небольшие ливни", 81: "ливни", 82: "сильные ливни",
    85: "небольшие снежные ливни", 86: "сильные снежные ливни",
    95: "гроза", 96: "гроза с градом", 99: "сильная гроза с градом",
}

MONTHS_RU = ["января", "февраля", "марта", "апреля", "мая", "июня",
             "июля", "августа", "сентября", "октября", "ноября", "декабря"]


def weather_desc(code):
    return WMO_RU.get(int(code), "без осадков")


def _weather_request(daily=None, days=1):
    """Open-Meteo: ключ не нужен, HTTPS. OpenWeather из РФ висит на TLS."""
    params = dict(CITY_COORDS, timezone=WEATHER_TZ, forecast_days=days)
    params["current"] = ("temperature_2m,apparent_temperature,"
                         "relative_humidity_2m,wind_speed_10m,weather_code")
    if daily:
        params["daily"] = daily
    response = requests.get(WEATHER_URL, params=params, timeout=10)
    response.raise_for_status()
    return response.json()


def get_weather_now():
    try:
        current = _weather_request()["current"]
        temperature = round(current["temperature_2m"])
        feels = round(current["apparent_temperature"])
        wind = round(current["wind_speed_10m"] / 3.6, 1)  # км/ч → м/с
        return {
            "_code": current["weather_code"],
            "Температура": f"{temperature} {_plural(temperature, 'градус', 'градуса', 'градусов')}",
            "Ощущается": f"{feels} {_plural(feels, 'градус', 'градуса', 'градусов')}",
            "Погода": weather_desc(current["weather_code"]),
            "Влажность": f"{current['relative_humidity_2m']}%",
            "Ветер": f"{wind} м/с",
        }
        esp_panel.clear(esp_panel.NODE_NET)
    except Exception as e:
        esp_panel.report(esp_panel.NODE_NET, esp_panel.STATE_SERVICE)
        return {"Ошибка": str(e)}


def get_weather_forecast(days=7):
    try:
        daily = _weather_request(daily="weather_code,temperature_2m_max", days=days)["daily"]
        result = {}
        for index, iso in enumerate(daily["time"][:days]):
            dt = datetime.datetime.strptime(iso, "%Y-%m-%d")
            date_ru = f"{dt.day} {MONTHS_RU[dt.month - 1]}"
            temperature = round(daily["temperature_2m_max"][index])
            result[date_ru] = (f"днём {temperature} "
                               f"{_plural(temperature, 'градус', 'градуса', 'градусов')}, "
                               f"{weather_desc(daily['weather_code'][index])}")
        esp_panel.clear(esp_panel.NODE_NET)
        return result
    except Exception as e:
        esp_panel.report(esp_panel.NODE_NET, esp_panel.STATE_SERVICE)
        return {"Ошибка": str(e)}


# ========================================
# ЗВУК: определение устройств и воспроизведение
# ========================================

_mic_device = None
_spk_device = None


def _parse_alsa(pflag):
    try:
        out = subprocess.run(["aplay" if pflag == "p" else "arecord", "-l"],
                             capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return []
    return re.findall(r"card (\d+):\s*([^\[]+)\[([^\]]*)\]", out)


def get_mic_device():
    """Первый USB-захват (USB PnP Sound Device), иначе plughw:0,0."""
    global _mic_device
    if _mic_device:
        return _mic_device
    if MIC_DEVICE:
        _mic_device = MIC_DEVICE
        return _mic_device
    for card, name, _ in _parse_alsa("c"):
        if "usb" in name.lower() or "pnp" in name.lower():
            _mic_device = f"plughw:{card},0"
            return _mic_device
    cards = _parse_alsa("c")
    _mic_device = f"plughw:{cards[0][0]},0" if cards else "plughw:0,0"
    return _mic_device


def get_spk_device():
    """Карта вывода: предпочитаем USB-колонку, а не встроенные наушники."""
    global _spk_device
    if _spk_device:
        return _spk_device
    if SPK_DEVICE:
        _spk_device = SPK_DEVICE
        return _spk_device
    cards = _parse_alsa("p")
    for card, name, _ in cards:
        if "usb" in name.lower() or "uac" in name.lower():
            _spk_device = f"plughw:{card},0"
            return _spk_device
    _spk_device = f"plughw:{cards[0][0]},0" if cards else "plughw:0,0"
    return _spk_device


_play_via_pw = None
_play_proc = None
_speech_epoch = 0


def _run_player(cmd):
    """Запускает плеер и запоминает процесс, чтобы его можно было остановить."""
    global _play_proc
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _play_proc = proc
    try:
        proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        proc.kill()
    finally:
        if _play_proc is proc:
            _play_proc = None
    return proc.returncode


def play_wav(path, level=None):
    """РРіСЂР°РµС‚ wav через PipeWire, при неудаче — через ALSA.

    На всё время звука поднимается audio_guard.audio_playing: основной
    распознаватель в это время молчит, поэтому ЧайОК не слышит сам себя.
    """
    global _play_via_pw
    level = (1.0 if volume.system_controlled() else volume.load()
             if level is None else max(0.0, min(1.0, level)))
    audio_guard.audio_playing.set()
    try:
        with audio_lock:
            if _play_via_pw is not False:
                try:
                    if _run_player(["pw-play", f"--volume={level:.2f}", path]) == 0:
                        _play_via_pw = True
                        return
                except Exception:
                    pass
                _play_via_pw = False
            try:
                _run_player(["aplay", "-q", "-D", get_spk_device(), path])
            except Exception as e:
                print("Ошибка воспроизведения:", e)
    finally:
        audio_guard.audio_playing.clear()


def play_effect(path, level=None):
    """Короткий звук интерфейса в отдельном потоке, микрофон на это время молчит."""
    if not path or not os.path.exists(path):
        return
    if not config.get("sound", "effects", default=True):
        return

    def run():
        try:
            play_wav(path, level)
        except Exception as exc:
            print(f"[звук] {os.path.basename(path)}: {exc}", file=sys.stderr)

    threading.Thread(target=run, daemon=True).start()


_thinking_proc = None


def start_thinking_sound():
    """Тихий цикл «думаю», пока модель генерирует ответ."""
    global _thinking_proc
    if _thinking_proc is not None and _thinking_proc.poll() is None:
        return
    if not config.get("sound", "thinking", default=True):
        return
    if not os.path.exists(THINKING_SOUND):
        return
    try:
        _thinking_proc = subprocess.Popen(
            ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet",
             "-loop", "0", "-volume", "40", THINKING_SOUND],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:
        print(f"[звук] думаю: {exc}", file=sys.stderr)


def stop_thinking_sound():
    global _thinking_proc
    proc = _thinking_proc
    _thinking_proc = None

    if proc is None:
        return
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=0.7)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


# ========================================
# ОЗВУЧКА
# ========================================

_speech_queue = queue.Queue()
_play_queue = queue.Queue()


def stop_speech():
    """Обрывает текущую озвучку и очищает очередь фраз."""
    global _speech_epoch, _play_proc
    _speech_epoch += 1
    for pending in (_speech_queue, _play_queue):
        while True:
            try:
                pending.get_nowait()
                pending.task_done()
            except queue.Empty:
                break
    proc = _play_proc
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    audio_guard.audio_playing.clear()
    return True


def speak_piper(text):
    """Ставит фразу в очередь — синтез идёт параллельно с воспроизведением."""
    if not text:
        return
    stop_thinking_sound()
    _speech_queue.put((_speech_epoch, text))


def boot_status(text):
    """Строка на загрузочном экране. Если Plymouth уже вышел — пишем причину в лог."""
    try:
        result = subprocess.run(["plymouth", "update", f"--status={text}"],
                                capture_output=True, timeout=2)
        if result.returncode != 0:
            reason = result.stderr.decode(errors="ignore").strip()
            print(f"[boot] не показать «{text}»: {reason}", file=sys.stderr)
    except Exception as exc:
        print(f"[boot] не показать «{text}»: {exc}", file=sys.stderr)


def speech_text(text):
    """Готовит текст для Piper: символы, на которых он запинается."""

    def percent_to_words(match):
        value = int(match.group(1))
        return f"{value} {_plural(value, 'процент', 'процента', 'процентов')}"

    # ударения и произношение: {"замок": "замо́к"} в config.json → voice.replace
    for word, replacement in VOICE_REPLACEMENTS.items():
        text = re.sub(rf"(?<![а-яёa-z]){re.escape(word)}(?![а-яёa-z])",
                      replacement, text, flags=re.IGNORECASE)

    # бе́лки-животные и белки́-полимеры: Piper всегда читает «бЕлки»,
    # в научном контексте ставим ударение сами
    lowered = text.lower()
    if "белки" in lowered and any(hint in lowered for hint in PROTEIN_HINTS):
        text = re.sub(r"(?<![а-яёa-z])белки(?![а-яёa-z])", "белки́", text,
                      flags=re.IGNORECASE)

    text = text.replace("м/с", "метров в секунду")
    text = text.replace("км/ч", "километров в час")
    text = re.sub(r"(\d+)\s*%", percent_to_words, text)
    text = text.replace("°C", " градусов").replace("°", " градусов")
    text = re.sub(r"(\d)\s*\.\s*(\d)", r"\1,\2", text)        # 3.8 → 3,8
    text = re.sub(r"(?<![\w-])-\s*(\d)", r"минус \1", text)   # -4 → минус 4
    text = re.sub(r"(?<![\w-])\+\s*(\d)", r"плюс \1", text)
    text = text.replace("×", " умножить на ")
    text = text.replace("÷", " разделить на ")
    text = text.replace("^", " в степени ")
    text = text.replace("=", " равно ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def phrase_cache_path(text):
    return speech_cache.cache_path(PHRASES_DIR, text)


def cache_phrase_file(text, source):
    """Кладёт готовый wav в кэш фраз и подрезает его размер."""
    try:
        speech_cache.store(PHRASES_DIR, text, source, PHRASES_LIMIT)
    except Exception as exc:
        print(f"[кэш фраз] {exc}", file=sys.stderr)


def play_cached_phrase(text):
    path = phrase_cache_path(text)
    if not os.path.exists(path):
        return False
    if radio_mod.player.active():
        radio_mod.player.duck()
    try:
        play_wav(path)
        esp_panel.clear(esp_panel.NODE_VOICE)
    except Exception as exc:
        print(f"[кэш фраз] воспроизведение: {exc}", file=sys.stderr)
        return False
    finally:
        if radio_mod.player.active():
            radio_mod.player.restore()
    return True


def _phrase_wav(text):
    """Готовит wav для фразы: из кэша или синтезом. Возвращает путь или None."""
    text = speech_text(text)
    if not text:
        return None
    path = phrase_cache_path(text)
    if os.path.exists(path):
        return path
    if not os.path.exists(PIPER_PATH) or not os.path.exists(PIPER_MODEL):
        esp_panel.report(esp_panel.NODE_VOICE, esp_panel.STATE_NOT_FOUND)
        return None
    handle, temp_file = tempfile.mkstemp(suffix=".wav")
    os.close(handle)
    try:
        # текст уходит в stdin, а не в shell — кавычки и $() безопасны
        res = subprocess.run(
            [PIPER_PATH, "--model", PIPER_MODEL, "--output_file", temp_file,
             "--length_scale", PIPER_LENGTH_SCALE,
             "--sentence_silence", PIPER_SENTENCE_SILENCE],
            input=text.encode("utf-8"),
            capture_output=True,
            timeout=120,
        )
        if res.returncode != 0:
            print("piper:", res.stderr.decode("utf-8", "replace")[:300])
            esp_panel.report(esp_panel.NODE_VOICE, esp_panel.STATE_DEVICE)
            return None
        cache_phrase_file(text, temp_file)
        return path if os.path.exists(path) else None
    except Exception as exc:
        print(f"Ошибка синтеза: {exc}")
        esp_panel.report(esp_panel.NODE_VOICE, esp_panel.STATE_DEVICE)
        return None
    finally:
        try:
            os.unlink(temp_file)
        except OSError:
            pass


def _play_file(path):
    if radio_mod.player.active():
        radio_mod.player.duck()
    try:
        play_wav(path)
        esp_panel.clear(esp_panel.NODE_VOICE)
    finally:
        if radio_mod.player.active():
            radio_mod.player.restore()


def _synth_worker():
    """Синтез идёт впереди воспроизведения: следующая фраза готова заранее."""
    while True:
        item = _speech_queue.get()
        try:
            if item is None:
                _play_queue.put(None)
                return
            epoch, text = item
            if epoch != _speech_epoch:
                continue
            path = _phrase_wav(text)
            if path and epoch == _speech_epoch:
                _play_queue.put((epoch, path))
        finally:
            _speech_queue.task_done()


def _play_worker():
    while True:
        item = _play_queue.get()
        try:
            if item is None:
                return
            epoch, path = item
            if epoch != _speech_epoch:
                continue
            _play_file(path)
        finally:
            _play_queue.task_done()


threading.Thread(target=_synth_worker, daemon=True).start()
threading.Thread(target=_play_worker, daemon=True).start()


def speak_piper_sync(text):
    """Синхронная озвучка — там, где порядок важнее паузы."""
    path = _phrase_wav(text)
    if path:
        _play_file(path)

# ========================================
# LLM (потоковая генерация)
# ========================================


LLM_HIT_LIMIT = {"value": False}


def _strip_think(pieces):
    """Убирает <think>…</think> и служебные токены из потока."""
    buf = ""
    inside = False
    for piece in pieces:
        buf += piece
        while True:
            if inside:
                idx = buf.find("</think>")
                if idx == -1:
                    buf = buf[-8:]
                    break
                buf = buf[idx + 8:]
                inside = False
                continue
            idx = buf.find("<think>")
            if idx == -1:
                keep = 8
                if len(buf) > keep:
                    safe = buf[:-keep]
                    for token in ("<|im_end|>", "<|im_start|>", "</think>"):
                        safe = safe.replace(token, "")
                    if safe:
                        yield safe
                    buf = buf[-keep:]
                break
            if idx > 0:
                yield buf[:idx]
            buf = buf[idx + 7:]
            inside = True
    if buf and not inside:
        for token in ("<|im_end|>", "<|im_start|>", "<think>", "</think>"):
            buf = buf.replace(token, "")
        if buf:
            yield buf


def _chatml(messages):
    """ChatML-промпт из истории: Bonsai обучена на этом формате.

    Пустой закрытый <think> в конце отключает «рассуждения» и экономит время.
    """
    parts = []
    for message in messages:
        parts.append(f"<|im_start|>{message['role']}\n{message['content']}<|im_end|>\n")
    parts.append("<|im_start|>assistant\n<think>\n</think>\n")
    return "".join(parts)


def _build_payload(provider, messages):
    return llm_providers.build_payload(provider, messages, _chatml)


def _cut_sentences(text, limit=None):
    """Обрезает текст после N законченных предложений: (текст, хватит_ли)."""
    limit = MAX_SENTENCES if limit is None else limit
    finished = re.findall(r"[^.!?…]+[.!?…]+", text)
    if len(finished) >= limit:
        return "".join(finished[:limit]).strip(), True
    return text, False


def warm_up_llm():
    """Прогревает кэш префикса: первый настоящий вопрос не ждёт обработки промпта.

    Замерено на Pi: без прогрева первый ответ ждёт 8–40 с, с прогрева — 0,7 с.
    """
    if not LLM_PROVIDERS:
        return
    provider = LLM_PROVIDERS[0]
    payload = _build_payload(provider, [{"role": "system", "content": LLM_SYSTEM_PROMPT},
                                        {"role": "user", "content": "привет"}])
    payload.pop("stream", None)
    if provider.get("kind") == "completion":
        payload["n_predict"] = 1
    else:
        payload["max_tokens"] = 1
        payload.get("options", {}).pop("num_predict", None)
    started = time.time()
    try:
        if provider.get("kind") != "gigachat":
            headers = llm_providers.build_headers(provider, None)
            requests.post(llm_providers._chat_url(provider), json=payload,
                          headers=headers, timeout=120)
            print(f"[LLM] прогрев за {time.time() - started:.1f} с", file=sys.stderr)
            esp_panel.clear(esp_panel.NODE_LLM)
    except Exception as exc:
        print(f"[LLM] прогрев не удался: {exc}", file=sys.stderr)
        esp_panel.report(esp_panel.NODE_LLM, esp_panel.STATE_NO_ANSWER)


def _take_speech_chunk(buffer):
    """Готовая к озвучке фраза и остаток буфера (логика в speech_split)."""
    return speech_split.take_speech_chunk(buffer, SOFT_SPLIT_CHARS, SOFT_MIN_CHARS)


def _provider_pieces(provider, r):
    """Поток кусков текста с учётом обрыва по лимиту токенов."""
    for piece, hit_limit in llm_providers.iter_tokens(r, provider["kind"]):
        if hit_limit:
            LLM_HIT_LIMIT["value"] = True
        if piece:
            yield piece


def ask_llm_streaming(command, ui_ref):
    global is_generating, pending_followup
    is_generating = True
    LLM_HIT_LIMIT["value"] = False
    ui_ref.status = "Generating..."
    dialogue_history.append({"role": "user", "content": command})
    messages = ([{"role": "system", "content": LLM_SYSTEM_PROMPT}]
                + dialogue_history[-HISTORY_LIMIT * 2:])
    ui_ref.response = ""
    full_text = ""
    sentence_buffer = ""
    try:
        for provider in LLM_PROVIDERS:
            r = llm_providers.ask_streaming(provider, messages, LLM_TIMEOUT, _chatml)
            if r is None:
                continue
            if r.status_code != 200:
                print(f"[LLM] {provider['name']}: HTTP {r.status_code}")
                r.close()
                continue

            print(f"[LLM] {provider['name']}")
            enough = False
            try:
                for piece in _strip_think(_provider_pieces(provider, r)):
                    full_text += piece
                    sentence_buffer += piece
                    ui_ref.response = full_text.strip()
                    # озвучиваем готовые куски по ходу генерации: сначала
                    # конец предложения, для длинных — ближайшая запятая
                    while True:
                        chunk, sentence_buffer = _take_speech_chunk(sentence_buffer)
                        if not chunk:
                            break
                        speak_piper(chunk)
                    # модель любит растекаться: после N предложений рвём поток
                    cut, enough = _cut_sentences(full_text)
                    if enough:
                        full_text = cut
                        ui_ref.response = cut
                        sentence_buffer = ""
                        break
            finally:
                r.close()

            if enough:
                break

            if full_text.strip():
                break
            print(f"[LLM] {provider['name']}: пустой ответ")

        if sentence_buffer.strip():
            speak_piper(sentence_buffer.strip())
        answer = full_text.strip()
        if LLM_HIT_LIMIT["value"] and answer and answer[-1] not in ".!?…":
            trimmed = re.sub(r"\s+\S*$", "", answer)
            if trimmed:
                answer = trimmed
                ui_ref.response = answer
        if answer:
            dialogue_history.append({"role": "assistant", "content": answer})
            del dialogue_history[:-HISTORY_LIMIT * 2]
            ui_ref.last_response = answer
            esp_panel.clear(esp_panel.NODE_LLM)
        else:
            ui_ref.response = "Ошибка: нейросеть недоступна."
            speak_piper("Извините, нейросеть недоступна.")
            dialogue_history.pop()
            esp_panel.report(esp_panel.NODE_LLM, esp_panel.STATE_NO_ANSWER)
    except Exception as e:
        print("[LLM] ошибка:", e)
        ui_ref.response = full_text.strip() or "Ошибка: нейросеть недоступна."
        if dialogue_history and dialogue_history[-1]["role"] == "user":
            dialogue_history.pop()
        esp_panel.report(esp_panel.NODE_LLM, esp_panel.STATE_EXCEPTION)
    finally:
        ui_ref.status = "Ready"
        is_generating = False
        pending_followup = True


# ========================================
# КОМАНДЫ
# ========================================

custom_commands = load_custom_commands()

RADIO_STOPWORDS = {"радио", "fm", "фм"}


def _norm_ru(text):
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^а-яa-z0-9 ]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def find_station_index(command, stations):
    """Станция по фразе-алиасу, затем по основе слова.

    Приоритет: точная фраза («ретро хит») важнее отдельного слова («ретро»),
    при равенстве выигрывает станция, стоящая выше в списке.
    Основа слова нужна для падежей: «дискотеку» → «дискотека».
    """
    normalized_cmd = _norm_ru(command)
    cmd = f" {normalized_cmd} "
    words = normalized_cmd.split()
    best = None

    for index, station in enumerate(stations):
        keys = [station["name"]] + list(station.get("aliases", []))
        for key in keys:
            normalized = _norm_ru(key)
            if not normalized:
                continue
            candidate = None
            if " " in normalized and f" {normalized} " in cmd:
                candidate = (2, len(normalized), -index)
            else:
                for word in normalized.split():
                    if word in RADIO_STOPWORDS:
                        continue
                    if word.isdigit():
                        if word in words:
                            candidate = (1, len(word), -index)
                            break
                        continue
                    if len(word) < 3:
                        continue
                    stem = word[:5]
                    if any(w.startswith(stem) for w in words):
                        candidate = (1, len(word), -index)
                        break
            if candidate and (best is None or candidate > best):
                best = candidate

    return -best[2] if best else None


def _set_volume(value):
    value = max(0.0, min(1.0, value))
    volume.save(value)
    if radio_mod.player.active():
        radio_mod.player.set_volume(value)
    return volume.describe()


def handle_volume_command(command):
    if any(phrase in command for phrase in ("выключи звук", "без звука", "тишина")):
        return _set_volume(0.0)
    if "на всю" in command or "максимальн" in command:
        return _set_volume(1.0)
    if "тише" in command or "потише" in command:
        return _set_volume(volume.load() - 0.1)
    if "громче" in command or "погромче" in command:
        return _set_volume(volume.load() + 0.1)
    if "громкость" in command or "звук" in command:
        numbers = re.findall(r"\d+", command)
        if not numbers:
            numbers = re.findall(r"\d+", calc._numbers_to_digits(command))
        if numbers:
            percent = max(0, min(100, int(numbers[0])))
            return _set_volume(percent / 100.0)
        return volume.describe()
    return None


RADIO_VERBS = ("включи", "включить", "включай", "поставь", "поставить",
               "вруби", "врубить", "запусти")
_RADIO_SKIP_WORDS = set(RADIO_VERBS) | {
    "радио", "радиостанцию", "радиостанция", "станцию", "станция",
    "станций", "пожалуйста", "мне", "на", "из",
}


def _radio_query(command):
    """Текст запроса без глагола и слова «радио»: «включи радио джаз» → «джаз»."""
    words = _norm_ru(command).split()
    return " ".join(w for w in words if w not in _RADIO_SKIP_WORDS)


def _radio_has_verb(command):
    words = re.findall(r"[а-яa-z0-9]+", command.lower())
    return bool(words) and words[0] in RADIO_VERBS


def _favorites_response(command):
    player = radio_mod.player
    favs = player.favorites()
    if "добав" in command or "сохран" in command or "запомн" in command:
        if not player.active():
            return "Сейчас ничего не играет — нечего добавить"
        name = player.add_favorite()
        return f"Добавил в избранное: {name}" if name else "Не получилось добавить"
    if any(word in command for word in ("убер", "удал")):
        target = None
        index = find_station_index(command, favs)
        if index is not None:
            target = favs[index]
        name = player.remove_favorite(target)
        if name:
            return f"Убрал из избранного: {name}"
        return "Этой станции нет в избранном"
    wants_list = any(word in command for word in ("список", "покаж", "что в", "какие"))
    if _radio_has_verb(command) and not wants_list:
        if not favs:
            return "В избранном пусто"
        index = None if any(w in command for w in ("следующ", "дальше")) else 0
        name = player.play_favorite(index)
        return f"Включаю из избранного: {name}" if name else "Не удалось включить"
    if not favs:
        return "В избранном пусто"
    return "В избранном: " + ", ".join(s["name"] for s in favs[:8])


def handle_radio_command(command):
    player = radio_mod.player

    if any(word in command for word in ("выключи", "отключи", "стоп", "хватит")):
        if player.active():
            return player.stop()
        return None

    if "избранн" in command or "любим" in command:
        return _favorites_response(command)

    has_radio_word = "радио" in command or "станц" in command
    has_verb = _radio_has_verb(command)
    if not has_radio_word and not has_verb:
        return None

    if has_radio_word:
        if "следующ" in command or "переключ" in command:
            name = player.next_station()
            return f"Станция: {name}" if name else "Не удалось переключить"
        if "предыдущ" in command or "назад" in command:
            name = player.prev_station()
            return f"Станция: {name}" if name else "Не удалось переключить"

        index = find_station_index(command, player.stations)
        if index is not None:
            name = player.start(index)
            return f"Включаю {name}" if name else "Не удалось включить радио"

        query = _radio_query(command)
        if query:
            favs = player.favorites()
            fav_index = find_station_index(query, favs)
            if fav_index is not None:
                name = player.play_playlist(favs, fav_index)
                return f"Включаю {name}" if name else "Не удалось включить радио"
            results = radio_catalog.search(query, limit=8)
            if results:
                name = player.play_playlist(results, 0)
                return f"Включаю {name}" if name else "Не удалось включить радио"
            return f"Не нашёл станцию «{query}»"

        if player.active():
            return f"Уже играет {player.station_name()}"
        name = player.start()
        return f"Включаю {name}" if name else "Не удалось включить радио"

    # «включи джаз», «поставь новости» — без слова «радио»
    if not has_verb:
        return None
    remainder = _radio_query(command)
    if not remainder:
        return None
    index = find_station_index(remainder, player.stations)
    if index is not None:
        name = player.start(index)
        return f"Включаю {name}" if name else "Не удалось включить радио"
    tags, _label = radio_catalog.find_genre(remainder)
    if not tags:
        return None
    results = radio_catalog.search(remainder, limit=8)
    if results:
        name = player.play_playlist(results, 0)
        return f"Включаю {name}" if name else "Не удалось включить радио"
    return f"Каталог радио не нашёл станции «{remainder}»"


def _plural(value, one, few, many):
    n = abs(int(value)) % 100
    if 11 <= n <= 19:
        return many
    n %= 10
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


def _timer_name(command):
    """Имя таймера из фразы: «таймер на пасту 8 минут» → «пасту»."""
    match = re.search(r"таймер\s+(?:на|для|про|под)?\s*(.+?)\s*\d", command)
    if not match:
        return ""
    name = match.group(1).strip(" ,.-")
    name = re.sub(r"^(на|для|про|под)\s+", "", name).strip()
    if name in ("", "на", "через"):
        return ""
    return name[:24]


def _timers_text():
    items = timer_mod.list_timers()
    if not items:
        return "Таймеров нет"
    parts = []
    for item in items:
        minutes, seconds = divmod(item["left"], 60)
        if minutes >= 60:
            hours, minutes = divmod(minutes, 60)
            body = f"{hours}:{minutes:02d}:{seconds:02d}"
        else:
            body = f"{minutes:02d}:{seconds:02d}"
        parts.append(f"{item['name'] or 'таймер'} — {body}")
    return "Таймеры: " + ", ".join(parts)


REMINDER_TRIGGERS = ("напомни", "напоминание", "напомнить")
REMINDER_TIME_RE = re.compile(
    r"(через\s+\d+\s*(?:минут\w*|час\w*|секунд\w*)"
    r"|(?:завтра\s+)?в\s+\d{1,2}(?:[:.\s]\d{2})?)")


def _reminder_seconds(command):
    """Сколько секунд ждать: «через 10 минут» или «в 15:30»."""
    low = command.lower()
    match = re.search(r"через\s+(\d+)\s*(минут|час|секунд)", low)
    if match:
        value = int(match.group(1))
        unit = (3600 if match.group(2).startswith("час")
                else 1 if match.group(2).startswith("секунд") else 60)
        return value * unit
    match = re.search(r"(завтра\s+)?в\s+(\d{1,2})(?:[:.\s](\d{2}))?", low)
    if not match:
        return None
    hour = int(match.group(2))
    minute = int(match.group(3) or 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    now = datetime.datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if match.group(1) or target <= now:
        target += datetime.timedelta(days=1)
    return max(1, int((target - now).total_seconds()))


def _reminder_text(command):
    text = REMINDER_TIME_RE.sub(" ", command, count=1)
    text = re.sub(r"^(напомни(?:ть)?|напоминание)\s*", "", text)
    return re.sub(r"\s+", " ", text).strip(" ,.-")


def handle_reminder_command(command):
    if not any(word in command for word in REMINDER_TRIGGERS + ("напоминания", "напоминаний")):
        return None
    if command in ("напоминания", "какие напоминания", "список напоминаний"):
        return reminders.describe()
    if any(word in command for word in ("отмени", "убери", "выключи", "очисти")):
        return "Напоминания убраны" if reminders.cancel() else "Напоминаний нет"
    seconds = _reminder_seconds(command)
    if seconds is None:
        return ("Скажи, когда: «напомни через 10 минут …» "
                "или «напомни в 15:30 …»")
    text = _reminder_text(command)
    if not text:
        return "Что напомнить?"
    reminders.add(text, seconds)
    return f"Напомню: {text}"


def handle_timer_command(command):
    if ("таймер" not in command and "напомни" not in command
            and "напоминание" not in command):
        return None

    if command in ("таймеры", "какие таймеры", "список таймеров", "что с таймерами"):
        return _timers_text()

    if "сколько" in command or "осталось" in command:
        return _timers_text() if timer_mod.list_timers() else "Таймер не запущен"

    name = _timer_name(command)

    if any(word in command for word in ("выключи", "отмени", "стоп", "хватит", "убери")):
        if name and timer_mod.cancel(name=name):
            return f"Убрал таймер «{name}»"
        return timer_mod.stop()

    numbers = re.findall(r"\d+", command)
    if not numbers:
        return "Скажи, на сколько: например, таймер на 5 минут"

    value = int(numbers[0])
    if "час" in command:
        unit, word = 3600, _plural(value, "час", "часа", "часов")
    elif "секунд" in command:
        unit, word = 1, _plural(value, "секунду", "секунды", "секунд")
    else:
        unit, word = 60, _plural(value, "минуту", "минуты", "минут")

    seconds = value * unit
    if seconds <= 0 or seconds > 24 * 3600:
        return "Такой таймер не поставлю"

    timer_mod.start(seconds, command, name=name)
    if name:
        return f"Таймер «{name}» на {value} {word}"
    return f"Таймер на {value} {word}"


def _scenario_weather_text():
    weather = get_weather_now()
    if "Ошибка" in weather:
        return ""
    return f"Сейчас {weather['Температура']}, {weather['Погода']}."


def handle_scenario_command(command):
    """Сценарии «Доброе утро» / «Спокойной ночи» из config.scenarios."""
    name = scenarios.detect(command)
    if not name:
        return None
    settings = scenarios.get(name)
    if not settings.get("enabled", True):
        return None
    parts = []
    say = str(settings.get("say") or "").strip()
    if say:
        parts.append(say)

    if name == "morning":
        if settings.get("weather"):
            weather_text = _scenario_weather_text()
            if weather_text:
                parts.append(weather_text)
        if settings.get("alarms"):
            text = alarm.describe_alarms()
            if text and text != "Будильники не установлены":
                parts.append(text if text.endswith(".") else text + ".")
        if settings.get("reminders"):
            text = reminders.describe()
            if text and "нет" not in text.lower():
                parts.append(text)
        if settings.get("radio"):
            station_name = str(settings.get("radio_station") or "").strip()
            index = (find_station_index(station_name, radio_mod.player.stations)
                     if station_name else None)
            played = (radio_mod.player.start(index) if index is not None
                      else radio_mod.player.start())
            if played:
                parts.append(f"Включаю {played}.")
        try:
            brightness = int(settings.get("brightness") or 0)
        except (TypeError, ValueError):
            brightness = 0
        if 5 <= brightness <= 100:
            value = max(1, int(_max_brightness() * brightness / 100))
            set_backlight(value)
            if ui is not None:
                ui._brightness_saved = value
                ui._screen_on = True
                ui.sleep_pending = False
    else:
        if settings.get("stop_radio") and radio_mod.player.active():
            radio_mod.player.stop()
            parts.append("Радио выключено.")
        if settings.get("stop_timers"):
            had_timers = timer_mod.is_running() or timer_mod.is_ringing()
            timer_mod.stop(silent=True)
            if had_timers:
                parts.append("Таймеры выключены.")
        if settings.get("screen_off") and ui is not None:
            ui.schedule_sleep(6.0)
            parts.append("Экран погаснет.")

    return " ".join(parts) if parts else "Готово."


def process_command(command):
    command = command.lower().strip()

    if command in ("стоп", "хватит", "замолчи", "тихо", "перестань"):
        stop_speech()
        if ui is not None and getattr(ui, "alarm_active", False):
            return alarm.stop_alarm(), None
        if timer_mod.is_ringing():
            return timer_mod.stop(), None
        if radio_mod.player.active():
            return radio_mod.player.stop(), None
        return "Остановил.", None

    if command in ("отмена", "отмени", "отменить", "отмени это", "отмени последнее"):
        stopped = False
        stop_speech()
        if timer_mod.is_running() or timer_mod.is_ringing():
            timer_mod.stop()
            stopped = True
        if radio_mod.player.active():
            radio_mod.player.stop()
            stopped = True
        return ("Отменил." if stopped else "Нечего отменять."), None

    if any(phrase in command for phrase in
           ("забудь всё", "забудь все", "очисти контекст", "новый разговор", "начнём заново")):
        dialogue_history.clear()
        return "Контекст очищен", None

    if timer_mod.is_ringing() and command in ("стоп", "хватит", "замолчи", "выключи"):
        return timer_mod.stop(), None

    reminder_response = handle_reminder_command(command)
    if reminder_response:
        return reminder_response, None

    timer_response = handle_timer_command(command)
    if timer_response:
        return timer_response, None

    if radio_mod.player.active() and command in ("стоп", "хватит", "замолчи", "выключи"):
        return radio_mod.player.stop(), None

    volume_response = handle_volume_command(command)
    if volume_response:
        return volume_response, None

    radio_response = handle_radio_command(command)
    if radio_response:
        return radio_response, None

    scenario_response = handle_scenario_command(command)
    if scenario_response:
        return scenario_response, None

    if "погода" in command and "прогноз" not in command:
        w = get_weather_now()
        if "Ошибка" in w:
            return f"Ошибка: {w['Ошибка']}", w
        text = (f"Сейчас в Москве {w['Температура']}, {w['Погода']}. "
                f"Ощущается как {w['Ощущается']}. Влажность {w['Влажность']}, ветер {w['Ветер']}.")
        return text, w

    if "прогноз" in command:
        days = 7 if "недел" in command or "7" in command else 3
        w = get_weather_forecast(days=days)
        if "Ошибка" in w:
            return f"Ошибка: {w['Ошибка']}", w
        text = f"Прогноз на {days} дней:\n"
        for date, info in w.items():
            text += f"{date}: {info}\n"
        return text, w

    alarm_response = alarm.process_alarm_command(command)
    if alarm_response:
        return alarm_response, None

    addition_response = addition.process_addition_command(command)
    if addition_response:
        return addition_response, None

    calc_response = calc.process_calc_command(command)
    if calc_response:
        return calc_response, None

    quick_response = quick.process_quick_command(command)
    if quick_response:
        return quick_response, None

    if "редактор" in command or "скрипт" in command:
        threading.Thread(target=open_script_editor, daemon=True).start()
        return "Открываю редактор.", None

    executed = run_custom_command(command)
    if executed:
        return f"Выполнено: {executed}", None

    return None, None


# ========================================
# ГОЛОС
# ========================================


class VoiceEngine:
    def __init__(self, model_path):
        if not os.path.exists(model_path):
            print(f"Модель Vosk не найдена: {model_path}", file=sys.stderr)
            esp_panel.report(esp_panel.NODE_MIC, esp_panel.STATE_NOT_FOUND)
            esp_panel.flush(1.0)
            sys.exit(1)
        vosk.SetLogLevel(-1)
        boot_status("Загружаю распознавание речи")
        try:
            self.model = vosk.Model(model_path)
            self.recognizer = vosk.KaldiRecognizer(self.model, AUDIO_RATE)
        except Exception:
            esp_panel.report(esp_panel.NODE_MIC, esp_panel.STATE_EXCEPTION)
            raise
        self.running = True
        self.wake_detected = False
        self.command_text = ""
        self.state = "waiting"
        self.last_text_time = 0
        self._partial_text = ""
        self._partial_since = 0.0
        self._listen_since = 0.0
        self._quiet_since = None
        self.process = None
        self._muted = False
        self._mic_error = False
        self._stop_model = None
        self._stop_rec = None
        self._barge_active = False
        self._barge_ignore_until = 0.0
        threading.Thread(target=self._load_stop_model, daemon=True).start()
        self.level = 0.0          # уровень микрофона 0..1 для индикатора
        self._debug_ts = 0.0
        self._debug_peak = 0
        self.calibrating = False
        self.calib_captures = []
        self.calib_live_text = ""
        self._start_arecord()
        threading.Thread(target=self._listen_loop, daemon=True).start()

    def _start_arecord(self):
        device = get_mic_device()
        cmd = ["arecord", "-D", device, "-f", "S16_LE", "-r", str(AUDIO_RATE),
               "-c", str(AUDIO_CHANNELS), "-t", "raw", "-q"]
        try:
            self.process = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, bufsize=10 ** 6)
        except Exception as exc:
            print(f"Микрофон не запустился: {exc}", file=sys.stderr)
            esp_panel.report(esp_panel.NODE_MIC, esp_panel.STATE_DEVICE)
            raise
        esp_panel.clear(esp_panel.NODE_MIC)
        print(f"Микрофон: {device}")

    def _is_wake_word(self, text):
        compact = text.replace(" ", "").replace("ё", "е")
        return any(word in compact for word in WAKE_COMPACT)

    @staticmethod
    def _strip_wake(text):
        """Убирает слово-активатор из фразы, оставляя саму команду."""
        rest = text
        for word in WAKE_WORDS:
            rest = rest.replace(word, " ")
        return " ".join(rest.split())

    def _load_stop_model(self):
        """Малая модель только для «ЧайОК, стоп» во время озвучки."""
        path = os.path.join(PROJECT_DIR, "vosk-model-small")
        if not os.path.isdir(path):
            return
        try:
            self._stop_model = vosk.Model(path)
            print("[barge] модель для остановки озвучки загружена", file=sys.stderr)
        except Exception as exc:
            print(f"[barge] {exc}", file=sys.stderr)

    @staticmethod
    def _is_barge_stop(text):
        compact = text.replace(" ", "").replace("ё", "е")
        if not any(word in compact for word in ("стоп", "замолчи", "хватит", "перестань")):
            return False
        return "чайок" in compact or "чаек" in compact

    def _barge_stop(self, data):
        if self._stop_model is None:
            return
        try:
            if self._stop_rec is None:
                self._stop_rec = vosk.KaldiRecognizer(self._stop_model, AUDIO_RATE)
            if self._stop_rec.AcceptWaveform(data):
                text = json.loads(self._stop_rec.Result()).get("text", "").lower()
                if self._is_barge_stop(text):
                    stop_speech()
                    self._barge_ignore_until = time.time() + 2.0
                    self._stop_rec.Reset()
            else:
                part = json.loads(self._stop_rec.PartialResult()).get("partial", "").lower()
                if self._is_barge_stop(part):
                    stop_speech()
                    self._barge_ignore_until = time.time() + 2.0
                    self._stop_rec.Reset()
        except Exception:
            self._stop_rec = None

    @staticmethod
    def _amplify(data):
        """Автоусиление: тихую речь тянем к пиковому AGC_TARGET, шум не трогаем."""
        samples = array("h", data)
        if not samples:
            return data
        peak = max(max(samples), -min(samples))
        if peak < NOISE_GATE:
            return data
        gain = min(AGC_MAX, AGC_TARGET / peak)
        if gain <= MIC_GAIN:
            return data
        boosted = array("h", (max(-32768, min(32767, int(value * gain)))
                              for value in samples))
        return boosted.tobytes()

    def _debug_mic(self, data):
        """Раз в секунду пишет уровень в журнал, если включён флаг."""
        if not os.path.exists(MIC_DEBUG_FLAG):
            return
        samples = array("h", data)
        if not samples:
            return
        self._debug_peak = max(self._debug_peak, max(max(samples), -min(samples)))
        now = time.time()
        if now - self._debug_ts < 1.0:
            return
        rms = (sum(value * value for value in samples[::2]) / max(1, len(samples[::2]))) ** 0.5
        print(f"[mic] rms={rms:.0f} peak={self._debug_peak}", file=sys.stderr)
        self._debug_ts = now
        self._debug_peak = 0

    @staticmethod
    def _rms(data):
        """Громкость кадра 0..1 — для индикатора прослушивания."""
        try:
            samples = array("h", data)
        except Exception:
            return 0.0
        if not samples:
            return 0.0
        chunk = samples[::2]  # каждый второй сэмпл — хватает для индикатора
        total = sum(sample * sample for sample in chunk)
        return min(1.0, (total / max(1, len(chunk))) ** 0.5 / 6000.0)

    def _can_end_early(self, partial):
        """Закончить фразу по затихшему частичному тексту, но не на одном активаторе.

        «чай ок», «чаекчаек» и прочие распознанные формы слова-активатора —
        ещё не команда: ждём, пока человек договорит.
        """
        rest = self._strip_wake(partial)
        if not rest:
            return False
        return len(rest.split()) >= EARLY_ENDPOINT_MIN_WORDS or len(rest) >= 10

    def _has_command_text(self):
        """Есть ли после активатора хоть какая-то команда."""
        return bool(self._strip_wake(self.command_text or "").strip()
                    or self._strip_wake(self._partial_text or "").strip())

    def _finish_listening(self, partial=""):
        """Закончить приём команды: дописать частичный текст и перейти к ответу."""
        partial = (partial or "").strip()
        if partial:
            self.command_text = (self.command_text + " " + partial).strip()
        self.state = "processing"

    def _start_listening(self, beep=True):
        global followup_until
        self.state = "listening"
        self.wake_detected = True
        if beep:
            play_effect(ACTIVATION_SOUND, level=1.0)
        self.command_text = ""
        self.last_text_time = time.time()
        self._partial_text = ""
        self._partial_since = 0.0
        self._listen_since = time.time()
        self._quiet_since = None
        followup_until = 0.0
        # пока ждём команду, радио приглушается
        if radio_mod.player.active():
            radio_mod.player.duck()

    def _in_followup(self, text):
        """Окно после ответа: слушаем уточнение без слова-активатора."""
        return bool(text) and time.time() < followup_until

    def _capture_for_calib(self, text):
        """Копит любое услышанное слово как алиас для «ЧайОК»."""
        compact = text.replace(" ", "").replace("ё", "е")
        # размер до здравого смысла (обычно 1–3 слова)
        word = compact[:24]
        if word and word not in self.calib_captures:
            self.calib_captures.append(word)
            self.last_text_time = time.time()
        self.calib_live_text = text

    def _listen_loop(self):
        while self.running:
            if not self.process or not self.process.stdout:
                time.sleep(0.1)
                continue
            data = self.process.stdout.read(AUDIO_CHUNK)
            if not data:
                if self.process.poll() is not None:
                    if not self._mic_error:
                        self._mic_error = True
                        esp_panel.report(esp_panel.NODE_MIC, esp_panel.STATE_DEVICE)
                        print("Микрофон: поток arecord завершился", file=sys.stderr)
                    time.sleep(1.0)
                else:
                    time.sleep(0.05)
                continue
            if self._mic_error:
                self._mic_error = False
                esp_panel.clear(esp_panel.NODE_MIC)
                print("Микрофон: поток восстановлен", file=sys.stderr)

            self.level = self.level * 0.6 + self._rms(data) * 0.4
            self._debug_mic(data)
            data = self._amplify(data)

            # Пока говорим, основной распознаватель молчит, но малая модель
            # слушает только «ЧайОК, стоп», чтобы можно было прервать озвучку.
            playing = audio_guard.audio_playing.is_set()
            if playing:
                if not self._barge_active:
                    self._barge_active = True
                    self._barge_ignore_until = time.time() + 1.0
                    if self._stop_rec is not None:
                        self._stop_rec.Reset()
                elif time.time() >= self._barge_ignore_until:
                    self._barge_stop(data)
            elif self._barge_active:
                self._barge_active = False
                if self._stop_rec is not None:
                    self._stop_rec.Reset()

            # поток читаем всегда (иначе ALSA захлёбывается), но пока говорим
            # сами — кадры в распознавание не отдаём
            muted = audio_guard.audio_playing.is_set() or is_generating
            if muted:
                if not self._muted:
                    self._muted = True
                    self.recognizer.Reset()
                    self.command_text = ""
                    # сигнал активации глушит микрофон на секунду — уже начатое
                    # слушание не отменяем, иначе экран навсегда остаётся Ready
                    if self.state != "listening":
                        self.state = "waiting"
                        self.wake_detected = False
                continue
            if self._muted:
                self._muted = False
                self.recognizer.Reset()

            try:
                accepted = self.recognizer.AcceptWaveform(data)
            except Exception as exc:
                print(f"[mic] распознавание сброшено: {exc}", file=sys.stderr)
                try:
                    self.recognizer = vosk.KaldiRecognizer(self.model, AUDIO_RATE)
                except Exception:
                    pass
                continue
            if accepted:
                res = json.loads(self.recognizer.Result())
                text = res.get("text", "").lower().strip()
                if text and os.path.exists(MIC_DEBUG_FLAG):
                    print(f"[mic] финал: {text}", file=sys.stderr)
                if self.calibrating:
                    if text:
                        self._capture_for_calib(text)
                elif self.state == "waiting":
                    if self._is_wake_word(text) or self._in_followup(text):
                        in_followup = self._in_followup(text)
                        rest = text if in_followup else self._strip_wake(text)
                        self._start_listening(beep=not rest)
                        # «ЧайОК, как дела» приходит одной фразой — команду не теряем
                        if rest:
                            self.command_text = rest
                            self.last_text_time = time.time()
                elif self.state == "listening":
                    if text:
                        self.command_text += " " + text
                        self.last_text_time = time.time()
                        self._partial_text = ""
                        self._partial_since = 0.0
            else:
                part = json.loads(self.recognizer.PartialResult())
                pt = part.get("partial", "").lower()
                if self.calibrating:
                    self.calib_live_text = pt
                elif pt:
                    if self.state == "waiting" and self._is_wake_word(pt):
                        # если в частичной фразе уже есть команда — сигналом не глушим
                        self._start_listening(beep=not self._strip_wake(pt))
                    elif self.state == "listening":
                        if pt != self._partial_text:
                            self._partial_text = pt
                            self._partial_since = time.time()
                            # тишину меряем по последнему изменению текста, а не по
                            # каждому кадру: фоновый шум иначе держит слушание вечно
                            self.last_text_time = time.time()
                        elif (EARLY_ENDPOINT > 0 and self._partial_since
                              and time.time() - self._partial_since >= EARLY_ENDPOINT
                              and self._can_end_early(pt)):
                            # текст не меняется — человек договорил, не ждём 2,5 с
                            self._finish_listening(pt)

            if self.state == "listening":
                now = time.time()
                if self.level >= SILENCE_LEVEL:
                    self._quiet_since = None
                elif self._quiet_since is None:
                    self._quiet_since = now
                if (self._quiet_since is not None
                        and now - self._quiet_since >= SILENCE_SECONDS
                        and self._has_command_text()):
                    # в микрофоне тихо — человек договорил, не слушаем фоновый шум
                    self._finish_listening(self._partial_text)
                elif self._listen_since and now - self._listen_since >= MAX_LISTEN_SECONDS:
                    self._finish_listening(self._partial_text)
                elif now - self.last_text_time > COMMAND_SILENCE:
                    self.state = "processing"
            time.sleep(0.01)

    def get_command(self):
        if self.state == "processing":
            cmd = self.command_text.strip().lower()
            self.command_text = ""
            self.state = "waiting"
            self._partial_text = ""
            self._partial_since = 0.0
            for word in WAKE_WORDS:
                cmd = cmd.replace(word, "").strip()
            if radio_mod.player.active():
                radio_mod.player.restore()
            if not cmd:
                # услышали только «ЧайОК»: команды нет, ждём следующую фразу,
                # а не отвечаем «привет» из quick.py
                print("[mic] после активатора нет команды — жду фразу", file=sys.stderr)
                self.wake_detected = True
                return None
            return cmd
        return None

    def is_wake_detected(self):
        if self.wake_detected:
            self.wake_detected = False
            return True
        return False

    def close(self):
        self.running = False
        if self.process:
            try:
                self.process.terminate()
            except Exception:
                pass


# ========================================
# ИНТЕРФЕЙС
# ========================================

_logo_cache = None


def get_logo():
    global _logo_cache
    if _logo_cache is None:
        try:
            _logo_cache = pygame.transform.scale(
                pygame.image.load(os.path.join(PROJECT_DIR, "logo.png")), (50, 50)
            )
        except Exception:
            _logo_cache = False
    return _logo_cache


def wrap_text(text, font, max_width):
    words = text.replace("\n", " ").split(" ")
    lines = []
    current = ""
    for word in words:
        test = current + word + " "
        if font.size(test)[0] < max_width:
            current = test
        else:
            if current:
                lines.append(current.strip())
            current = word + " "
    if current:
        lines.append(current.strip())
    return lines


SCREEN_BACKGROUNDS = {"main": 0, "radio": 95, "idle": 130}
SCREEN_BRIGHTNESS = {"main": 34}
CARD_BACKDROP_CACHE = {}
# (zoom, anchor_y): 1.55 и низ картинки поднимают волну над карточкой со станцией
SCREEN_CROP = {"radio": (1.55, 1.0)}


WALLPAPER_DIR = os.path.join(PROJECT_DIR, "wallpapers")

CUSTOM_WALLPAPERS = {
    "main": ("main", "wallpaper_main"),
    "radio": ("radio", "wallpaper_radio"),
    "idle": ("idle", "wallpaper_idle"),
}


def screen_background(kind):
    """Своя обои из настроек → bg_<kind>_<season> → bg_<kind> → bg_<season>."""
    _stem, key = CUSTOM_WALLPAPERS.get(kind, (kind, None))
    custom = wallpapers_mod.custom_wallpaper(config.get("screen", default={}) or {},
                                             WALLPAPER_DIR, key)
    if custom:
        return custom
    month = datetime.date.today().month
    if month in (3, 4, 5):
        season = "spring"
    elif month in (6, 7, 8):
        season = "summer"
    elif month in (9, 10, 11):
        season = "autumn"
    else:
        season = "winter"
    for stem in (f"bg_{kind}_{season}", f"bg_{kind}", f"bg_{season}"):
        for ext in (".jpg", ".png"):
            path = os.path.join(PROJECT_DIR, stem + ext)
            if os.path.exists(path):
                return path
    return None


def load_cover(path, size, zoom=1.0, anchor_y=0.5):
    """Заполняет экран картинкой с обрезкой краёв — без растягивания."""
    image = pygame.image.load(path).convert()
    src_w, src_h = image.get_size()
    dst_w, dst_h = size
    scale = max(dst_w / src_w, dst_h / src_h) * zoom
    image = pygame.transform.smoothscale(
        image, (max(dst_w, round(src_w * scale)), max(dst_h, round(src_h * scale))))
    width, height = image.get_size()
    # anchor_y: 0 — верх картинки, 1 — низ; так волну радио можно поднять выше
    return image.subsurface(((width - dst_w) // 2, int((height - dst_h) * anchor_y),
                             dst_w, dst_h)).copy()


def card_backdrop(rect, path, alpha):
    """Картинка-подложка под текстом ответа, обрезанная по скруглённым углам."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    key = (path, mtime, rect.width, rect.height, alpha)
    cached = CARD_BACKDROP_CACHE.get(key)
    if cached is not None:
        return cached if cached.get_width() else None
    try:
        image = load_cover(path, (rect.width, rect.height)).convert_alpha()
    except Exception as e:
        print(f"[экран] подложка {os.path.basename(path)}: {e}", file=sys.stderr)
        CARD_BACKDROP_CACHE.clear()
        CARD_BACKDROP_CACHE[key] = pygame.Surface((0, 0), pygame.SRCALPHA)
        return None
    mask = pygame.Surface((rect.width, rect.height), pygame.SRCALPHA)
    draw_rounded_rect(mask, (255, 255, 255, 255),
                      pygame.Rect(0, 0, rect.width, rect.height), radius=8)
    image.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
    image.set_alpha(alpha)
    if len(CARD_BACKDROP_CACHE) > 8:
        CARD_BACKDROP_CACHE.clear()
    CARD_BACKDROP_CACHE[key] = image
    return image


class ChayOKUI:
    def __init__(self):
        self.status = "Ready"
        self.response = "Я ЧайОК, голосовой помощник."
        self.last_response = self.response
        self.reveal = 0.0          # сколько символов ответа уже показано
        self._last_tick = pygame.time.get_ticks()
        self.subtext = "Скажи 'ЧайОК' или нажми кнопку"
        self.weather_data = None
        self.show_buttons = True
        self.alarm_active = False
        self.timer_active = False
        self.alarm_stop_rect = None
        self.setup_buttons()
        self.voice = None
        self.last_activity = time.time()
        self.idle = False
        self.sleep_pending = False
        self.sleep_at = 0.0
        self._bg_cache = {}
        self._screen_on = True
        self._brightness_saved = _max_brightness()
        self.settings_open = False
        self.settings_message = ""
        self.calib_start = 0.0
        self.calib_max = 0.0
        self.calib_result = ""
        self.stop_rect = None
        set_backlight(self._brightness_saved)  # выйти из притухания прошлого запуска

    def touch(self):
        self.last_activity = time.time()
        self.idle = False
        self.sleep_pending = False

    def schedule_sleep(self, delay=6.0):
        """Погасить экран после сценария (когда договорит и стихнет)."""
        self.sleep_pending = True
        self.sleep_at = time.time() + float(delay)

    def sleep_screen(self):
        self.sleep_pending = False
        self._screen_on = False
        self._brightness_saved = _max_brightness()
        set_backlight(0)
        self.last_activity = 0.0
        self.idle = True
        print("[scenario] экран погашен", file=sys.stderr)

    def _paint_bg(self, kind):
        """Кладёт затемнённый фон экрана. Готовый кадр кэшируется."""
        alpha = SCREEN_BACKGROUNDS.get(kind, 150)
        path = screen_background(kind)
        try:
            mtime = os.path.getmtime(path) if path else 0
        except OSError:
            mtime = 0
        key = (path, mtime, alpha)
        background = self._bg_cache.get(key)
        if background is None:
            background = False
            if path:
                try:
                    zoom, anchor = SCREEN_CROP.get(kind, (1.0, 0.5))
                    image = load_cover(path, (SCREEN_WIDTH, SCREEN_HEIGHT), zoom, anchor)
                    bright = SCREEN_BRIGHTNESS.get(kind)
                    if bright:
                        image.fill((bright, bright, bright), special_flags=pygame.BLEND_RGB_ADD)
                    if alpha:
                        veil = pygame.Surface((SCREEN_WIDTH, SCREEN_HEIGHT), pygame.SRCALPHA)
                        veil.fill((6, 10, 14, alpha))
                        image.blit(veil, (0, 0))
                    background = image
                except Exception as exc:
                    print(f"[bg] не загрузить {path}: {exc}", file=sys.stderr)
            self._bg_cache[key] = background
        if background:
            screen.blit(background, (0, 0))
        else:
            screen.fill(COLORS["bg"])

    def _player_rects(self):
        y = 366
        centers = {"prev": SCREEN_WIDTH // 2 - 110, "stop": SCREEN_WIDTH // 2,
                   "next": SCREEN_WIDTH // 2 + 110}
        return {key: pygame.Rect(cx - 34, y, 68, 68) for key, cx in centers.items()}

    def _draw_player(self):
        """Круглые кнопки плеера: назад, стоп, вперёд."""
        mouse = pygame.mouse.get_pos()
        self.player_rects = self._player_rects()
        for key, rect in self.player_rects.items():
            color = COLORS["button_hover"] if rect.collidepoint(mouse) else COLORS["button"]
            pygame.draw.circle(screen, color, rect.center, 32)
            cx, cy = rect.center
            if key == "stop":
                pygame.draw.rect(screen, (255, 255, 255), pygame.Rect(cx - 10, cy - 10, 20, 20))
            else:
                direction = -1 if key == "prev" else 1
                for offset in (-11, 1):
                    tip = cx + direction * (offset + 10)
                    pygame.draw.polygon(screen, (255, 255, 255), [
                        (cx + direction * offset, cy - 12),
                        (cx + direction * offset, cy + 12),
                        (tip, cy),
                    ])

    def _card(self, rect, border):
        """Полупрозрачная карточка — фон просвечивает."""
        surface = pygame.Surface(rect.size, pygame.SRCALPHA)
        draw_rounded_rect(surface, (*COLORS["card_bg"], 200),
                          pygame.Rect(0, 0, rect.width, rect.height), radius=8)
        screen.blit(surface, rect.topleft)
        pygame.draw.rect(screen, border, rect, 1, border_radius=8)

    def _draw_idle(self):
        """Заставка: сезонный фон, крупные часы, дата, подсказка."""
        self._paint_bg("idle")
        if holiday_mode():
            draw_snow(screen, pygame.time.get_ticks() / 1000.0)

        now = datetime.datetime.now()

        def centered(text, font, color, y):
            shadow = font.render(text, True, (4, 8, 12))
            screen.blit(shadow, shadow.get_rect(center=(SCREEN_WIDTH // 2 + 2, y + 3)))
            rendered = font.render(text, True, color)
            screen.blit(rendered, rendered.get_rect(center=(SCREEN_WIDTH // 2, y)))

        centered(now.strftime("%H:%M"), font_idle_clock, COLORS["text"], 200)
        centered(f"{WEEKDAYS[now.weekday()]}, {now.day} {MONTHS[now.month - 1]}",
                 font_idle_date, COLORS["text"], 292)
        centered("скажи «ЧайОК»", font_idle_hint, COLORS["primary"], 444)
        self._draw_panel_qr(24, 314, 140, label=True)
        self._draw_battery(458)
        if holiday_mode():
            seconds = pygame.time.get_ticks() / 1000.0
            draw_garland_lights(screen, seconds)
            draw_garland_ornaments(screen, seconds)

    def _draw_panel_qr(self, x, y, box_size, label=False):
        """QR на панель ЧайОК в светлой карточке (тёмные модули на светлом)."""
        try:
            url = get_panel_url()
            card = pygame.Rect(x, y, box_size, box_size)
            draw_rounded_rect(screen, (244, 249, 247), card, radius=10)
            image = _qr_surface(url, box_size - 12)
            if image:
                screen.blit(image, image.get_rect(center=card.center))
            if label:
                text = font_tiny.render("панель", True, COLORS["text_dim"])
                screen.blit(text, (x, y - 16))
        except Exception as exc:
            print(f"[qr] {exc}", file=sys.stderr)

    def _draw_battery(self, y=432, right=SCREEN_WIDTH - 30):
        """Иконка батареи + текст, выровнено вправо. Ничего не рисует без батареи."""
        level, state = get_battery_status()
        if level is None:
            return
        if state == "charging":
            label = f"{level}% · заряжается"
            color = COLORS["salad"]
        elif state == "discharging":
            label = f"{level}% · от батареи"
            color = COLORS["text_dim"]
        else:
            label = f"{level}%"
            color = (COLORS["salad"] if level > 60
                     else COLORS["accent"] if level > 30 else COLORS["error"])
        rendered = font_small.render(label, True, color)
        text_x = right - rendered.get_width()
        draw_battery_icon(screen, text_x - 8, y - 1, level, state, COLORS)
        screen.blit(rendered, (text_x, y))

    def setup_buttons(self):
        btn_w, btn_h, spacing = 105, 45, 6
        y = 360
        button_defs = [
            ("Привет", "привет"),
            ("Погода", "погода"),
            ("Прогноз", "прогноз на неделю"),
            ("Радио", "__radio__"),
            ("Будильник", "__alarm_editor__"),
            ("", "__settings__"),
            ("Выключить", "__shutdown__"),
        ]
        total_w = len(button_defs) * (btn_w + spacing) - spacing
        start_x = (SCREEN_WIDTH - total_w) // 2
        self.buttons = []
        for i, (label, command) in enumerate(button_defs):
            self.buttons.append({
                "rect": pygame.Rect(start_x + i * (btn_w + spacing), y, btn_w, btn_h),
                "label": label,
                "command": command,
                "hover": False,
            })

    def show_alarm(self, level, label):
        self.alarm_active = True
        self.status = f"Р‘РЈР”РР›Р¬РќРРљ: {label}"
        self.response = "Нажми СТОП"
        self.subtext = "Повтор каждые 5 минут"
        self.show_buttons = False
        self.update_display_alarm()

    def _draw_state_indicator(self, rect, now_ms):
        """Три состояния: говорим, думаем, слушаем."""
        seconds = now_ms / 1000.0
        center = (rect.centerx, rect.centery)

        if audio_guard.audio_playing.is_set():
            pulse = 12 + 3 * math.sin(seconds * 7)
            pygame.draw.circle(screen, COLORS["primary"], center, int(pulse), 2)
            pygame.draw.circle(screen, COLORS["secondary"], center, int(pulse) + 5, 1)
            return

        if is_generating:
            for index in range(3):
                angle = seconds * 4 + index * (2 * math.pi / 3)
                x = center[0] + math.cos(angle) * 15
                y = center[1] + math.sin(angle) * 15
                glow = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(seconds * 6 + index * 2))
                color = tuple(int(channel * glow) for channel in COLORS["accent"])
                pygame.draw.circle(screen, color, (int(x), int(y)), 4)
            return

        if self.voice is not None and getattr(self.voice, "state", "") == "listening":
            level = getattr(self.voice, "level", 0.0)
            radius = 11 + 4 * math.sin(seconds * 5) + 14 * level
            pygame.draw.circle(screen, COLORS["secondary"], center, int(radius), 2)
            pygame.draw.circle(screen, COLORS["primary"], center, int(radius) + 5, 1)

    def _draw_stop_screen(self, status_text):
        screen.fill(COLORS["bg"])
        if holiday_mode():
            draw_garland(screen, pygame.time.get_ticks() / 1000.0)
        screen.blit(font_title.render("ChayOK", True, COLORS["primary"]), (30, 20))
        screen.blit(font_status.render(status_text, True, COLORS["error"]), (30, 110))
        sub = font_small.render("Скажи «стоп» или нажми кнопку", True, COLORS["text_dim"])
        screen.blit(sub, (30, 160))
        btn_rect = pygame.Rect(SCREEN_WIDTH // 2 - 150, SCREEN_HEIGHT // 2 + 30, 300, 80)
        draw_rounded_rect(screen, (200, 30, 30), btn_rect, radius=12)
        btn_text = font_title.render("СТОП", True, (255, 255, 255))
        screen.blit(btn_text, btn_text.get_rect(center=btn_rect.center))
        self.alarm_stop_rect = btn_rect
        pygame.display.flip()

    def update_display_alarm(self):
        self._draw_stop_screen(self.status)

    def show_timer(self):
        if not self.timer_active:
            self.timer_active = True
            self.show_buttons = False
        self._draw_stop_screen("ТАЙМЕР: время вышло")

    def _settings_rects(self):
        return {
            "close": pygame.Rect(716, 16, 48, 44),
            "accents": [pygame.Rect(40 + index * 70, 96, 44, 44)
                        for index in range(len(ACCENT_PALETTE))],
            "calib": pygame.Rect(40, 200, 250, 44),
            "alarm": pygame.Rect(40, 310, 200, 44),
            "script": pygame.Rect(260, 310, 200, 44),
            "debug": pygame.Rect(40, 374, 510, 44),
            "reset": pygame.Rect(480, 310, 280, 44),
        }

    def open_settings(self):
        self.settings_open = True
        self.settings_message = ""
        stop_speech()
        self.touch()
        self.update_display()

    def close_settings(self):
        self.settings_open = False
        self.touch()
        self.update_display()

    def _settings_button(self, rect, label, active=False):
        hover = rect.collidepoint(pygame.mouse.get_pos())
        color = (COLORS["button_hover"] if hover else
                 COLORS["primary"] if active else COLORS["button"])
        draw_rounded_rect(screen, color, rect, radius=8)
        text = font_button.render(label, True, (255, 255, 255))
        screen.blit(text, text.get_rect(center=rect.center))

    def _save_settings(self, audio=None, accent=None):
        cfg = config.as_dict()
        if accent is not None:
            cfg.setdefault("ui", {})["accent"] = accent
        if audio:
            cfg.setdefault("audio", {}).update(audio)
        try:
            config.save(cfg)
        except Exception as exc:
            print(f"[settings] {exc}", file=sys.stderr)
            self.settings_message = "Не удалось сохранить"

    def _start_calibration(self):
        if not self.voice:
            self.settings_message = "Микрофон ещё не готов"
            return
        self.calib_start = time.time()
        self.calib_max = 0.0
        self.calib_result = ""
        self.voice.calibrating = True
        self.voice.calib_captures = []
        self.voice.calib_live_text = ""
        self.voice.state = "waiting"
        self.voice.wake_detected = False
        self.settings_message = "Скажите любое слово — сохраню как алиас «ЧайОК»"

    def _finish_calibration(self):
        global AGC_TARGET, AGC_MAX
        if not self.calib_start:
            return
        level = self.calib_max
        if level < 0.15:
            target, max_gain = 26000.0, 10.0
            verdict = "Тихо — усиление повышено"
        elif level > 0.65:
            target, max_gain = 17000.0, 4.0
            verdict = "Громко — усиление снижено"
        else:
            target, max_gain = 20000.0, 6.0
            verdict = "Уровень хороший"
        AGC_TARGET = target
        AGC_MAX = max_gain
        self._save_settings(audio={"agc_target": target, "agc_max": max_gain})
        self.calib_result = f"{verdict} (уровень {level:.2f})"
        self.calib_start = 0.0
        if self.voice:
            self.voice.calibrating = False
            self.voice.calib_live_text = ""
        variants = self._merge_wake_words()
        self.settings_message = f"Калибровка сохранена · алиасы: {variants}"

    def _merge_wake_words(self):
        """Дополняет wake_words распознанными вариантами и обновляет конфиг."""
        global WAKE_WORDS, WAKE_COMPACT
        captures = [str(c).strip() for c in
                    getattr(getattr(self, "voice", None), "calib_captures", []) or []]
        merged = []
        for word in list(WAKE_WORDS) + captures:
            if word and word not in merged:
                merged.append(word)
        try:
            cfg = config.as_dict()
            cfg.setdefault("voice_input", {})["wake_words"] = merged
            config.save(cfg)
        except Exception as exc:
            print(f"[settings] не сохранить wake_words: {exc}", file=sys.stderr)
        WAKE_WORDS = merged
        WAKE_COMPACT = [word.replace(" ", "").replace("ё", "е") for word in merged]
        return ", ".join(merged)

    def _reset_settings(self):
        global AGC_TARGET, AGC_MAX
        apply_accent(ACCENT_DEFAULT)
        AGC_TARGET = 20000.0
        AGC_MAX = 6.0
        self._save_settings(audio={"agc_target": 20000.0, "agc_max": 6.0, "gain": 1.0},
                            accent=ACCENT_DEFAULT)
        self.calib_start = 0.0
        self.calib_result = ""
        if self.voice:
            self.voice.calibrating = False
            self.voice.calib_captures = []
            self.voice.calib_live_text = ""
        self.settings_message = "Вернул настройки по умолчанию"

    def _draw_settings(self):
        screen.fill(COLORS["bg"])
        rects = self._settings_rects()
        screen.blit(font_status.render("Настройки", True, COLORS["text"]), (40, 20))

        close = rects["close"]
        draw_rounded_rect(screen, COLORS["button"], close, radius=8)
        cross = font_status.render("×", True, (255, 255, 255))
        screen.blit(cross, cross.get_rect(center=close.center))
        self._draw_panel_qr(SCREEN_WIDTH - 40 - 98, 68, 98)

        screen.blit(font_small.render("АКЦЕНТНЫЙ ЦВЕТ", True, COLORS["text_dim"]), (40, 72))
        current_name = next((name for name, value, _ in ACCENT_PALETTE
                             if value.lower() == ACCENT_CURRENT.lower()), "")
        if current_name:
            screen.blit(font_small.render(f"· {current_name}", True, COLORS["primary"]), (228, 72))
        for (_name, value, rgb), rect in zip(ACCENT_PALETTE, rects["accents"]):
            pygame.draw.circle(screen, rgb, rect.center, 18)
            if value.lower() == ACCENT_CURRENT.lower():
                pygame.draw.circle(screen, (255, 255, 255), rect.center, 22, 2)

        screen.blit(font_small.render("МИКРОФОН", True, COLORS["text_dim"]), (40, 178))
        active = bool(self.calib_start)
        self._settings_button(rects["calib"],
                              "Идёт калибровка…" if active else "Калибровать алиасы",
                              active=active)
        bar = pygame.Rect(310, 200, 450, 44)
        draw_rounded_rect(screen, COLORS["card_bg"], bar, radius=8)
        pygame.draw.rect(screen, COLORS["border"], bar, 1, border_radius=8)

        if active:
            elapsed = time.time() - self.calib_start
            raw_level = float(getattr(self.voice, "level", 0.0)) if self.voice else 0.0
            self.calib_max = max(self.calib_max, raw_level)
            fill = max(0.0, min(1.0, self.calib_max))
            if fill > 0:
                draw_rounded_rect(
                    screen, COLORS["salad"],
                    pygame.Rect(bar.x + 2, bar.y + 2, int((bar.width - 4) * fill), bar.height - 4),
                    radius=6)
            got = len(getattr(self.voice, "calib_captures", [])) if self.voice else 0
            live = (getattr(self.voice, "calib_live_text", "") if self.voice else "").strip()
            hint = f"Слышу: {live or '…'} · вариантов {got}"
            if elapsed >= 5 or got >= 3:
                self._finish_calibration()
                hint = self.calib_result
        else:
            hint = self.calib_result or "Нажмите и скажите слово — сохраню алиас"
        screen.blit(font_small.render(hint, True, COLORS["text"]), (310, 250))

        screen.blit(font_small.render("БЫСТРЫЕ КОМАНДЫ", True, COLORS["text_dim"]), (40, 288))
        self._settings_button(rects["alarm"], "Будильник")
        self._settings_button(rects["script"], "Команды")
        self._settings_button(rects["reset"], "Вернуть как было")

        screen.blit(font_small.render("ЭКРАН", True, COLORS["text_dim"]), (40, 358))
        debug_on = bool(config.get("screen", "debug_line", default=True))
        self._settings_button(rects["debug"],
                              "Отладка: ВКЛ" if debug_on else "Отладка: ВЫКЛ",
                              active=debug_on)

        if self.settings_message:
            screen.blit(font_small.render(self.settings_message, True, COLORS["salad"]), (40, 424))
        hint = "«ЧайОК, стоп» — прервать озвучку · «повтори» · «отмена»"
        screen.blit(font_tiny.render(hint, True, COLORS["text_dim"]), (40, 452))

    def _handle_settings_click(self, pos):
        rects = self._settings_rects()
        if rects["close"].collidepoint(pos):
            self.close_settings()
            return True
        for (name, value, _rgb), rect in zip(ACCENT_PALETTE, rects["accents"]):
            if rect.collidepoint(pos):
                apply_accent(value)
                self._save_settings(accent=value)
                self.settings_message = f"Акцент: {name.lower()}"
                self.touch()
                self.update_display()
                return True
        if rects["calib"].collidepoint(pos):
            self._start_calibration()
            self.update_display()
            return True
        if rects["alarm"].collidepoint(pos):
            self.close_settings()
            threading.Thread(target=open_alarm_editor, daemon=True).start()
            return True
        if rects["script"].collidepoint(pos):
            self.close_settings()
            threading.Thread(target=open_script_editor, daemon=True).start()
            return True
        if rects["debug"].collidepoint(pos):
            cfg = config.as_dict()
            screen_cfg = cfg.setdefault("screen", {})
            screen_cfg["debug_line"] = not bool(screen_cfg.get("debug_line", True))
            try:
                config.save(cfg)
            except Exception as exc:
                print(f"[settings] {exc}", file=sys.stderr)
            self.settings_message = ("Отладка включена" if screen_cfg["debug_line"]
                                     else "Отладка выключена")
            self.touch()
            self.update_display()
            return True
        if rects["reset"].collidepoint(pos):
            self._reset_settings()
            self.touch()
            self.update_display()
            return True
        self.touch()
        return True

    def handle_click(self, pos):
        global is_generating
        if self.settings_open:
            return self._handle_settings_click(pos)
        if (self.stop_rect and audio_guard.audio_playing.is_set()
                and self.stop_rect.collidepoint(pos)):
            stop_speech()
            self.response = "Остановил."
            self.status = "Ready"
            self.update_display()
            return True
        if self.idle:
            self.touch()
            self.update_display()
            return True
        if radio_mod.player.active():
            rects = getattr(self, "player_rects", None) or self._player_rects()
            if rects["stop"].collidepoint(pos):
                self.response = radio_mod.player.stop()
                self.update_display()
                return True
            for key, action in (("prev", radio_mod.player.prev_station),
                                ("next", radio_mod.player.next_station)):
                if rects[key].collidepoint(pos):
                    name = action()
                    self.response = f"Радио: {name}" if name else "Не вышло переключить"
                    self.update_display()
                    return True
        if self.timer_active and self.alarm_stop_rect and self.alarm_stop_rect.collidepoint(pos):
            timer_mod.stop()
            self.timer_active = False
            self.show_buttons = True
            self.status = "Ready"
            self.response = "Таймер выключен"
            self.update_display()
            return True
        if self.alarm_active and self.alarm_stop_rect and self.alarm_stop_rect.collidepoint(pos):
            alarm.stop_alarm()
            self.alarm_active = False
            self.show_buttons = True
            self.status = "Ready"
            self.response = "Будильник выключен"
            self.update_display()
            return True
        if not self.alarm_active and not is_generating:
            for btn in self.buttons:
                if btn["rect"].collidepoint(pos):
                    if btn["command"] == "__alarm_editor__":
                        threading.Thread(target=open_alarm_editor, daemon=True).start()
                        self.response = "Открываю редактор будильника."
                    elif btn["command"] == "__settings__":
                        self.open_settings()
                        return True
                    elif btn["command"] == "__radio__":
                        if radio_mod.player.active():
                            self.response = radio_mod.player.stop()
                        else:
                            name = radio_mod.player.start()
                            self.response = f"Радио: {name}" if name else "Не удалось включить радио"
                        self.update_display()
                    elif btn["command"] == "__shutdown__":
                        self.response = "Выключаю..."
                        self.update_display()
                        speak_piper_sync("Выключаю")
                        time.sleep(1)
                        subprocess.run(["sudo", "shutdown", "-h", "now"])
                        pygame.quit()
                        sys.exit(0)
                    else:
                        self.execute_command(btn["command"])
                    return True
        return False

    def execute_command(self, command):
        global is_generating
        if is_generating:
            return
        normalized = command.strip().lower().rstrip(" .!…")
        if normalized in ("повтори", "повтори последнее", "скажи еще раз",
                          "скажи ещё раз", "еще раз", "ещё раз"):
            text = self.last_response or "Пока нечего повторять."
            self.response = text
            self.status = "Response:"
            self.reveal = 0.0
            self.update_display()
            speak_piper(text)
            return
        self.status = "Thinking..."
        self.reveal = 0.0
        self.update_display()

        response, weather = process_command(command)

        if response is not None:
            self.response = response
            self.last_response = response
            self.status = "Response:"
            self.weather_data = weather
            self.update_display()
            speak_piper(response)
        else:
            self.weather_data = None
            threading.Thread(target=ask_llm_streaming, args=(command, self), daemon=True).start()

    def update_status(self, status, subtext=""):
        self.status = status
        self.subtext = subtext
        self.touch()
        self.update_display()

    def update_display(self):
        # отладочные флаги: открыть настройки или разбудить экран один раз
        if os.path.exists("/tmp/chayok_wake"):
            try:
                os.unlink("/tmp/chayok_wake")
            except Exception:
                pass
            self.settings_open = False
            self.touch()
        if not self.settings_open and os.path.exists("/tmp/chayok_settings"):
            try:
                os.unlink("/tmp/chayok_settings")
            except Exception:
                pass
            self.settings_open = True
        voice_busy = bool(self.voice and getattr(self.voice, "state", "waiting") != "waiting")
        busy = (self.alarm_active or self.timer_active or radio_mod.player.active()
                or voice_busy or audio_guard.audio_playing.is_set() or is_generating
                or self.settings_open)
        if busy:
            self.last_activity = time.time()
            if self.sleep_pending and (voice_busy or radio_mod.player.active()
                                       or self.alarm_active or self.timer_active):
                self.sleep_pending = False
        was_idle = self.idle
        self.idle = not busy and (time.time() - self.last_activity >= IDLE_AFTER)
        if self.idle != was_idle:
            print("[idle] заставка " + ("включена" if self.idle else "скрыта"), file=sys.stderr)
        if self.settings_open:
            self._draw_settings()
            pygame.display.flip()
            return
        if self.idle:
            # Подсветку не трогаем: у этой DSI-панели баг, экран гаснет
            # вместо притухания. Показываем только заставку с часами.
            self._draw_idle()
            pygame.display.flip()
            return

        if not self._screen_on:
            set_backlight(self._brightness_saved)
            self._screen_on = True
            print("[idle] экран включён", file=sys.stderr)

        self._paint_bg("radio" if radio_mod.player.active() else "main")
        if holiday_mode():
            # снег и гирлянда под интерфейсом: надписи и карточки остаются читаемыми
            draw_garland(screen, pygame.time.get_ticks() / 1000.0)

        # посимвольный вывод ответа
        now_ms = pygame.time.get_ticks()
        delta = min(0.25, max(0.0, (now_ms - self._last_tick) / 1000.0))
        self._last_tick = now_ms
        full_text = self.response or ""
        if self.reveal < len(full_text):
            self.reveal = min(len(full_text), self.reveal + delta * 60)
        elif self.reveal > len(full_text):
            self.reveal = len(full_text)
        visible_text = full_text[:int(self.reveal)]

        now = datetime.datetime.now()
        clock = font_clock.render(now.strftime("%H:%M"), True, COLORS["primary"])
        screen.blit(clock, (SCREEN_WIDTH - 30 - clock.get_width(), 6))
        date_text = f"{WEEKDAYS[now.weekday()]}, {now.day} {MONTHS[now.month - 1]}"
        rendered_date = font_tiny.render(date_text, True, COLORS["text_dim"])
        screen.blit(rendered_date, (SCREEN_WIDTH - 30 - rendered_date.get_width(), 54))

        screen.blit(font_title.render("ChayOK", True, COLORS["primary"]), (30, 12))
        if "Ready" in self.status:
            status_col = COLORS["salad"]
        elif "Thinking" in self.status or "Generating" in self.status:
            status_col = COLORS["accent"]
        elif "Listening" in self.status:
            status_col = COLORS["secondary"]
        else:
            status_col = COLORS["text"]
        screen.blit(font_status.render(self.status, True, status_col), (30, 88))
        if audio_guard.audio_playing.is_set():
            self.stop_rect = pygame.Rect(SCREEN_WIDTH - 200, 74, 170, 52)
            draw_rounded_rect(screen, (190, 40, 40), self.stop_rect, radius=10)
            stop_text = font_button.render("СТОП", True, (255, 255, 255))
            screen.blit(stop_text, stop_text.get_rect(center=self.stop_rect.center))
        else:
            self.stop_rect = None
            self._draw_state_indicator(pygame.Rect(SCREEN_WIDTH - 110, 84, 80, 46), now_ms)

        alarm_data = cached_alarm()
        if alarm_data.get("enabled"):
            alarm_txt = f"Будильник {alarm_data['hour']:02d}:{alarm_data['minute']:02d}"
        else:
            alarm_txt = "Будильник выкл"
        info_parts = [alarm_txt, f"Звук {volume.percent()}%"]
        if radio_mod.player.active():
            info_parts.insert(0, f"Радио: {radio_mod.player.station_name()}")
        timer_text = timer_mod.describe()
        if timer_text:
            info_parts.insert(0, timer_text)
        if config.get("screen", "debug_line", default=True):
            screen.blit(font_tiny.render(" · ".join(info_parts), True, COLORS["text_dim"]),
                        (30, 128))
            web_label = font_tiny.render(f"веб-панель · {get_web_address()}",
                                         True, COLORS["text_dim"])
            screen.blit(web_label, (SCREEN_WIDTH - 30 - web_label.get_width(), 128))

        card_w = SCREEN_WIDTH - 60
        if self.weather_data and "Ошибка" not in self.weather_data:
            card_w = SCREEN_WIDTH - 320

        if full_text:
            card = pygame.Rect(30, 150, card_w, 198)
            self._card(card, COLORS["border"])
            backdrop_name = str(config.get("screen", "answer_image", default="") or "")
            backdrop_alpha = int(config.get("screen", "answer_alpha", default=90))
            if backdrop_name and backdrop_alpha > 0:
                if os.path.isabs(backdrop_name):
                    backdrop_path = backdrop_name
                elif os.path.exists(os.path.join(WALLPAPER_DIR, backdrop_name)):
                    backdrop_path = os.path.join(WALLPAPER_DIR, backdrop_name)
                else:
                    backdrop_path = os.path.join(PROJECT_DIR, backdrop_name)
                backdrop = card_backdrop(card, backdrop_path, min(255, backdrop_alpha))
                if backdrop is not None:
                    screen.blit(backdrop, (card.x, card.y))
            lines = wrap_text(visible_text, font_text, card_w - 40)
            y = 168
            max_lines = (card.height - 36) // 30
            shown = lines[-max_lines:] if lines else []
            if len(lines) > max_lines:
                shown[0] = "… " + shown[0]
            for line in shown:
                screen.blit(font_text.render(line, True, COLORS["text"]), (50, y))
                y += 30

            if self.weather_data and "Ошибка" not in self.weather_data:
                wx, wy = SCREEN_WIDTH - 280, 150
                panel = pygame.Rect(wx, wy, 250, 190)
                weather_bg = screen_background("weather")
                if weather_bg:
                    backdrop = card_backdrop(panel, weather_bg, 200)
                    if backdrop is not None:
                        screen.blit(backdrop, (panel.x, panel.y))
                veil = pygame.Surface((panel.width, panel.height), pygame.SRCALPHA)
                draw_rounded_rect(veil, (6, 10, 14, 90),
                                  pygame.Rect(0, 0, panel.width, panel.height), 8)
                screen.blit(veil, (panel.x, panel.y))
                pygame.draw.rect(screen, COLORS["secondary"], panel, 1, border_radius=8)

                icon_kind = weather_icon_kind(self.weather_data.get("_code", 3))
                draw_weather_icon(screen, icon_kind, pygame.Rect(wx + 10, wy + 10, 64, 64))

                # описание переносится по словам: "Небольшие снежные ливни" не влезает в строку
                header_lines = wrap_text(str(self.weather_data.get("Погода", "")).capitalize(),
                                         font_tiny, 148)[:3]
                text_y = wy + 12
                for line in header_lines:
                    screen.blit(font_tiny.render(line, True, COLORS["text"]), (wx + 84, text_y))
                    text_y += 22

                y_offset = max(wy + 80, text_y + 6)
                rows = [(k, v) for k, v in self.weather_data.items()
                        if not k.startswith("_") and k != "Погода"]
                for key, value in rows[:4]:
                    for line in wrap_text(f"{key}: {value}", font_tiny, panel.width - 24)[:2]:
                        screen.blit(font_tiny.render(line, True, COLORS["text"]), (wx + 12, y_offset))
                        y_offset += 22

        if self.subtext:
            screen.blit(font_small.render(self.subtext, True, COLORS["text_dim"]), (30, 432))
        self._draw_battery(432)

        if self.show_buttons and not radio_mod.player.active():
            mouse_pos = pygame.mouse.get_pos()
            for btn in self.buttons:
                color = COLORS["button_hover"] if btn["rect"].collidepoint(mouse_pos) else COLORS["button"]
                draw_rounded_rect(screen, color, btn["rect"], radius=8)
                if btn["command"] == "__settings__":
                    icon = get_settings_icon()
                    if icon:
                        screen.blit(icon, icon.get_rect(center=btn["rect"].center))
                    else:
                        draw_gear(screen, btn["rect"].center, 11, (255, 255, 255))
                else:
                    icon = get_button_icon(btn["command"])
                    if icon:
                        screen.blit(icon, icon.get_rect(center=btn["rect"].center))
                    else:
                        btn_text = font_button.render(btn["label"], True, (255, 255, 255))
                        screen.blit(btn_text, btn_text.get_rect(center=btn["rect"].center))

        if self.show_buttons and radio_mod.player.active():
            self._draw_player()

        pygame.display.flip()


# ========================================
# ГЛАВНАЯ
# ========================================

ui = None


def panel_status():
    """Что показывает веб-панель в шапке."""
    return {
        "app_status": ui.status if ui else "запуск",
        "response": (ui.response if ui else "")[:300],
        "llm_alive": watchdog.is_alive(),
    }


def _web_calibration_worker(ui_ref, duration=5.0):
    """Собирает уровень микрофона для калибровки из веб-панели."""
    started = time.time()
    peak = 0.0
    while time.time() - started < duration:
        try:
            peak = max(peak, float(getattr(ui_ref.voice, "level", 0.0) or 0.0))
        except Exception:
            pass
        time.sleep(0.05)
    if ui_ref.calib_start:
        ui_ref.calib_max = peak
        ui_ref._finish_calibration()


def panel_device():
    """Состояние устройства для карточки настроек в веб-панели."""
    result = {
        "accent": ACCENT_CURRENT,
        "palette": [{"name": name, "value": value}
                    for name, value, _ in ACCENT_PALETTE],
    }
    if ui:
        result["level"] = float(getattr(ui.voice, "level", 0.0) or 0.0) if ui.voice else 0.0
        result["calibrating"] = bool(ui.calib_start)
        result["remaining"] = (max(0, 5 - int(time.time() - ui.calib_start))
                                if ui.calib_start else 0)
        result["calib_result"] = ui.calib_result
        result["live"] = (getattr(ui.voice, "calib_live_text", "") if ui.voice else "").strip()
        result["captures"] = list(getattr(ui.voice, "calib_captures", [])) if ui.voice else []
    return result


def panel_set_accent(value):
    allowed = {item.lower() for _, item, _ in ACCENT_PALETTE}
    value = str(value)
    if value.lower() not in allowed:
        return {"error": "неизвестный акцент"}
    apply_accent(value)
    cfg = config.as_dict()
    cfg.setdefault("ui", {})["accent"] = value
    config.save(cfg)
    if ui:
        ui.touch()
    return panel_device()


def panel_calibrate():
    if not ui or not ui.voice:
        return {"error": "микрофон ещё не готов"}
    if not ui.calib_start:
        ui._start_calibration()
        threading.Thread(target=_web_calibration_worker, args=(ui,), daemon=True).start()
    return panel_device()


def panel_reset():
    if not ui:
        return {"error": "интерфейс ещё не готов"}
    ui._reset_settings()
    ui.touch()
    return panel_device()


def restart_app():
    """Перезапуск на месте: ставим флаг, наблюдатель сделает execv."""
    try:
        with open(RELOAD_FLAG, "w", encoding="utf-8") as f:
            f.write(str(time.time()))
    except Exception as e:
        print("не смог поставить флаг перезапуска:", e)


def watch_reload():
    """Ждёт флаг от update.sh или веб-панели и перезапускает процесс."""
    while True:
        if os.path.exists(RELOAD_FLAG):
            try:
                os.unlink(RELOAD_FLAG)
            except Exception:
                pass
            print("перезапуск по флагу")
            try:
                radio_mod.player.stop()
            except Exception:
                pass
            health.mark_clean()
            time.sleep(0.3)
            os.execv(sys.executable, [sys.executable] + sys.argv)
        time.sleep(1.5)


def install_crash_hook():
    """Необработанное исключение — письмо, а не тихая смерть."""
    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        if not esp_panel.status().get("errors"):
            esp_panel.report(esp_panel.NODE_APP, esp_panel.STATE_EXCEPTION)
            esp_panel.flush(1.5)
        notifier.notify("ЧайОК: ошибка", text[-2500:], key="crash")
        notifier.flush(4)
        health.mark_clean()
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook


def alarm_ui_callback(level, label):
    global alarm_pending
    alarm_pending = (level, label)


def install_signal_handlers():
    """SIGTERM от systemd — штатная остановка, а не тихая смерть."""
    def handler(signum, frame):
        esp_panel.report(esp_panel.NODE_APP, esp_panel.STATE_STOPPED)
        esp_panel.flush(1.0)
        health.mark_clean()
        notifier.notify(
            "ЧайОК остановлен",
            f"Получен сигнал {signum}, приложение завершается.\n"
            f"Время: {time.strftime('%d.%m.%Y %H:%M:%S')}",
            key="stop",
        )
        notifier.flush(4)
        try:
            radio_mod.player.stop()
        except Exception:
            pass
        set_backlight(_max_brightness())
        pygame.quit()
        sys.exit(0)

    signal.signal(signal.SIGTERM, handler)


def main():
    global ui, custom_commands, alarm_pending, followup_until, pending_followup
    install_crash_hook()
    install_signal_handlers()
    esp_panel.from_config(config)
    esp_panel.ok()
    if getattr(config, "LOAD_ERROR", None):
        esp_panel.report(esp_panel.NODE_FILES, esp_panel.STATE_CONFIG)
    boot_status("Запускаю интерфейс")
    os.makedirs(PROJECT_DIR, exist_ok=True)
    os.makedirs(os.path.join(PROJECT_DIR, "sounds"), exist_ok=True)
    os.makedirs(PHRASES_DIR, exist_ok=True)
    custom_commands = load_custom_commands()
    if not os.path.exists(commands_path()):
        save_custom_commands(["включи свет", "выключи свет"])

    previous_run = health.mark_running()
    if previous_run and not previous_run.get("clean", False):
        started_at = previous_run.get("started")
        started_text = (time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(started_at))
                        if isinstance(started_at, (int, float)) else "неизвестно")
        notifier.notify(
            "ЧайОК: аварийный перезапуск",
            f"Прошлый запуск (начат {started_text}) завершился нештатно — "
            f"без сигнала штатного завершения (watchdog, OOM или kill).\n"
            f"Сейчас: {time.strftime('%d.%m.%Y %H:%M:%S')}",
            key="crash_restart",
        )
    notifier.notify(
        "ЧайОК запущен",
        f"Устройство: {os.uname().nodename}\n"
        f"Время: {time.strftime('%d.%m.%Y %H:%M:%S')}\n"
        f"Модель LLM: {LLM_PROVIDERS[0]['name']}",
        key="start",
    )
    watchdog.start()
    health.start_monitor()
    telegram_bot.start()
    threading.Thread(target=watch_reload, daemon=True).start()
    if webpanel.start(status_provider=panel_status, restart_callback=restart_app,
                      device_provider=panel_device, accent_callback=panel_set_accent,
                      calibrate_callback=panel_calibrate, reset_callback=panel_reset):
        esp_panel.clear(esp_panel.NODE_WEB)
    elif config.get("web", "enabled", default=True):
        esp_panel.report(esp_panel.NODE_WEB, esp_panel.STATE_NOT_RUNNING)

    ui = ChayOKUI()
    ui.update_display()
    threading.Thread(target=alarm.alarm_checker, args=(alarm_ui_callback,), daemon=True).start()

    voice_holder = {}

    def _load_voice():
        try:
            engine = VoiceEngine(VOSK_MODEL_PATH)
        except Exception as exc:
            print(f"Микрофон не запустился: {exc}", file=sys.stderr)
            voice_holder["error"] = "Микрофон недоступен"
            return
        voice_holder["engine"] = engine
        ui.voice = engine
        print("Микрофон готов")
        boot_status("Готов к работе")
        voice_holder["ready"] = True
        esp_panel.report(esp_panel.NODE_APP, esp_panel.STATE_OK)

    ui.update_status("Запускаю…", "Загружаю распознавание речи")
    threading.Thread(target=_load_voice, daemon=True).start()
    threading.Thread(target=warm_up_llm, daemon=True).start()
    health.beat(force=True)
    health.notify_ready()
    health.watchdog_ping(force=True)

    running = True
    try:
        while running:
            health.beat()
            health.watchdog_ping()
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    ui.handle_click(event.pos)
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    running = False

            if voice_holder.pop("ready", False):
                ui.update_status("Ready", "Скажи 'ЧайОК' или нажми кнопку")
            voice_error = voice_holder.pop("error", None)
            if voice_error:
                ui.update_status("Ready", voice_error)

            if is_generating:
                start_thinking_sound()
            else:
                stop_thinking_sound()

            if alarm_pending is not None:
                level, label = alarm_pending
                alarm_pending = None
                ui.show_alarm(level, label)

            for reminder in reminders.take_due():
                message = f"Напоминание: {reminder['text']}"
                ui.response = message
                ui.touch()
                speak_piper(message)

            if timer_mod.is_ringing():
                radio_mod.player.mute()
                ui.show_timer()
            else:
                radio_mod.player.unmute()
                if ui.timer_active:
                    ui.timer_active = False
                    ui.show_buttons = True
                    ui.status = "Ready"
                    ui.response = "Таймер выключен"

            # окно продолжения открываем только после того, как договорили
            if pending_followup and not audio_guard.audio_playing.is_set():
                followup_until = time.time() + FOLLOWUP_SECONDS
                pending_followup = False
                ui.subtext = "Слушаю продолжение..."
            elif followup_until and time.time() > followup_until:
                followup_until = 0.0
                pending_followup = False
                ui.subtext = "Скажи 'ЧайОК' или нажми кнопку"

            if not ui.alarm_active:
                engine = voice_holder.get("engine")
                command = engine.get_command() if engine else None
                if command:
                    ui.execute_command(command)
                elif engine and not ui.timer_active and engine.is_wake_detected():
                    ui.update_status("Listening...", "Говорите...")

            voice_active = bool(ui.voice and getattr(ui.voice, "state", "waiting") != "waiting")
            if (ui.sleep_pending and not audio_guard.audio_playing.is_set()
                    and not voice_active and time.time() >= ui.sleep_at):
                ui.sleep_screen()

            if not ui.alarm_active and not ui.timer_active:
                ui.update_display()
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        stop_thinking_sound()
        engine = voice_holder.get("engine")
        if engine:
            engine.close()
        try:
            radio_mod.player.stop()
        except Exception:
            pass
        health.mark_clean()
        notifier.notify(
            "ЧайОК остановлен",
            f"Приложение завершило работу.\nВремя: {time.strftime('%d.%m.%Y %H:%M:%S')}",
            key="stop",
        )
        notifier.flush(4)
        set_backlight(_max_brightness())  # не оставлять панель притушенной
        esp_panel.report(esp_panel.NODE_APP, esp_panel.STATE_STOPPED)
        esp_panel.flush(1.0)
        esp_panel.close()
        pygame.quit()
        sys.exit(0)


if __name__ == "__main__":
    print("ChayOK — голосовой помощник")
    main()
