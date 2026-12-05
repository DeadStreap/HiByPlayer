#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HiByLink Web Remote — мост «браузер ⇄ HiBy-плеер».

Однофайловый HTTP-сервер (только стандартная библиотека Python 3.8+):
  • клиент протокола HiByLink (TCP :4001, бинарный D-Bus-подобный формат);
  • REST API + Server-Sent Events для веб-интерфейса (index.html рядом).

Запуск:  python server.py            # интерфейс на http://localhost:8080
Переменные окружения:
  WEB_PORT=8080  WEB_BIND=0.0.0.0  HIBY_HOST=192.168.x.x[:порт]
  HIBY_AUTO_RECONNECT=1  HIBY_DISCOVERY=1  HIBY_VERBOSE=0

Формат протокола восстановлен сообществом; первоисточник фактов —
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
"""
import hashlib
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

MSG_MAGIC = 0xA5A5
MSG_ENDIAN = 0x6C           # 'l' — little endian, как в D-Bus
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


def build_catalog_index(songs, album_names=None):
    """Сгруппировать треки по папкам, как в HiByStats: артист = папка,
    альбом = подпапка. Теги «A, B» не разбивают артиста на фиты."""
    devices = {}
    for name in album_names or []:
        key = album_display(name).casefold()
        if key and key not in devices:
            devices[key] = clean_text(name)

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
            "albums": out_albums, "tracks": tracks}


CATALOG_TTL = 300
CATALOG_LOCK = threading.Lock()
CATALOG = {"host": None, "at": 0.0, "data": None}


def _fetch_list(link, uri):
    size = max(int(link.list_size(uri) or 0), 0)
    items = []
    for start in range(0, size, 30):          # плеер отдаёт страницы по 30
        items += link.list_page(uri, start, min(start + 29, size - 1))
    return items


def catalog_index(force=False):
    """Полный список песен, сгруппированный по папкам. Кешируется по хосту."""
    link = PLAYER.require()
    host = PLAYER.host or ""
    now = time.time()
    with CATALOG_LOCK:
        cached = CATALOG["data"]
        if (not force and cached is not None and CATALOG["host"] == host
                and now - CATALOG["at"] < CATALOG_TTL):
            return cached
        songs = _fetch_list(link, URI_ALL_SONGS)
        try:
            album_names = [it.get("name") or "" for it in
                           _fetch_list(link, URI_ALBUMS)]
        except Exception as e:                # без имён альбомов каталог тоже годен
            log("список альбомов недоступен:", e)
            album_names = []
        data = build_catalog_index(songs, album_names)
        data["host"] = host
        data["built_at"] = int(now)
        CATALOG.update(host=host, at=now, data=data)
        return data


def uri_album(name):
    return "2#1@" + "[05]" + name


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
    items = []
    for start in range(0, size, 30):
        page = link.list_page(uri, start, min(start + 29, size - 1))
        for item in page:
            if item.get("uuid"):
                items.append({"uri": uri, "uuid": item["uuid"],
                              "name": item.get("name") or "",
                              "artist": item.get("artist") or "",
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
    остальные — куски тела по 2008 байт."""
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

    def __init__(self):
        self.buf = bytearray()
        self.pending = {}

    def feed(self, data):
        self.buf += data
        msgs = []
        magic = struct.pack("<I", FRAME_MAGIC)
        while True:
            i = self.buf.find(magic)
            if i < 0:
                del self.buf[:-3]
                return msgs
            del self.buf[:i]
            if len(self.buf) < FRAME_HDR:
                return msgs
            _, crc, ver, flen, _idx, seq, remaining = struct.unpack_from("<IHHIIII", self.buf)
            if ver != FRAME_VERSION or flen < FRAME_HDR or flen > 0x800:
                del self.buf[:4]          # мусор — ищем магию дальше
                continue
            if len(self.buf) < flen:
                return msgs               # кадр пришёл не целиком
            frame = bytes(self.buf[:flen])
            del self.buf[:flen]
            if crc16(frame[6:]) != crc:
                log("! кадр отброшен: CRC не сошёлся")
                continue
            parts = self.pending.setdefault(seq, [])
            parts.append(frame[FRAME_HDR:])
            if flen == remaining:         # последний кадр сообщения
                self.pending.pop(seq, None)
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
        self.lock = threading.Lock()
        self.on_signal = None
        self.on_close = None
        self.closed = False
        threading.Thread(target=self._rx, daemon=True).start()

    def _rx(self):
        while True:
            try:
                data = self.sock.recv(65536)
            except OSError:
                break
            if not data:
                log("! плеер закрыл соединение")
                break
            for m in self.reader.feed(data):
                self._dispatch(m)
        self.closed = True
        for ev, _slot in list(self.pending.values()):
            ev.set()
        if self.on_close:
            self.on_close()

    def _dispatch(self, m):
        args = m.args()
        if self.verbose:
            log("<<", m.type, m.id, m.sig, args)
        if m.type == MSG_RETURN and m.id in self.pending:
            _ev, slot = self.pending.pop(m.id)
            slot.append((args, m.sig))
            _ev.set()
        elif m.type == MSG_SIGNAL and args and self.on_signal:
            action = args[0]
            self.on_signal(action, args[1:])

    def call(self, action_id, args=(), wait=3.0, with_sig=False):
        """Вызвать действие. with_sig=True → (значения, сигнатура ответа)."""
        sig, body = encode_args([("u", action_id)] + list(args))
        with self.lock:
            mid, seq = self.msg_id, self.stream_seq
            self.msg_id = mid + 1 if mid < 0xFFFF else 11
            self.stream_seq += 1
            ev, slot = threading.Event(), []
            self.pending[mid] = (ev, slot)
            msg = Message(MSG_CALL, mid, 1, sig, body)
            if self.verbose:
                log(">>", hex(action_id), mid, sig)
            try:
                for f in frames_for(msg, seq):
                    self.sock.sendall(f)
            except OSError:
                self.pending.pop(mid, None)
                raise
        if not wait:
            return None
        if not ev.wait(wait):
            self.pending.pop(mid, None)
            raise TimeoutError("плеер не ответил на " + hex(action_id))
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
        """Добавить треки в плейлист. source_uri — список, в котором они лежат."""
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
        try:
            self.sock.close()
        except OSError:
            pass


