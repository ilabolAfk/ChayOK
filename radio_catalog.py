"""Каталог интернет-радиостанций через открытый Radio-browser API.

Поиск идёт по жанру (русское слово → теги) или по названию станции.
Ответы кэшируются в памяти на 10 минут, запросы ограничены таймаутом.
"""

import json
import re
import threading
import time
import urllib.parse
import urllib.request

MIRRORS = (
    "https://all.api.radio-browser.info",
    "https://de1.api.radio-browser.info",
    "https://nl1.api.radio-browser.info",
)
USER_AGENT = "ChayOK/2.3 (+https://github.com/ilabolAfk/ChayOK)"
TIMEOUT = 6
CACHE_TTL = 600
DEFAULT_LIMIT = 10

# основа слова → теги Radio-browser
GENRES = (
    ("джаз", ("jazz",)),
    ("новост", ("news",)),
    ("класси", ("classical",)),
    ("релакс", ("chillout", "lounge", "ambient")),
    ("электрон", ("electronic", "electro", "techno", "house")),
    ("шансон", ("chanson",)),
    ("блюз", ("blues",)),
    ("кантри", ("country",)),
    ("фолк", ("folk",)),
    ("метал", ("metal", "heavy metal")),
    ("инди", ("indie",)),
    ("диско", ("disco",)),
    ("танц", ("dance",)),
    ("ретро", ("retro", "oldies")),
    ("рэп", ("rap", "hip hop")),
    ("хип хоп", ("hip hop", "hip-hop")),
    ("хип-хоп", ("hip-hop", "hip hop")),
    ("хипхоп", ("hip hop", "hip-hop")),
    ("эстрад", ("pop",)),
    ("инструментал", ("instrumental",)),
    ("детск", ("children",)),
)
_POP_WORDS = {"поп", "попа", "попсу", "попса", "попсы", "попсовую", "попсовое", "попсовый"}
_FALLBACK_GENRES = (("рок", ("rock",)),)

_cache = {}
_cache_lock = threading.Lock()


def normalize(text):
    text = (text or "").lower().replace("ё", "е")
    text = re.sub(r"[^а-яa-z0-9 ]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def find_genre(text):
    """Возвращает (теги, слово-жанр) по русской фразе, иначе (None, None)."""
    norm = normalize(text)
    words = norm.split()
    if not words:
        return None, None
    padded = " " + norm + " "
    best = None
    for stem, tags in GENRES:
        if " " in stem:
            if " " + stem in padded or stem in padded:
                match = stem in norm
                score = (2, len(stem))
            else:
                match, score = False, None
        else:
            hit = any(w.startswith(stem) for w in words) if len(stem) >= 3 else False
            match = hit
            score = (1, len(stem)) if hit else None
        if match and (best is None or score > best[0]):
            best = (score, tags, stem)
    if best:
        return list(best[1]), best[2]
    for w in words:
        if w in _POP_WORDS:
            return ["pop"], "поп"
    for stem, tags in _FALLBACK_GENRES:
        if any(w.startswith(stem) for w in words):
            return list(tags), stem
    return None, None


def _fetch(mirror, params):
    query = urllib.parse.urlencode(params)
    url = f"{mirror}/json/stations/search?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read().decode("utf-8", "replace")
    data = json.loads(raw)
    return data if isinstance(data, list) else []


def _clean_name(name):
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    return name[:80]


def _parse_station(item):
    if not isinstance(item, dict):
        return None
    url = str(item.get("url_resolved") or item.get("url") or "").strip()
    if not re.match(r"^https?://", url, re.I):
        return None
    name = _clean_name(item.get("name"))
    if not name:
        return None
    tags = str(item.get("tags") or "").strip()
    return {
        "name": name,
        "url": url,
        "tags": tags,
        "country": str(item.get("country") or "").strip(),
        "codec": str(item.get("codec") or "").strip(),
        "bitrate": item.get("bitrate") or 0,
        "votes": item.get("votes") or 0,
        "source": "radio-browser",
    }


def _request_stations(params, limit):
    for mirror in MIRRORS:
        try:
            items = _fetch(mirror, params)
        except Exception:
            continue
        stations, seen = [], set()
        for item in items:
            station = _parse_station(item)
            if not station:
                continue
            key = (station["name"].lower(), station["url"])
            if key in seen:
                continue
            seen.add(key)
            stations.append(station)
            if len(stations) >= limit:
                break
        if stations:
            return stations
    return []


def _cached(key, loader, ttl=CACHE_TTL):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return [dict(s) for s in hit[1]]
    result = loader()
    with _cache_lock:
        _cache[key] = (now, [dict(s) for s in result])
    return result


def search(query, limit=DEFAULT_LIMIT):
    """Ищет станции по жанру или названию. Возвращает список словарей."""
    query = (query or "").strip()
    if not query:
        return []
    try:
        limit = max(1, min(int(limit), 25))
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    tags, _label = find_genre(query)
    if tags:
        for tag in tags:
            params = {
                "tag": tag, "countrycode": "RU", "hidebroken": "true",
                "order": "clickcount", "reverse": "true", "limit": limit,
            }
            stations = _cached(("tag", tag, limit), lambda p=params: _request_stations(p, limit))
            if stations:
                return stations
        params = {
            "name": query, "hidebroken": "true",
            "order": "clickcount", "reverse": "true", "limit": limit,
        }
        return _cached(("name", query, limit), lambda p=params: _request_stations(p, limit))
    params = {
        "name": query, "hidebroken": "true",
        "order": "clickcount", "reverse": "true", "limit": limit,
    }
    return _cached(("name", query, limit), lambda p=params: _request_stations(p, limit))


def clear_cache():
    with _cache_lock:
        _cache.clear()