"""Разбивка текста на фразы для потоковой озвучки.

Отдельный модуль без pygame: логику легко проверять тестами.
"""

import re

SOFT_SPLIT_CHARS = 70
SOFT_MIN_CHARS = 25


def take_speech_chunk(buffer, soft_split_chars=None, soft_min_chars=None):
    """Готовая к озвучке фраза и остаток буфера.

    Сначала ищем конец предложения; если фраза уже длинная, а точка ещё
    не пришла — режем по подходящей запятой, чтобы не ждать конца абзаца.
    Возвращает (фраза или None, остаток).
    """
    soft_split_chars = SOFT_SPLIT_CHARS if soft_split_chars is None else soft_split_chars
    soft_min_chars = SOFT_MIN_CHARS if soft_min_chars is None else soft_min_chars

    match = re.search(r"[^.!?…]*[.!?…](?=\s|$)", buffer)
    if match:
        chunk = match.group(0).strip()
        if len(chunk) < 5:
            return None, buffer
        return chunk, buffer[match.end():].lstrip()

    if len(buffer) < soft_split_chars:
        return None, buffer

    pick = None
    for boundary in re.finditer(r"[,;:—](?=\s)", buffer):
        end = boundary.end()
        if end < soft_min_chars:
            continue
        if end <= soft_split_chars:
            pick = end
            continue
        if pick is None:
            pick = end
        break

    if pick is None:
        return None, buffer
    chunk = buffer[:pick].strip()
    if len(chunk) < 5:
        return None, buffer
    return chunk, buffer[pick:].lstrip()
