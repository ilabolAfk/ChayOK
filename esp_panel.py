"""Экран ошибок ChayOK-helper на ESP32.

Плата показывает две цифры: первая — узел, вторая — состояние. Протокол
описан в репозитории ChayOK-helper: строки ``C<код>\\n`` и ответ ``OK <код>``.

ESP может быть ещё не подключён. Поэтому отправка идёт в фоновом потоке,
а последнее состояние хранится в памяти: как только плата появится на порту,
она сразу получит актуальный код. Основной цикл ЧайОК при этом не блокируется.

Узлы и состояния:

    from esp_panel import NODE_LLM, STATE_NO_ANSWER
    esp_panel.report(NODE_LLM, STATE_NO_ANSWER)

    esp_panel.clear(NODE_LLM)   # узел восстановился
    esp_panel.ok()              # сбросить все ошибки (00)
"""

from __future__ import annotations

import os
import sys
import threading
import time

try:  # pyserial нужен только на самом устройстве
    import serial
except ImportError:  # pragma: no cover
    serial = None

DEFAULT_PORT = "/dev/serial0"
DEFAULT_BAUD = 115200
DEFAULT_RETRY = 30.0
LOG_EVERY = 300.0

NODE_APP = 0
NODE_MIC = 1
NODE_LLM = 2
NODE_VOICE = 3
NODE_NET = 4
NODE_RADIO = 5
NODE_ALARM = 6
NODE_WEB = 7
NODE_POWER = 8
NODE_FILES = 9

STATE_OK = 0
STATE_NOT_RUNNING = 1
STATE_NO_ANSWER = 2
STATE_NOT_FOUND = 3
STATE_DEVICE = 4
STATE_SERVICE = 5
STATE_CONFIG = 6
STATE_RESTARTING = 7
STATE_STOPPED = 8
STATE_EXCEPTION = 9

NODE_NAMES = {
    NODE_APP: "chayok",
    NODE_MIC: "mic",
    NODE_LLM: "llm",
    NODE_VOICE: "voice",
    NODE_NET: "net",
    NODE_RADIO: "radio",
    NODE_ALARM: "alarm",
    NODE_WEB: "web",
    NODE_POWER: "power",
    NODE_FILES: "files",
}

STATE_NAMES = {
    STATE_OK: "ok",
    STATE_NOT_RUNNING: "not running",
    STATE_NO_ANSWER: "no answer",
    STATE_NOT_FOUND: "not found",
    STATE_DEVICE: "device error",
    STATE_SERVICE: "service error",
    STATE_CONFIG: "config error",
    STATE_RESTARTING: "restarting",
    STATE_STOPPED: "stopped",
    STATE_EXCEPTION: "exception",
}


def make_code(what: int, state: int) -> str:
    if not (0 <= what <= 9 and 0 <= state <= 9):
        raise ValueError("what и state должны быть 0..9")
    return f"{what}{state}"


def parse_code(code: str) -> tuple[int, int]:
    code = str(code).strip()
    if len(code) != 2 or not code.isdigit():
        raise ValueError("код — две цифры, например '22'")
    return int(code[0]), int(code[1])


