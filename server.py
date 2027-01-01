#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HiByLink Web Remote - мост «браузер ⇄ HiBy-плеер».

Однофайловый HTTP-сервер (только стандартная библиотека Python 3.8+):
  • клиент протокола HiByLink (TCP :4001, бинарный D-Bus-подобный формат);
  • REST API + Server-Sent Events для веб-интерфейса (index.html рядом).

Запуск:  python server.py            # интерфейс на http://localhost:8080
Переменные окружения:
  WEB_PORT=8080  WEB_BIND=127.0.0.1  WEB_TOKEN=  HIBY_HOST=192.168.x.x[:порт]
  HIBY_ALLOWED_HOSTS=  HIBY_AUTO_RECONNECT=1  HIBY_DISCOVERY=1  HIBY_VERBOSE=0

Формат протокола восстановлен сообществом; первоисточник фактов -
исследование geceo/hiby-remote-control (PROTOCOL.md), реализация здесь своя.

API (JSON, если не указано иное):
  GET  /                      веб-интерфейс
  GET  /api/state             текущее состояние плеера
  GET  /api/events            SSE, событие "state" при каждом изменении
  GET  /api/devices           плееры, найденные UDP-обнаружением
  GET  /api/cover?v=          обложка играющего трека (image/jpeg|png)
  GET  /api/album-cover?album=&artist= | ?song=&artist=
                              обложка из кеша/локальной папки/iTunes/Deezer
  GET  /api/list?uri=&start=&count=[&size=]   страница списка медиатеки
  GET  /api/meta?uri=&uuid=   полные теги трека
  GET  /api/tracks?dir=&file= вложенные треки CUE/ISO
  POST /api/connect    {"host": "ip[:порт]"}
  POST /api/disconnect {}
  POST /api/control    {"cmd": "...", "value": N}  play|pause|toggle|stop|
                           next|prev|volume|seek|mode|refresh
  POST /api/play       {"uri","uuid"} | {"uri","index"} | {"dir","file","track"}
  GET  /api/favorites[?refresh=1]  uuid треков в «Избранном» плеера
  POST /api/favorite   {"uuid": "...", "value": true|false}
  POST /api/window/activate {"show": true|false}  поднять окно настольного
                           приложения (без окна - 503)
