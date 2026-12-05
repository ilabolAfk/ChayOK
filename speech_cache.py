"""Кэш озвученных фраз: wav по md5 текста, с ограничением количества.

Модуль без pygame и без обращения к устройству — удобно тестировать.
"""

import glob
import hashlib
import os
import shutil


def cache_path(directory, text):
    digest = hashlib.md5(text.encode("utf-8")).hexdigest()
    return os.path.join(directory, digest + ".wav")


def store(directory, text, source, limit=600):
    """Кладёт wav в кэш и удаляет самые старые файлы сверх limit."""
    os.makedirs(directory, exist_ok=True)
    target = cache_path(directory, text)
    if not os.path.exists(target):
        shutil.copyfile(source, target)
    files = sorted(glob.glob(os.path.join(directory, "*.wav")),
                   key=os.path.getmtime)
    removed = 0
    for old in files[:-limit] if limit > 0 else []:
        try:
            os.remove(old)
            removed += 1
        except OSError:
            pass
    return target, removed


def has(directory, text):
    return os.path.exists(cache_path(directory, text))