# ------------------------------------------------------------- обнаружение
def parse_beacon(data, src):
    """UDP-маячок плеера: 334-байтный бинарный 'HLBM' или JSON."""
    if len(data) >= 0x14E and data[:4] == b"HLBM":
        (crc,) = struct.unpack_from("<H", data, 4)
        addr = data[14:78].split(b"\0")[0].decode("utf-8", "replace")
        name = data[78:334].split(b"\0")[0].decode("utf-8", "replace")
        return {"source": src, "address": addr, "name": name,
                "crc_ok": crc16(data[6:0x14E]) == crc}
    try:
        j = json.loads(data.decode("utf-8"))
        return {"source": src, **j}
    except Exception:
        return {"source": src, "raw_hex": data.hex()}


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
            self.errors.append("%s: %s" % (kind, e))
            log("обнаружение", kind, "недоступно:", e)
            return
        while True:
            try:
                data, (ip, _p) = s.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            info = parse_beacon(data, ip)
            name = info.get("name") or info.get("deviceName") or ip
            with self.lock:
                self.devices[ip] = {"host": ip, "name": name, "seen": time.time()}

    def list(self):
        now = time.time()
        with self.lock:
            for k in [k for k, d in self.devices.items() if now - d["seen"] > self.TTL]:
                del self.devices[k]
            return sorted(self.devices.values(), key=lambda d: d["name"])


