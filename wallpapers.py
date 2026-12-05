"""Выбор обоев экрана: своя картинка из wallpapers или стандартная."""

import os


def custom_wallpaper(screen_cfg, wallpapers_dir, key):
    """Путь к своим обоям из настроек или None, если их нет."""
    name = str(((screen_cfg or {}).get(key)) or "").strip()
    if not name:
        return None
    path = name if os.path.isabs(name) else os.path.join(wallpapers_dir, name)
    if os.path.exists(path):
        return path
    return None