class EspPanel:
    """Неблокирующая отправка кодов на ESP32 с переподключением.

    Ошибки хранятся по узлам: если модель упала, а потом восстановилась,
    её код снимается и на экран возвращается предыдущая активная ошибка
    или 00.
    """

    def __init__(
        self,
        port: str = DEFAULT_PORT,
        baud: int = DEFAULT_BAUD,
        enabled: bool = True,
        retry: float = DEFAULT_RETRY,
        verbose: bool = False,
        timeout: float = 1.0,
        simulate: bool = False,
        serial_factory=None,
    ) -> None:
        self.port = port
        self.baud = baud
        self.enabled = enabled
        self.retry = max(1.0, float(retry))
        self.verbose = verbose
        self.timeout = timeout
        self.simulate = simulate
        self._factory = serial_factory or (serial.Serial if serial is not None else None)

        self._errors: dict[int, tuple[int, int]] = {}
        self._seq = 0
        self._want = "00"
        self._sent = None
        self._connected = False
        self._last_error = ""
        self._last_log = 0.0
        self._ser = None
        self._running = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._wake = threading.Event()

        if self.enabled and self._factory is None:
            self._last_error = "нет pyserial (pip install pyserial)"
            self._log(self._last_error, always=True)

    # --- публичное API ---

    def report(self, what: int, state: int, force: bool = False) -> None:
        """Поставить состояние узла. state=0 снимает ошибку узла."""
        make_code(what, state)
        with self._lock:
            if state == STATE_OK:
                self._errors.pop(what, None)
            else:
                self._seq += 1
                self._errors[what] = (state, self._seq)
            self._want = self._display_code()
            if force:
                self._sent = None
        self._wake.set()

    def clear(self, what: int | None = None) -> None:
        """Снять ошибку узла или все ошибки сразу."""
        with self._lock:
            if what is None:
                self._errors.clear()
            else:
                self._errors.pop(what, None)
            self._want = self._display_code()
        self._wake.set()

    def ok(self) -> None:
        self.clear(None)

    def code(self, code: str, force: bool = False) -> None:
        what, state = parse_code(code)
        self.report(what, state, force=force)

    def status(self) -> dict:
        with self._lock:
            return {
                "enabled": self.enabled,
                "port": self.port,
                "connected": self._connected,
                "want": self._want,
                "sent": self._sent,
                "errors": {NODE_NAMES.get(n, n): STATE_NAMES.get(s, s)
                           for n, (s, _) in self._errors.items()},
                "last_error": self._last_error,
            }

    def start(self) -> "EspPanel":
        if not self.enabled or self._thread is not None:
            return self
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="esp-panel", daemon=True)
        self._thread.start()
        self._wake.set()  # первая попытка сразу, не ждём retry
        return self

    def flush(self, timeout: float = 1.0) -> bool:
        """Подождать, пока последнее состояние уйдёт на плату."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._sent == self._want:
                return True
            time.sleep(0.02)
        return self._sent == self._want

    def close(self) -> None:
        self._running = False
        self._wake.set()
        with self._lock:
            ser = self._ser
            self._ser = None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    # --- внутреннее ---

    def _display_code(self) -> str:
        if not self._errors:
            return "00"
        node, (state, _) = max(self._errors.items(), key=lambda item: item[1][1])
        return make_code(node, state)

    def _log(self, msg: str, always: bool = False) -> None:
        now = time.time()
        if self.verbose or always or now - self._last_log >= LOG_EVERY:
            self._last_log = now
            print(f"[esp] {msg}", file=sys.stderr)

    def _loop(self) -> None:
        while self._running:
            self._wake.wait(self.retry)
            self._wake.clear()
            if not self._running:
                break
            with self._lock:
                want = self._want
                if want == self._sent:
                    continue
            self._send(want)

    def _send(self, code: str) -> bool:
        if self.simulate:
            with self._lock:
                self._sent = code
                self._connected = True
            self._log(f"симуляция: код {code}", always=True)
            return True
        if self._factory is None:
            return False
        was_connected = self._connected
        try:
            if self._ser is None:
                self._ser = self._factory(self.port, self.baud, timeout=self.timeout,
                                          write_timeout=self.timeout)
                time.sleep(0.1)
                try:
                    self._ser.reset_input_buffer()
                except Exception:
                    pass
            try:
                self._ser.reset_input_buffer()
            except Exception:
                pass
            self._ser.write(f"C{code}\n".encode("ascii"))
            self._ser.flush()
            ack = ""
            try:
                ack = self._ser.readline().decode("ascii", "ignore").strip()
            except Exception:
                ack = ""
            if ack == f"OK {code}":
                with self._lock:
                    self._sent = code
                    self._connected = True
                    self._last_error = ""
                self._log(f"код {code} принят платой", always=not was_connected)
                return True
            with self._lock:
                self._connected = False
                self._last_error = "нет подтверждения от платы"
            self._log(f"код {code} без подтверждения (порт {self.port})")
            return False
        except Exception as exc:
            with self._lock:
                self._connected = False
                self._last_error = str(exc)
            self._log(f"{self.port}: {exc}")
            try:
                if self._ser is not None:
                    self._ser.close()
            except Exception:
                pass
            self._ser = None
            return False


_panel: EspPanel | None = None


def init(**kwargs) -> EspPanel:
    """Создать панель и запустить фоновую отправку."""
    global _panel
    if _panel is not None:
        _panel.close()
    _panel = EspPanel(**kwargs).start()
    return _panel


def get() -> EspPanel | None:
    return _panel


def report(what: int, state: int, force: bool = False) -> None:
    if _panel is not None:
        _panel.report(what, state, force=force)


def clear(what: int | None = None) -> None:
    if _panel is not None:
        _panel.clear(what)


def ok() -> None:
    if _panel is not None:
        _panel.ok()


def code(value: str, force: bool = False) -> None:
    if _panel is not None:
        _panel.code(value, force=force)


def flush(timeout: float = 1.0) -> bool:
    return _panel.flush(timeout) if _panel is not None else False


def close() -> None:
    if _panel is not None:
        _panel.close()


def status() -> dict:
    return _panel.status() if _panel is not None else {"enabled": False}


def from_config(cfg) -> EspPanel:
    """Создать панель по секции ``esp`` в config.json."""
    return init(
        port=cfg.get("esp", "port", default=DEFAULT_PORT),
        baud=int(cfg.get("esp", "baud", default=DEFAULT_BAUD)),
        enabled=bool(cfg.get("esp", "enabled", default=True)),
        retry=float(cfg.get("esp", "retry_seconds", default=DEFAULT_RETRY)),
        verbose=bool(cfg.get("esp", "verbose", default=False)),
        simulate=bool(cfg.get("esp", "simulate", default=False))
        or os.environ.get("CHAYOK_ESP_SIM") == "1",
    )
