"""Радио для ЧайОК: поток ffplay → cvlc → mpg123, громкость через pactl.

pw-play сетевые URL не умеет (libsndfile требует файл), поэтому потоки играет
ffplay с SDL_AUDIODRIVER=pulse — иначе SDL цепляется за встроенную звуковуху.
"""

import json
import os
import shutil
import subprocess
import threading
import time

import config
import esp_panel
import volume

BASE_DIR = "/home/pi/ChayOK"
STATIONS_FILE = os.path.join(BASE_DIR, "radio.json")
FAVORITES_FILE = os.path.join(BASE_DIR, "radio_favorites.json")

os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())

DEFAULT_STATIONS = [
    {"name": "Европа Плюс", "url": "https://ep128.hostingradio.ru:8030/ep128"},
    {"name": "Ретро ФМ", "url": "https://retroserver.streamr.ru:8043/retro128"},
    {"name": "Наше Радио", "url": "https://nashe1.hostingradio.ru:80/nashe-128.mp3"},
    {"name": "Максимум", "url": "https://maximum.hostingradio.ru/maximum96.aacp"},
    {"name": "DFM", "url": "https://dfm.hostingradio.ru/dfm96.aacp"},
]

DUCK_FACTOR = float(config.get("radio", "duck_factor", default=0.2))


