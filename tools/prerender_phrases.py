"""Предгенерация озвучки: статичные фразы quick.py сохраняются в ChayOK/phrases.

Запуск на устройстве:
    cd /home/pi/ChayOK && ./venv/bin/python tools/prerender_phrases.py
"""

import os
import subprocess
import sys
import tempfile

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

BASE = "/home/pi/ChayOK"
sys.path.insert(0, BASE)
os.chdir(BASE)

import main  # noqa: E402
import quick  # noqa: E402


def collect_phrases():
    phrases = set()
    for name in dir(quick):
        if not name.isupper():
            continue
        value = getattr(quick, name)
        if isinstance(value, str):
            phrases.add(value)
        elif isinstance(value, (tuple, list)):
            phrases.update(item for item in value if isinstance(item, str))
    return {text for text in phrases if len(text.strip()) > 1}


def synthesize(spoken):
    handle, tmp = tempfile.mkstemp(suffix=".wav")
    os.close(handle)
    try:
        result = subprocess.run(
            [main.PIPER_PATH, "--model", main.PIPER_MODEL, "--output_file", tmp,
             "--length_scale", main.PIPER_LENGTH_SCALE,
             "--sentence_silence", main.PIPER_SENTENCE_SILENCE],
            input=spoken.encode("utf-8"), capture_output=True, timeout=120)
        if result.returncode != 0:
            print("ошибка:", spoken[:40],
                  result.stderr.decode("utf-8", "replace")[:120])
            return False
        main.cache_phrase_file(spoken, tmp)
        return True
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def run():
    os.makedirs(main.PHRASES_DIR, exist_ok=True)
    phrases = collect_phrases()
    added = 0
    for text in sorted(phrases):
        spoken = main.speech_text(text)
        if not spoken:
            continue
        if os.path.exists(main.phrase_cache_path(spoken)):
            continue
        if synthesize(spoken):
            added += 1
            print(f"готово: {spoken[:60]}")
    total = len([n for n in os.listdir(main.PHRASES_DIR) if n.endswith(".wav")])
    print(f"добавлено {added}, всего в кэше {total}")


if __name__ == "__main__":
    run()