# ------------------------------------------------------------- обложки альбомов
# Плеер на старте отдаёт чёрную заглушку 480×480 (~4 КБ) вместо обложки уже
# играющего трека. Если её сохранить или показать, обложка останется чёрной
# до смены песни. Настоящие обложки заметно крупнее (в кеше — от 26 КБ).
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
    «обложка по uuid альбома» в протоколе нет — её нет и у официального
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

    def __init__(self):
        self.lock = threading.Lock()
        self.mem = {}                     # key → bytes | None (включая промахи)
        self.inflight = {}                # key → Event (дедупликация параллельных)
        self.hints = {}                   # альбом → артист (из метаданных играющих)
        self.honest = set()               # ключи, для которых уже пришла обложка с плеера
        self.dir_index = None             # ленивый индекс HIBY_LOCAL_MUSIC_DIR
        self.gap_lock = threading.Lock()
        self._last_http = 0.0

    # --- открытый интерфейс
    def get(self, album, artist=None):
        if not album:
            return None
        artist = artist or self._hint(album) or self._player_artist(album) or ""
        return self._through(self.key_of(album, artist),
                             lambda: self._resolve_album(album, artist))

    def _player_artist(self, album):
        """Артист альбома — от плеера: в списках альбомов протокол артиста не
        передаёт, зато первый трек альбома его содержит. Точный артист резко
        снижает число ложных совпадений во внешних каталогах."""
        try:
            link = PLAYER.require()
            r = link.call(A_LIST_ITEMS, [("s", "2#1@[05]" + album), ("u", 0), ("u", 0)],
                          wait=5)
            if r and len(r) > 1 and r[1]:
                artist = dict(zip(SONG_FIELDS, r[1][0])).get("artist")
                if artist:
                    self.learn(album, artist)
                    return artist
        except Exception:
            pass                          # плеер недоступен — ищем как есть
        return None

    def get_song(self, name, artist=None):
        if not name:
            return None
        artist = artist or ""
        return self._through(self.key_of("\x02song:" + name, artist),
                             lambda: self._resolve_song(name, artist))

    def learn(self, album, artist):
        """Запоминаем «альбом → артист» из тегов играющих треков: списки альбомов
        протоколом передаются без артиста, а подсказка резко улучшает поиск."""
        if album and artist:
            with self.lock:
                self.hints.setdefault(" ".join(sorted(_norm_tokens(album))), artist)

    def save_player_cover(self, data, meta):
        """Обложка играющего трека от плеера — самый честный источник.

        Кладём её в кеш поверх прежней (в том числе найденной во внешнем
        каталоге), чтобы постепенно вся медиатека получила настоящие обложки.
        Ключи — альбом и отдельно трек: списки и карточки ищут по-разному.
        """
        if not COVERS_ON or not data or len(data) < 64:
            return
        if is_blank_cover(data):          # чёрная заглушка — не обложка
            return
        if not isinstance(meta, dict):
            return
        album = clean_text(meta.get("album"))
        artist = clean_text(meta.get("artist"))
        title = clean_text(meta.get("title"))
        keys = []
        if album:
            keys.append(self.key_of(album, artist))
            if artist:
                self.learn(album, artist)   # заодно уточняем поиск по альбому
        if title:
            keys.append(self.key_of("\x02song:" + title, artist))
        if not keys:
            return
        with self.lock:
            if all(self.mem.get(key) == data for key in keys):
                return                    # эта обложка уже в кеше
            for key in keys:
                self.honest.add(key)
                self.mem[key] = data
        for key in keys:
            self._write(key, data)

    # --- ключи и кеш
    @staticmethod
    def key_of(album, artist):
        a = " ".join(sorted(_norm_tokens(album)))
        r = " ".join(sorted(_norm_tokens(artist)))
        return hashlib.sha1((r + "\x1f" + a).encode("utf-8")).hexdigest()

    def _hint(self, album):
        with self.lock:
            return self.hints.get(" ".join(sorted(_norm_tokens(album))))

    def _through(self, key, resolve_fn):
        with self.lock:
            if key in self.mem:
                return self.mem[key]
            disk = self._disk(key)
            if disk == "miss":
                self.mem[key] = None
                return None
            if disk:
                data = self._read(disk)
                if data:
                    self.mem[key] = data
                    return data
                # пустой/чёрный файл — ищем заново и перезапишем настоящей
            ev = self.inflight.get(key)
            owner = ev is None
            if owner:
                ev = self.inflight[key] = threading.Event()
        if not owner:
            ev.wait(20)                   # наш запрос уже выполняется — ждём
            return self.mem.get(key)
        try:
            data = resolve_fn() or None
        except Exception as e:
            # сетевой сбой: промах НЕ кешируем, следующий запрос повторит попытку
            log("обложка не найдена:", e)
            with self.lock:
                self.mem[key] = None
                ev = self.inflight.pop(key)
            ev.set()
            return None
        with self.lock:
            if key in self.honest:       # пока искали, пришла обложка с плеера
                data = self.mem.get(key)
            else:
                self.mem[key] = data
            ev = self.inflight.pop(key)
        self._write(key, data)            # None → файл .miss: каталог не нашёл такой альбом
        ev.set()
        return data

    @staticmethod
    def _disk(key):
        for ext in (".jpg", ".png", ".webp"):
            p = COVERS_DIR / (key + ext)
            if p.exists():
                return p
        if (COVERS_DIR / (key + ".miss")).exists():
            return "miss"
        return None

    @staticmethod
    def _read(p):
        try:
            data = p.read_bytes()
            if len(data) <= 64 or is_blank_cover(data):
                return None
            return data
        except OSError:
            return None

    def _write(self, key, data):
        try:
            COVERS_DIR.mkdir(parents=True, exist_ok=True)
            if data:
                ext = (".png" if data[:4] == b"\x89PNG"
                       else ".webp" if data[:4] == b"RIFF" else ".jpg")
                tmp = COVERS_DIR / (key + ".part")
                tmp.write_bytes(data)
                tmp.replace(COVERS_DIR / (key + ext))
                for other in (".jpg", ".png", ".webp", ".miss"):
                    if other != ext:  # старый формат/промах больше не актуален
                        (COVERS_DIR / (key + other)).unlink(missing_ok=True)
            else:
                for ext in (".jpg", ".png", ".webp"):
                    (COVERS_DIR / (key + ext)).unlink(missing_ok=True)
                (COVERS_DIR / (key + ".miss")).touch()
        except OSError as e:
            log("кеш обложек не записан:", e)

    # --- источники
    def _resolve_album(self, album, artist):
        data = self._local_cover(album)
        if data:
            return data
        q = quote((artist + " " + album).strip())
        try:
            data = self._deezer(q, album, artist, "album")
        except Exception as e:
            log("Deezer недоступен:", e)
            data = None
        if data:
            return data
        return self._itunes(q, album, artist, "album")

    def _resolve_song(self, name, artist):
        data = self._local_cover(name)
        if data:
            return data
        q = quote((name + " " + (artist or "")).strip())
        try:
            data = self._deezer(q, name, artist, "track")
        except Exception as e:
            log("Deezer недоступен:", e)
            data = None
        if data:
            return data
        return self._itunes(q, name, artist, "song")

    def _http(self, url, timeout=TIMEOUT):
        with self.gap_lock:               # вежливый темп запросов
            wait = self.NICE_GAP - (time.time() - self._last_http)
            if wait > 0:
                time.sleep(wait)
            self._last_http = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (HiByWebRemote)"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()

    def _json(self, url):
        return json.loads(self._http(url).decode("utf-8", "replace"))

    @staticmethod
    def _pick(cands, want_artist, want_title):
        """cands: [(артист, название, url)] → url наиболее правдоподобного."""
        want_a, want_t = _norm_tokens(want_artist), _norm_tokens(want_title)
        both = title_only = None
        for a, t, url in cands:
            if not url:
                continue
            low_a, low_t = (a or "").lower(), (t or "").lower()
            ok_a = bool(want_a and (want_a & _norm_tokens(a) or " ".join(want_a) in low_a))
            ok_t = bool(want_t and (want_t & _norm_tokens(t) or " ".join(want_t) in low_t))
            if ok_a and ok_t:
                both = both or url
            if ok_t:
                title_only = title_only or url    # сборники: совпадение альбома важнее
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
        with self.lock:
            if self.dir_index is not None:
                return self.dir_index
            idx = {}
            if LOCAL_MUSIC_DIR and os.path.isdir(LOCAL_MUSIC_DIR):
                for root, dirs, _files in os.walk(LOCAL_MUSIC_DIR):
                    if os.path.relpath(root, LOCAL_MUSIC_DIR).count(os.sep) >= 3:
                        dirs[:] = []          # глубина 3 хватает: артист/альбом
                        continue
                    idx.setdefault(self._dir_key(os.path.basename(root)), root)
            self.dir_index = idx
            return idx

    def _local_cover(self, album):
        idx = self._local_index()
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

    def __init__(self):
        self.clients = set()
        self.lock = threading.Lock()

    def subscribe(self):
        q = queue.Queue(maxsize=50)
        with self.lock:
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
    max_volume на R1 — просто [100]."""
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
    """Метаданные приходят как [row], [[row]] или готовая строка полей —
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
    """

    def __init__(self, lead_ms=QUEUE_LEAD_MS, path=None):
        self.lock = threading.RLock()
        self.items = []
        self.pos = -1                # индекс текущего трека очереди, -1 — ещё не начинали
        self.owner = False           # очередь управляет переходами
        self.seq = 0
        self.version = 0             # меняется при любом изменении списка/курсора
        self.pending = None          # (uuid, время) — ждём, пока плеер переключится
        self.played_at = 0.0         # когда очередь сама включала трек
        self.lead_ms = lead_ms
        self.shuffle = False         # «вперемешку» реализуется самой очередью
        self.saved_order = None      # ids предстоящих треков в прежнем порядке
        self.path = Path(path) if path else None
        self.dirty = False           # есть несохранённые изменения (см. flush)
        self.awaiting_confirm = False  # после загрузки ждём подтверждения трека

    def _touch(self):
        self.version += 1
        self.dirty = True
        self.awaiting_confirm = False

    def flush(self):
        """Сохранить очередь, если она менялась. Пишет атомарно, вне lock."""
        if not self.path:
            return False
        with self.lock:
            if not self.dirty:
                self.dirty = False
                return False
            data = {
                "version": 1,
                "items": [dict(item) for item in self.items],
                "pos": self.pos,
                "owner": self.owner,
                "shuffle": self.shuffle,
                "saved_order": list(self.saved_order) if self.saved_order else None,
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
        shuffle = bool(raw.get("shuffle")) and len(items) > 0
        saved = raw.get("saved_order")
        saved = [int(x) for x in saved if isinstance(x, int)] if shuffle and isinstance(saved, list) else None
        with self.lock:
            self.items = items
            self.pos = pos
            self.owner = bool(raw.get("owner")) and bool(items)
            self.shuffle = shuffle
            self.saved_order = saved
            self.seq = max(self.seq, seq)
            self.version = max(_int_or_zero(raw.get("version")), 1) if items else 0
            self.dirty = False
            # owner=true восстановлен авансом: пока плеер не подтвердит свой
            # трек, очередь не имеет права перескакивать на следующий.
            self.awaiting_confirm = self.owner and bool(items)
        return bool(items)

    def snapshot(self):
        """Компактное состояние для общего /api/state: без списка треков."""
        with self.lock:
            return {"pos": self.pos, "owner": self.owner,
                    "count": len(self.items), "version": self.version,
                    "shuffle": self.shuffle}

    def full(self):
        """Полное состояние для страницы очереди и ответов /api/queue."""
        with self.lock:
            return {"items": [dict(item) for item in self.items],
                    "pos": self.pos, "owner": self.owner,
                    "count": len(self.items), "version": self.version,
                    "shuffle": self.shuffle}

    def _normalise(self, item):
        if not isinstance(item, dict):
            return None
        uuid = str(item.get("uuid") or item.get("track") or "").strip()
        if not uuid:                  # у CUE-трека uuid — это id внутри файла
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
                at = self.pos + 1 if self.pos >= 0 else 0
                self.items[at:at] = clean
                if not self.owner:   # «следующим» забирает ближайший переход
                    self.owner = True
            else:
                self.items.extend(clean)
            self._touch()
        return len(clean)

    def play_index(self, index):
        with self.lock:
            if not (0 <= index < len(self.items)):
                return None
            self.pos = index
            self.owner = True
            item = dict(self.items[index])
            self.pending = (item["uuid"], time.time() + 8)
            self._touch()
            return item

    def next_item(self):
        with self.lock:
            if not self.owner:
                return None
            if not self.items:
                self.owner = False
                self._touch()
                return None
            newpos = self.pos + 1 if self.pos >= 0 else 0
            if newpos >= len(self.items):   # очередь кончилась — дальше играет R1
                self.owner = False
                self._touch()
                return None
            self.pos = newpos
            item = dict(self.items[newpos])
            self.pending = (item["uuid"], time.time() + 8)
            self._touch()
            return item

    def prev_item(self):
        with self.lock:
            if not self.owner or not self.items:
                return None
            if self.pos == 0:              # ушли до очереди; next снова начнёт с первого
                self.pos = -1
                self._touch()
                return None
            if self.pos < 0:
                return None
            self.pos -= 1
            item = dict(self.items[self.pos])
            self.pending = (item["uuid"], time.time() + 8)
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
                del self.items[index]
                if index < self.pos:
                    self.pos -= 1
                elif index == self.pos:
                    self.pos = index - 1   # next пойдёт на следующий за удалённым
                if not self.items:
                    self.pos = -1
                    self.owner = False
                    self.pending = None
                self._touch()
                return True
            return False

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

    def clear(self):
        with self.lock:
            self.items = []
            self.pos = -1
            self.owner = False
            self.pending = None
            self._touch()

    def deactivate(self):
        """Пользователь запустил что-то своё — очередь больше не перехватывает."""
        with self.lock:
            if not self.owner:
                return False
            self.owner = False
            self.pending = None
            self._touch()
            return True

    def set_shuffle(self, on, keep_first=False):
        """Перемешать предстоящие треки, не трогая текущий и уже сыгранные.

        Случайный порядок хранится в самой очереди: тогда следующий трек,
        который показывает интерфейс, — это ровно тот, что включит мост.
        keep_first оставляет ближайший трек на месте (важно для «Следующим»).
        Выключение возвращает прежний порядок только предстоящих треков:
        сыгранная часть и текущий остаются на месте, поэтому при
        переключении режимов ничего не теряется и не повторяется.
        """
        on = bool(on)
        with self.lock:
            if on == self.shuffle:
                return False
            start = self.pos + 1 if self.pos >= 0 else 0
            if on:
                self.saved_order = [item["id"] for item in self.items[start:]]
                if keep_first and start < len(self.items):
                    start += 1
                tail = self.items[start:]
                random.shuffle(tail)
                self.items[start:] = tail
                self.shuffle = True
            else:
                if self.saved_order:
                    rank = {item_id: i
                            for i, item_id in enumerate(self.saved_order)}
                    tail = self.items[start:]
                    tail.sort(key=lambda item: rank.get(item["id"], len(rank)))
                    self.items[start:] = tail
                    self.saved_order = None
                self.shuffle = False
            self._touch()
            return True

    def note_uuid(self, uuid):
        """Плеер подтвердил трек.

        Свой переход очереди просто снимает ожидание. Если же трек сменил
        сам плеер (кнопкой), очередь подстраивает курсор, а на чужой трек
        реагирует отключением — чтобы не переигрывать уже сыгранное.
        """
        with self.lock:
            if self.pending:
                if uuid == self.pending[0]:
                    self.pending = None
                return
            if self.awaiting_confirm and uuid:
                self.awaiting_confirm = False
            if not self.owner or not uuid:
                return
            index = next((i for i, item in enumerate(self.items)
                          if item["uuid"] == uuid), None)
            if index is None:
                self.owner = False
                self._touch()
                return
            if index != self.pos:
                self.pos = index
                self._touch()

    def play_item(self, player, item):
        body = {key: item.get(key) for key in
                ("uri", "uuid", "dir", "file", "track") if item.get(key)}
        try:
            result = player.play(body, from_queue=True)
        except Exception as e:
            log("очередь: трек не запустился:", e)
            result = None
        ok = bool(result and result.get("ok"))
        if ok:
            with self.lock:
                self.played_at = time.time()
        else:
            with self.lock:
                self.owner = False
                self.pending = None
                self._touch()
        return ok

    def tick(self, player):
        """Вызывается из фонового потока: пора ли включить следующий трек."""
        with self.lock:
            if not self.owner or not self.items:
                return False
            pos = self.pos
            pending = self.pending
        snap = player.snapshot()
        if pending:
            if snap.get("uuid") == pending[0]:
                with self.lock:
                    if self.pending and self.pending[0] == pending[0]:
                        self.pending = None
                return False
            if time.time() < pending[1]:
                return False
            with self.lock:
                if self.pending and self.pending[0] == pending[0]:
                    self.pending = None
        if snap.get("play_state") != 1:
            return False
        with self.lock:
            if not self.owner or self.pos != pos:
                return False
            played_at = self.played_at
            awaiting = self.awaiting_confirm
            expected = (self.items[pos]["uuid"]
                        if 0 <= pos < len(self.items) else None)
        if awaiting and (not expected or snap.get("uuid") != expected):
            # После рестарта очередь ещё не подтвердила свой трек: не перескакиваем,
            # пока плеер играет что-то другое (note_uuid затем отпустит очередь).
            return False
        progress_at = snap.get("progress_at")
        if played_at and (not progress_at or progress_at <= played_at):
            return False               # прогресс ещё от прошлого трека
        meta = snap.get("meta") or {}
        duration = _int_or_zero(meta.get("duration"))
        progress = snap.get("progress")
        if duration <= 0 or not isinstance(progress, int):
            return False
        elapsed = max(0.0, time.time() - progress_at)
        remaining = duration - (progress + elapsed * 1000)
        if remaining > self.lead_ms:
            return False
        with self.lock:                # состояние могло измениться, пока считали
            if not self.owner or self.pos != pos:
                return False
        item = self.next_item()
        if item:
            self.play_item(player, item)
        return True


class Player:
    """Сессия с одним плеером: подключение, автопереподключение, кеш обложки."""

    def __init__(self, hub, default_host=None, auto_reconnect=True, verbose=False):
        self.hub = hub
        self.lock = threading.RLock()
        self.status_lock = threading.Lock()
        self.link = None
        self.host = default_host or None
        self.want_connected = bool(default_host)
        self.cover = None
        self.cover_uuid = None       # какому треку принадлежит self.cover
        self.fav_cache = None        # {"uuids": [...], "at": time}
        self.state = blank_state()
        self.auto_reconnect = auto_reconnect
        self.verbose = verbose
        threading.Thread(target=self._worker, daemon=True).start()

    def snapshot(self):
        with self.lock:
            s = dict(self.state)
        s["host"] = self.host
        s["queue"] = QUEUE.snapshot()
        return s

    def publish(self):
        self.hub.publish(self.snapshot())

    def current_cover(self):
        """Обложка только текущего трека.

        Плеер присылает новую картинку с задержкой, а старая ещё лежит в
        памяти. Отдавать её как обложку нового трека нельзя — иначе клиент
        показывает картинку прошлой песни.
        """
        with self.lock:
            if not self.cover or is_blank_cover(self.cover):
                return None
            if (self.cover_uuid is not None
                    and self.cover_uuid != self.state.get("uuid")):
                return None
            return self.cover

    def _update(self, **kw):
        with self.lock:
            self.state.update(kw)
        self.hub.publish(self.snapshot())

    # --- подключение
    def connect(self, host):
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
            self._drop_link()
        self._update(connected=False, connecting=False, error=None)

    def close(self):
        """Закрыть сокет, не отправляя A_DISCONNECT: музыка на плеере продолжается."""
        with self.lock:
            self.want_connected = False
            link, self.link = self.link, None
            if link:
                link.on_close = None
                try:
                    link.sock.close()
                except OSError:
                    pass

    def _drop_link(self):
        link, self.link = self.link, None
        if link:
            link.on_close = None
            threading.Thread(target=link.close, daemon=True).start()

    def _open(self):
        host = self.host
        if not host:
            return False
        sock = link = None
        self._update(connecting=True, error=None)
        name, _, port = host.partition(":")
        try:
            sock = socket.create_connection((name, int(port or WIFI_PORT)), timeout=4)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.settimeout(None)
            link = Link(sock, verbose=self.verbose)
            link.on_signal = self._on_signal
            link.on_close = lambda: self._on_close(link)
            link.handshake()
        except Exception as e:
            log("подключение к", host, "не удалось:", e)
            if link is not None:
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
        with self.lock:
            if self.host != host:          # пока коннектились, попросили другой хост
                link.close()
                return False
            self.link = link
            self.cover = None
            self.cover_uuid = None
            self.fav_cache = None
            self.state = blank_state()
            self.state["host"] = host
        log("подключено:", host)
        self._update(connected=True, connecting=False)
        threading.Thread(target=self._initial_sync, args=(link,), daemon=True).start()
        return True

    def _initial_sync(self, link):
        dev = {}
        for key, act in DEV_INFO_ACTIONS:
            try:
                r = link.call(act)
                val = dev_value(key, r)
                if val is not _MISSING:
                    dev[key] = val
            except Exception as e:
                log("инфо об устройстве", key, "не получено:", e)
        self._update(device=dev)
        try:                                # крупные обложки: 720×720
            link.call(A_SET_COVER_SIZE, [("q", 720), ("q", 720)], wait=2.0)
        except Exception as e:
            log("размер обложки не задан:", e)
        self.request_status(link, cover=True)

    def _read_status(self, link, cover=False):
        """Собрать состояние из ответов на GET-запросы.

        Прошивка R1 отвечает значением прямо в RETURN, а не только сигналом,
        поэтому нельзя полагаться на одни сигналы: после подключения они
        приходят не для всех полей.
        """
        changes = {}
        for key, act in (("play_state", A_PLAY_STATE), ("play_mode", A_PLAY_MODE),
                         ("progress", A_PROGRESS), ("volume", A_VOLUME),
                         ("playlist", A_PLAYLIST_NAME), ("uuid", A_PLAY_UUID),
                         ("meta", A_META_INFO)):
            try:
                vals, _sig = link.call(act, wait=2.0, with_sig=True)
            except TimeoutError as e:
                log("статус", key, "не получен:", e)
                continue
            except (ConnectionError, OSError):
                break                   # соединение закрыли — молча выходим
            if key in ("play_state", "play_mode"):
                v = _last_int(vals)
                valid = (1, 2, 3) if key == "play_state" else (1, 2, 3, 4)
                if v is not _MISSING and v in valid:
                    changes[key] = v
            elif key in ("progress", "volume"):
                v = _last_int(vals)
                if v is _MISSING or v < 0:
                    continue
                # [0] — это ack от старых прошивок/mock; не затираем сигнал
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
        if cover:
            try:
                vals, _sig = link.call(A_COVER, wait=4.0, with_sig=True)
            except TimeoutError as e:
                log("обложка не получена:", e)
            except (ConnectionError, OSError):
                pass
            else:
                data = next((v for v in reversed(vals)
                             if isinstance(v, (bytes, bytearray)) and v), None)
                if data:
                    changes["_cover"] = bytes(data)
        return changes

    def request_status(self, link=None, cover=False):
        link = link or self.link
        if not link:
            return
        with self.status_lock:
            changes = self._read_status(link, cover)
            if not changes:
                return
            if "progress" in changes:
                changes["progress_at"] = time.time()
            art = changes.pop("_cover", None)
            if is_blank_cover(art):      # заглушка вместо обложки
                art = None
            with self.lock:
                if self.link is not link:   # за время запроса переподключились
                    return
                self.state.update(changes)
                if art:
                    self.cover = art
                    self.cover_uuid = self.state.get("uuid")
                    self.state["cover_version"] += 1
            meta = changes.get("meta")
            if isinstance(meta, dict):
                COVERSTORE.learn(meta.get("album"), meta.get("artist"))
            if art:
                with self.lock:
                    state_meta = dict(self.state.get("meta") or {})
                COVERSTORE.save_player_cover(art, state_meta)
            if "uuid" in changes:
                QUEUE.note_uuid(changes["uuid"])
        self.hub.publish(self.snapshot())

    def _on_close(self, link):
        with self.lock:
            if self.link is not link:
                return
            self.link = None
        log("соединение с", self.host, "закрыто")
        self._update(connected=False, connecting=False,
                     error="плеер закрыл соединение")

    def _on_signal(self, action, vals):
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
            QUEUE.note_uuid(v)
            with self.lock:
                changed = v != self.state.get("uuid")
            if changed:
                # Обложка прошлого трека остаётся в памяти до прихода новой.
                # Меняем версию сразу: /api/cover перестанет её отдавать
                # (cover_uuid уже не совпадает), а клиент перезапросит картинку.
                with self.lock:
                    ver = self.state["cover_version"] + 1
                self._update(uuid=v, cover_version=ver)
                self._request_async(cover=True)   # не блокируем поток приёма
        elif action == A_META_INFO:
            meta = _pick_meta(vals)
            if meta is _MISSING:
                return
            self._update(meta=meta)
            COVERSTORE.learn(meta.get("album"), meta.get("artist"))
        elif action == A_COVER:
            data = next((x for x in reversed(vals)
                         if isinstance(x, (bytes, bytearray)) and x), None)
            if data and not is_blank_cover(data):
                with self.lock:
                    self.cover = bytes(data)
                    self.cover_uuid = self.state.get("uuid")
                    ver = self.state["cover_version"] + 1
                    meta = dict(self.state.get("meta") or {})
                self._update(cover_version=ver)
                # Прошивка присылает обложку сигналом, а не в RETURN: к этому
                # моменту метаданные уже текущего трека, так что кладём её в
                # кеш сразу — иначе честная обложка с плеера не сохранится.
                COVERSTORE.save_player_cover(self.cover, meta)
        elif action == A_PLAY_ERROR:
            self._update(play_error=v)
        elif action == A_RESET_DATA:
            self._request_async(cover=True)
        elif self.verbose:
            log("сигнал", hex(action), vals)

    def _request_async(self, cover=False):
        link = self.link
        if link:
            threading.Thread(target=self.request_status, args=(link, cover),
                             daemon=True).start()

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
                    self.request_status(link)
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

    def release_queue_shuffle(self):
        """Очередь отпустила переходы — вернуть плееру «вперемешку».

        Пока очередь играет вперемешку, R1 держится в режиме «подряд»:
        иначе он сам выбирает следующий трек и следующий в интерфейсе
        не совпадает с тем, что реально заиграет.
        """
        if QUEUE.owner or not QUEUE.shuffle:
            return
        QUEUE.set_shuffle(False)
        self.set_device_mode(4)

    def control(self, cmd, value=None):
        link = self.require()
        if cmd == "toggle":
            cmd = "pause" if self.state.get("play_state") == 1 else "play"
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
            self.publish()             # очередь могла только что закончиться
            self.release_queue_shuffle()
            r = link.call(A_NEXT)
        elif cmd == "prev":
            item = QUEUE.prev_item()
            if item:
                if self.play_item(item):
                    return {"ok": True, "code": 0, "queue": True}
                return {"ok": False, "code": -1, "queue": True}
            self.publish()
            self.release_queue_shuffle()
            r = link.call(A_PREV)
        elif cmd == "volume":
            r = link.call(A_SET_VOLUME, [("y", int(value))])
            self._update(volume=int(value))
        elif cmd == "seek":
            r = link.call(A_SET_PROGRESS, [("u", int(value))])
            self._update(progress=int(value), progress_at=time.time())
        elif cmd == "mode":
            value = int(value)
            if value == 4 and QUEUE.owner:
                # «Вперемешку» делает сама очередь: она уже перемешала список,
                # а R1 в режиме «подряд» играет ровно показанный трек.
                QUEUE.set_shuffle(True)
                self.set_device_mode(1)
                return {"ok": True, "code": 0, "queue": True}
            if value != 4:
                QUEUE.set_shuffle(False)
            r = link.call(A_SET_PLAY_MODE, [("y", value)])
            if r[0] >= 0:
                self._update(play_mode=value)
        elif cmd == "refresh":
            self.request_status(link, cover=True)
            return {"ok": True}
        else:
            raise ValueError("неизвестная команда %r" % cmd)
        if cmd in ("play", "pause", "stop") and r[0] >= 0:
            self._update(play_state={"play": 1, "pause": 2, "stop": 3}[cmd])
        if cmd in ("next", "prev"):
            # трек сменится не мгновенно: обновим состояние чуть позже
            threading.Timer(0.6, self.request_status, args=(link, True)).start()
        return {"ok": r[0] >= 0, "code": r[0]}

    def play_item(self, item):
        """Включить конкретный трек очереди и разослать состояние."""
        ok = QUEUE.play_item(self, item)
        self.publish()
        return ok

    def play(self, body, from_queue=False):
        if not from_queue and QUEUE.deactivate():
            self.publish()
            self.release_queue_shuffle()
        link = self.require()
        if body.get("track"):
            r = link.play_track_uuid(uri_folder(body["dir"]), body["file"], body["track"])
        elif body.get("uuid"):
            r = link.play_uuid(body["uri"], body["uuid"])
        else:
            index = int(body.get("index") or 0)
            items = link.list_page(body["uri"], index, index)
            if not items:
                raise RuntimeError("список пуст или недоступен")
            r = link.play_uuid(body["uri"], items[0]["uuid"])
        self.request_status(link, cover=True)
        return {"ok": r[0] >= 0, "code": r[0]}

    # --- избранное: штатный плейлист плеера 1#1@[08]
    def favourites(self, force=False):
        """UUID всех треков в «Избранном» плеера (короткий кеш)."""
        link = self.require()
        with self.lock:
            cache = self.fav_cache
            if not force and cache and time.time() - cache["at"] < 15:
                return list(cache["uuids"])
        size = link.list_size(URI_FAVOURITES)
        uuids = []
        start = 0
        while start < max(size, 0):
            page = link.list_page(URI_FAVOURITES, start, min(start + 29, size - 1))
            uuids += [it["uuid"] for it in page if it.get("uuid")]
            start += 30
        with self.lock:
            self.fav_cache = {"uuids": uuids, "at": time.time()}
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
        with self.lock:
            cache = self.fav_cache
            uuids = list(cache["uuids"]) if cache else None
            if ok and uuids is not None:
                if value and uuid not in uuids:
                    uuids.append(uuid)
                elif not value:
                    uuids = [u for u in uuids if u != uuid]
                self.fav_cache = {"uuids": uuids, "at": time.time()}
            elif ok:
                self.fav_cache = None
        if ok:
            threading.Timer(1.0, self._sync_favourites).start()
        return {"ok": ok, "code": r[0] if r else -1,
                "uuids": self.favourites()}

    def _sync_favourites(self):
        try:
            self.favourites(force=True)
        except Exception as e:
            log("избранное не обновилось:", e)


# ---------------------------------------------------------------------- HTTP
STATIC = Path(os.environ.get("HIBY_STATIC") or str(Path(__file__).resolve().parent))
WEB_PORT = int(os.environ.get("WEB_PORT", "8080"))
WEB_BIND = os.environ.get("WEB_BIND", "0.0.0.0")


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


def _queue_worker():
    """Небольшой запас до конца трека: заранее включаем следующий из очереди."""
    while True:
        time.sleep(0.15)
        try:
            QUEUE.flush()                 # очередь должна пережить закрытие окна
            if QUEUE.owner and PLAYER.link:
                if (PLAYER.state.get("play_mode") == 4
                        and not QUEUE.shuffle):
                    # очередь включилась при активном «вперемешку»: первый
                    # трек оставляем как есть, остальные перемешиваем сами
                    QUEUE.set_shuffle(True, keep_first=True)
                    PLAYER.set_device_mode(1)
                if QUEUE.tick(PLAYER):
                    PLAYER.publish()
                PLAYER.release_queue_shuffle()   # очередь могла только что кончиться
        except Exception as e:
            log("очередь:", e)


threading.Thread(target=_queue_worker, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "HiByWebRemote/1.0"

    def log_message(self, fmt, *args):
        if VERBOSE:
            log("http", fmt % args)

    # --- помощники
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        headers = {"Cache-Control": "no-store"}
        headers.update(extra or {})
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _route(self, routes):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
        fn = routes.get(u.path)
        if not fn:
            return self._send(404, {"error": "not found"})
        try:
            fn(q)
        except (RuntimeError, ValueError, KeyError, TimeoutError,
                ConnectionError, OSError) as e:
            code = 400 if isinstance(e, (ValueError, KeyError)) else 502
            self._send(code, {"error": str(e)})

    # --- GET
    def do_GET(self):
        self._route({
            "/": lambda q: self._static("index.html"),
            "/index.html": lambda q: self._static("index.html"),
            "/api/state": lambda q: self._send(200, PLAYER.snapshot()),
            "/api/devices": lambda q: self._send(200, {"devices": DISCO.list(),
                                                       "errors": DISCO.errors}),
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
            self._send(200, (STATIC / name).read_bytes(), "text/html; charset=utf-8")
        except OSError:
            self._send(404, {"error": "index.html не найден рядом с server.py"})

    def _cover(self, q):
        img = PLAYER.current_cover()
        if not img:
            return self._send(404, {"error": "no cover"})
        ctype = "image/png" if img[:4] == b"\x89PNG" else "image/jpeg"
        self._send(200, bytes(img), ctype)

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
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        sub = HUB.subscribe()
        try:
            first = json.dumps(PLAYER.snapshot(), ensure_ascii=False)
            self.wfile.write(("event: state\ndata: %s\n\n" % first).encode("utf-8"))
            self.wfile.flush()
            while True:
                try:
                    data = sub.get(timeout=15)
                except queue.Empty:
                    data = None
                if data is not None:
                    self.wfile.write(("event: state\ndata: %s\n\n" % data).encode("utf-8"))
                else:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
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
        self._route({
            "/api/connect": self._connect,
            "/api/disconnect": lambda q: (PLAYER.disconnect(), self._send(200, {"ok": True})),
            "/api/control": self._control,
            "/api/play": self._play,
            "/api/favorite": self._favorite,
            "/api/queue": self._queue,
        })

    def _connect(self, q):
        host = (self._json_body().get("host") or "").strip()
        if not host:
            raise ValueError("нужен host")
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
        if action == "add":
            added = QUEUE.add(b.get("items") or [], str(b.get("position") or "end"))
        elif action == "add_list":
            added = QUEUE.add(queue_items_from_uri(b.get("uri")),
                              str(b.get("position") or "end"))
        elif action == "add_random":
            added = QUEUE.add(random_queue_items(b.get("uri")),
                              str(b.get("position") or "end"))
        elif action == "play":
            item = QUEUE.play_index(int(b.get("index") or 0))
            if PLAYER.snapshot().get("play_mode") == 4:
                QUEUE.set_shuffle(True)   # текущий уже выбран, дальше — вперемешку
                PLAYER.set_device_mode(1)
            if item:
                added = 1 if PLAYER.play_item(item) else 0
        elif action == "remove":
            QUEUE.remove(b.get("id"))
        elif action == "move":
            QUEUE.move(b.get("id"), b.get("to"))
        elif action == "clear":
            QUEUE.clear()
        elif action == "deactivate":
            QUEUE.deactivate()
        else:
            raise ValueError("неизвестное действие очереди %r" % action)
        PLAYER.release_queue_shuffle()
        PLAYER.publish()
        self._send(200, {"ok": True, "added": added, "queue": QUEUE.full()})


def make_server(port=None, bind=None):
    srv = ThreadingHTTPServer((WEB_BIND if bind is None else bind,
                               WEB_PORT if port is None else port), Handler)
    srv.daemon_threads = True
    return srv


def main():
    srv = make_server()
    log("HiByLink Web Remote: http://%s:%d%s" %
        (WEB_BIND, WEB_PORT, " (плеер %s)" % DEFAULT_HOST if DEFAULT_HOST else ""))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