"""
import hashlib
import hmac
import ipaddress
import json
import os
import queue
import random
import re
import socket
import struct
import sys
import threading
import time
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

# ------------------------------------------------------------------ константы
WIFI_PORT = 4001            # TCP-канал управления; же порт у UDP-multicast
BCAST_PORT = 4003           # UDP-broadcast обнаружение (режим точки доступа)
MCAST_GROUP = "239.0.0.5"

FRAME_MAGIC = 0x5AA5AA55    # в памяти: 55 AA A5 5A
FRAME_VERSION = 0x0100
FRAME_HDR = 24
FRAME_MAX_BODY = 0x7D8      # 2008 байт полезной нагрузки в кадре
LINK_SOCK_TIMEOUT = 30.0    # предел одной блокирующей операции send/recv

MSG_MAGIC = 0xA5A5
MSG_ENDIAN = 0x6C           # 'l' - little endian, как в D-Bus
MSG_CALL, MSG_RETURN, MSG_SIGNAL = 1, 2, 4

SVC_SDP = 0xC500
SVC_DEV_INFO = 0xC501
SVC_MEDIA_INFO = 0xC502
SVC_MEDIA_CTRL = 0xC503
SVC_MEDIA_LIST = 0xC504


def aid(svc, act):
    """action_id = (сервис << 16) | действие."""
    return (svc << 16) | act


A_CONNECT = aid(SVC_SDP, 3)
A_DISCONNECT = aid(SVC_SDP, 4)
A_DISCOVER_SVC = aid(SVC_SDP, 5)

A_PLAY_STATE = aid(SVC_MEDIA_INFO, 0x1101)      # y: 1 играет, 2 пауза, 3 стоп
A_PLAY_MODE = aid(SVC_MEDIA_INFO, 0x1102)       # y: 1 подряд, 2 повтор всех, 3 повтор трека, 4 вперемешку
A_PROGRESS = aid(SVC_MEDIA_INFO, 0x1103)        # u: позиция, мс
A_COVER = aid(SVC_MEDIA_INFO, 0x1104)           # ay: JPEG
A_VOLUME = aid(SVC_MEDIA_INFO, 0x1105)          # y: 0..MaxVolume
A_PLAYLIST_NAME = aid(SVC_MEDIA_INFO, 0x1106)   # s
A_PLAY_UUID = aid(SVC_MEDIA_INFO, 0x1107)       # s
A_META_INFO = aid(SVC_MEDIA_INFO, 0x1108)       # a(sssssssuuuuqyyy)
A_RESET_DATA = aid(SVC_MEDIA_INFO, 0x1109)
A_PLAY_ERROR = aid(SVC_MEDIA_INFO, 0x110A)

A_SET_PLAY_STATE = aid(SVC_MEDIA_CTRL, 0x1201)
A_SET_PLAY_MODE = aid(SVC_MEDIA_CTRL, 0x1202)
A_SET_VOLUME = aid(SVC_MEDIA_CTRL, 0x1203)
A_PLAY_UUID_CMD = aid(SVC_MEDIA_CTRL, 0x1204)   # s uri, s uuid
A_PREV = aid(SVC_MEDIA_CTRL, 0x1205)
A_NEXT = aid(SVC_MEDIA_CTRL, 0x1206)
A_SET_PROGRESS = aid(SVC_MEDIA_CTRL, 0x1207)    # u мс
A_SET_COVER_SIZE = aid(SVC_MEDIA_CTRL, 0x1211)  # q w, q h
A_PLAY_TRACK_UUID = aid(SVC_MEDIA_CTRL, 0x120A)  # s dir, s file, s track
A_ADD_TO_PLAYLIST = aid(SVC_MEDIA_CTRL, 0x120B)  # s источник, s плейлист, a(s) uuid, i число
A_REMOVE_FROM_PLAYLIST = aid(SVC_MEDIA_CTRL, 0x120C)  # s плейлист, a(s) uuid, i число

A_LIST_SIZE = aid(SVC_MEDIA_LIST, 0x1301)       # s uri → размер в поле error_code
A_LIST_ITEMS = aid(SVC_MEDIA_LIST, 0x1302)      # s uri, u start, u end (вкл.)
A_LIST_LISTS = aid(SVC_MEDIA_LIST, 0x1303)
A_META_GET = aid(SVC_MEDIA_LIST, 0x1304)        # s uri, s uuid
A_TRACK_INFO = aid(SVC_MEDIA_LIST, 0x1305)      # s dir, s file

_LOCAL_HOST_SUFFIXES = (".local", ".lan", ".home", ".internal",
                        ".localdomain")


def split_host_port(value, default_port=None):
    """Разобрать «host[:port]» / «[IPv6]:port» → (host, port|None)."""
    if not isinstance(value, str):
        raise ValueError("неверный адрес")
    value = value.strip()
    if not value or len(value) > 255:
        raise ValueError("неверный адрес")
    if any(ord(ch) < 0x21 or ch in "/\\@?#" for ch in value):
        raise ValueError("неверный адрес")
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            raise ValueError("неверный адрес")
        name, rest = value[1:end], value[end + 1:]
        if rest and not rest.startswith(":"):
            raise ValueError("неверный адрес")
        port_text = rest[1:] if rest else ""
        had_colon = bool(rest)
        try:
            ipaddress.IPv6Address(name)
        except ValueError:
            raise ValueError("неверный IPv6-адрес")
    else:
        had_colon = ":" in value
        if value.count(":") > 1:
            raise ValueError("неверный адрес")
        name, _, port_text = value.partition(":")
        if not name:
            raise ValueError("неверный адрес")
    if had_colon:
        if not port_text or not port_text.isdigit():
            raise ValueError("неверный порт")
        port = int(port_text)
        if not (1 <= port <= 65535):
            raise ValueError("неверный порт")
    else:
        port = default_port
    return name, port


def validate_player_host(value):
    """Проверить адрес плеера для ручного подключения (локальная сеть)."""
    name, _port = split_host_port(value, WIFI_PORT)
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        host = name.rstrip(".").lower()
        if not host or len(host) > 253:
            raise ValueError("неверный адрес плеера")
        labels = host.split(".")
        if any(not re.fullmatch(
                r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
               for label in labels):
            raise ValueError("неверный адрес плеера")
        if len(labels) > 1 and not host.endswith(_LOCAL_HOST_SUFFIXES):
            raise ValueError("адрес плеера должен быть в локальной сети")
    else:
        if (ip.is_unspecified or ip.is_multicast
                or (ip.is_reserved and not ip.is_loopback)
                or (ip.is_global and not ip.is_private
                    and not ip.is_link_local)):
            raise ValueError("недопустимый адрес плеера")
    return value.strip()


DEV_INFO_ACTIONS = (                            # (ключ состояния, action_id)
    ("manufacturer", aid(SVC_DEV_INFO, 0x1001)),
    ("model", aid(SVC_DEV_INFO, 0x1002)),
    ("firmware", aid(SVC_DEV_INFO, 0x1004)),
    ("max_volume", aid(SVC_DEV_INFO, 0x1008)),
)

# порядок полей структур на проводе
SONG_FIELDS = ("name", "artist", "uuid", "index", "sample_rate", "quality", "sample_bits")
LIST_FIELDS = ("name", "uuid", "index", "data")
TRACK_FIELDS = ("name", "uuid", "number")
META_FIELDS = ("title", "artist", "album", "year", "genre", "path", "note", "duration",
               "file_size", "bitrate", "sample_rate", "format", "sample_bits",
               "channels", "quality")

# URI библиотеки: "<глубина>#<0=список списков|1=песни>@[категория]имя..."
CAT_CUR, CAT_ALL, CAT_PLAYLISTS, CAT_ARTISTS = "00", "01", "02", "03"
CAT_GENRES, CAT_ALBUMS, CAT_FILES, CAT_SEARCH = "04", "05", "06", "07"
CAT_FAV, CAT_RECENT = "08", "09"

URI_QUEUE = "1#1@[00]"
URI_ALL_SONGS = "1#1@[01]"
URI_PLAYLISTS = "1#0@[02]"
URI_ARTISTS = "1#0@[03]"
URI_GENRES = "1#0@[04]"
URI_ALBUMS = "1#0@[05]"
URI_FILES_ROOT = "2#0@[06]\\"
URI_FAVOURITES = "1#1@[08]"
URI_RECENT = "1#1@[09]"

# Насколько раньше конца трека просить плеер включить следующий. Сигналы
# прогресса приходят примерно раз в 800 мс; запас компенсирует задержку
# команды. Подбирается на живом R1 переменной HIBY_QUEUE_LEAD_MS.
QUEUE_LEAD_MS = max(100, min(2000, int(os.environ.get("HIBY_QUEUE_LEAD_MS", "300"))))

LOOSE_ALBUM = "(синглы и loose-файлы)"
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\ufeff]")
_ALBUM_YEAR_RE = re.compile(r"^[\s(]*((?:19|20)\d{2})[\s)]*\s*[-\u2013\u2014]?\s*")
_PATH_RE = re.compile(r"<path>(.*?)<cue_id>", re.S)


def clean_text(value):
    """Строка с провода без управляющих/невидимых символов, NFC, trim."""
    text = str(value or "").replace("\u00a0", " ")
    text = _CONTROL_RE.sub("", text)
    try:
        text = unicodedata.normalize("NFC", text)
    except Exception:
        pass
    return text.strip()


def song_path_parts(uuid):
    """Путь трека из uuid плеера: <path>a:\\Artist\\Album\\file<cue_id>…"""
    match = _PATH_RE.search(str(uuid or ""))
    raw = match.group(1) if match else str(uuid or "")
    path = clean_text(raw).replace("\\", "/")
    path = re.sub(r"^[A-Za-z]:/?", "", path)
    return [part for part in (clean_text(p) for p in path.split("/")) if part]


def album_display(name):
    """Название альбома без года папки: «(2023) - ANEMONE» → «ANEMONE»."""
    text = clean_text(name)
    stripped = _ALBUM_YEAR_RE.sub("", text)
    return stripped or text


def album_year(name):
    match = _ALBUM_YEAR_RE.match(clean_text(name))
    return int(match.group(1)) if match else None


def _natural_key(value):
    return [int(part) if part.isdigit() else part.casefold()
            for part in re.split(r"(\d+)", str(value or ""))]


def build_catalog_index(songs, album_names=None, genre_names=None):
    """Сгруппировать треки по папкам, как в HiByStats: артист = папка,
    альбом = подпапка. Теги «A, B» не разбивают артиста на фиты. Жанры
    приходят отдельным списком плеера (1#0@[04])."""
    devices = {}
    for name in album_names or []:
        key = album_display(name).casefold()
        if key and key not in devices:
            devices[key] = clean_text(name)

    genres, seen_genres = [], set()
    for raw in genre_names or []:
        if isinstance(raw, dict):
            name = raw.get("name")
            count = raw.get("data")
        else:
            name, count = raw, None
        name = clean_text(name)
        key = name.casefold()
        if not key or key in seen_genres:
            continue
        seen_genres.add(key)
        entry = {"name": name, "key": key}
        try:
            if count is not None:
                entry["tracks"] = max(int(count), 0)
        except (TypeError, ValueError):
            pass
        genres.append(entry)
    genres.sort(key=lambda g: g["name"].casefold())

    artists, albums, tracks = {}, {}, []
    for song in songs or []:
        parts = song_path_parts(song.get("uuid"))
        if len(parts) >= 2:
            artist = parts[0]
            folder = parts[1] if len(parts) >= 3 else ""
        else:                                # мок/плеер без пути: берём теги
            artist = clean_text(song.get("artist"))
            folder = clean_text(song.get("album"))
        artist = artist or "Без исполнителя"
        display = album_display(folder) if folder else LOOSE_ALBUM
        year = album_year(folder) if folder else None
        artist_key = artist.casefold()
        album_key = artist_key + "\x1f" + display.casefold()

        entry = artists.get(artist_key)
        if entry is None:
            entry = artists[artist_key] = {
                "name": artist, "tracks": 0, "album_keys": set(), "_names": {},
                "_first": ""}
        entry["_names"][artist] = entry["_names"].get(artist, 0) + 1
        entry["tracks"] += 1
        entry["album_keys"].add(album_key)

        album = albums.get(album_key)
        if album is None:
            album = albums[album_key] = {
                "artist": artist, "artist_key": artist_key, "name": display,
                "folder": folder, "year": year, "tracks": 0,
                "device": devices.get(display.casefold(), ""), "_names": {},
                "_first": ""}
        album["_names"][display] = album["_names"].get(display, 0) + 1
        album["tracks"] += 1

        filename = parts[-1] if parts else ""
        title = clean_text(song.get("name")) or clean_text(
            re.sub(r"\.[a-z0-9]+$", "", filename, flags=re.I))
        title = title or filename or "Без названия"
        if not entry["_first"]:
            entry["_first"] = title
        if not album["_first"]:
            album["_first"] = title
        tracks.append({
            "name": title or filename or "Без названия",
            "uuid": song.get("uuid") or "",
            "artist": artist, "artist_key": artist_key,
            "album": display, "album_key": album_key,
            "year": year, "index": song.get("index"),
            "_sort": _natural_key(filename or title),
        })

    for entry in artists.values():
        if entry["_names"]:
            entry["name"] = max(entry["_names"].items(),
                                key=lambda kv: (kv[1], kv[0]))[0]
        entry.pop("_names", None)
    for album in albums.values():
        if album["_names"]:
            album["name"] = max(album["_names"].items(),
                                key=lambda kv: (kv[1], kv[0]))[0]
        album.pop("_names", None)
        album["device"] = album["device"] or devices.get(
            album["name"].casefold(), "")

    tracks.sort(key=lambda t: (t["artist_key"], t["year"] or 9999,
                               t["album_key"], t["_sort"]))
    for track in tracks:
        track.pop("_sort", None)

    by_artist = {}
    for album in albums.values():
        by_artist.setdefault(album["artist_key"], []).append(album)

    out_albums = []
    for album_key, album in albums.items():
        owner = artists[album["artist_key"]]
        out_albums.append({
            "key": album_key,
            "name": album["name"], "folder": album["folder"],
            "artist": owner["name"], "artist_key": album["artist_key"],
            "year": album["year"], "tracks": album["tracks"],
            "device": album["device"],
            "cover_album": ((album["device"] or album["name"])
                            if album["folder"] else ""),
            "cover_artist": owner["name"],
            "cover_song": album["_first"],
        })
    out_albums.sort(key=lambda a: (a["artist"].casefold(), a["year"] or 9999,
                                   a["name"].casefold()))

    out_artists = []
    for key, entry in artists.items():
        group = by_artist.get(key, [])
        group.sort(key=lambda a: (a["folder"] == "", -a["tracks"],
                                  a["year"] or 9999, a["name"].casefold()))
        main = group[0] if group else None
        out_artists.append({
            "name": entry["name"], "key": key,
            "tracks": entry["tracks"], "albums": len(entry["album_keys"]),
            "cover_album": ((main["device"] or main["name"])
                            if main and main["folder"] else ""),
            "cover_artist": entry["name"],
            "cover_song": entry["_first"],
        })
    out_artists.sort(key=lambda a: a["name"].casefold())

    return {"ready": True, "songs": len(tracks), "artists": out_artists,
            "albums": out_albums, "genres": genres, "tracks": tracks}


CATALOG_TTL = 300
CATALOG_LOCK = threading.Lock()          # только доступ к CATALOG (без сети)
CATALOG_BUILD_LOCK = threading.Lock()    # single-flight сборки каталога
CATALOG = {"host": None, "at": 0.0, "data": None}


def _fetch_list(link, uri):
    size = max(int(link.list_size(uri) or 0), 0)
    items = []
    for start in range(0, size, 30):          # плеер отдаёт страницы по 30
        items += link.list_page(uri, start, min(start + 29, size - 1))
    return items


def catalog_index(force=False):
    """Полный список песен, сгруппированный по папкам. Кешируется по хосту.

    Сетевые запросы к плееру идут без CATALOG_LOCK: иначе один медленный
    список блокировал бы обложки и другие чтения кеша. Параллельные запросы
    собирают каталог один раз (CATALOG_BUILD_LOCK) и получают общий результат.
    """
    link = PLAYER.require()
    host = PLAYER.host or ""
    requested_at = time.time()
    with CATALOG_LOCK:
        cached = CATALOG["data"]
        if (not force and cached is not None and CATALOG["host"] == host
                and requested_at - CATALOG["at"] < CATALOG_TTL):
            return cached
    with CATALOG_BUILD_LOCK:
        now = time.time()
        with CATALOG_LOCK:
            cached = CATALOG["data"]
            if cached is not None and CATALOG["host"] == host:
                fresh = now - CATALOG["at"] < CATALOG_TTL
                # force=True пересобирает, если только сборка не завершилась
                # уже после начала этого запроса (single-flight).
                if (not force and fresh) or (force and CATALOG["at"] >= requested_at):
                    return cached
        songs = _fetch_list(link, URI_ALL_SONGS)
        try:
            album_names = [it.get("name") or "" for it in
                           _fetch_list(link, URI_ALBUMS)]
        except Exception as e:                # без имён альбомов каталог тоже годен
            log("список альбомов недоступен:", e)
            album_names = []
        try:
            genre_items = _fetch_list(link, URI_GENRES)
        except Exception as e:                # без списка жанров каталог тоже годен
            log("список жанров недоступен:", e)
            genre_items = []
        data = build_catalog_index(songs, album_names, genre_items)
        data["host"] = host
        data["built_at"] = int(now)
        with CATALOG_LOCK:
            CATALOG.update(host=host, at=now, data=data)
        return data


def uri_album(name):
    return "2#1@" + "[05]" + name


def uri_genre(name):
    return "2#1@" + "[04]" + name


def uri_artist_albums(name):
    return "3#0@[03]" + name + "@[05]"


def uri_folder(path):
    return "2#0@[06]" + path


def uri_search(query, kind):
    """kind: songs | albums | artists | genres."""
    if kind == "songs":
        return "3#1@[07]" + query + "@[01]"
    tail = {"albums": "@[05]", "artists": "@[03]", "genres": "@[04]"}[kind]
    return "3#0@[07]" + query + tail


def is_list_of_lists(uri):
    return len(uri) > 2 and uri[2] == "0"


def queue_items_from_uri(uri):
    """Прочитать весь список треков с плеера и превратить его в элементы очереди."""
    uri = str(uri or "").strip()
    if not uri:
        raise ValueError("нужен uri")
    if is_list_of_lists(uri):
        raise ValueError("это список списков, а не треки")
    link = PLAYER.require()
    size = max(int(link.list_size(uri) or 0), 0)
    # Список треков альбома несёт имя альбома в самом URI: благодаря этому
    # строки очереди ищут обложку альбома (и получают новую с плеера), а не
    # только свою обложку трека.
    album = clean_text(uri[8:]) if uri.startswith("2#1@[05]") else ""
    items = []
    for start in range(0, size, 30):
        page = link.list_page(uri, start, min(start + 29, size - 1))
        for item in page:
            if item.get("uuid"):
                items.append({"uri": uri, "uuid": item["uuid"],
                              "name": item.get("name") or "",
                              "artist": item.get("artist") or "",
                              "album": album,
                              "duration": item.get("duration") or 0})
    return items


def random_queue_items(uri=None):
    """Весь список (по умолчанию вся медиатека) в случайном порядке."""
    items = queue_items_from_uri(uri or URI_ALL_SONGS)
    random.shuffle(items)
    return items


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


# ------------------------------------------------------------------------ CRC
_CRC_TABLE = []


def _build_crc_table():
    for byte in range(256):
        crc = byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
        _CRC_TABLE.append(crc)


_build_crc_table()


def crc16(data):
    """CRC-16/MODBUS: poly 0xA001 (отражённый), init 0xFFFF, без финального XOR."""
    crc = 0xFFFF
    for b in data:
        crc = (crc >> 8) ^ _CRC_TABLE[(crc ^ b) & 0xFF]
    return crc


# ---------------------------------------------------------------- кодирование
_FIXED = {"y": "<B", "b": "<B", "n": "<h", "q": "<H", "i": "<i", "u": "<I",
          "x": "<q", "t": "<Q", "d": "<d"}


def encode_args(pairs):
    """pairs: [(сигнатура, значение), ...] → (сигнатура-строка, bytes).
    Пакуется без выравнивания, в порядке сигнатуры."""
    sig = ""
    body = bytearray()
    for t, v in pairs:
        if t in _FIXED:
            body += struct.pack(_FIXED[t], v)
        elif t == "s":
            raw = str(v).encode("utf-8") + b"\0"
            body += struct.pack("<I", len(raw)) + raw
        elif t == "ay":
            raw = bytes(v)
            body += struct.pack("<I", len(raw)) + raw
        elif t == "a(s)":
            body += struct.pack("<I", len(v))
            for item in v:
                raw = str(item).encode("utf-8") + b"\0"
                body += struct.pack("<I", len(raw)) + raw
        elif t.startswith("a") and len(t) == 2 and t[1] in _FIXED:
            body += struct.pack("<I", len(v))
            for e in v:
                body += struct.pack(_FIXED[t[1]], e)
        else:
            raise ValueError("неподдерживаемый тип " + t)
        sig += t
    return sig, bytes(body)


def split_signature(sig):
    """'ua(ssu)y' → ['u','a(ssu)','y']."""
    out, i = [], 0
    while i < len(sig):
        if sig[i] == "a":
            if i + 1 < len(sig) and sig[i + 1] == "(":
                j = sig.index(")", i)
                out.append(sig[i:j + 1])
                i = j + 1
            else:
                out.append(sig[i:i + 2])
                i += 2
        else:
            out.append(sig[i])
            i += 1
    return out


def decode_args(sig, body):
    """Разбор тела по сигнатуре. При ошибке возвращает частичный результат
    с остатком в hex, чтобы потерянные данные можно было разобрать вручную."""
    vals, off = [], 0

    def one(t):
        nonlocal off
        if t in _FIXED:
            fmt = _FIXED[t]
            (v,) = struct.unpack_from(fmt, body, off)
            off += struct.calcsize(fmt)
            return v
        if t == "s":
            (n,) = struct.unpack_from("<I", body, off)
            off += 4
            v = body[off:off + n].rstrip(b"\0").decode("utf-8", "replace")
            off += n
            return v
        if t.startswith("a("):
            (n,) = struct.unpack_from("<I", body, off)
            off += 4
            fields = split_signature(t[2:-1])
            rows = []
            for _ in range(n):
                rows.append([one(f) for f in fields])
            return [row[0] for row in rows] if len(fields) == 1 else rows
        if t.startswith("a"):
            (n,) = struct.unpack_from("<I", body, off)
            off += 4
            if t[1] in "yb":
                v = bytes(body[off:off + n])
                off += n
                return v
            return [one(t[1]) for _ in range(n)]
        raise ValueError("неподдерживаемый тип " + t)

    try:
        for t in split_signature(sig):
            vals.append(one(t))
    except Exception as e:
        vals.append({"decode_error": str(e), "rest_hex": body[off:].hex()})
    return vals


# ------------------------------------------------------------------ сообщения
class Message:
    __slots__ = ("type", "id", "prio", "sig", "body")

    def __init__(self, mtype, msg_id, prio, sig, body):
        self.type, self.id, self.prio, self.sig, self.body = mtype, msg_id, prio, sig, body

    def pack_header(self):
        sig = self.sig.encode("ascii") + b"\0"
        return struct.pack("<HBBBBHII", MSG_MAGIC, MSG_ENDIAN, self.type, self.prio,
                           1, self.id, len(self.body), len(sig)) + sig

    @classmethod
    def parse(cls, header, body):
        magic, endian, mtype, prio, ver, mid, blen, slen = struct.unpack_from("<HBBBBHII", header)
        if magic != MSG_MAGIC:
            raise ValueError("неверная магия сообщения")
        sig = header[16:16 + slen].rstrip(b"\0").decode("ascii", "replace")
        return cls(mtype, mid, prio, sig, body[:blen])

    def args(self):
        return decode_args(self.sig, self.body)


def frames_for(msg, stream_seq):
    """Разрезает сообщение на кадры: кадр 0 несёт только заголовок сообщения,
    остальные - куски тела по 2008 байт."""
    pieces = [msg.pack_header()]
    pieces += [msg.body[i:i + FRAME_MAX_BODY]
               for i in range(0, len(msg.body), FRAME_MAX_BODY)]
    remaining = sum(len(p) + FRAME_HDR for p in pieces)
    out = []
    for idx, piece in enumerate(pieces):
        flen = len(piece) + FRAME_HDR
        tail = struct.pack("<HIIII", FRAME_VERSION, flen, idx, stream_seq, remaining) + piece
        out.append(struct.pack("<IH", FRAME_MAGIC, crc16(tail)) + tail)
        remaining -= flen
    return out


class FrameReader:
    """Собирает кадры из потока байт обратно в Message (по stream_seq)."""

    MAX_BUF = 1 << 20          # недопустимо длинный «хвост» без кадра
    MAX_PENDING = 32           # одновременно собираемых сообщений
    MAX_PARTS = 1024           # кадров в одном сообщении (≈2 МБ)
    MAX_PENDING_BYTES = 8 << 20

    def __init__(self):
        self.buf = bytearray()
        self.pending = {}
        self._pending_bytes = 0

    def _drop_pending(self, seq):
        parts = self.pending.pop(seq, None)
        if parts:
            self._pending_bytes -= sum(len(p) for p in parts)
        return parts

    def _pack(self, msgs):
        """Оставить только последние байты, если буфер разросся без кадров."""
        if len(self.buf) > self.MAX_BUF:
            log("! поток кадров: буфер переполнен, сброс")
            del self.buf[:len(self.buf) - (self.MAX_BUF // 2)]
        return msgs

    def feed(self, data):
        self.buf += data
        msgs = []
        magic = struct.pack("<I", FRAME_MAGIC)
        while True:
            i = self.buf.find(magic)
            if i < 0:
                del self.buf[:-3]
                return self._pack(msgs)
            del self.buf[:i]
            if len(self.buf) < FRAME_HDR:
                return self._pack(msgs)
            _, crc, ver, flen, _idx, seq, remaining = struct.unpack_from("<IHHIIII", self.buf)
            if ver != FRAME_VERSION or flen < FRAME_HDR or flen > 0x800:
                del self.buf[:4]          # мусор - ищем магию дальше
                continue
            if len(self.buf) < flen:
                return self._pack(msgs)   # кадр пришёл не целиком
            frame = bytes(self.buf[:flen])
            del self.buf[:flen]
            if crc16(frame[6:]) != crc:
                log("! кадр отброшен: CRC не сошёлся")
                continue
            chunk = frame[FRAME_HDR:]
            parts = self.pending.get(seq)
            if parts is None:
                while len(self.pending) >= self.MAX_PENDING:
                    old = next(iter(self.pending))
                    self._drop_pending(old)
                    log("! слишком много незавершённых сообщений - старые отброшены")
                parts = self.pending[seq] = []
            if (len(parts) >= self.MAX_PARTS
                    or self._pending_bytes + len(chunk) > self.MAX_PENDING_BYTES):
                self._drop_pending(seq)
                log("! сообщение слишком длинное - отброшено")
                continue
            parts.append(chunk)
            self._pending_bytes += len(chunk)
            if flen == remaining:         # последний кадр сообщения
                self._drop_pending(seq)
                try:
                    msgs.append(Message.parse(parts[0], b"".join(parts[1:])))
                except Exception as e:
                    log("! битое сообщение:", e)
        return msgs


# ---------------------------------------------------------------------- links
class Link:
    """Клиент HiByLink поверх TCP. call() шлёт method call и ждёт return;
    сигналы уходят в колбэк on_signal(name, values)."""

    def __init__(self, sock, verbose=False):
        self.sock = sock
        self.verbose = verbose
        self.reader = FrameReader()
        self.msg_id = 11            # нативная библиотека начинает счёт с 11
        self.stream_seq = 11
        self.pending = {}           # id → (Event, [ответ])
        self.lock = threading.Lock()        # ожидающие ответа/id, но не запись в сокет
        self._send_lock = threading.Lock()  # сериализация sendall вне self.lock
        self._close_notified = False
        self._close_notify_lock = threading.Lock()
        self.on_signal = None
        self.on_close = None
        self.closed = False
        threading.Thread(target=self._rx, daemon=True).start()

    def _fail_pending(self):
        """Пометить соединение закрытым и разбудить всех ожидающих."""
        with self.lock:
            self.closed = True
            pending = list(self.pending.values())
            self.pending.clear()
        for ev, _slot in pending:
            ev.set()

    def _finish(self):
        """Завершить соединение один раз: разбудить ожидающих и позвать on_close."""
        self._fail_pending()
        with self._close_notify_lock:
            if self._close_notified:
                return
            self._close_notified = True
            callback = self.on_close
        if callback is not None:
            try:
                callback()
            except Exception as e:
                log("! ошибка обработки закрытия соединения:", e)

    def _abort_transport(self):
        """Ошибка отправки/closed: закрыть сокет, разбудить ожидающих, сообщить."""
        try:
            self.sock.close()
        except OSError:
            pass
        self._finish()

    def _rx(self):
        try:
            while True:
                try:
                    data = self.sock.recv(65536)
                except (socket.timeout, TimeoutError):
                    continue                    # плановый таймаут сокета
                except OSError:
                    break
                if not data:
                    log("! плеер закрыл соединение")
                    break
                try:
                    messages = self.reader.feed(data)
                except Exception as e:
                    log("! ошибка разбора потока кадров:", e)
                    break
                for m in messages:
                    try:
                        self._dispatch(m)
                    except Exception as e:
                        # Сбой одного обработчика не должен ронять приём:
                        # иначе соединение останется «живым» без ответов.
                        log("! ошибка обработки сообщения:", e)
        finally:
            try:
                self.sock.close()
            except OSError:
                pass
            self._finish()

    def _dispatch(self, m):
        args = m.args()
        if self.verbose:
            log("<<", m.type, m.id, m.sig, args)
        if m.type == MSG_RETURN:
            with self.lock:
                entry = self.pending.pop(m.id, None)
            if entry is not None:
                ev, slot = entry
                slot.append((args, m.sig))
                ev.set()
        elif m.type == MSG_SIGNAL and args and self.on_signal:
            action = args[0]
            self.on_signal(action, args[1:])

    def _next_msg_id_locked(self):
        """Свободный id вызова; после 0xFFFF не переиспользует занятые."""
        for _ in range(0xFFFF - 11 + 1):
            mid = self.msg_id
            self.msg_id = mid + 1 if mid < 0xFFFF else 11
            if mid not in self.pending:
                return mid
        raise RuntimeError("слишком много ожидающих вызовов")

    def call(self, action_id, args=(), wait=3.0, with_sig=False):
        """Вызвать действие. with_sig=True → (значения, сигнатура ответа).

        self.lock защищает только таблицу ожидающих и счётчики; выделение
        id/seq и запись в сокет идут под отдельным _send_lock (поэтому кадры
        уходят в порядке возрастания stream_seq), а общий дедлайн вызова
        включает и ожидание записи, и ожидание ответа.
        """
        sig, body = encode_args([("u", action_id)] + list(args))
        deadline = (time.monotonic() + wait) if wait else None
        if deadline is None:
            acquired = self._send_lock.acquire()
        else:
            left = deadline - time.monotonic()
            acquired = left > 0 and self._send_lock.acquire(timeout=left)
        if not acquired:
            raise TimeoutError("плеер не ответил на " + hex(action_id))
        mid = None
        ev = slot = None
        failed = aborted = False
        try:
            with self.lock:
                if self.closed:
                    raise ConnectionError("соединение закрыто")
                mid = self._next_msg_id_locked()
                seq = self.stream_seq
                self.stream_seq += 1
                if wait:
                    ev, slot = threading.Event(), []
                    self.pending[mid] = (ev, slot)
            msg = Message(MSG_CALL, mid, 1, sig, body)
            if self.verbose:
                log(">>", hex(action_id), mid, sig)
            try:
                for f in frames_for(msg, seq):
                    self.sock.sendall(f)
            except Exception:
                failed = True
                raise
        except Exception:
            if mid is not None and wait:
                with self.lock:
                    self.pending.pop(mid, None)
            aborted = failed
            if failed:                  # закрыть до освобождения _send_lock:
                self._fail_pending()    # никто не отправит в уже сломанный сокет
            raise
        finally:
            self._send_lock.release()
            if aborted:                 # уже без _send_lock: on_close не под ним
                self._abort_transport()
        if not wait:
            return None
        left = deadline - time.monotonic()
        if left <= 0 or not ev.wait(left):
            with self.lock:
                self.pending.pop(mid, None)
            raise TimeoutError("плеер не ответил на " + hex(action_id))
        with self.lock:
            self.pending.pop(mid, None)
        if not slot:
            raise ConnectionError("соединение закрыто")
        vals, rsig = slot[0]        # [error_code, выходы...]
        return (vals, rsig) if with_sig else vals

    # --- высокоуровневые операции
    def handshake(self):
        r = self.call(A_CONNECT, [("s", "Guest"), ("s", ""), ("i", 0)])
        if r[0] < 0:
            raise RuntimeError("плеер отклонил подключение (код %d)" % r[0])
        self.call(A_DISCOVER_SVC, wait=2.0)

    def list_size(self, uri):
        """Размер списка возвращается в поле error_code."""
        return self.call(A_LIST_SIZE, [("s", uri)], wait=15)[0]

    def list_page(self, uri, start, end):
        act = A_LIST_LISTS if is_list_of_lists(uri) else A_LIST_ITEMS
        r = self.call(act, [("s", uri), ("u", start), ("u", end)], wait=15)
        if r[0] < 0 or len(r) < 2:
            return []
        fields = LIST_FIELDS if act == A_LIST_LISTS else SONG_FIELDS
        return [dict(zip(fields, row)) for row in r[1]]

    def meta_info(self, uri, uuid):
        r = self.call(A_META_GET, [("s", uri), ("s", uuid)], wait=15)
        if len(r) > 1:
            return [dict(zip(META_FIELDS, row)) for row in r[1]]
        return r

    def track_info(self, dir_uri, file_path):
        r = self.call(A_TRACK_INFO, [("s", dir_uri), ("s", file_path)], wait=15)
        if len(r) > 1:
            return [dict(zip(TRACK_FIELDS, row)) for row in r[1]]
        return r

    def play_uuid(self, uri, uuid):
        return self.call(A_PLAY_UUID_CMD, [("s", uri), ("s", uuid)], wait=15)

    def play_track_uuid(self, dir_uri, file_path, track_uuid):
        return self.call(A_PLAY_TRACK_UUID,
                         [("s", dir_uri), ("s", file_path), ("s", track_uuid)], wait=15)

    def add_to_playlist(self, source_uri, playlist_uri, uuids):
        """Добавить треки в плейлист. source_uri - список, в котором они лежат."""
        uuids = [str(u) for u in uuids if u]
        if not uuids:
            return [0]
        return self.call(A_ADD_TO_PLAYLIST,
                         [("s", source_uri), ("s", playlist_uri),
                          ("a(s)", uuids), ("i", len(uuids))], wait=20)

    def remove_from_playlist(self, playlist_uri, uuids):
        uuids = [str(u) for u in uuids if u]
        if not uuids:
            return [0]
        return self.call(A_REMOVE_FROM_PLAYLIST,
                         [("s", playlist_uri), ("a(s)", uuids), ("i", len(uuids))], wait=20)

    def close(self):
        try:
            self.call(A_DISCONNECT, wait=1.0)
        except Exception:
            pass
        self._abort_transport()


# ------------------------------------------------------------- обнаружение
def parse_beacon(data, src):
    """UDP-маячок плеера: 334-байтный бинарный 'HLBM' или JSON."""
    try:
        raw = bytes(data)
    except (TypeError, ValueError):
        return {"source": src, "raw_hex": ""}
    if len(raw) >= 0x14E and raw[:4] == b"HLBM":
        (crc,) = struct.unpack_from("<H", raw, 4)
        addr = raw[14:78].split(b"\0")[0].decode("utf-8", "replace")
        name = raw[78:334].split(b"\0")[0].decode("utf-8", "replace")
        return {"source": src, "address": addr, "name": name,
                "crc_ok": crc16(raw[6:0x14E]) == crc}
    try:
        j = json.loads(raw.decode("utf-8"))
    except Exception:
        return {"source": src, "raw_hex": raw.hex()}
    if not isinstance(j, dict):
        return {"source": src, "raw_hex": raw.hex()}
    info = dict(j)
    info["source"] = src          # адрес отправителя клиент подменить не может
    for key in ("name", "deviceName"):
        if key in info and not isinstance(info[key], str):
            info[key] = ""
    return info


def _beacon_name(info, fallback):
    for key in ("name", "deviceName"):
        value = info.get(key)
        if isinstance(value, str):
            value = clean_text(value)
            if value:
                return value
    return fallback


class Discovery:
    """Постоянные слушатели multicast 239.0.0.5:4001 и broadcast :4003."""

    TTL = 30

    def __init__(self, enabled=True):
        self.devices = {}
        self.errors = []
        self.lock = threading.Lock()
        if enabled:
            for kind in ("mcast", "bcast"):
                threading.Thread(target=self._listen_loop, args=(kind,), daemon=True).start()

    def _open_socket(self, kind):
        if kind == "mcast":
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", WIFI_PORT))
            mreq = struct.pack("4s4s", socket.inet_aton(MCAST_GROUP),
                               socket.inet_aton("0.0.0.0"))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        else:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", BCAST_PORT))
        s.settimeout(1.0)
        return s

    def _listen_loop(self, kind):
        try:
            s = self._open_socket(kind)
        except OSError as e:
            with self.lock:
                self.errors.append("%s: %s" % (kind, e))
            log("обнаружение", kind, "недоступно:", e)
            return
        try:
            while True:
                try:
                    data, (ip, _p) = s.recvfrom(2048)
                except socket.timeout:
                    continue
                except OSError:
                    return
                info = parse_beacon(data, ip)
                name = _beacon_name(info, ip)
                with self.lock:
                    self.devices[ip] = {"host": ip, "name": name,
                                        "seen": time.time()}
        finally:
            try:
                s.close()
            except OSError:
                pass

    def errors_snapshot(self):
        with self.lock:
            return list(self.errors)

    def list(self):
        now = time.time()
        with self.lock:
            for k in [k for k, d in self.devices.items() if now - d["seen"] > self.TTL]:
                del self.devices[k]
            devices = list(self.devices.values())
        return sorted(devices,
                      key=lambda d: str(d.get("name") or d.get("host") or ""))


# ------------------------------------------------------------- обложки альбомов
# Плеер на старте отдаёт чёрную заглушку 480×480 (~4 КБ) вместо обложки уже
# играющего трека. Если её сохранить или показать, обложка останется чёрной
# до смены песни. Настоящие обложки заметно крупнее (в кеше - от 26 КБ).
BLANK_COVER_SHA1 = "9623f23c0739a4a73a57b26c9b3331945054e8ef"
MIN_PLAYER_COVER = 8192


def is_blank_cover(data):
    """Похоже ли изображение на чёрную заглушку, а не на обложку."""
    if not data:
        return False
    raw = bytes(data)
    if hashlib.sha1(raw).hexdigest() == BLANK_COVER_SHA1:
        return True
    return raw[:2] == b"\xff\xd8" and len(raw) < MIN_PLAYER_COVER


def _norm_tokens(s):
    """Нижний регистр без пунктуации, набор значимых слов."""
    clean = "".join(ch if (ch.isalnum() or ch.isspace()) else " " for ch in (s or "").lower())
    return set(clean.split()) - {"the", "a", "an"}


class CoverStore:
    """Обложки неиграющих альбомов.

    HiByLink отдаёт обложку только для играющего трека (сигнал 0x1104), команды
    «обложка по uuid альбома» в протоколе нет - её нет и у официального
    приложения. Поэтому для остальной медиатеки, по порядку:
      1) дисковый кеш рядом с server.py (переживает перезапуски);
      2) локальная папка с музыкой: cover.jpg / folder.jpg и т.п.
         (HIBY_LOCAL_MUSIC_DIR, работает офлайн);
      3) Deezer Search API (без ключа);
      4) iTunes Search API (без ключа, 600×600).
    Промахи помечаются файлом *.miss, чтобы не долбить API впустую.
    """

    TIMEOUT = 6
    NICE_GAP = 0.15                       # пауза между запросами к внешним API
    DIR_INDEX_TTL = 60                    # как часто перечитывать локальные папки
    EXTERNAL_WORKERS = 2                  # ограниченный пул внешнего поиска
    EXTERNAL_QUEUE_MAX = 24               # не копим бесконечную очередь задач
    MEM_MAX_ITEMS = 400                   # LRU памяти (включая промахи)
    MEM_MAX_BYTES = 32 * 1024 * 1024
    DISK_MAX_BYTES = 256 * 1024 * 1024
    DISK_MAX_FILES = 4000
    MISS_TTL = 14 * 86400                 # через сколько перепроверять промах
    MISS_MAX_FILES = 1000
    PRUNE_EVERY = 16                      # чистим диск не на каждую запись
    CB_FAILURES = 3                       # порог circuit breaker на хост
    CB_COOLDOWN = 30.0
    CB_MAX_COOLDOWN = 300.0
    PLAYER_ARTIST_TIMEOUT = 2.0
    EXTERNAL_BUDGET = 12.0                # общий бюджет сетевых шагов поиска

    def __init__(self):
        self.lock = threading.Lock()      # только память (mem/honest/hints/inflight)
        self.io_lock = threading.RLock()  # запись на диск: без self.lock и по порядку
        self.mem = {}                     # key → bytes | None (включая промахи)
        self.inflight = {}                # key → Event (дедупликация параллельных)
        self.hints = {}                   # альбом → артист (из метаданных играющих)
        self.song_hints = {}              # трек → артист (из метаданных играющих)
        self.honest = set()               # ключи, для которых уже пришла обложка с плеера
        self.miss_at = {}                 # key → time.time() для промахов в памяти
        self._mem_bytes = 0
        self._pool = None
        self._pool_lock = threading.Lock()
        self._ext_lock = threading.Lock()
        self._pending_external = 0
        self._cb = {}                     # host → {failures, open_until}
        self._cb_lock = threading.Lock()
        self._writes_since_prune = 0
        self._pruned_once = False
        self.dir_index = None             # ленивый индекс HIBY_LOCAL_MUSIC_DIR
        self.dir_index_at = 0.0
        self._dir_lock = threading.Lock()
        self._dir_refreshing = False
        self.gap_lock = threading.Lock()
        self._last_http = 0.0
        self._http_budget = threading.local()
        self.rev = 0                     # ревизия кеша обложек для инвалидации в браузере
        self.on_change = None             # колбэк при изменении ревизии (для SSE)
        self._schedule_dir_index()

    # --- локальный индекс папок (в фоне)
    def _schedule_dir_index(self):
        """Прогреть индекс HIBY_LOCAL_MUSIC_DIR в фоне, не тормозя старт."""
        if not LOCAL_MUSIC_DIR:
            return
        with self._dir_lock:
            if self._dir_refreshing:
                return
            if (self.dir_index is not None
                    and time.time() - self.dir_index_at < self.DIR_INDEX_TTL):
                return
            self._dir_refreshing = True
        try:
            threading.Thread(target=self._refresh_dir_index, daemon=True,
                             name="hiby-cover-dirs").start()
        except Exception:
            with self._dir_lock:
                self._dir_refreshing = False

    def _walk_local_index(self):
        idx = {}
        if LOCAL_MUSIC_DIR and os.path.isdir(LOCAL_MUSIC_DIR):
            for root, dirs, _files in os.walk(LOCAL_MUSIC_DIR):
                if os.path.relpath(root, LOCAL_MUSIC_DIR).count(os.sep) >= 3:
                    dirs[:] = []          # глубина 3 хватает: артист/альбом
                    continue
                idx.setdefault(self._dir_key(os.path.basename(root)), root)
        return idx

    def _refresh_dir_index(self):
        try:
            idx = self._walk_local_index()
            with self._dir_lock:
                self.dir_index = idx
                self.dir_index_at = time.time()
        except Exception as e:
            log("индекс локальных папок не построен:", e)
        finally:
            with self._dir_lock:
                self._dir_refreshing = False

    # --- ограниченная память (LRU) и промахи
    @staticmethod
    def _data_size(value):
        if isinstance(value, (bytes, bytearray, memoryview)):
            return len(value)
        return 0

    def _recount_mem_locked(self):
        self._mem_bytes = sum(self._data_size(v) for v in self.mem.values())
        return self._mem_bytes

    def _touch_mem_locked(self, key):
        if key in self.mem:
            value = self.mem.pop(key)
            self.mem[key] = value

    def _trim_mem_locked(self, keep=None):
        self._recount_mem_locked()
        if (len(self.mem) <= self.MEM_MAX_ITEMS
                and self._mem_bytes <= self.MEM_MAX_BYTES):
            return
        order = [k for k in self.mem if k != keep]
        if keep in self.mem:
            order.append(keep)
        for key in order:
            if (len(self.mem) <= self.MEM_MAX_ITEMS
                    and self._mem_bytes <= self.MEM_MAX_BYTES):
                break
            if len(self.mem) <= 1:
                break                     # одну самую свежую картинку оставляем
            value = self.mem.pop(key)
            self.miss_at.pop(key, None)
            self._mem_bytes -= self._data_size(value)
        self._recount_mem_locked()

    def _mem_put_locked(self, key, value):
        if key in self.mem:
            self.mem.pop(key)
        self.mem[key] = value
        if value is None:
            self.miss_at.setdefault(key, time.time())
        else:
            self.miss_at.pop(key, None)
        self._trim_mem_locked(keep=key)

    def _expire_misses_locked(self, keys=None):
        now = time.time()
        if keys is None:
            keys = list(self.mem)
        for key in keys:
            if key not in self.mem or self.mem[key] is not None:
                continue
            when = self.miss_at.get(key)
            if when is None:
                self.miss_at[key] = now
            elif now - when > self.MISS_TTL:
                self.mem.pop(key, None)
                self.miss_at.pop(key, None)

    def _notify_change(self):
        callback = self.on_change
        if callback is None:
            return
        try:
            callback()
        except Exception as e:
            log("обработка изменения кеша обложек не удалась:", e)

    # --- ключи, подсказки и алиасы
    _ARTIST_SPLIT_RE = re.compile(
        r"\s*(?:,|&|/|\bfeat\.?\b|\bft\.?\b|\bfeaturing\b|\bwith\b)\s*",
        re.I)

    @staticmethod
    def _album_hint_key(album):
        return " ".join(sorted(_norm_tokens(album)))

    @classmethod
    def _album_variants(cls, album):
        """Название альбома и его вариант без года/скобок папки."""
        album = clean_text(album)
        if not album:
            return []
        variants = [album]
        display = album_display(album)
        if display and display != album:
            variants.append(display)
        return variants

    @classmethod
    def _album_keys(cls, album, artist, include_empty=False):
        keys = []
        for label in cls._album_variants(album):
            for key in cls._keys_for(label, artist, include_empty):
                if key not in keys:
                    keys.append(key)
        return keys

    @staticmethod
    def _song_hint_key(name):
        return " ".join(sorted(_norm_tokens(name)))

    @classmethod
    def _artist_variants(cls, artist):
        """Варианты написания артиста: полный и основные участники.

        Теги плеера могут содержать «BOOKER, Metox» или «A feat. B», а папка
        каталога - только основного артиста. Обложка должна находиться по
        обоим ключам, но без подстановки чужого исполнителя.
        """
        artist = clean_text(artist)
        if not artist:
            return [""]
        variants = [artist]
        for part in cls._ARTIST_SPLIT_RE.split(artist):
            part = clean_text(part)
            if part and part not in variants:
                variants.append(part)
        return variants

    @classmethod
    def _keys_for(cls, label, artist, include_empty=False):
        keys = []
        for variant in cls._artist_variants(artist):
            key = cls.key_of(label, variant)
            if key not in keys:
                keys.append(key)
        if include_empty:
            key = cls.key_of(label, "")
            if key not in keys:
                keys.append(key)
        return keys

    def _hint(self, album):
        with self.lock:
            for label in self._album_variants(album):
                artist = self.hints.get(self._album_hint_key(label))
                if artist:
                    return artist
            return None

    def _song_hint(self, name):
        with self.lock:
            return self.song_hints.get(self._song_hint_key(name))

    # --- открытый интерфейс
    def get(self, album, artist=None):
        if not album:
            return None
        hint = self._hint(album)
        artist = clean_text(artist) if artist else ""
        keys = []

        def add(new_keys):
            for key in new_keys:
                if key and key not in keys:
                    keys.append(key)

        if hint:                          # подсказка от плеера - самый точный ключ
            add(self._album_keys(album, hint))
        if artist:
            add(self._album_keys(album, artist))
        else:                             # без артиста - пока только пустой алиас
            add(self._album_keys(album, "", include_empty=True))
        query = [hint or artist]
        # Быстрый ответ из памяти/диска до обращения к плееру за артистом.
        hit = self._through(keys)
        if hit:
            return hit
        prepare = None
        if not artist and not hint:
            # В списках альбомов протокол не передаёт артиста, но первый трек
            # альбома содержит его теги: уточняем ключи у плеера в фоне.
            def prepare():
                pa = self._player_artist(album)
                if not pa:
                    return []
                query[0] = pa
                return self._album_keys(album, pa)
        return self._through(
            keys,
            lambda: self._resolve_album(album, query[0]),
            background=True, prepare=prepare)

    def _player_artist(self, album):
        """Артист альбома - от плеера: в списках альбомов протокол артиста не
        передаёт, зато первый трек альбома его содержит. Точный артист резко
        снижает число ложных совпадений во внешних каталогах."""
        try:
            link = PLAYER.require()
            r = link.call(A_LIST_ITEMS, [("s", "2#1@[05]" + album), ("u", 0), ("u", 0)],
                          wait=self.PLAYER_ARTIST_TIMEOUT)
            if r and len(r) > 1 and r[1]:
                artist = dict(zip(SONG_FIELDS, r[1][0])).get("artist")
                if artist:
                    self.learn(album, artist)
                    return artist
        except Exception:
            pass                          # плеер недоступен - ищем как есть
        return None

    def get_song(self, name, artist=None):
        if not name:
            return None
        hint = self._song_hint(name)
        artist = clean_text(artist) if artist else ""
        label = "\x02song:" + name
        keys = []
        if hint:
            for key in self._keys_for(label, hint):
                if key not in keys:
                    keys.append(key)
        for key in self._keys_for(label, artist):
            if key not in keys:
                keys.append(key)
        if not hint and not artist:
            for key in self._keys_for(label, "", include_empty=True):
                if key not in keys:
                    keys.append(key)
        query_artist = hint or artist
        return self._through(keys,
                             lambda: self._resolve_song(name, query_artist),
                             background=True)

    def learn(self, album, artist):
        """Запоминаем «альбом → артист» из тегов играющих треков: списки альбомов
        протоколом передаются без артиста, а подсказка резко улучшает поиск.
        Более свежие теги плеера важнее прежней догадки."""
        album, artist = clean_text(album), clean_text(artist)
        if album and artist:
            with self.lock:
                for label in self._album_variants(album):
                    self.hints[self._album_hint_key(label)] = artist

    def learn_song(self, name, artist):
        name, artist = clean_text(name), clean_text(artist)
        if name and artist:
            with self.lock:
                self.song_hints[self._song_hint_key(name)] = artist

    @staticmethod
    def _catalog_album_for(uuid):
        """Альбом и его треки из уже загруженного каталога (без запросов к плееру)."""
        if not uuid:
            return None, []
        try:
            with CATALOG_LOCK:
                data = CATALOG.get("data")
        except NameError:
            data = None
        if not data:
            return None, []
        track = next((t for t in data.get("tracks") or []
                      if t.get("uuid") == uuid), None)
        if not track:
            return None, []
        album_key = track.get("album_key")
        album = next((a for a in data.get("albums") or []
                      if a.get("key") == album_key), None)
        if not album:
            return None, []
        tracks = [t for t in data.get("tracks") or []
                  if t.get("album_key") == album_key]
        return album, tracks

    def save_player_cover(self, data, meta, uuid=""):
        """Обложка играющего трека от плеера - самый честный источник.

        Кладём её в кеш поверх прежней (в том числе найденной во внешнем
        каталоге), чтобы постепенно вся медиатека получила настоящие обложки.
        Ключи - альбом и отдельно трек, включая алиасы артиста и пустой
        артист (чтобы находить обложку из каталога/после перезапуска).
        Дополнительно пишем альбом из пути файла и общую обложку loose-группы
        артиста, чтобы карточка/строки обновлялись при игре любого её трека.
        """
        if not COVERS_ON or not data or len(data) < 64:
            return
        if is_blank_cover(data):          # чёрная заглушка - не обложка
            return
        if not isinstance(meta, dict):
            return
        album = clean_text(meta.get("album"))
        artist = clean_text(meta.get("artist"))
        title = clean_text(meta.get("title"))
        keys = []

        def add_keys(new_keys):
            for key in new_keys:
                if key and key not in keys:
                    keys.append(key)

        if album:
            add_keys(self._album_keys(album, artist, include_empty=True))
        if title:
            add_keys(self._keys_for("\x02song:" + title, artist,
                                    include_empty=True))

        parts = song_path_parts(uuid) if uuid else []
        path_artist = parts[0] if len(parts) >= 2 else ""
        path_album = parts[1] if len(parts) >= 3 else ""
        if path_album:
            add_keys(self._album_keys(path_album, path_artist,
                                      include_empty=True))

        cat_album, cat_tracks = self._catalog_album_for(uuid)
        if len(parts) == 2:
            loose = True
        elif len(parts) >= 3:
            loose = False
        elif not album:
            loose = True
        elif cat_album is not None:
            loose = not cat_album.get("folder")
        else:
            loose = False
        if cat_album is not None:
            cat_artist = clean_text(cat_album.get("artist"))
            if not loose:
                # Название альбома в каталоге/списке устройства может
                # отличаться от тега (год в папке, имя устройства) - пишем
                # все варианты, чтобы карточка и страница альбома обновились.
                for label in (cat_album.get("folder"), cat_album.get("name"),
                              cat_album.get("device")):
                    label = clean_text(label)
                    if label:
                        add_keys(self._album_keys(label, cat_artist,
                                                  include_empty=True))
            # Обложка альбома относится ко всем его трекам: обновляем и их
            # song-ключи, чтобы строки «Все песни»/плейлистов/поиска не
            # показывали старую картинку после смены обложки с плеера.
            for tr in cat_tracks:
                tr_name = clean_text(tr.get("name"))
                tr_artist = (clean_text(tr.get("artist")) or cat_artist
                             or artist or path_artist)
                if tr_name:
                    add_keys(self._keys_for("\x02song:" + tr_name,
                                            tr_artist, include_empty=True))

        if loose:
            group_artist = ((cat_album or {}).get("artist") or artist
                            or path_artist)
            for who in (artist, path_artist, group_artist):
                if who:
                    add_keys(self._album_keys(LOOSE_ALBUM, who,
                                              include_empty=True))
            cover_song = clean_text((cat_album or {}).get("cover_song"))
            if cover_song:
                for who in (artist, group_artist, path_artist):
                    if who:
                        add_keys(self._keys_for("\x02song:" + cover_song, who,
                                                include_empty=True))

        if not keys:
            return
        if album and artist:
            self.learn(album, artist)      # заодно уточняем поиск по альбому
        if title and artist:
            self.learn_song(title, artist)
        # Диск пишем под io_lock (порядок записей), но не под self.lock:
        # чтение из памяти не должно ждать файловых операций.
        with self.io_lock:
            with self.lock:
                if all(key in self.honest and self.mem.get(key) == data
                       for key in keys):
                    return                # эта обложка уже в кеше
                for key in keys:
                    self.honest.add(key)
                    self._mem_put_locked(key, data)
            for key in keys:
                # force=True: честная обложка с плеера обновляет и прежнюю honest.
                # Ревизию поднимаем один раз на весь альбом/трек, а не на алиас.
                self._write(key, data, force=True, bump=False, notify=False)
            with self.lock:
                self.rev += 1
        self._notify_change()

    # --- ключи и кеш
    @staticmethod
    def key_of(album, artist):
        a = " ".join(sorted(_norm_tokens(album)))
        r = " ".join(sorted(_norm_tokens(artist)))
        return hashlib.sha1((r + "\x1f" + a).encode("utf-8")).hexdigest()

    def _mem_hit_locked(self, keys):
        """Готовая обложка из памяти: честная с плеера важнее внешней."""
        for key in keys:
            if key in self.honest and self.mem.get(key):
                self._touch_mem_locked(key)
                return self.mem[key]
        for key in keys:
            if self.mem.get(key):
                self._touch_mem_locked(key)
                return self.mem[key]
        return None

    def _external_pool(self):
        pool = self._pool
        if pool is not None:
            return pool
        with self._pool_lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(
                    max_workers=self.EXTERNAL_WORKERS,
                    thread_name_prefix="hiby-cover")
            return self._pool

    def _submit_resolve(self, keys, primary, ev, resolve_fn, prepare=None):
        """Запустить внешний поиск в ограниченном пуле (без бесконечной очереди)."""
        with self._ext_lock:
            if self._pending_external >= self.EXTERNAL_QUEUE_MAX:
                raise RuntimeError("очередь внешнего поиска обложек переполнена")
            self._pending_external += 1

        def task():
            try:
                return self._resolve_and_cache(keys, primary, ev, resolve_fn,
                                               prepare=prepare)
            finally:
                with self._ext_lock:
                    self._pending_external = max(0, self._pending_external - 1)

        try:
            self._external_pool().submit(task)
        except Exception:
            with self._ext_lock:
                self._pending_external = max(0, self._pending_external - 1)
            raise

    def _resolve_and_cache(self, keys, primary, ev, resolve_fn, prepare=None):
        """Выполнить поиск и разложить результат/промах по алиасам."""
        try:
            try:
                if prepare is not None:
                    extra = prepare() or ()
                    added = False
                    for key in extra:
                        if key and key not in keys:
                            keys.append(key)
                            added = True
                    if added:
                        # Артист от плеера мог уточнить ключ до уже готовой
                        # обложки в кеше; будим UI, раз HTTP-запрос уже ответил.
                        hit = self._through(keys)
                        if hit:
                            with self.lock:
                                self.rev += 1
                            self._notify_change()
                            return hit
                data = resolve_fn() or None
            except Exception as e:
                # сетевой сбой/перегрузка: промах НЕ кешируем, следующий запрос повторит
                log("обложка не найдена:", e)
                return None
            result = None
            writes = []
            changed = False
            with self.io_lock:
                with self.lock:
                    # Пока искали, с плеера могла прийти честная обложка: она
                    # главнее внешнего результата, в том числе промаха.
                    honest = next((self.mem[key] for key in keys
                                   if key in self.honest and self.mem.get(key)),
                                  None)
                    if honest:
                        return honest
                    for key in keys:
                        if key in self.honest:
                            continue
                        if self.mem.get(key):
                            continue      # параллельно уже нашли готовую обложку
                        # None → .miss: каталог не нашёл альбом/трек
                        self._mem_put_locked(key, data)
                        writes.append(key)
                        if data:
                            changed = True
                    result = next((self.mem[key] for key in keys
                                   if self.mem.get(key)), data)
                for key in writes:
                    if self._write(key, data, bump=False, notify=False):
                        changed = True
            if changed:
                with self.lock:
                    self.rev += 1
                self._notify_change()
            return result
        finally:
            with self.lock:
                if self.inflight.get(primary) is ev:
                    self.inflight.pop(primary, None)
            ev.set()

    def _through(self, keys, resolve_fn=None, background=False, prepare=None):
        """Вернуть обложку из памяти/диска, иначе найти через resolve_fn.

        Без resolve_fn выполняется только быстрый поиск в кеше. С
        background=True внешний поиск уходит в ограниченный пул и вызывающий
        поток не ждёт его: результат (или промах) допишется в кеш, а
        подписчики SSE получат новый covers_version через on_change.
        """
        if isinstance(keys, str):
            keys = [keys]
        keys = list(dict.fromkeys(k for k in keys if k))
        if not keys:
            return None
        with self.lock:
            self._expire_misses_locked(keys)
            hit = self._mem_hit_locked(keys)
            if hit:
                return hit
            known_miss = {k for k in keys
                          if k in self.mem and self.mem[k] is None}
            if len(known_miss) == len(keys):
                return None               # все алиасы уже проверяли безрезультатно
        # Диск проверяем без self.lock: файловые операции медленные.
        for key in keys:
            if key in known_miss:
                continue
            disk = self._disk(key)
            if disk == "miss":
                with self.lock:
                    if key not in self.mem:
                        self._mem_put_locked(key, None)
                known_miss.add(key)
                continue
            if not disk:
                continue
            data = self._read(disk)
            if not data:
                # пустой/чёрный файл - ищем заново и перезапишем настоящей
                continue
            with self.lock:
                hit = self._mem_hit_locked(keys)
                if hit:
                    return hit
                if not self.mem.get(key):
                    self._mem_put_locked(key, data)
                return data
        if resolve_fn is None:
            return None
        with self.lock:
            self._expire_misses_locked(keys)
            hit = self._mem_hit_locked(keys)
            if hit:
                return hit
            known_miss = {k for k in keys
                          if k in self.mem and self.mem[k] is None}
            if len(known_miss) == len(keys):
                return None
            primary = next((k for k in keys if k not in known_miss), keys[0])
            ev = self.inflight.get(primary)
            owner = ev is None
            if owner:
                ev = self.inflight[primary] = threading.Event()
        if not owner:
            if background:
                return None               # этот поиск уже идёт в фоне
            ev.wait(20.0)
            with self.lock:
                return self._mem_hit_locked(keys)
        if background:
            try:
                self._submit_resolve(keys, primary, ev, resolve_fn,
                                     prepare=prepare)
            except Exception as e:
                log("внешний поиск обложки пропущен:", e)
                with self.lock:
                    if self.inflight.get(primary) is ev:
                        self.inflight.pop(primary, None)
                ev.set()
            return None
        return self._resolve_and_cache(keys, primary, ev, resolve_fn,
                                       prepare=prepare)

    @classmethod
    def _disk(cls, key):
        for ext in (".jpg", ".png", ".webp"):
            p = COVERS_DIR / (key + ext)
            if p.exists():
                return p
        miss = COVERS_DIR / (key + ".miss")
        try:
            st = miss.stat()
        except OSError:
            return None
        if time.time() - st.st_mtime > cls.MISS_TTL:
            try:
                miss.unlink()
            except OSError:
                pass
            return None                       # устаревший промах перепроверяем
        return "miss"

    @staticmethod
    def _read(p):
        try:
            data = p.read_bytes()
            if len(data) <= 64 or is_blank_cover(data):
                return None
            return data
        except OSError:
            return None

    def _prune_disk(self, keep=None):
        """Подчистить диск: TTL/лимит .miss, лимиты размера и числа файлов."""
        with self.io_lock:
            now = time.time()
            misses = []
            images = []
            count = 0
            total_bytes = 0
            try:
                entries = list(os.scandir(COVERS_DIR))
            except OSError:
                return
            for entry in entries:
                name = entry.name
                try:
                    if not entry.is_file():
                        continue
                    st = entry.stat()
                except OSError:
                    continue
                if name.endswith(".part"):
                    if now - st.st_mtime > 3600:
                        try:
                            os.unlink(entry.path)
                        except OSError:
                            pass
                    continue
                if name.endswith(".miss"):
                    if now - st.st_mtime > self.MISS_TTL:
                        try:
                            os.unlink(entry.path)
                        except OSError:
                            pass
                        continue
                    misses.append((st.st_mtime, entry.path))
                    count += 1
                    continue
                ext = os.path.splitext(name)[1].lower()
                if ext in (".jpg", ".jpeg", ".png", ".webp"):
                    images.append((st.st_mtime, st.st_size, entry.path))
                    count += 1
                    total_bytes += st.st_size
            misses.sort()
            while len(misses) > self.MISS_MAX_FILES:
                _mtime, path = misses.pop(0)
                try:
                    os.unlink(path)
                    count -= 1
                except OSError:
                    pass
            images.sort()
            for _mtime, size, path in images:
                if count <= self.DISK_MAX_FILES and total_bytes <= self.DISK_MAX_BYTES:
                    break
                if keep and os.path.splitext(os.path.basename(path))[0] == keep:
                    continue
                try:
                    os.unlink(path)
                    count -= 1
                    total_bytes -= size
                except OSError:
                    pass

    # --- circuit breaker для внешних API
    def _cb_host(self, url):
        try:
            return (urlparse(url).hostname or "").lower() or "external"
        except ValueError:
            return "external"

    def _cb_check(self, host):
        now = time.time()
        with self._cb_lock:
            rec = self._cb.get(host)
            if rec and rec.get("open_until", 0.0) > now:
                return False
        return True

    def _cb_success(self, host):
        with self._cb_lock:
            self._cb.pop(host, None)

    def _cb_failure(self, host):
        now = time.time()
        with self._cb_lock:
            rec = self._cb.setdefault(host, {"failures": 0, "open_until": 0.0})
            rec["failures"] += 1
            if rec["failures"] >= self.CB_FAILURES:
                extra = rec["failures"] - self.CB_FAILURES
                cooldown = min(self.CB_MAX_COOLDOWN,
                               self.CB_COOLDOWN * (2 ** min(extra, 8)))
                rec["open_until"] = now + cooldown
            return rec

    def _write(self, key, data, force=False, bump=True, notify=True):
        changed = False
        with self.io_lock:
            if not force:
                with self.lock:
                    if key in self.honest and self.mem.get(key) != data:
                        return False              # честную обложку внешний не трогает
            tmp = None
            try:
                COVERS_DIR.mkdir(parents=True, exist_ok=True)
                if data:
                    ext = (".png" if data[:4] == b"\x89PNG"
                           else ".webp" if data[:4] == b"RIFF" else ".jpg")
                    tmp = COVERS_DIR / (key + ".%s.part" % os.urandom(6).hex())
                    tmp.write_bytes(data)
                    tmp.replace(COVERS_DIR / (key + ext))
                    tmp = None
                    changed = True
                    for other in (".jpg", ".png", ".webp", ".miss"):
                        if other != ext:  # старый формат/промах больше не актуален
                            (COVERS_DIR / (key + other)).unlink(missing_ok=True)
                else:
                    for ext in (".jpg", ".png", ".webp"):
                        (COVERS_DIR / (key + ext)).unlink(missing_ok=True)
                    (COVERS_DIR / (key + ".miss")).touch()
            except OSError as e:
                log("кеш обложек не записан:", e)
            finally:
                if tmp is not None:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
            if changed and bump:
                with self.lock:
                    self.rev += 1
            self._writes_since_prune += 1
            if not self._pruned_once or self._writes_since_prune >= self.PRUNE_EVERY:
                self._pruned_once = True
                self._writes_since_prune = 0
                self._prune_disk(keep=key)
        if changed and notify and bump:
            self._notify_change()
        return changed

    def revision(self):
        """Номер ревизии кеша обложек: растёт при каждом обновлении картинки."""
        with self.lock:
            return self.rev

    # --- источники
    def _resolve_album(self, album, artist):
        data = self._local_cover(album)
        if data:
            return data
        q = quote((artist + " " + album).strip())
        deadline = time.monotonic() + self.EXTERNAL_BUDGET
        old_budget = getattr(self._http_budget, "deadline", None)
        self._http_budget.deadline = deadline
        try:
            try:
                data = self._deezer(q, album, artist, "album")
            except Exception as e:
                log("Deezer недоступен:", e)
                data = None
            if data:
                return data
            if time.monotonic() >= deadline:
                return None
            return self._itunes(q, album, artist, "album")
        finally:
            self._http_budget.deadline = old_budget

    def _resolve_song(self, name, artist):
        data = self._local_cover(name)
        if data:
            return data
        q = quote((name + " " + (artist or "")).strip())
        deadline = time.monotonic() + self.EXTERNAL_BUDGET
        old_budget = getattr(self._http_budget, "deadline", None)
        self._http_budget.deadline = deadline
        try:
            try:
                data = self._deezer(q, name, artist, "track")
            except Exception as e:
                log("Deezer недоступен:", e)
                data = None
            if data:
                return data
            if time.monotonic() >= deadline:
                return None
            return self._itunes(q, name, artist, "song")
        finally:
            self._http_budget.deadline = old_budget

    def _http(self, url, timeout=TIMEOUT):
        host = self._cb_host(url)
        if not self._cb_check(host):
            raise OSError("внешний сервис %s временно отключён" % host)
        deadline = getattr(self._http_budget, "deadline", None)
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0.05:
                raise TimeoutError("бюджет внешнего поиска исчерпан")
            timeout = min(timeout, left)
        with self.gap_lock:               # вежливый темп запросов
            wait = self.NICE_GAP - (time.time() - self._last_http)
            if wait > 0:
                time.sleep(wait)
            self._last_http = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (HiByWebRemote)"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
        except Exception:
            self._cb_failure(host)
            raise
        self._cb_success(host)
        return data

    def _json(self, url):
        return json.loads(self._http(url).decode("utf-8", "replace"))

    @staticmethod
    def _pick(cands, want_artist, want_title):
        """cands: [(артист, название, url)] → url наиболее правдоподобного.

        Чужого исполнителя не подставляем: совпадение только по названию
        допустимо лишь когда исполнитель неизвестен (пустой want_artist).
        """
        want_a, want_t = _norm_tokens(want_artist), _norm_tokens(want_title)
        want_ts = " ".join(sorted(want_t))
        both = title_only = None
        for a, t, url in cands:
            if not url:
                continue
            cand_a = _norm_tokens(a)
            cand_t = _norm_tokens(t)
            # Артист совпадает, если наборы слов совпадают или один входит в
            # другой («A feat. B» ↔ «A»). Общего слова «artist» мало.
            ok_a = bool(want_a and cand_a
                        and (want_a <= cand_a or cand_a <= want_a))
            cand_ts = " ".join(sorted(cand_t))
            ok_t = bool(want_t and cand_t and (
                want_t <= cand_t or cand_t <= want_t
                or (want_ts and want_ts in cand_ts)
                or (cand_ts and cand_ts in want_ts)))
            if ok_a and ok_t:
                both = both or url
            elif ok_t and not want_a:
                title_only = title_only or url   # исполнитель неизвестен
        return both or title_only

    def _itunes(self, q, title, artist, entity):
        js = self._json("https://itunes.apple.com/search?term=" + q +
                        "&entity=" + entity + "&limit=5")
        cands = []
        for r in js.get("results", []):
            art = (r.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
            t = r.get("collectionName") if entity == "album" else r.get("trackName")
            cands.append((r.get("artistName") or "", t or "", art))
        pick = self._pick(cands, artist, title)
        return self._http(pick, timeout=10) if pick else None

    def _deezer(self, q, title, artist, kind):
        js = self._json("https://api.deezer.com/search/%s?q=%s&limit=5"
                        % ("album" if kind == "album" else "track", q))
        cands = []
        for d in js.get("data", []):
            art = ((d.get("album") or d).get("cover_xl")
                   or (d.get("album") or d).get("cover_big")
                   or (d.get("album") or d).get("cover_medium"))
            cands.append(((d.get("artist") or {}).get("name") or "",
                          d.get("title") or "", art))
        pick = self._pick(cands, artist, title)
        return self._http(pick, timeout=10) if pick else None

    # --- локальная папка
    @staticmethod
    def _dir_key(name):
        return " ".join(sorted(_norm_tokens(name)))

    def _local_index(self):
        now = time.time()
        with self._dir_lock:              # не держим self.lock во время os.walk
            if (self.dir_index is not None
                    and now - self.dir_index_at < self.DIR_INDEX_TTL):
                return self.dir_index
        idx = self._walk_local_index()    # обход без _dir_lock и self.lock
        with self._dir_lock:
            self.dir_index = idx
            self.dir_index_at = time.time()
        return idx

    def _local_cover(self, album):
        with self._dir_lock:
            idx = self.dir_index
            fresh = (idx is not None
                     and time.time() - self.dir_index_at < self.DIR_INDEX_TTL)
        if not fresh:
            self._schedule_dir_index()    # обновляем индекс в фоне
        if not idx:
            return None
        key = self._dir_key(album)
        root = idx.get(key)
        if not root and key:                  # «…(Deluxe Edition)» и т.п.
            for k, v in idx.items():
                if key in k or k in key:
                    root = v
                    break
        if not root:
            return None
        best = None
        try:
            for f in sorted(os.listdir(root)):
                low = f.lower()
                if not low.endswith((".jpg", ".jpeg", ".png", ".webp")):
                    continue
                stem = os.path.splitext(low)[0]
                if stem in ("cover", "folder", "front", "album", "art") or stem.startswith("cover"):
                    return self._read(Path(root) / f)
                best = best or (Path(root) / f)
        except OSError:
            return None
        return self._read(best) if best else None


# ---------------------------------------------------------------- сессия плеера
class Hub:
    """Fan-out снапшотов состояния подписчикам SSE."""

    MAX_CLIENTS = 64

    def __init__(self):
        self.clients = set()
        self.lock = threading.Lock()

    def subscribe(self):
        q = queue.Queue(maxsize=50)
        with self.lock:
            if len(self.clients) >= self.MAX_CLIENTS:
                return None
            self.clients.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)

    def publish(self, payload):
        data = json.dumps(payload, ensure_ascii=False)
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(data)
                except queue.Full:
                    try:                    # медленный клиент: выкинуть старый снапшот
                        q.get_nowait()
                        q.put_nowait(data)
                    except queue.Empty:
                        pass


def blank_state():
    return {"connected": False, "connecting": False, "host": None, "error": None,
            "device": {}, "play_state": None, "play_mode": None, "volume": None,
            "progress": None, "progress_at": None, "playlist": None, "uuid": None,
            "meta": None, "cover_version": 0, "play_error": None}


_MISSING = object()


def _last_int(vals):
    for v in reversed(vals):
        if isinstance(v, int) and not isinstance(v, bool):
            return v
    return _MISSING


def _last_text(vals):
    for v in reversed(vals):
        if isinstance(v, str) and v:
            return v
    return _MISSING


def dev_value(key, vals):
    """Значение из ответа DeviceInformation: строки идут как [0, str],
    max_volume на R1 - просто [100]."""
    if not vals or not isinstance(vals[0], int) or vals[0] < 0:
        return _MISSING
    if key == "max_volume":
        for v in reversed(vals):
            if isinstance(v, int) and not isinstance(v, bool) and v > 0:
                return v
    elif len(vals) > 1 and isinstance(vals[1], str) and vals[1]:
        return vals[1]
    return _MISSING


def meta_from_value(v):
    """Метаданные приходят как [row], [[row]] или готовая строка полей -
    в зависимости от прошивки и от того, сигнал это или ответ на запрос."""
    if isinstance(v, dict):
        return v
    if not isinstance(v, list) or not v:
        return None
    if all(isinstance(x, (str, int, float)) for x in v):
        return dict(zip(META_FIELDS, v)) if len(v) >= 8 else None
    first = v[0]
    if isinstance(first, dict):
        return first
    if isinstance(first, list):
        return meta_from_value(first)
    return None


def _pick_meta(vals):
    for v in reversed(vals):
        if isinstance(v, list):
            meta = meta_from_value(v)
            if meta:
                return meta
    return _MISSING


def meta_identity(meta):
    """Поля, по которым проверяем, что обложка относится к тем же тегам."""
    if not isinstance(meta, dict):
        return None
    return tuple(clean_text(meta.get(key)) for key in ("title", "artist", "album"))


def _int_or_zero(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


class Queue:
    """Очередь живёт только в мосте.

    R1 не знает про список: мост хранит треки у себя и перед концом текущего
    трека отправляет плееру обычный play_uuid на следующий. Поэтому очередь
    работает с любыми источниками и не оставляет следов на устройстве.

    Пока очередь активна, она - единственный источник переходов и режимов.
    R1 на это время принудительно держится в режиме «подряд» (1), а прежний
    режим плеера запоминается и возвращается при выходе из очереди.
    """

    MODES = (1, 2, 3, 4)
    PENDING_TIMEOUT = 8.0
    CONFIRM_TIMEOUT = 12.0       # сколько ждём подтверждения трека после рестарта
    PROGRESS_MAX_AGE = 3.0       # данные прогресса старше этого - не считаем остаток

    def __init__(self, lead_ms=QUEUE_LEAD_MS, path=None):
        self.lock = threading.RLock()
        self._flush_lock = threading.Lock()
        self.items = []
        self.pos = -1                # индекс текущего трека очереди, -1 - ещё не начинали
        self.owner = False           # очередь управляет переходами
        self.mode = 1                # 1 подряд (по кругу), 2 повтор всех, 3 повтор трека, 4 вперемешку
        self.source = ""             # откуда запущена очередь ("home" - с «Главной»)
        self.seq = 0
        self.version = 0             # меняется при любом изменении списка/курсора
        self.pending = None          # {"id","uuid","until","from","from_id"} - ждём, пока плеер переключится
        self.detached_uuid = None    # uuid удалённого текущего трека, который ещё доигрывает
        self.played_at = 0.0         # когда очередь сама включала трек
        self.lead_ms = lead_ms
        self.path = Path(path) if path else None
        self.dirty = False           # есть несохранённые изменения (см. flush)
        self.awaiting_confirm = False  # после загрузки ждём подтверждения трека
        self.awaiting_since = 0.0    # когда начали ждать подтверждения
        self._last_play_state = None # для отслеживания паузы/возобновления
        self._resume_at = 0.0        # после паузы ждём прогресс не раньше этого момента
        self._refresh_at = 0.0       # троттлинг фонового запроса статуса из tick
        self.device_locked = False   # R1 удерживается в режиме «подряд»
        self.device_mode = 1         # режим R1, который нужно вернуть при выходе

    def set_source(self, value):
        """Запомнить, откуда запущена очередь (например, «home»)."""
        source = value.strip()[:32] if isinstance(value, str) else ""
        with self.lock:
            if self.source == source:
                return False
            self.source = source
            self.dirty = True
            return True

    @property
    def shuffle(self):
        return self.mode == 4

    def _touch(self):
        self.version += 1
        self.dirty = True
        self.awaiting_confirm = False
        self.awaiting_since = 0.0

    def arm_confirm_timeout(self):
        """Начать отсчёт подтверждения заново (например, после подключения)."""
        with self.lock:
            if self.awaiting_confirm:
                self.awaiting_since = time.time()

    def flush(self):
        """Сохранить очередь, если она менялась. Пишет атомарно, вне lock."""
        if not self.path:
            return False
        with self._flush_lock:
            with self.lock:
                if not self.dirty:
                    self.dirty = False
                    return False
                data = {
                    "version": 2,
                    "items": [dict(item) for item in self.items],
                    "pos": self.pos,
                    "owner": self.owner,
                    "mode": self.mode,
                    "source": self.source,
                    "shuffle": self.mode == 4,
                    "device_locked": self.device_locked,
                    "device_mode": self.device_mode,
                    "seq": self.seq,
                }
                self.dirty = False
            try:
                path = self.path
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path)
            except OSError as e:
                with self.lock:
                    self.dirty = True
                log("очередь не сохранена:", e)
                return False
        return True

    def load(self):
        """Восстановить очередь, сохранённую при прошлом закрытии."""
        if not self.path:
            return False
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(raw, dict):
            return False
        items, seen = [], set()
        for entry in raw.get("items") or []:
            if not isinstance(entry, dict):
                continue
            item = self._normalise(entry)
            if not item:
                continue
            item_id = _int_or_zero(entry.get("id"))
            if item_id > 0 and item_id not in seen:
                item["id"] = item_id
                seen.add(item_id)
            elif item["id"] in seen:
                continue
            seen.add(item["id"])
            items.append(item)
        seq = max([_int_or_zero(raw.get("seq"))] + [item["id"] for item in items])
        try:
            pos = int(raw.get("pos", -1))
        except (TypeError, ValueError):
            pos = -1
        if items and not (-1 <= pos < len(items)):
            pos = -1
        if not items:
            pos = -1
        try:
            mode = int(raw.get("mode"))
        except (TypeError, ValueError):
            mode = 4 if raw.get("shuffle") else 1
        if mode not in self.MODES:
            mode = 1
        owner = bool(raw.get("owner")) and bool(items) and pos >= 0
        source = raw.get("source")
        source = source.strip()[:32] if isinstance(source, str) else ""
        if "device_locked" in raw:
            device_locked = bool(raw.get("device_locked"))
        else:
            # Старый формат не помнил режим R1: пусть sync_queue_device
            # запомнит фактический режим при первом же подключении.
            device_locked = False
        try:
            device_mode = int(raw.get("device_mode") or 1)
        except (TypeError, ValueError):
            device_mode = 1
        if device_mode not in self.MODES:
            device_mode = 1
        with self.lock:
            self.items = items
            self.pos = pos
            self.owner = owner
            self.mode = mode
            self.source = source if owner else ""
            self.seq = max(self.seq, seq)
            self.version = max(_int_or_zero(raw.get("version")), 1) if items else 0
            self.dirty = False
            self.pending = None
            self.detached_uuid = None
            self.played_at = 0.0
            self.device_locked = device_locked
            self.device_mode = device_mode
            self._last_play_state = None
            self._resume_at = 0.0
            # owner=true восстановлен авансом: пока плеер не подтвердит свой
            # именно сохранённый трек, очередь не имеет права перескакивать
            # на следующий и не подстраивает курсор под чужой трек.
            self.awaiting_confirm = owner and bool(items)
            self.awaiting_since = time.time() if self.awaiting_confirm else 0.0
        return bool(items)

    def snapshot(self):
        """Компактное состояние для общего /api/state: без списка треков."""
        with self.lock:
            return {"pos": self.pos, "owner": self.owner,
                    "count": len(self.items), "version": self.version,
                    "mode": self.mode, "shuffle": self.mode == 4,
                    "source": self.source if self.owner else "",
                    "awaiting_confirm": self.awaiting_confirm}

    def full(self):
        """Полное состояние для страницы очереди и ответов /api/queue."""
        with self.lock:
            return {"items": [dict(item) for item in self.items],
                    "pos": self.pos, "owner": self.owner,
                    "count": len(self.items), "version": self.version,
                    "mode": self.mode, "shuffle": self.mode == 4,
                    "source": self.source if self.owner else "",
                    "awaiting_confirm": self.awaiting_confirm}

    def _normalise(self, item):
        if not isinstance(item, dict):
            return None
        uuid = str(item.get("uuid") or item.get("track") or "").strip()
        if not uuid:                  # у CUE-трека uuid - это id внутри файла
            return None
        self.seq += 1
        entry = {
            "id": self.seq,
            "name": clean_text(item.get("name")) or "Без названия",
            "artist": clean_text(item.get("artist")),
            "album": clean_text(item.get("album")),
            "uri": str(item.get("uri") or "").strip(),
            "uuid": uuid,
            "duration": _int_or_zero(item.get("duration")),
        }
        track = str(item.get("track") or "").strip()
        if track:                     # вложенный трек CUE/ISO
            entry["track"] = track
            entry["file"] = str(item.get("file") or "").strip()
            entry["dir"] = str(item.get("dir") or "").strip()
        return entry

    def add(self, items, position="end"):
        with self.lock:
            clean = [self._normalise(item) for item in (items or [])]
            clean = [item for item in clean if item]
            if not clean:
                return 0
            if position == "next":
                at = self.pos + 1 if 0 <= self.pos < len(self.items) else 0
                self.items[at:at] = clean
            else:
                self.items.extend(clean)
            self._touch()
        return len(clean)

    def _arm_pending(self, item, from_uuid, from_id):
        now = time.time()
        # detached_uuid не сбрасываем: удалённый трек ещё доигрывает и должен
        # оставаться источником запоздавших сигналов до подтверждения цели.
        self.pending = {
            "id": item["id"],
            "uuid": item["uuid"],
            "until": now + self.PENDING_TIMEOUT,
            "from": from_uuid,
            "from_id": from_id,
            "at": now,
        }

    def _pending_origin(self, old_item):
        """Кто реально играет сейчас: удалённый detached или элемент курсора."""
        if self.detached_uuid:
            return self.detached_uuid, None
        if old_item:
            return old_item["uuid"], old_item["id"]
        return None, None

    def play_index(self, index, from_uuid=None):
        with self.lock:
            if not (0 <= index < len(self.items)):
                return None
            old_pos = self.pos
            old_item = (self.items[old_pos]
                        if 0 <= old_pos < len(self.items) else None)
            from_uuid_cur, from_id = self._pending_origin(old_item)
            if from_uuid is not None:
                # Очередь была выключена и не знала, что играет на плеере:
                # вызывающий передаёт фактический uuid, чтобы запоздавшие
                # сигналы старого трека не погасили только что запущенную очередь.
                from_uuid_cur = from_uuid or None
                from_id = (old_item["id"] if old_item
                           and old_item["uuid"] == from_uuid_cur else None)
            self.pos = index
            self.owner = True
            item = dict(self.items[index])
            self._arm_pending(item, from_uuid_cur, from_id)
            self._touch()
            return item

    def _reshuffle_cycle(self, current_id):
        """Новый круг шаффла: все треки, но не начинаем с только что игравшего."""
        shuffled = list(self.items)
        random.shuffle(shuffled)
        if len(shuffled) > 1 and shuffled[0]["id"] == current_id:
            shuffled[0], shuffled[-1] = shuffled[-1], shuffled[0]
        self.items = shuffled

    def next_item(self, auto=False):
        with self.lock:
            if not self.owner or not self.items:
                return None
            old_pos = self.pos
            old_item = (self.items[old_pos]
                        if 0 <= old_pos < len(self.items) else None)
            old_id = old_item["id"] if old_item else None
            if old_pos < 0:
                newpos = 0
            elif self.mode == 3 and auto and not self.detached_uuid:
                newpos = old_pos             # повтор текущего трека
            else:
                newpos = old_pos + 1
                if newpos >= len(self.items):
                    if self.mode == 4:
                        self._reshuffle_cycle(old_id)
                    newpos = 0
            from_uuid, from_id = self._pending_origin(old_item)
            item = dict(self.items[newpos])
            self.pos = newpos
            self._arm_pending(item, from_uuid, from_id)
            self._touch()
            return item

    def prev_item(self):
        with self.lock:
            if not self.owner or not self.items:
                return None
            old_pos = self.pos
            old_item = (self.items[old_pos]
                        if 0 <= old_pos < len(self.items) else None)
            if self.detached_uuid and old_pos >= 0:
                newpos = old_pos             # шаг назад от удалённого, но играющего
            elif old_pos <= 0:
                newpos = len(self.items) - 1
            else:
                newpos = old_pos - 1
            from_uuid, from_id = self._pending_origin(old_item)
            item = dict(self.items[newpos])
            self.pos = newpos
            self._arm_pending(item, from_uuid, from_id)
            self._touch()
            return item

    def remove(self, item_id):
        try:
            item_id = int(item_id)
        except (TypeError, ValueError):
            return False
        with self.lock:
            for index, item in enumerate(self.items):
                if item["id"] != item_id:
                    continue
                removed_uuid = item["uuid"]
                del self.items[index]
                if self.pending and self.pending.get("id") == item_id:
                    self.pending = None
                if index < self.pos:
                    self.pos -= 1
                elif index == self.pos:
                    self.pos = index - 1   # next пойдёт на следующий за удалённым
                    self.pending = None
                    self.played_at = 0.0
                    if self.items and not self.detached_uuid:
                        # Если уже играет ранее удалённый detached-трек, он и
                        # остаётся источником запоздавших сигналов.
                        self.detached_uuid = removed_uuid
                if not self.items:
                    self.pos = -1
                    self.owner = False
                    self.source = ""
                    self.pending = None
                    self.detached_uuid = None
                    self.played_at = 0.0
                self._touch()
                return True
            return False

    def clear_next(self):
        """Убрать всё, что идёт после текущего трека (история и текущий остаются)."""
        with self.lock:
            if not self.items:
                return 0
            start = self.pos + 1 if 0 <= self.pos < len(self.items) else 0
            removed = len(self.items) - start
            if removed <= 0:
                return 0
            kept = self.items[:start]
            kept_ids = {item["id"] for item in kept}
            self.items = kept
            if self.pending and self.pending.get("id") not in kept_ids:
                self.pending = None
            if not self.items:
                self.pos = -1
                self.owner = False
                self.source = ""
                self.pending = None
                self.detached_uuid = None
                self.played_at = 0.0
            self._touch()
            return removed

    def restore(self, snapshot):
        """Вернуть очередь из снимка (Undo): сохраняет id, курсор, режим и owner."""
        if not isinstance(snapshot, dict):
            return False
        items, seen = [], set()
        for entry in snapshot.get("items") or []:
            if not isinstance(entry, dict):
                continue
            item = self._normalise(entry)
            if not item:
                continue
            item_id = _int_or_zero(entry.get("id"))
            if item_id > 0 and item_id not in seen:
                item["id"] = item_id
                seen.add(item_id)
            elif item["id"] in seen:
                continue
            seen.add(item["id"])
            items.append(item)
        try:
            pos = int(snapshot.get("pos", -1))
        except (TypeError, ValueError):
            pos = -1
        if items and not (-1 <= pos < len(items)):
            pos = -1
        if not items:
            pos = -1
        try:
            mode = int(snapshot.get("mode"))
        except (TypeError, ValueError):
            mode = 1
        if mode not in self.MODES:
            mode = 1
        owner = bool(snapshot.get("owner")) and bool(items) and pos >= 0
        source = snapshot.get("source")
        source = source.strip()[:32] if isinstance(source, str) else ""
        with self.lock:
            self.items = items
            self.pos = pos
            self.owner = owner
            self.mode = mode
            self.source = source if owner else ""
            self.seq = max([self.seq] + [item["id"] for item in items])
            self.pending = None
            self.detached_uuid = None
            self.played_at = 0.0
            self.awaiting_confirm = False
            self.awaiting_since = 0.0
            self._last_play_state = None
            self._resume_at = 0.0
            self._touch()
        return True

    def move(self, item_id, to):
        try:
            item_id, to = int(item_id), int(to)
        except (TypeError, ValueError):
            return False
        with self.lock:
            index = next((i for i, item in enumerate(self.items)
                          if item["id"] == item_id), None)
            if index is None or not self.items:
                return False
            to = max(0, min(to, len(self.items) - 1))
            if index == to:
                return False
            current = (self.items[self.pos]["id"]
                       if 0 <= self.pos < len(self.items) else None)
            self.items.insert(to, self.items.pop(index))
            if current is not None:
                self.pos = next(i for i, item in enumerate(self.items)
                                if item["id"] == current)
            self._touch()
            return True

    def move_next(self, item_id):
        """Поставить элемент сразу после текущего («Играть следующим»)."""
        try:
            item_id = int(item_id)
        except (TypeError, ValueError):
            return False
        with self.lock:
            index = next((i for i, item in enumerate(self.items)
                          if item["id"] == item_id), None)
            if index is None or not self.items:
                return False
            current = (self.items[self.pos]["id"]
                       if 0 <= self.pos < len(self.items) else None)
            if current is None:
                if index == 0:
                    return False
                target = 0
            else:
                if index == self.pos or index == self.pos + 1:
                    return False
                # после извлечения элемента курсор сдвинется на 1, если
                # элемент стоял выше него; вставка идёт сразу за курсором
                target = self.pos if index < self.pos else self.pos + 1
            self.move(item_id, target)
            return True

    def clear(self):
        with self.lock:
            self.items = []
            self.pos = -1
            self.owner = False
            self.source = ""
            self.mode = 1
            self.pending = None
            self.detached_uuid = None
            self.played_at = 0.0
            self.awaiting_confirm = False
            self.awaiting_since = 0.0
            self._last_play_state = None
            self._resume_at = 0.0
            self._touch()

    def deactivate(self):
        """Пользователь запустил что-то своё - очередь больше не перехватывает."""
        with self.lock:
            if not self.owner:
                if self.awaiting_confirm:
                    self.awaiting_confirm = False
                    self.awaiting_since = 0.0
                    self._touch()
                return False
            self.owner = False
            self.source = ""
            self.pending = None
            self.detached_uuid = None
            self.played_at = 0.0
            self.awaiting_confirm = False
            self.awaiting_since = 0.0
            self._resume_at = 0.0
            self._touch()
            return True

    def lock_device(self, current_mode):
        """Запомнить режим R1 и заблокировать его в «подряд» на время очереди."""
        with self.lock:
            if self.device_locked:
                return False
            try:
                current_mode = int(current_mode)
            except (TypeError, ValueError):
                current_mode = 1
            if current_mode not in self.MODES:
                current_mode = 1
            self.device_locked = True
            self.device_mode = current_mode
            self.dirty = True
            return True

    def restore_device_mode(self):
        with self.lock:
            return self.device_mode if self.device_locked else None

    def clear_device_lock(self):
        with self.lock:
            if not self.device_locked:
                return None
            self.device_locked = False
            self.dirty = True
            return self.device_mode

    def _tail_start(self):
        return self.pos + 1 if 0 <= self.pos < len(self.items) else 0

    def _shuffle_tail(self, keep_first=False):
        """Перемешать предстоящие треки (текущий и история остаются на месте)."""
        start = self._tail_start()
        if keep_first and start < len(self.items):
            start += 1
        tail = self.items[start:]
        if len(tail) > 1:
            before = [item["id"] for item in tail]
            random.shuffle(tail)
            if [item["id"] for item in tail] == before:
                tail.append(tail.pop(0))    # порядок должен заметно измениться
        self.items[start:] = tail
        self.mode = 4

    def reshuffle_pending(self):
        """Перемешать предстоящие треки (текущий и история остаются на месте)."""
        with self.lock:
            if not self.items:
                return False
            self._shuffle_tail()
            self._touch()
            return True

    def set_shuffle(self, on, keep_first=False):
        """Включить/выключить «вперемешку».

        Включение перемешивает только предстоящие треки; уже сыгранные и
        текущий остаются на месте. Выключение просто продолжает играть в
        текущем порядке списка - никакого возврата к «исходному» порядку нет.
        """
        on = bool(on)
        with self.lock:
            if on:
                if self.mode == 4:
                    return False
                self._shuffle_tail(keep_first=keep_first)
            else:
                if self.mode != 4:
                    return False
                self.mode = 1
            self._touch()
            return True

    def set_mode(self, value):
        """Сменить собственный режим очереди (1..4), не отправляя его на R1."""
        try:
            value = int(value)
        except (TypeError, ValueError):
            return False
        with self.lock:
            if value not in self.MODES:
                return False
            if value == 4:
                return self.set_shuffle(True)
            if value == self.mode:
                return False
            self.mode = value
            self._touch()
            return True

    def _sync_manual_uuid_locked(self, uuid):
        self.detached_uuid = None
        index = next((i for i, item in enumerate(self.items)
                      if item["uuid"] == uuid), None)
        if index is None:
            self.owner = False
            self.source = ""
            self.pending = None
            self.played_at = 0.0
            self._touch()
            return False
        if index != self.pos:
            self.pos = index
            self.played_at = 0.0
            self.pending = None
            self._touch()
        return True

    def note_uuid(self, uuid):
        """Плеер подтвердил трек.

        Свой переход очереди просто снимает ожидание. Если же трек сменил
        сам плеер (кнопкой), очередь подстраивает курсор, а на чужой трек
        реагирует отключением - чтобы не переигрывать уже сыгранное.
        После загрузки подтверждаем только точный сохранённый трек: чужой
        или другой трек на плеере не должен переставлять курсор очереди.
        """
        with self.lock:
            if not uuid:
                return
            if self.awaiting_confirm:
                self.awaiting_confirm = False
                self.awaiting_since = 0.0
                expected = (self.items[self.pos]["uuid"]
                            if 0 <= self.pos < len(self.items) else None)
                if self.owner and expected == uuid:
                    self.version += 1
                    return
                if self.owner:
                    self.owner = False
                    self.source = ""
                    self.pending = None
                    self.detached_uuid = None
                    self.played_at = 0.0
                    self._touch()
                return
            if self.pending:
                if uuid == self.pending.get("uuid"):
                    self.pending = None
                    self.detached_uuid = None
                    return
                if (uuid == self.pending.get("from")
                        or (self.detached_uuid
                            and uuid == self.detached_uuid)):
                    return                 # запоздавший сигнал прошлого/удалённого трека
                self.pending = None
                if self.owner:
                    self._sync_manual_uuid_locked(uuid)
                return
            if not self.owner:
                return
            if self.detached_uuid and uuid == self.detached_uuid:
                return                     # удалённый трек всё ещё играет
            expected = (self.items[self.pos]["uuid"]
                        if 0 <= self.pos < len(self.items) else None)
            if uuid == expected:
                self.detached_uuid = None  # плеер вернулся/остался на курсоре
                return
            self._sync_manual_uuid_locked(uuid)

    def play_item(self, player, item):
        body = {key: item.get(key) for key in
                ("uri", "uuid", "dir", "file", "track") if item.get(key)}
        with self.lock:
            pending = self.pending
            need_origin = bool(
                pending and pending.get("uuid") == item.get("uuid")
                and not pending.get("from"))
        if need_origin:
            # Очередь не знала прошлый трек (была выключена) - берём его из
            # снимка плеера (вне lock очереди), чтобы запоздавший сигнал не
            # погасил pending.
            snap = getattr(player, "snapshot", None)
            current = snap().get("uuid") if callable(snap) else None
            if current and current != item.get("uuid"):
                with self.lock:
                    if self.pending is pending:
                        pending["from"] = current
        try:
            result = player.play(body, from_queue=True)
        except Exception as e:
            log("очередь: трек не запустился:", e)
            result = None
        ok = bool(result and result.get("ok"))
        with self.lock:
            if ok:
                self.played_at = time.time()
            else:
                self.owner = False
                self.source = ""
                self.pending = None
                self.detached_uuid = None
                self.played_at = 0.0
                self._touch()
        return ok

    def _cancel_pending_timeout(self, pending, snap_uuid):
        """Снять зависшее ожидание, не перескакивая чужой трек."""
        with self.lock:
            if self.pending is not pending:
                return False
            self.pending = None
            self.detached_uuid = None
            origin_id = pending.get("from_id")
            if snap_uuid == (pending.get("from") or "") and origin_id is not None:
                index = next((i for i, item in enumerate(self.items)
                              if item["id"] == origin_id), None)
                if index is not None:
                    self.pos = index
                self.owner = False
                self.source = ""
                self.played_at = 0.0
                self._touch()
            else:
                self.owner = False
                self.source = ""
                self.played_at = 0.0
                self._touch()
            return True

    def tick(self, player):
        """Вызывается из фонового потока: пора ли включить следующий трек."""
        with self.lock:
            if not self.owner or not self.items:
                return False
            pos = self.pos
            pending = self.pending
            played_at = self.played_at
            awaiting = self.awaiting_confirm
            awaiting_since = self.awaiting_since
            expected = (self.items[pos]["uuid"]
                        if 0 <= pos < len(self.items) else None)
            detached = self.detached_uuid
        snap = player.snapshot()
        snap_uuid = snap.get("uuid")
        now = time.time()
        play_state = snap.get("play_state")
        with self.lock:
            prev_state = self._last_play_state
            self._last_play_state = play_state
            resumed = play_state == 1 and prev_state in (2, 3)
            if resumed:
                self._resume_at = now
            elif play_state != 1:
                self._resume_at = 0.0
            resume_at = self._resume_at if play_state == 1 else 0.0
        if pending:
            if snap_uuid == pending.get("uuid"):
                with self.lock:
                    if self.pending is pending:
                        self.pending = None
                        self.detached_uuid = None
                return False
            if snap_uuid == pending.get("from"):
                if now >= pending.get("until", 0):
                    self._cancel_pending_timeout(pending, snap_uuid)
                return False
            if now < pending.get("until", 0) and snap_uuid != pending.get("uuid"):
                # Плеер уже показывает другой трек (ручная смена): реагируем
                # сразу, не дожидаясь таймаута.
                if snap_uuid:
                    self.note_uuid(snap_uuid)
                return False
            self._cancel_pending_timeout(pending, snap_uuid)
            return False
        if awaiting and (not expected or snap_uuid != expected):
            # После рестарта очередь ещё не подтвердила свой трек: не
            # перескакиваем, пока плеер играет что-то другое. Если
            # подтверждения нет слишком долго (плеер стоит, трек удалён),
            # отпускаем очередь: UI покажет «Продолжить» вместо вечного
            # «очередь играет».
            if not expected or now - awaiting_since > self.CONFIRM_TIMEOUT:
                with self.lock:
                    if self.awaiting_confirm:
                        self.owner = False
                        self.source = ""
                        self.pending = None
                        self.detached_uuid = None
                        self.played_at = 0.0
                        self.awaiting_confirm = False
                        self.awaiting_since = 0.0
                        self._touch()
            return False
        if awaiting and expected and snap_uuid == expected:
            with self.lock:
                if self.awaiting_confirm:
                    self.awaiting_confirm = False
                    self.awaiting_since = 0.0
                    self.version += 1
        if detached and snap_uuid == expected:
            # Плеер всё-таки на прежнем треке (удалённый ещё не заиграл).
            with self.lock:
                if self.detached_uuid == detached:
                    self.detached_uuid = None
            detached = None
        with self.lock:
            if not self.owner or self.pos != pos:
                return False
            played_at = self.played_at
            expected = (self.items[pos]["uuid"]
                        if 0 <= pos < len(self.items) else None)
            detached = self.detached_uuid
        if not expected or (snap_uuid != expected and snap_uuid != detached):
            if snap_uuid:
                self.note_uuid(snap_uuid)
            return False
        if play_state != 1:
            return False
        progress_at = snap.get("progress_at")
        if played_at and (not progress_at or progress_at <= played_at):
            return False               # прогресс ещё от прошлого трека
        if resume_at and (not isinstance(progress_at, (int, float))
                          or progress_at < resume_at):
            # После паузы старый progress_at не должен считаться временем
            # воспроизведения: ждём свежий сигнал прогресса.
            need_refresh = False
            with self.lock:
                if now - self._refresh_at >= 2.0:
                    self._refresh_at = now
                    need_refresh = True
            if need_refresh:
                refresh = getattr(player, "request_refresh", None)
                if callable(refresh):
                    refresh()
            return False
        if not isinstance(progress_at, (int, float)):
            return False
        if now - progress_at > self.PROGRESS_MAX_AGE:
            # Прогресс устарел (пауза, обрыв сигналов): не досчитываем остаток
            # по старым данным, иначе после паузы очередь мгновенно перескочит.
            need_refresh = False
            with self.lock:
                if now - self._refresh_at >= 2.0:
                    self._refresh_at = now
                    need_refresh = True
            if need_refresh:
                refresh = getattr(player, "request_refresh", None)
                if callable(refresh):
                    refresh()
            return False
        meta = snap.get("meta") or {}
        duration = _int_or_zero(meta.get("duration"))
        progress = snap.get("progress")
        if duration <= 0 or not isinstance(progress, int):
            return False
        elapsed = max(0.0, now - progress_at)
        remaining = duration - (progress + elapsed * 1000)
        if remaining > self.lead_ms:
            return False
        with self.lock:                # состояние могло измениться, пока считали
            if not self.owner or self.pos != pos:
                return False
        item = self.next_item(auto=True)
        if item:
            self.play_item(player, item)
        return True


class Player:
    """Сессия с одним плеером: подключение, автопереподключение, кеш обложки."""

    STATUS_CALL_TIMEOUT = 2.0
    COVER_CALL_TIMEOUT = 4.0
    STATUS_DEADLINE = 5.0

    def __init__(self, hub, default_host=None, auto_reconnect=True, verbose=False):
        self.hub = hub
        self.lock = threading.RLock()
        self._connect_lock = threading.Lock()   # сериализация пользовательских connect()
        self._open_lock = threading.Lock()      # одновременно открываем только один сокет
        self.link = None
        self.host = default_host or None
        self.want_connected = bool(default_host)
        self.cover = None
        self.cover_uuid = None       # какому треку принадлежит self.cover
        self.meta_uuid = None        # какому uuid принадлежат state["meta"]
        self._uuid_epoch = 0         # меняется при смене uuid (для гонок GET/сигналов)
        self._meta_epoch = 0         # меняется при смене meta
        self._cover_epoch = 0        # меняется при получении новой обложки
        self._cover_req_at = 0.0     # троттлинг повторных запросов обложки
        self._cover_req_pending = False
        self._cover_req_gen = 0
        self._status_cv = threading.Condition()
        self._status_plain_pending = False
        self._status_plain_cover = False
        self._status_plain_due = 0.0
        self._status_cover_gen = 0
        self._status_cover_due = 0.0
        self.cover_save_lock = threading.Lock()   # порядок записи обложек в кеш
        self._cover_save_event = threading.Event()
        self._cover_save_thread = None
        self.fav_cache = None        # {"uuids": [...], "at": time}
        self._fav_fetch_lock = threading.Lock()
        self._fav_epoch = 0
        self.state = blank_state()
        self.auto_reconnect = auto_reconnect
        self.verbose = verbose
        self._queue_sync_at = 0.0
        threading.Thread(target=self._worker, daemon=True,
                         name="hiby-worker").start()
        threading.Thread(target=self._status_worker, daemon=True,
                         name="hiby-status").start()

    def _save_current_cover(self):
        """Сохранить в кеш только актуальную подтверждённую обложку.

        cover_save_lock задаёт порядок записей: медленная запись старой
        обложки не завершится после записи новой (обложка альбома - от
        последней полученной)."""
        with self.cover_save_lock:
            with self.lock:
                uuid = self.state.get("uuid")
                data = self.cover
                if not (uuid and data and self.cover_uuid == uuid
                        and self.meta_uuid == uuid
                        and not is_blank_cover(data)):
                    return
                meta = dict(self.state.get("meta") or {})
                if not meta:
                    return
            COVERSTORE.save_player_cover(data, meta, uuid=uuid)

    def _queue_cover_save(self):
        """Поставить сохранение текущей обложки в фоновый поток.

        Поток приёма сигналов не должен ждать диск и блокировки CoverStore.
        Повторные сигналы коалесцируются: воркер всё равно берёт последнюю
        подтверждённую обложку из состояния."""
        with self.lock:
            if self._cover_save_thread is None:
                self._cover_save_thread = threading.Thread(
                    target=self._cover_save_worker, daemon=True,
                    name="hiby-cover-save")
                self._cover_save_thread.start()
        self._cover_save_event.set()

    def _cover_save_worker(self):
        while True:
            self._cover_save_event.wait()
            self._cover_save_event.clear()
            try:
                self._save_current_cover()
            except Exception as e:
                log("обложка не сохранена в кеш:", e)

    def snapshot(self):
        with self.lock:
            s = dict(self.state)
        s["host"] = self.host
        s["queue"] = QUEUE.snapshot()
        store = globals().get("COVERSTORE")
        rev = 0
        if store is not None and isinstance(getattr(store, "rev", None), int):
            rev = store.revision()
        s["covers_version"] = rev
        return s

    def publish(self):
        self.hub.publish(self.snapshot())

    def current_cover(self):
        """Обложка только текущего трека.

        Плеер присылает новую картинку с задержкой, а старая ещё лежит в
        памяти. Отдавать её как обложку нового трека нельзя - иначе клиент
        показывает картинку прошлой песни.
        """
        with self.lock:
            if not self.cover or is_blank_cover(self.cover):
                return None
            uuid = self.state.get("uuid")
            if not uuid or self.cover_uuid != uuid:
                return None
            return self.cover

    def _update(self, **kw):
        with self.lock:
            if "uuid" in kw and kw["uuid"] != self.state.get("uuid"):
                self._uuid_epoch += 1
            if "meta" in kw and kw["meta"] != self.state.get("meta"):
                self._meta_epoch += 1
            self.state.update(kw)
        self.hub.publish(self.snapshot())

    def _reset_playback(self):
        """Сбросить состояние текущего трека (при смене/отключении).

        Вызывается под self.lock или снаружи - lock реентерабельный.
        """
        with self.lock:
            self.cover = None
            self.cover_uuid = None
            self.meta_uuid = None
            self._uuid_epoch += 1
            self._meta_epoch += 1
            self._cover_epoch += 1
            self._cover_req_pending = False
            self._cover_req_gen += 1
            self.state.update(
                uuid=None, meta=None, progress=None, progress_at=None,
                play_state=None, play_mode=None, playlist=None,
                play_error=None, device={},
                cover_version=self.state.get("cover_version", 0) + 1,
            )

    # --- подключение
    def connect(self, host):
        with self._connect_lock:
            with self.lock:
                self._drop_link()
                self.host = host
                self.want_connected = True
            ok = self._open()
            if ok:
                _save_config(host=host)
            else:
                with self.lock:
                    self.want_connected = False
            return ok

    def disconnect(self):
        with self.lock:
            self.want_connected = False
            self.fav_cache = None
            self._fav_epoch += 1
            self._drop_link()
            self._reset_playback()
        self._update(connected=False, connecting=False, error=None)

    def close(self):
        """Закрыть сокет, не отправляя A_DISCONNECT: музыка на плеере продолжается."""
        with self.lock:
            self.want_connected = False
            link, self.link = self.link, None
            if link:
                link.on_signal = None
                link.on_close = None
                try:
                    link.sock.close()
                except OSError:
                    pass

    def _drop_link(self):
        link, self.link = self.link, None
        if link:
            link.on_signal = None
            link.on_close = None
            threading.Thread(target=link.close, daemon=True).start()

    def _open(self):
        with self._open_lock:
            return self._open_locked()

    def _open_locked(self):
        host = self.host
        if not host:
            return False
        sock = link = None
        self._update(connecting=True, error=None)
        try:
            name, port = split_host_port(host, WIFI_PORT)
            sock = socket.create_connection((name, port), timeout=4)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.settimeout(LINK_SOCK_TIMEOUT)
            link = Link(sock, verbose=self.verbose)
            link.on_signal = (lambda action, vals, l=link:
                              self._on_signal(l, action, vals))
            link.on_close = lambda: self._on_close(link)
            link.handshake()
        except Exception as e:
            log("подключение к", host, "не удалось:", e)
            if link is not None:
                link.on_signal = None
                link.on_close = None
                try:
                    link.sock.close()
                except OSError:
                    pass
            elif sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            self._update(connected=False, connecting=False,
                         error="%s: %s" % (host, e))
            return False
        stale = False
        old = None
        with self.lock:
            if self.host != host or not self.want_connected:
                # пока коннектились, попросили другой хост или закрыли мост
                stale = True
            else:
                old, self.link = self.link, link
                self.cover = None
                self.cover_uuid = None
                self.meta_uuid = None
                self._uuid_epoch += 1
                self._meta_epoch += 1
                self._cover_epoch += 1
                self._cover_req_pending = False
                self._cover_req_gen += 1
                self.fav_cache = None
                self._fav_epoch += 1
                self.state = blank_state()
                self.state["host"] = host
        if stale:
            link.on_signal = None
            link.on_close = None
            threading.Thread(target=link.close, daemon=True).start()
            return False
        if old is not None and old is not link:
            old.on_signal = None
            old.on_close = None
            threading.Thread(target=old.close, daemon=True).start()
        QUEUE.arm_confirm_timeout()
        log("подключено:", host)
        self._update(connected=True, connecting=False)
        threading.Thread(target=self._initial_sync, args=(link,), daemon=True).start()
        return True

    def _initial_sync(self, link):
        dev = {}
        for key, act in DEV_INFO_ACTIONS:
            with self.lock:
                if self.link is not link:
                    return
            try:
                r = link.call(act)
                val = dev_value(key, r)
                if val is not _MISSING:
                    dev[key] = val
            except Exception as e:
                log("инфо об устройстве", key, "не получено:", e)
        with self.lock:
            if self.link is not link:
                return
        self._update(device=dev)
        try:                                # крупные обложки: 720×720
            link.call(A_SET_COVER_SIZE, [("q", 720), ("q", 720)], wait=2.0)
        except Exception as e:
            log("размер обложки не задан:", e)
        with self.lock:
            current = self.link is link
        if current:
            self.request_refresh(cover=True)

    @staticmethod
    def _call_status(link, deadline, act, wait, with_sig=False):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("общий дедлайн статуса истёк")
        return link.call(act, wait=min(wait, left), with_sig=with_sig)

    def _read_uuid_meta(self, link, deadline=None):
        """Перечитать uuid и теги - для проверки, что обложка от того же трека."""
        if deadline is None:
            deadline = time.monotonic() + self.STATUS_DEADLINE
        try:
            vals, _ = self._call_status(link, deadline, A_PLAY_UUID,
                                        self.STATUS_CALL_TIMEOUT, with_sig=True)
        except TimeoutError:
            return _MISSING, _MISSING
        uuid = _last_text(vals)
        if uuid is _MISSING:
            return _MISSING, _MISSING
        try:
            mvals, _ = self._call_status(link, deadline, A_META_INFO,
                                         self.STATUS_CALL_TIMEOUT,
                                         with_sig=True)
        except TimeoutError:
            return uuid, _MISSING
        return uuid, _pick_meta(mvals)

    def _read_status(self, link, cover=False):
        """Собрать состояние из ответов на GET-запросы.

        Прошивка R1 отвечает значением прямо в RETURN, а не только сигналом,
        поэтому нельзя полагаться на одни сигналы: после подключения они
        приходят не для всех полей. Все запросы укладываются в общий
        STATUS_DEADLINE, чтобы медленный плеер не занимал воркер навсегда.
        """
        changes = {}
        deadline = time.monotonic() + self.STATUS_DEADLINE
        for key, act in (("play_state", A_PLAY_STATE), ("play_mode", A_PLAY_MODE),
                         ("progress", A_PROGRESS), ("volume", A_VOLUME),
                         ("playlist", A_PLAYLIST_NAME), ("uuid", A_PLAY_UUID),
                         ("meta", A_META_INFO)):
            if time.monotonic() >= deadline:
                log("статус: общий дедлайн истёк")
                break
            try:
                vals, _sig = self._call_status(
                    link, deadline, act, self.STATUS_CALL_TIMEOUT, with_sig=True)
            except TimeoutError as e:
                log("статус", key, "не получен:", e)
                if time.monotonic() >= deadline:
                    break
                continue
            except (ConnectionError, OSError):
                break                   # соединение закрыли - молча выходим
            if key in ("play_state", "play_mode"):
                v = _last_int(vals)
                valid = (1, 2, 3) if key == "play_state" else (1, 2, 3, 4)
                if v is not _MISSING and v in valid:
                    changes[key] = v
            elif key in ("progress", "volume"):
                v = _last_int(vals)
                if v is _MISSING or v < 0:
                    continue
                # [0] - это ack от старых прошивок/mock; не затираем сигнал
                if v == 0 and self.state.get(key) is not None:
                    continue
                changes[key] = v
            elif key in ("playlist", "uuid"):
                v = _last_text(vals)
                if v is not _MISSING:
                    changes[key] = v
            elif key == "meta":
                meta = _pick_meta(vals)
                if meta is not _MISSING:
                    changes[key] = meta
        if cover and time.monotonic() < deadline:
            for _attempt in range(2):
                if time.monotonic() >= deadline:
                    break
                try:
                    vals, _sig = self._call_status(
                        link, deadline, A_COVER, self.COVER_CALL_TIMEOUT,
                        with_sig=True)
                except TimeoutError as e:
                    log("обложка не получена:", e)
                    break
                except (ConnectionError, OSError):
                    break
                data = next((v for v in reversed(vals)
                             if isinstance(v, (bytes, bytearray)) and v), None)
                if not data:
                    break
                # Читаем uuid/теги ещё раз после обложки: если трек сменился
                # между GET-запросами, картинка уже чужая.
                try:
                    post_uuid, post_meta = self._read_uuid_meta(link, deadline)
                except (ConnectionError, OSError):
                    break
                base_uuid = changes.get("uuid", self.state.get("uuid"))
                base_meta = changes.get("meta", self.state.get("meta"))
                if (post_uuid is not _MISSING and post_meta is not _MISSING
                        and post_uuid == base_uuid
                        and meta_identity(post_meta) == meta_identity(base_meta)):
                    changes["_cover"] = bytes(data)
                    break
                # трек/теги сменились - обновляем их и пробуем ещё раз
                if post_uuid is not _MISSING:
                    changes["uuid"] = post_uuid
                if post_meta is not _MISSING:
                    changes["meta"] = post_meta
                if post_uuid is _MISSING or post_meta is _MISSING:
                    break
        return changes

    def request_status(self, link=None, cover=False):
        """Синхронно обновить состояние (для стадии подключения и ручного
        «Обновить»). Фоновые обновления идут через _status_worker."""
        link = link or self.link
        if not link:
            return
        self._apply_status(link, cover=cover)

    def _apply_status(self, link, cover=False):
        """Прочитать статус и применить его с проверкой эпох.

        Сетевые вызовы не удерживают общий lock: сигналы и другие чтения
        могут идти параллельно, а устаревшие ответы отсекаются эпохами."""
        with self.lock:
            uuid_epoch = self._uuid_epoch
            meta_epoch = self._meta_epoch
            cover_epoch = self._cover_epoch
        changes = self._read_status(link, cover)
        if not changes:
            return
        if "progress" in changes:
            changes["progress_at"] = time.time()
        art = changes.pop("_cover", None)
        if is_blank_cover(art):      # заглушка вместо обложки
            art = None
        applied_meta = None
        need_save = False
        with self.lock:
            if self.link is not link:   # за время запроса переподключились
                return
            old_uuid = self.state.get("uuid")
            # Сигнал, пришедший во время GET, свежее ответа: не откатываем
            # трек/теги и не привязываем обложку к разъехавшимся данным.
            if (self._uuid_epoch != uuid_epoch
                    and changes.get("uuid") != self.state.get("uuid")):
                changes.pop("uuid", None)
                changes.pop("meta", None)
                art = None
            elif (self._meta_epoch != meta_epoch
                  and meta_identity(changes.get("meta"))
                  != meta_identity(self.state.get("meta"))):
                changes.pop("meta", None)
                art = None
            if art and self._cover_epoch != cover_epoch:
                art = None           # сигнал с более свежей обложкой уже пришёл
            uuid_in = changes.get("uuid")
            uuid_changed = ("uuid" in changes
                            and changes["uuid"] != old_uuid)
            if uuid_changed:
                self._uuid_epoch += 1
                if "meta" not in changes:
                    # Нет тегов нового трека в этом же ответе - не оставляем
                    # старые название/исполнителя/длительность.
                    changes["meta"] = None
                changes.setdefault("progress", 0)
                changes["progress_at"] = time.time()
                changes["play_error"] = None
            if ("meta" in changes
                    and changes["meta"] != self.state.get("meta")):
                self._meta_epoch += 1
            self.state.update(changes)
            if "meta" in changes:
                self.meta_uuid = self.state.get("uuid")
                if isinstance(changes["meta"], dict):
                    applied_meta = dict(changes["meta"])
                need_save = True
            elif uuid_changed:
                self.meta_uuid = None
            if art:
                self.cover = art
                self.cover_uuid = self.state.get("uuid")
                self._cover_epoch += 1
                self.state["cover_version"] += 1
                need_save = True
        if applied_meta:
            COVERSTORE.learn(applied_meta.get("album"),
                             applied_meta.get("artist"))
            COVERSTORE.learn_song(applied_meta.get("title"),
                                  applied_meta.get("artist"))
        if need_save:
            # Пришла обложка или обновились теги - сохраняем последнюю
            # обложку в фоне, не задерживая ответ и поток приёма.
            self._queue_cover_save()
        if uuid_in is not None and (uuid_in != old_uuid
                                    or QUEUE.awaiting_confirm):
            QUEUE.note_uuid(uuid_in)
        self.hub.publish(self.snapshot())

    def _on_close(self, link):
        with self.lock:
            if self.link is not link:
                return
            self.link = None
            self._reset_playback()
        log("соединение с", self.host, "закрыто")
        self._update(connected=False, connecting=False,
                     error="плеер закрыл соединение")

    def _on_signal(self, link, action, vals=_MISSING):
        if vals is _MISSING:            # прямой вызов в тестах: _on_signal(action, vals)
            action, vals = link, action
        else:
            with self.lock:
                if self.link is not link:
                    return
        v = vals[0] if vals else None
        if action == A_PLAY_STATE:
            if v in (1, 2, 3):
                self._update(play_state=v)
        elif action == A_PLAY_MODE:
            if v in (1, 2, 3, 4):
                self._update(play_mode=v)
        elif action == A_VOLUME:
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                self._update(volume=v)
        elif action == A_PROGRESS:
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                self._update(progress=v, progress_at=time.time())
        elif action == A_PLAYLIST_NAME:
            if isinstance(v, str):
                self._update(playlist=v)
        elif action == A_PLAY_UUID:
            if not isinstance(v, str):
                return
            with self.lock:
                changed = v != self.state.get("uuid")
            was_awaiting = QUEUE.awaiting_confirm
            if changed or was_awaiting:
                QUEUE.note_uuid(v)
            if changed:
                # Обложка и теги прошлого трека не должны привязаться к новому:
                # старая картинка остаётся в памяти, но current_cover её уже не
                # отдаёт (cover_uuid ≠ uuid), а новая обложка ждёт свои теги.
                # Метаданные/прогресс/ошибка прошлого трека тоже сбрасываются,
                # иначе UI до прихода новых тегов показывает старую песню.
                with self.lock:
                    if self.state.get("uuid") != v:
                        self.state["uuid"] = v
                        self._uuid_epoch += 1
                        self._cover_epoch += 1
                        self._meta_epoch += 1
                        self.meta_uuid = None
                        self.state["meta"] = None
                        self.state["progress"] = 0
                        self.state["progress_at"] = time.time()
                        self.state["play_error"] = None
                        self.state["cover_version"] += 1
                self.hub.publish(self.snapshot())
                if v:
                    self._request_cover_async()   # не блокируем поток приёма
            elif was_awaiting:
                self.hub.publish(self.snapshot())
        elif action == A_META_INFO:
            meta = _pick_meta(vals)
            if meta is _MISSING:
                return
            with self.lock:
                uuid = self.state.get("uuid")
                if meta != self.state.get("meta"):
                    self._meta_epoch += 1
                self.state["meta"] = meta
                self.meta_uuid = uuid
                has_cover = bool(uuid and self.cover
                                 and self.cover_uuid == uuid
                                 and not is_blank_cover(self.cover))
                need_cover = bool(uuid and not has_cover)
            COVERSTORE.learn(meta.get("album"), meta.get("artist"))
            COVERSTORE.learn_song(meta.get("title"), meta.get("artist"))
            if has_cover:
                # Обложка могла прийти раньше тегов - сохраняем её под ними.
                self._queue_cover_save()
            if need_cover:
                self._request_cover_async()
            self.hub.publish(self.snapshot())
        elif action == A_COVER:
            data = next((x for x in reversed(vals)
                         if isinstance(x, (bytes, bytearray)) and x), None)
            if data and not is_blank_cover(data):
                data = bytes(data)
                with self.lock:
                    uuid = self.state.get("uuid")
                    ok = bool(uuid and self.meta_uuid == uuid)
                    if ok:
                        self.cover = data
                        self.cover_uuid = uuid
                        self._cover_epoch += 1
                        self.state["cover_version"] += 1
                if ok:
                    # Сначала кеш (и обложка альбома), потом версия для клиента:
                    # иначе UI перезапросит старую картинку раньше записи.
                    # Запись в кеш - фоном, чтобы не тормозить поток приёма.
                    self._queue_cover_save()
                    self.hub.publish(self.snapshot())
                else:
                    # Обложка пришла раньше тегов/сменился трек - не привязываем
                    # её к неподтверждённым метаданным, а перечитываем статус.
                    if uuid:
                        self._request_cover_async()
        elif action == A_PLAY_ERROR:
            # 0/пустое значение плеер шлёт как «ошибки нет» при смене трека:
            # не превращаем его в ошибку воспроизведения в интерфейсе.
            code = v if (isinstance(v, int) and not isinstance(v, bool)
                         and v > 0) else None
            with self.lock:
                changed = self.state.get("play_error") != code
            if changed:
                self._update(play_error=code)
        elif action == A_RESET_DATA:
            self._request_async(cover=True)
        elif self.verbose:
            log("сигнал", hex(action), vals)

    def _request_cover_async(self):
        """Запросить обложку с плеера, не чаще раза в ~0.7 с.

        Если запрос пришёл раньше срока, ставим отложенный хвостовой запрос:
        событие (например, приход тегов после обложки) не должно теряться."""
        with self.lock:
            now = time.time()
            wait = 0.7 - (now - self._cover_req_at)
            if wait <= 0:
                self._cover_req_at = now
                self._cover_req_pending = False
                self._cover_req_gen += 1
                gen = self._cover_req_gen
                delay = 0.0
            elif self._cover_req_pending:
                return
            else:
                self._cover_req_pending = True
                self._cover_req_gen += 1
                gen = self._cover_req_gen
                delay = wait
        self._schedule_cover_status(gen, delay)

    def _schedule_cover_status(self, gen, delay):
        with self._status_cv:
            self._status_cover_gen = gen
            self._status_cover_due = time.monotonic() + max(0.0, delay)
            self._status_cv.notify()

    def _request_async(self, cover=False, delay=0.0):
        """Поставить фоновое обновление статуса в общую очередь воркера."""
        with self._status_cv:
            due = time.monotonic() + max(0.0, delay)
            if (not self._status_plain_pending
                    or due < self._status_plain_due):
                self._status_plain_due = due
            self._status_plain_pending = True
            if cover:
                self._status_plain_cover = True
            self._status_cv.notify()

    def request_refresh(self, cover=False):
        """Фоновый запрос статуса (не блокирует вызывающий поток)."""
        self._request_async(cover=cover)

    def _status_worker(self):
        """Единственный фоновый поток обновлений статуса.

        Запросы (сигналы, таймеры, ручное обновление) коалесцируются:
        пока идёт один запрос, все новые схлопываются в один следующий."""
        while True:
            plain = plain_cover = False
            gen = 0
            with self._status_cv:
                while True:
                    now = time.monotonic()
                    due_plain = (self._status_plain_due
                                 if self._status_plain_pending else None)
                    due_cover = (self._status_cover_due
                                 if self._status_cover_gen else None)
                    if due_plain is None and due_cover is None:
                        self._status_cv.wait()
                        continue
                    due = min(d for d in (due_plain, due_cover)
                              if d is not None)
                    if due > now:
                        self._status_cv.wait(due - now)
                        continue
                    if due_plain is not None and due_plain <= now:
                        plain = True
                        plain_cover = self._status_plain_cover
                        self._status_plain_pending = False
                        self._status_plain_cover = False
                    if due_cover is not None and due_cover <= now:
                        gen = self._status_cover_gen
                        self._status_cover_gen = 0
                    break
            if gen:
                with self.lock:
                    if gen == self._cover_req_gen:
                        self._cover_req_pending = False
                        self._cover_req_at = time.time()
                    else:
                        gen = 0
            if not plain and not gen:
                continue
            link = self.link
            if not link:
                continue
            try:
                self._apply_status(link, cover=plain_cover or bool(gen))
            except Exception as e:
                log("обновление статуса не удалось:", e)

    def _worker(self):
        """Одна попытка на старте; переподключение только после успешного сеанса."""
        if self.want_connected and self.host:
            self._open()
            if not self.state.get("connected"):
                with self.lock:
                    self.want_connected = False
        last_try = last_full = last_tick = 0
        while True:
            time.sleep(1)
            now = time.time()
            link = self.link
            if link is None:
                if (self.want_connected and self.auto_reconnect and self.host
                        and now - last_try > 5 and not self.state.get("connecting")):
                    last_try = now
                    self._open()
                continue
            try:
                if self.state.get("play_state") == 1 and now - last_tick > 2:
                    last_tick = now
                    link.call(A_PROGRESS, wait=0)   # страховка, сигналы идут каждые ~800 мс
                if now - last_full > 30:
                    last_full = now
                    self._request_async()
            except OSError as e:
                log("опрос не удался:", e)

    # --- команды
    def require(self):
        link = self.link
        if not link:
            raise RuntimeError("нет подключения к плееру")
        return link

    def set_device_mode(self, value):
        """Сменить режим на плеере, обновив локальное состояние."""
        link = self.link
        if not link:
            return False
        value = int(value)
        try:
            r = link.call(A_SET_PLAY_MODE, [("y", value)])
        except (ConnectionError, OSError):
            return False
        if r[0] >= 0:
            self._update(play_mode=value)
            return True
        return False

    def sync_queue_device(self):
        """Держать R1 в «подряд», пока очередь активна; вернуть прежний режим.

        Режим плеера меняется только здесь и при явном выходе из очереди.
        Если R1 недоступен, попытка повторится позже (не чаще раза в 2 с).
        """
        if not self.link:
            return
        with self.lock:
            device_mode = self.state.get("play_mode")
        if device_mode not in Queue.MODES:
            return                     # режим R1 ещё не прочитан
        if QUEUE.owner:
            if not QUEUE.device_locked:
                QUEUE.lock_device(device_mode)
            if device_mode != 1:
                now = time.time()
                if now - self._queue_sync_at >= 2:
                    if not self.set_device_mode(1):
                        self._queue_sync_at = now
            return
        restore = QUEUE.restore_device_mode()
        if restore is None:
            return
        if device_mode == restore:
            QUEUE.clear_device_lock()
            return
        now = time.time()
        if now - self._queue_sync_at >= 2:
            if self.set_device_mode(restore):
                QUEUE.clear_device_lock()
            else:
                self._queue_sync_at = now

    def control(self, cmd, value=None):
        link = self.require()
        if cmd == "toggle":
            with self.lock:
                playing = self.state.get("play_state") == 1
            cmd = "pause" if playing else "play"
        if cmd == "play":
            r = link.call(A_SET_PLAY_STATE, [("y", 1)])
        elif cmd == "pause":
            r = link.call(A_SET_PLAY_STATE, [("y", 2)])
        elif cmd == "stop":
            r = link.call(A_SET_PLAY_STATE, [("y", 3)])
        elif cmd == "next":
            item = QUEUE.next_item()
            if item:
                if self.play_item(item):
                    return {"ok": True, "code": 0, "queue": True}
                return {"ok": False, "code": -1, "queue": True}
            self.publish()
            r = link.call(A_NEXT)
        elif cmd == "prev":
            item = QUEUE.prev_item()
            if item:
                if self.play_item(item):
                    return {"ok": True, "code": 0, "queue": True}
                return {"ok": False, "code": -1, "queue": True}
            self.publish()
            r = link.call(A_PREV)
        elif cmd == "volume":
            try:
                volume = int(value)
            except (TypeError, ValueError):
                raise ValueError("неверная громкость %r" % (value,))
            max_volume = _int_or_zero(
                (self.state.get("device") or {}).get("max_volume")) or 100
            max_volume = min(max_volume, 255)      # тип y на проводе - uint8
            if not (0 <= volume <= max_volume):
                raise ValueError("громкость вне диапазона 0..%d" % max_volume)
            r = link.call(A_SET_VOLUME, [("y", volume)])
            if r[0] >= 0:
                self._update(volume=volume)
        elif cmd == "seek":
            try:
                pos = int(value)
            except (TypeError, ValueError):
                raise ValueError("неверная позиция %r" % (value,))
            if pos < 0:
                raise ValueError("позиция не может быть отрицательной")
            duration = _int_or_zero(
                (self.state.get("meta") or {}).get("duration"))
            if duration and pos > duration:
                pos = duration
            pos = min(pos, 0xFFFFFFFF)             # тип u на проводе - uint32
            r = link.call(A_SET_PROGRESS, [("u", pos)])
            if r[0] >= 0:
                self._update(progress=pos, progress_at=time.time())
        elif cmd == "mode":
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValueError("неверный режим %r" % (value,))
            if value not in Queue.MODES:
                raise ValueError("неизвестный режим %r" % value)
            if QUEUE.owner:
                # Пока очередь активна, кнопка режима управляет очередью.
                # R1 остаётся в «подряд», иначе его автопереходы конфликтуют
                # с PlayUuid и путают сыгранные/несыгранные треки.
                changed = QUEUE.set_mode(value)
                self.sync_queue_device()
                self.publish()
                return {"ok": True, "code": 0, "queue": True, "changed": changed}
            r = link.call(A_SET_PLAY_MODE, [("y", value)])
            if r[0] >= 0:
                self._update(play_mode=value)
        elif cmd == "refresh":
            with self.lock:
                before = self.state.get("cover_version")
            self.request_refresh(cover=True)
            return {"ok": True, "pending": True, "updated": False,
                    "cover_version": before}
        else:
            raise ValueError("неизвестная команда %r" % cmd)
        if cmd in ("play", "pause", "stop") and r[0] >= 0:
            self._update(play_state={"play": 1, "pause": 2, "stop": 3}[cmd])
        if cmd in ("next", "prev"):
            # трек сменится не мгновенно: обновим состояние чуть позже
            self._request_async(cover=True, delay=0.6)
        return {"ok": r[0] >= 0, "code": r[0]}

    def play_item(self, item):
        """Включить конкретный трек очереди и разослать состояние."""
        ok = QUEUE.play_item(self, item)
        self.sync_queue_device()
        self.publish()
        return ok

    def play(self, body, from_queue=False):
        if not isinstance(body, dict):
            raise ValueError("ожидается JSON-объект")
        link = self.require()
        if from_queue:
            self.sync_queue_device()
        else:
            if QUEUE.deactivate():
                self.publish()
            self.sync_queue_device()      # вернуть R1 его прежний режим
            if body.get("mode") is not None:
                try:
                    mode = int(body["mode"])
                except (TypeError, ValueError):
                    mode = None
                if mode in Queue.MODES and self.state.get("play_mode") != mode:
                    if self.set_device_mode(mode):
                        QUEUE.clear_device_lock()
        if body.get("track"):
            dir_uri = str(body.get("dir") or "").strip()
            file_name = str(body.get("file") or "").strip()
            track = str(body.get("track") or "").strip()
            if not (dir_uri and file_name and track):
                raise ValueError("нужны dir, file и track")
            r = link.play_track_uuid(uri_folder(dir_uri), file_name, track)
        elif body.get("uuid"):
            uuid = str(body.get("uuid") or "").strip()
            if not uuid:
                raise ValueError("нужен uuid")
            uri = str(body.get("uri") or URI_ALL_SONGS).strip() or URI_ALL_SONGS
            r = link.play_uuid(uri, uuid)
        else:
            try:
                index = int(body.get("index") or 0)
            except (TypeError, ValueError):
                raise ValueError("неверный index %r" % (body.get("index"),))
            if index < 0:
                raise ValueError("index не может быть отрицательным")
            uri = str(body.get("uri") or "").strip()
            if not uri:
                raise ValueError("нужен uri")
            items = link.list_page(uri, index, index)
            if not items:
                raise RuntimeError("список пуст или недоступен")
            r = link.play_uuid(uri, items[0]["uuid"])
        self.request_refresh(cover=True)
        return {"ok": r[0] >= 0, "code": r[0]}

    # --- избранное: штатный плейлист плеера 1#1@[08]
    def favourites(self, force=False):
        """UUID всех треков в «Избранном» плеера (короткий кеш).

        Параллельные запросы не читают плейлист каждый раз: первый тянет
        список, остальные ждут и берут общий результат.
        """
        link = self.require()
        if not force:
            with self.lock:
                cache = self.fav_cache
                if cache and time.time() - cache["at"] < 15:
                    return list(cache["uuids"])
        with self._fav_fetch_lock:
            if not force:
                with self.lock:
                    cache = self.fav_cache
                    if cache and time.time() - cache["at"] < 15:
                        return list(cache["uuids"])
            with self.lock:
                epoch = self._fav_epoch
            size = link.list_size(URI_FAVOURITES)
            uuids = []
            start = 0
            while start < max(size, 0):
                page = link.list_page(URI_FAVOURITES, start,
                                      min(start + 29, size - 1))
                uuids += [it["uuid"] for it in page if it.get("uuid")]
                start += 30
            with self.lock:
                if self.link is link and self._fav_epoch == epoch:
                    self.fav_cache = {"uuids": uuids, "at": time.time()}
                elif self.fav_cache:
                    # Пока читали, избранное поменяли локально или переподключились:
                    # не затираем более свежий кеш старым ответом.
                    uuids = list(self.fav_cache["uuids"])
            return uuids

    def set_favourite(self, uuid, value):
        """Добавить/убрать трек в «Избранном» на самом плеере."""
        uuid = str(uuid or "").strip()
        if not uuid:
            raise ValueError("нужен uuid")
        link = self.require()
        if value:
            r = link.add_to_playlist(URI_ALL_SONGS, URI_FAVOURITES, [uuid])
        else:
            r = link.remove_from_playlist(URI_FAVOURITES, [uuid])
        ok = bool(r) and r[0] >= 0
        result_uuids = None
        with self.lock:
            cache = self.fav_cache
            if ok and cache:
                uuids = list(cache["uuids"])
                if value and uuid not in uuids:
                    uuids.append(uuid)
                elif not value:
                    uuids = [u for u in uuids if u != uuid]
                self.fav_cache = {"uuids": uuids, "at": time.time()}
                self._fav_epoch += 1
                result_uuids = list(uuids)
        if ok:
            timer = threading.Timer(1.0, self._sync_favourites)
            timer.daemon = True
            timer.start()
        return {"ok": ok, "code": r[0] if r else -1,
                "uuids": result_uuids if result_uuids is not None else []}

    def _sync_favourites(self):
        try:
            self.favourites(force=True)
        except Exception as e:
            log("избранное не обновилось:", e)


# ---------------------------------------------------------------------- HTTP
STATIC = Path(os.environ.get("HIBY_STATIC") or str(Path(__file__).resolve().parent))
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".webp": "image/webp",
}
WEB_PORT = int(os.environ.get("WEB_PORT", "8080"))
# По умолчанию только локальный доступ. Для управления с телефона в LAN
# запускайте server.py с WEB_BIND=0.0.0.0 (см. README).
WEB_BIND = os.environ.get("WEB_BIND", "127.0.0.1")
# Необязательный общий токен для /api/* (заголовок X-HiBy-Token, Bearer или
# ?token=). Для доступа из LAN рекомендуется задать его вместе с WEB_BIND.
WEB_TOKEN = os.environ.get("WEB_TOKEN", "").strip()
# Дополнительные имена хостов через запятую, если открываете пульт не по IP
# (localhost, IP-литералы и имя этого ПК разрешены и без списка).
EXTRA_HOST_NAMES = frozenset(
    name.strip().lower().rstrip(".")
    for name in os.environ.get("HIBY_ALLOWED_HOSTS", "").split(",")
    if name.strip())
MAX_BODY = 1 << 20             # 1 МБ - больше JSON-запросам моста не нужно
HTTP_IDLE_TIMEOUT = 10.0       # чтение запроса и keep-alive (slowloris)
HTTP_BODY_TIMEOUT = 10.0       # чтение тела запроса целиком
BODY_DRAIN_TIMEOUT = 0.5       # чтение тела перед ранним ответом об ошибке
HTTP_WRITE_TIMEOUT = 10.0      # запись ответа и событий SSE
SSE_KEEPALIVE = 15.0
HTTP_MAX_THREADS = 96

# Колбэк настольной оболочки: показать окно из трея. Остаётся None у
# standalone-сервера (python server.py) - тогда второй экземпляр откроет окно сам.
WINDOW_ACTIVATOR = None


def _is_loopback_bind(bind):
    text = str(bind or "").strip().lower()
    if text == "localhost":
        return True
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _allowed_host_names():
    names = {"localhost"}
    try:
        host = socket.gethostname().strip().lower().rstrip(".")
        if host:
            names.add(host)
    except OSError:
        pass
    names.update(EXTRA_HOST_NAMES)
    return names


def _host_header_allowed(host_header, bind_ip=None):
    """Проверить Host (и имя из Origin): localhost, IP или белый список.

    Имена хостов из публичного DNS не принимаются: это защищает от DNS
    rebinding, когда чужой сайт указывает своим именем на IP этого ПК.
    """
    try:
        name, _port = split_host_port(str(host_header or ""), None)
    except ValueError:
        return False
    host = name.lower().rstrip(".")
    if host in _allowed_host_names():
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    if not bind_ip:
        return True
    try:
        bind = ipaddress.ip_address(str(bind_ip))
    except ValueError:
        return False
    return bind.is_unspecified or addr == bind


def _config_path():
    return Path(os.environ.get("HIBY_CONFIG") or str(STATIC / "config.json"))


def queue_path():
    """Где лежит сохранённая очередь: рядом с конфигом приложения."""
    return Path(os.environ.get("HIBY_QUEUE_FILE")
                or str(_config_path().with_name("queue.json")))


def _load_config():
    try:
        data = json.loads(_config_path().read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_config(**values):
    path = _config_path()
    try:
        data = _load_config()
        data.update(values)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        log("не удалось сохранить настройки:", e)


DEFAULT_HOST = (os.environ.get("HIBY_HOST", "").strip()
                or str(_load_config().get("host") or ""))
AUTO_RECONNECT = os.environ.get("HIBY_AUTO_RECONNECT", "1") != "0"
DISCOVERY_ON = os.environ.get("HIBY_DISCOVERY", "1") != "0"
VERBOSE = os.environ.get("HIBY_VERBOSE", "0") == "1"
COVERS_ON = os.environ.get("HIBY_COVERS", "1") != "0"
COVERS_DIR = Path(os.environ.get("HIBY_COVER_CACHE") or str(STATIC / "cover_cache"))
LOCAL_MUSIC_DIR = os.environ.get("HIBY_LOCAL_MUSIC_DIR", "").strip() or None

HUB = Hub()
QUEUE = Queue(lead_ms=QUEUE_LEAD_MS, path=queue_path())
QUEUE.load()                          # очередь переживает перезапуск приложения
PLAYER = Player(HUB, default_host=DEFAULT_HOST or None,
                auto_reconnect=AUTO_RECONNECT, verbose=VERBOSE)
DISCO = Discovery(enabled=DISCOVERY_ON)
COVERSTORE = CoverStore()


def _coverstore_changed():
    """Новая обложка в кеше: разослать covers_version подписчикам SSE."""
    try:
        PLAYER.publish()
    except Exception:
        pass


COVERSTORE.on_change = _coverstore_changed


def _queue_worker():
    """Небольшой запас до конца трека: заранее включаем следующий из очереди."""
    while True:
        time.sleep(0.15)
        try:
            QUEUE.flush()                 # очередь должна пережить закрытие окна
            PLAYER.sync_queue_device()    # режим R1: подряд в очереди, прежний вне неё
            if QUEUE.owner and PLAYER.link:
                if QUEUE.tick(PLAYER):
                    PLAYER.publish()
        except Exception as e:
            log("очередь:", e)


threading.Thread(target=_queue_worker, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "HiByWebRemote/1.0"
    timeout = HTTP_IDLE_TIMEOUT

    def log_message(self, fmt, *args):
        if VERBOSE:
            log("http", fmt % args)

    # --- помощники
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if (getattr(self, "command", "") == "POST"
                and not getattr(self, "_request_body_consumed", False)):
            self._discard_body()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        headers = {"Cache-Control": "no-store"}
        if getattr(self, "close_connection", True):
            headers["Connection"] = "close"
        headers.update(extra or {})
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _bind_ip(self):
        try:
            return str(self.server.server_address[0] or "")
        except (AttributeError, IndexError, TypeError):
            return WEB_BIND

    def _authorize(self):
        """Проверить Host и, если задан WEB_TOKEN, токен для /api/*."""
        if not _host_header_allowed(self.headers.get("Host"), self._bind_ip()):
            self.close_connection = True
            self._send(403, {"error": "недопустимый Host"})
            return False
        u = urlparse(self.path)
        if WEB_TOKEN and u.path.startswith("/api/"):
            token = self.headers.get("X-HiBy-Token") or ""
            if not token:
                vals = parse_qs(u.query, keep_blank_values=True).get("token")
                token = vals[-1] if vals else ""
            if not token:
                auth = self.headers.get("Authorization") or ""
                if auth.lower().startswith("bearer "):
                    token = auth[7:].strip()
            if not token or not hmac.compare_digest(token, WEB_TOKEN):
                self._send(401, {"error": "нужен токен"})
                return False
        return True

    def _origin_allowed(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        if origin.strip().lower() == "null":
            return False
        host_header = self.headers.get("Host") or ""
        try:
            parsed = urlparse(origin)
            if parsed.scheme not in ("http", "https"):
                return False
            if parsed.username is not None or parsed.password is not None:
                return False
            origin_host = parsed.hostname or ""
            origin_port = parsed.port
            if origin_port is None:
                origin_port = 443 if parsed.scheme == "https" else 80
            host_name, host_port = split_host_port(host_header, None)
            if host_port is None:
                host_port = 80
        except (TypeError, ValueError):
            return False
        if origin_host.lower().rstrip(".") != host_name.lower().rstrip("."):
            return False
        if origin_port != host_port:
            return False
        return _host_header_allowed(host_header, self._bind_ip())

    def _read_body(self, n, timeout=None):
        """Прочитать ровно n байт с общим дедлайном (защита от slowloris)."""
        if timeout is None:
            timeout = HTTP_BODY_TIMEOUT
        deadline = time.monotonic() + timeout
        chunks = []
        remaining = n
        try:
            while remaining > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise ValueError("таймаут чтения тела запроса")
                self.connection.settimeout(left)
                read1 = getattr(self.rfile, "read1", None)
                chunk = (read1(min(remaining, 65536)) if read1
                         else self.rfile.read(min(remaining, 65536)))
                if not chunk:
                    raise ValueError("неполное тело запроса")
                chunks.append(chunk)
                remaining -= len(chunk)
        except (socket.timeout, TimeoutError):
            raise ValueError("таймаут чтения тела запроса")
        finally:
            try:
                self.connection.settimeout(self.timeout)
            except OSError:
                pass
        return b"".join(chunks)

    def _discard_body(self):
        """Дочитать небольшое тело POST перед ответом, чтобы не слать RST."""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1:
            if lengths:
                self.close_connection = True
            return
        try:
            n = int(lengths[0])
        except (TypeError, ValueError):
            self.close_connection = True
            return
        if n <= 0:
            return
        if n > MAX_BODY:
            self.close_connection = True
            return
        try:
            self._read_body(n, timeout=min(HTTP_BODY_TIMEOUT,
                                          BODY_DRAIN_TIMEOUT))
        except (ValueError, OSError):
            self.close_connection = True

    def _json_body(self):
        try:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("неподдерживаемая Transfer-Encoding")
            lengths = self.headers.get_all("Content-Length") or []
            if len(lengths) > 1:
                raise ValueError("неверный Content-Length")
            try:
                n = int(lengths[0]) if lengths else 0
            except (TypeError, ValueError):
                raise ValueError("неверный Content-Length")
            if n < 0:
                raise ValueError("неверный Content-Length")
            if n > MAX_BODY:
                raise ValueError("тело запроса слишком большое")
            raw = self._read_body(n) if n else b"{}"
            self._request_body_consumed = True
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                raise ValueError("неверный JSON")
            if not isinstance(body, dict):
                raise ValueError("ожидается JSON-объект")
            return body
        except ValueError:
            self.close_connection = True
            raise

    def _route(self, routes):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
        fn = routes.get(u.path)
        if not fn:
            return self._send(404, {"error": "not found"})
        try:
            fn(q)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, KeyError, TypeError, struct.error) as e:
            self._send(400, {"error": str(e) or e.__class__.__name__})
        except (RuntimeError, TimeoutError, ConnectionError, OSError) as e:
            self._send(502, {"error": str(e) or e.__class__.__name__})
        except Exception as e:
            log("http", u.path, "внутренняя ошибка:", e)
            self._send(500, {"error": "внутренняя ошибка"})

    # --- GET
    def do_GET(self):
        if not self._authorize():
            return
        self._route({
            "/": lambda q: self._static("index.html"),
            "/index.html": lambda q: self._static("index.html"),
            "/web/dist/app.js": lambda q: self._static("web/dist/app.js"),
            "/web/dist/app.css": lambda q: self._static("web/dist/app.css"),
            "/api/state": lambda q: self._send(200, PLAYER.snapshot()),
            "/api/devices": lambda q: self._send(200, {"devices": DISCO.list(),
                                                       "errors": DISCO.errors_snapshot()}),
            "/api/events": self._events,
            "/api/cover": self._cover,
            "/api/album-cover": self._album_cover,
            "/api/list": self._list,
            "/api/meta": self._meta,
            "/api/tracks": self._tracks,
            "/api/catalog": self._catalog,
            "/api/favorites": self._favorites,
            "/api/queue": lambda q: self._send(200, {"queue": QUEUE.full()}),
        })

    def _static(self, name):
        try:
            root = Path(STATIC).resolve()
            path = (root / name).resolve()
            path.relative_to(root)          # не отдаём файлы за пределами STATIC
            data = path.read_bytes()
        except (OSError, ValueError):
            self._send(404, {"error": "файл не найден: %s" % name})
            return
        ctype = STATIC_TYPES.get(path.suffix.lower(), "application/octet-stream")
        self._send(200, data, ctype)

    def _cover(self, q):
        img = PLAYER.current_cover()
        if not img:
            return self._send(404, {"error": "no cover"})
        ctype = "image/png" if img[:4] == b"\x89PNG" else "image/jpeg"
        self._send(200, bytes(img), ctype, {"Cache-Control": "no-store"})

    def _album_cover(self, q):
        if not COVERS_ON:
            return self._send(404, {"error": "covers disabled"})
        album, song = q.get("album") or "", q.get("song") or ""
        artist = q.get("artist") or ""
        if not album and not song:
            raise ValueError("нужен album или song")
        data = COVERSTORE.get(album, artist) if album else COVERSTORE.get_song(song, artist)
        if not data:
            return self._send(404, {"error": "no cover"})
        etag = '"%s"' % hashlib.sha1(data).hexdigest()[:20]
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.end_headers()
            return
        ctype = ("image/png" if data[:4] == b"\x89PNG"
                 else "image/webp" if data[:4] == b"RIFF" else "image/jpeg")
        # no-cache + ETag: обложку могла заменить живая с плеера, поэтому
        # браузер должен перепроверять её, а не держать год как immutable.
        self._send(200, data, ctype, {"Cache-Control": "no-cache", "ETag": etag})

    def _events(self, q):
        sub = HUB.subscribe()
        if sub is None:
            return self._send(503, {"error": "слишком много подписчиков"})
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.close_connection = True
            try:
                self.connection.settimeout(HTTP_WRITE_TIMEOUT)
            except OSError:
                pass
            first = json.dumps(PLAYER.snapshot(), ensure_ascii=False)
            self.wfile.write(("event: state\ndata: %s\n\n" % first).encode("utf-8"))
            self.wfile.flush()
            while True:
                try:
                    data = sub.get(timeout=SSE_KEEPALIVE)
                except queue.Empty:
                    data = None
                if data is not None:
                    self.wfile.write(("event: state\ndata: %s\n\n" % data).encode("utf-8"))
                else:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass
        finally:
            HUB.unsubscribe(sub)

    def _list(self, q):
        link = PLAYER.require()
        uri = q["uri"]
        start = int(q.get("start") or 0)
        count = min(int(q.get("count") or 60), 200)
        size = int(q["size"]) if q.get("size") else link.list_size(uri)
        items = []
        if size > 0 and start < size:
            end = min(start + count, size) - 1
            for s in range(start, end + 1, 30):   # плеер отдаёт страницы по 30
                items += link.list_page(uri, s, min(s + 29, end))
        self._send(200, {"uri": uri, "size": max(size, 0), "start": start,
                         "kind": "lists" if is_list_of_lists(uri) else "songs",
                         "items": items})

    def _meta(self, q):
        self._send(200, {"meta": PLAYER.require().meta_info(q["uri"], q["uuid"])})

    def _tracks(self, q):
        link = PLAYER.require()
        self._send(200, {"tracks": link.track_info(uri_folder(q["dir"]), q["file"])})

    def _catalog(self, q):
        self._send(200, catalog_index(force=bool(q.get("refresh"))))

    def _favorites(self, q):
        try:
            uuids = PLAYER.favourites(force=bool(q.get("refresh")))
            self._send(200, {"uuids": uuids, "count": len(uuids)})
        except TimeoutError:
            self._send(200, {"uuids": [], "count": 0, "error": "плеер не ответил"})

    # --- POST
    def do_POST(self):
        self._request_body_consumed = False
        if not self._authorize():
            return
        # Защита от CSRF: браузер не отправит application/json с чужого сайта
        # без CORS-preflight (OPTIONS мы не обслуживаем), а обычная форма
        # может прислать только text/plain / form-urlencoded.
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._send(415, {"error": "нужен Content-Type: application/json"})
        if not self._origin_allowed():
            return self._send(403, {"error": "чужой Origin"})
        self._route({
            "/api/connect": self._connect,
            "/api/disconnect": lambda q: (PLAYER.disconnect(), self._send(200, {"ok": True})),
            "/api/control": self._control,
            "/api/play": self._play,
            "/api/favorite": self._favorite,
            "/api/queue": self._queue,
            "/api/window/activate": self._activate_window,
        })

    def _activate_window(self, q):
        """Показать окно запущенного приложения по запросу второго экземпляра."""
        body = self._json_body()
        show = body.get("show", True) is not False
        activator = WINDOW_ACTIVATOR
        if not callable(activator):
            return self._send(503, {"ok": False, "error": "окно недоступно"})
        if show:
            try:
                ok = bool(activator())
            except Exception as e:
                log("не удалось показать окно:", e)
                ok = False
            if not ok:
                return self._send(503, {"ok": False,
                                        "error": "не удалось показать окно"})
        self._send(200, {"ok": True})

    def _connect(self, q):
        host = self._json_body().get("host")
        if not isinstance(host, str):
            raise ValueError("нужен host")
        host = host.strip()
        if not host or len(host) > 255:
            raise ValueError("нужен host")
        validate_player_host(host)
        ok = PLAYER.connect(host)
        self._send(200 if ok else 502, PLAYER.snapshot())

    def _control(self, q):
        b = self._json_body()
        self._send(200, PLAYER.control(b["cmd"], b.get("value")))

    def _play(self, q):
        self._send(200, PLAYER.play(self._json_body()))

    def _favorite(self, q):
        b = self._json_body()
        if b.get("value") is None:
            raise ValueError("нужен value")
        self._send(200, PLAYER.set_favourite(b.get("uuid"), bool(b["value"])))

    def _queue(self, q):
        b = self._json_body()
        action = str(b.get("action") or "add")
        added = 0
        removed = 0
        if action == "add":
            added = QUEUE.add(b.get("items") or [], str(b.get("position") or "end"))
        elif action == "add_list":
            added = QUEUE.add(queue_items_from_uri(b.get("uri")),
                              str(b.get("position") or "end"))
        elif action == "add_random":
            # Кнопка «+ Случайные песни» не передаёт uri - берём всю медиатеку.
            # Перемешиваем добавленный список и включаем режим очереди
            # «Вперемешку»; R1 при этом остаётся в режиме «подряд».
            added = QUEUE.add(queue_items_from_uri(b.get("uri") or URI_ALL_SONGS),
                              str(b.get("position") or "end"))
            if added:
                if QUEUE.mode == 4:
                    QUEUE.reshuffle_pending()
                else:
                    QUEUE.set_shuffle(True)
        elif action == "play_shuffled":
            # «Вперемешку» из медиатеки/альбома/артиста: не переключаем R1 в
            # shuffle, а собираем перемешанную очередь и запускаем её с начала.
            items = b.get("items")
            if not isinstance(items, list) or not items:
                items = queue_items_from_uri(b.get("uri") or URI_ALL_SONGS)
            QUEUE.clear()
            added = QUEUE.add(items, "end")
            if not added:
                raise ValueError("список пуст")
            QUEUE.set_shuffle(True)
            with PLAYER.lock:
                origin = PLAYER.state.get("uuid")
            item = QUEUE.play_index(0, from_uuid=origin)
            if not (item and PLAYER.play_item(item)):
                raise ValueError("плеер не начал воспроизведение")
            QUEUE.set_source(b.get("source"))
        elif action == "play":
            try:
                index = int(b.get("index") if b.get("index") is not None else 0)
            except (TypeError, ValueError):
                raise ValueError("неверный index")
            with PLAYER.lock:
                origin = PLAYER.state.get("uuid")
            item = QUEUE.play_index(index, from_uuid=origin)
            if not item:
                raise ValueError("нет трека с таким индексом")
            added = 1 if PLAYER.play_item(item) else 0
        elif action == "remove":
            QUEUE.remove(b.get("id"))
        elif action == "move":
            QUEUE.move(b.get("id"), b.get("to"))
        elif action == "play_next":
            QUEUE.move_next(b.get("id"))
        elif action == "clear_next":
            removed = QUEUE.clear_next()
        elif action == "restore":
            if not QUEUE.restore(b.get("snapshot")):
                raise ValueError("неверный снимок очереди")
        elif action == "clear":
            QUEUE.clear()
        elif action == "deactivate":
            QUEUE.deactivate()
        else:
            raise ValueError("неизвестное действие очереди %r" % action)
        PLAYER.sync_queue_device()
        PLAYER.publish()
        self._send(200, {"ok": True, "added": added, "removed": removed,
                         "queue": QUEUE.full()})


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    """HTTP-сервер с ограничением одновременно обслуживаемых соединений."""

    daemon_threads = True
    request_queue_size = 64
    max_threads = HTTP_MAX_THREADS

    def __init__(self, server_address, RequestHandlerClass,
                 bind_and_activate=True):
        self._slots = threading.BoundedSemaphore(self.max_threads)
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Connection: close\r\nContent-Length: 0\r\n\r\n")
                try:
                    request.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                # Дочитываем запрос, иначе close() с непрочитанными данными
                # на Windows шлёт RST и клиент не успевает увидеть 503.
                request.settimeout(0.1)
                drained = 0
                while drained < 65536:
                    try:
                        chunk = request.recv(4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    drained += len(chunk)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def make_server(port=None, bind=None):
    srv = BoundedThreadingHTTPServer((WEB_BIND if bind is None else bind,
                                      WEB_PORT if port is None else port),
                                     Handler)
    srv.daemon_threads = True
    return srv


def main():
    srv = make_server()
    log("HiByLink Web Remote: http://%s:%d%s" %
        (WEB_BIND, WEB_PORT, " (плеер %s)" % DEFAULT_HOST if DEFAULT_HOST else ""))
    if not _is_loopback_bind(WEB_BIND) and not WEB_TOKEN:
        log("внимание: доступно в сети без токена; задайте WEB_TOKEN для защиты")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