def load_stations():
    try:
        with open(STATIONS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        stations = [s for s in data.get("stations", []) if s.get("url")]
        if stations:
            default = int(data.get("default", 0))
            return stations, default if 0 <= default < len(stations) else 0
    except Exception:
        pass
    return DEFAULT_STATIONS, 0


def load_favorites():
    try:
        with open(FAVORITES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [s for s in data.get("stations", []) if s.get("url")]
    except Exception:
        return []


def save_favorites(stations):
    data = {"stations": [dict(s) for s in stations if s.get("url")]}
    try:
        tmp = FAVORITES_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, FAVORITES_FILE)
        return True
    except Exception:
        return False


class Radio:
    def __init__(self):
        self.stations, self.index = load_stations()
        self.current = dict(self.stations[self.index]) if self.stations else None
        self.queue = []
        self.fav_list = load_favorites()
        self.proc = None
        self.stream_id = None
        self.ducked = False
        self.muted = False
        self._lock = threading.Lock()

    # ---------- состояние ----------

    def active(self):
        return self.proc is not None and self.proc.poll() is None

    def _current_locked(self):
        if self.current:
            return self.current
        if self.stations:
            return self.stations[self.index]
        return None

    def current_station(self):
        station = self._current_locked()
        return dict(station) if station else None

    def station_name(self):
        station = self._current_locked()
        return station["name"] if station else ""

    # ---------- запуск ----------

    def _player_command(self, url):
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
        if shutil.which("ffplay"):
            env["SDL_AUDIODRIVER"] = "pulse"
            return ["ffplay", "-nodisp", "-loglevel", "quiet", "-volume", "100", url], env
        if shutil.which("cvlc"):
            return ["cvlc", "--aout=pulse", "--intf", "dummy", "--quiet", url], env
        if shutil.which("mpg123"):
            return ["mpg123", "-q", url], env
        return None, env

    @staticmethod
    def _sink_input_ids():
        try:
            out = subprocess.run(["pactl", "list", "short", "sink-inputs"],
                                 capture_output=True, text=True, timeout=5).stdout
        except Exception:
            return set()
        return {line.split("\t")[0] for line in out.splitlines() if line.strip()}

    def _apply_volume(self, fraction):
        if not self.stream_id:
            return
        pct = max(0, min(100, int(round(fraction * 100))))
        try:
            subprocess.run(["pactl", "set-sink-input-volume", self.stream_id, f"{pct}%"],
                           capture_output=True, timeout=5)
        except Exception:
            pass

    def _run_locked(self, station):
        """Запускает поток station (вызывается под self._lock)."""
        self.current = dict(station)
        self.stop_locked()
        url = station["url"]
        before = self._sink_input_ids()
        cmd, env = self._player_command(url)
        if not cmd:
            print("Радио: нет доступного плеера")
            esp_panel.report(esp_panel.NODE_RADIO, esp_panel.STATE_NOT_FOUND)
            return None
        try:
            self.proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
        except Exception as e:
            print("Радио: не удалось запустить плеер:", e)
            self.proc = None
            esp_panel.report(esp_panel.NODE_RADIO, esp_panel.STATE_DEVICE)
            return None

        self.stream_id = None
        for _ in range(20):
            time.sleep(0.25)
            if self.proc.poll() is not None:
                break
            new_ids = self._sink_input_ids() - before
            if new_ids:
                self.stream_id = sorted(new_ids)[-1]
                break

        self.ducked = False
        self.muted = False
        self._apply_volume(self._current_fraction())
        if self.proc.poll() is not None:
            esp_panel.report(esp_panel.NODE_RADIO, esp_panel.STATE_SERVICE)
            self.proc = None
            return None
        esp_panel.clear(esp_panel.NODE_RADIO)
        print(f"Радио: {station.get('name', '')}")
        return station.get("name", "")

    def start(self, station=None):
        with self._lock:
            if station is not None:
                if isinstance(station, dict):
                    self.queue = []
                    self.current = dict(station)
                else:
                    self.queue = []
                    self.index = station
                    if not self.stations:
                        esp_panel.report(esp_panel.NODE_RADIO, esp_panel.STATE_NOT_FOUND)
                        return None
                    self.current = dict(self.stations[self.index])
            elif not self._current_locked():
                esp_panel.report(esp_panel.NODE_RADIO, esp_panel.STATE_NOT_FOUND)
                return None
            return self._run_locked(self._current_locked())

    def play_station(self, station):
        if not station or not station.get("url"):
            return None
        with self._lock:
            self.queue = []
            return self._run_locked(station)

    def play_playlist(self, stations, index=0):
        stations = [dict(s) for s in (stations or []) if s.get("url")]
        if not stations:
            return None
        index = max(0, min(int(index), len(stations) - 1))
        with self._lock:
            self.queue = stations
            return self._run_locked(stations[index])

    def stop_locked(self):
        if self.proc is not None:
            try:
                if self.proc.poll() is None:
                    self.proc.terminate()
                    try:
                        self.proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
            except Exception:
                pass
            self.proc = None
        self.stream_id = None
        self.ducked = False
        self.muted = False

    def stop(self):
        with self._lock:
            self.stop_locked()
        return "Радио выключено"

    # ---------- управление ----------

    def _queue_index_locked(self):
        if not self.queue or not self.current:
            return None
        url = self.current.get("url")
        for i, station in enumerate(self.queue):
            if station.get("url") == url:
                return i
        return None

    def next_station(self):
        with self._lock:
            q_idx = self._queue_index_locked()
            if q_idx is not None and len(self.queue) > 1:
                nxt = self.queue[(q_idx + 1) % len(self.queue)]
                return self._run_locked(nxt)
            if not self.stations:
                return None
            self.queue = []
            self.index = (self.index + 1) % len(self.stations)
            return self._run_locked(self.stations[self.index])

    def prev_station(self):
        with self._lock:
            q_idx = self._queue_index_locked()
            if q_idx is not None and len(self.queue) > 1:
                prv = self.queue[(q_idx - 1) % len(self.queue)]
                return self._run_locked(prv)
            if not self.stations:
                return None
            self.queue = []
            self.index = (self.index - 1) % len(self.stations)
            return self._run_locked(self.stations[self.index])

    def set_volume(self, fraction):
        volume.save(fraction)
        self._apply_volume(self._current_fraction())
        return fraction

    def _current_fraction(self):
        """Целевая громкость потока: mute (таймер) → duck (речь) → обычная."""
        if self.muted:
            return 0.0
        if self.ducked:
            return DUCK_FACTOR
        return 1.0 if volume.system_controlled() else volume.load()

    def duck(self):
        if not self.active() or self.ducked:
            return
        self.ducked = True
        self._apply_volume(self._current_fraction())

    def restore(self):
        if not self.active() or not self.ducked:
            return
        self.ducked = False
        self._apply_volume(self._current_fraction())

    def mute(self):
        """Полностью заглушить радио (например, пока звонит таймер)."""
        if not self.active() or self.muted:
            return
        self.muted = True
        self._apply_volume(0.0)

    def unmute(self):
        """Вернуть радио после таймера (с учётом duck, если помощник говорит)."""
        if not self.muted:
            return
        self.muted = False
        if self.active():
            self._apply_volume(self._current_fraction())

    # ---------- избранное ----------

    def favorites(self):
        with self._lock:
            return [dict(s) for s in self.fav_list]

    def add_favorite(self, station=None):
        with self._lock:
            st = station or self._current_locked()
            if not st or not st.get("url"):
                return None
            if any(f.get("url") == st["url"] for f in self.fav_list):
                return st.get("name")
            item = {"name": st.get("name", ""), "url": st["url"]}
            for key in ("tags", "country", "source"):
                if st.get(key):
                    item[key] = st[key]
            self.fav_list.append(item)
            save_favorites(self.fav_list)
            return item["name"]

    def remove_favorite(self, station=None):
        with self._lock:
            st = station or self._current_locked()
            if not st or not st.get("url"):
                return None
            before = len(self.fav_list)
            self.fav_list = [f for f in self.fav_list if f.get("url") != st["url"]]
            if len(self.fav_list) == before:
                return None
            save_favorites(self.fav_list)
            return st.get("name")

    def play_favorite(self, index=None):
        with self._lock:
            if not self.fav_list:
                return None
            if index is None:
                idx = 0
                if self.current:
                    urls = [f.get("url") for f in self.fav_list]
                    if self.current.get("url") in urls:
                        idx = (urls.index(self.current.get("url")) + 1) % len(self.fav_list)
            else:
                idx = int(index) % len(self.fav_list)
            self.queue = [dict(s) for s in self.fav_list]
            return self._run_locked(self.fav_list[idx])

    def describe(self):
        if self.active():
            return f"Радио: {self.station_name()}"
        return "Радио выключено"


player = Radio()