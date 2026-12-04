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
  GET  /api/list?uri=&start=&count=[&size=]   страница списка медиатеки
  GET  /api/meta?uri=&uuid=   полные теги трека
  GET  /api/tracks?dir=&file= вложенные треки CUE/ISO
  POST /api/connect    {"host": "ip[:порт]"}
  POST /api/disconnect {}
  POST /api/control    {"cmd": "...", "value": N}  play|pause|toggle|stop|
                           next|prev|volume|seek|mode|refresh
  POST /api/play       {"uri","uuid"} | {"uri","index"} | {"dir","file","track"}
"""
import json
import os
import queue
import socket
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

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
            return rows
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
            slot.append(args)
            _ev.set()
        elif m.type == MSG_SIGNAL and args and self.on_signal:
            action = args[0]
            self.on_signal(action, args[1:])

    def call(self, action_id, args=(), wait=3.0):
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
        return slot[0]              # [error_code, выходы...]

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


class Player:
    """Сессия с одним плеером: подключение, автопереподключение, кеш обложки."""

    def __init__(self, hub, default_host=None, auto_reconnect=True, verbose=False):
        self.hub = hub
        self.lock = threading.RLock()
        self.link = None
        self.host = default_host or None
        self.want_connected = bool(default_host)
        self.cover = None
        self.state = blank_state()
        self.auto_reconnect = auto_reconnect
        self.verbose = verbose
        threading.Thread(target=self._worker, daemon=True).start()

    def snapshot(self):
        with self.lock:
            s = dict(self.state)
        s["host"] = self.host
        return s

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
        return self._open()

    def disconnect(self):
        with self.lock:
            self.want_connected = False
            self._drop_link()
        self._update(connected=False, connecting=False, error=None)

    def _drop_link(self):
        link, self.link = self.link, None
        if link:
            link.on_close = None
            threading.Thread(target=link.close, daemon=True).start()

    def _open(self):
        host = self.host
        if not host:
            return False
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
            self._update(connected=False, connecting=False,
                         error="%s: %s" % (host, e))
            return False
        with self.lock:
            if self.host != host:          # пока коннектились, попросили другой хост
                link.close()
                return False
            self.link = link
            self.cover = None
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
                if r and r[0] >= 0 and len(r) > 1:
                    dev[key] = r[1]
            except Exception as e:
                log("инфо об устройстве", key, "не получено:", e)
        self._update(device=dev)
        try:                                # крупные обложки: 720×720
            link.call(A_SET_COVER_SIZE, [("q", 720), ("q", 720)], wait=0)
        except OSError:
            pass
        self.request_status(link, cover=True)

    def request_status(self, link=None, cover=False):
        link = link or self.link
        if not link:
            return
        actions = [A_PLAY_STATE, A_PLAY_MODE, A_PROGRESS, A_VOLUME,
                   A_PLAYLIST_NAME, A_PLAY_UUID, A_META_INFO]
        if cover:
            actions.append(A_COVER)
        try:
            for a in actions:               # GET возвращает только ack, значение — сигналом
                link.call(a, wait=0)
        except OSError as e:
            log("запрос статуса не удался:", e)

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
            self._update(play_state=v)
        elif action == A_PLAY_MODE:
            self._update(play_mode=v)
        elif action == A_VOLUME:
            self._update(volume=v)
        elif action == A_PROGRESS:
            self._update(progress=v, progress_at=time.time())
        elif action == A_PLAYLIST_NAME:
            self._update(playlist=v)
        elif action == A_PLAY_UUID:
            changed = v != self.state.get("uuid")
            self._update(uuid=v)
            if changed and self.link:       # новый трек: обновить теги и обложку
                for a in (A_META_INFO, A_COVER, A_PROGRESS):
                    try:
                        self.link.call(a, wait=0)
                    except OSError:
                        pass
        elif action == A_META_INFO:
            meta = None
            if isinstance(v, list) and v and not isinstance(v[0], dict):
                meta = dict(zip(META_FIELDS, v[0]))
            elif isinstance(v, list) and v:
                meta = v[0]
            self._update(meta=meta)
        elif action == A_COVER:
            with self.lock:
                self.cover = v if isinstance(v, (bytes, bytearray)) and v else None
                ver = self.state["cover_version"] + 1
            self._update(cover_version=ver)
        elif action == A_PLAY_ERROR:
            self._update(play_error=v)
        elif action == A_RESET_DATA:
            self.request_status(cover=True)
        elif self.verbose:
            log("сигнал", hex(action), vals)

    def _worker(self):
        """Переподключение при обрыве; страховочный опрос прогресса и статуса."""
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
            r = link.call(A_NEXT)
        elif cmd == "prev":
            r = link.call(A_PREV)
        elif cmd == "volume":
            r = link.call(A_SET_VOLUME, [("y", int(value))])
            self._update(volume=int(value))
        elif cmd == "seek":
            r = link.call(A_SET_PROGRESS, [("u", int(value))])
            self._update(progress=int(value), progress_at=time.time())
        elif cmd == "mode":
            r = link.call(A_SET_PLAY_MODE, [("y", int(value))])
        elif cmd == "refresh":
            self.request_status(link, cover=True)
            return {"ok": True}
        else:
            raise ValueError("неизвестная команда %r" % cmd)
        # некоторые плееры сами не пушат сигнал после команды — переспросим
        for a in (A_PLAY_STATE, A_PLAY_MODE, A_VOLUME):
            link.call(a, wait=0)
        return {"ok": r[0] >= 0, "code": r[0]}

    def play(self, body):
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


# ---------------------------------------------------------------------- HTTP
STATIC = Path(__file__).resolve().parent
WEB_PORT = int(os.environ.get("WEB_PORT", "8080"))
WEB_BIND = os.environ.get("WEB_BIND", "0.0.0.0")
DEFAULT_HOST = os.environ.get("HIBY_HOST", "").strip()
AUTO_RECONNECT = os.environ.get("HIBY_AUTO_RECONNECT", "1") != "0"
DISCOVERY_ON = os.environ.get("HIBY_DISCOVERY", "1") != "0"
VERBOSE = os.environ.get("HIBY_VERBOSE", "0") == "1"

HUB = Hub()
PLAYER = Player(HUB, default_host=DEFAULT_HOST or None,
                auto_reconnect=AUTO_RECONNECT, verbose=VERBOSE)
DISCO = Discovery(enabled=DISCOVERY_ON)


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
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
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
            "/api/list": self._list,
            "/api/meta": self._meta,
            "/api/tracks": self._tracks,
        })

    def _static(self, name):
        try:
            self._send(200, (STATIC / name).read_bytes(), "text/html; charset=utf-8")
        except OSError:
            self._send(404, {"error": "index.html не найден рядом с server.py"})

    def _cover(self, q):
        img = PLAYER.cover
        if not img:
            return self._send(404, {"error": "no cover"})
        ctype = "image/png" if img[:4] == b"\x89PNG" else "image/jpeg"
        self._send(200, bytes(img), ctype)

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

    # --- POST
    def do_POST(self):
        self._route({
            "/api/connect": self._connect,
            "/api/disconnect": lambda q: (PLAYER.disconnect(), self._send(200, {"ok": True})),
            "/api/control": self._control,
            "/api/play": self._play,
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


def main():
    srv = ThreadingHTTPServer((WEB_BIND, WEB_PORT), Handler)
    srv.daemon_threads = True
    log("HiByLink Web Remote: http://%s:%d%s" %
        (WEB_BIND, WEB_PORT, " (плеер %s)" % DEFAULT_HOST if DEFAULT_HOST else ""))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
