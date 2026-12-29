#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Фиктивный HiByLink-плеер - для проверки веб-пульта без реального устройства.

python mock_player.py            # слушает 127.0.0.1:44001 (MOCK_PORT, MOCK_BIND)
python mock_player.py 45001

Поддерживает: Connect, GET-запросы статуса (значения приходят сигналами),
SetPlayState/Mode/Volume/Progress, PlayUuid, prev/next, списки медиатеки
(альбомы/артисты/жанры/плейлисты/избранное/недавнее/очередь/файлы), поиск,
CUE-треки, пуш прогресса каждые 800 мс. Библиотека: 4 альбома (включая
кириллицу), 2 плейлиста, файловый раздел с CUE.
"""
import base64
import os
import socket
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("HIBY_DISCOVERY", "0")   # импорт server.py не должен поднимать UDP-слушатели
# импорт server.py создаёт PLAYER и иначе полез бы к реальному R1 из config.json
os.environ.setdefault("HIBY_HOST", "127.0.0.1:1")
from server import (FrameReader, Message, decode_args, encode_args, frames_for,  # noqa: E402
                    aid, SVC_SDP, SVC_DEV_INFO, SVC_MEDIA_INFO, SVC_MEDIA_CTRL,
                    SVC_MEDIA_LIST, MSG_CALL, MSG_RETURN, MSG_SIGNAL)

COVER_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAYEBAUEBAYFBQUGBgYHCQ4JCQgICRINDQoOFRIWFhUSFBQXGiEcFxgfGRQUHScdHyIjJSUlFhwpLCgkKyEkJST/2wBDAQYGBgkICREJCREkGBQYJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCQkJCT/wAARCABgAGADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDg/Lo8urXl+1L5dfb858pyFXy6Xyqs+VS+UaamVyFby6PLq15VL5ftVKY+Qq+XS+VVny/al8v2p84+Qq+XS+VVny6XyqfOVyFby6PLq15ftS+VVc4+Qd5dL5VWfLpfLrzecvkKvl0vlVZ8ul8umplchW8ujyqteXS+XVKY+Qq+X7UvlVZ8ul8unzj5Ct5dHlVa8ujy6fOVyFby/al8v2qz5dL5dVzj5B/lUeX7VZ8ul8uvN5y+QreVR5ftVry6XyqamPkKvlUvl+1WfLpfLpqZXIVvKo8v2q15dHlU+cfIVvKpfL9qs+XS+VVc5XIVfKpfL9qs+XS+XT5x8g/yqXy6s+WPSjyq83nL5Ct5VL5Z9Ks+XS+VTUx8hV8ql8v2q15dHlVSmVyFbyqXy6s+X7UeVT5x8hW8ql8v2qz5ftS+VT5x8hW8v2pfKqz5dHlVXOVyD/LpfLqz5XtS+V7V5vOXyFXyqXy6teX7UeX7U1MfIVvLpfLqz5VHl+1NTK5Ct5dL5dWfK9qXyvanzj5Cr5dL5dWvKo8uq5x8hW8ul8urPlUvl+1PnK5B3l0vl1Z8ql8s+lebzl8hV8ul8urXlUeXTUx8hW8ul8qrPlUvln0qlMrkKvl0vlVZ8ql8s+lPnHyFby6PKq15VL5dPnHyFXy6Xyqs+X7UvlGq5x8h/9k=")

# ------------------------------------------------------------------ библиотека
SONGS_SIG = "sssuuyy"     # name, artist, uuid, index, sample_rate, quality, sample_bits
LISTS_SIG = "ssuu"        # name, uuid, index, data
TRACKS_SIG = "ssq"        # name, uuid, number
META_SIG = "sssssssuuuuqyyy"

_uid = [0]


def song(name, artist, album, dur, sr, bits, kbps, genre, year):
    _uid[0] += 1
    return {"name": name, "artist": artist, "album": album, "uuid": "u%d" % _uid[0],
            "dur": dur, "sr": sr, "bits": bits, "kbps": kbps, "genre": genre,
            "year": year, "path": "/storage/sd_0/Music/%s/%s.flac" % (album, name)}


LIBRARY = [
    song("So What", "Miles Davis", "Kind of Blue", 542000, 44100, 16, 912, "Jazz", "1959"),
    song("Freddie Freeloader", "Miles Davis", "Kind of Blue", 589000, 44100, 16, 928, "Jazz", "1959"),
    song("Blue in Green", "Miles Davis", "Kind of Blue", 337000, 44100, 16, 901, "Jazz", "1959"),
    song("All Blues", "Miles Davis", "Kind of Blue", 693000, 44100, 16, 934, "Jazz", "1959"),
    song("Flamenco Sketches", "Miles Davis", "Kind of Blue", 566000, 44100, 16, 907, "Jazz", "1959"),
    song("Дальше действовать будем мы", "Кино", "Ночной рейс", 264000, 44100, 16, 878, "Rock", "1986"),
    song("Спокойная ночь", "Кино", "Ночной рейс", 372000, 44100, 16, 861, "Rock", "1986"),
    song("Do I Wanna Know?", "Arctic Monkeys", "AM", 272000, 44100, 24, 1101, "Rock", "2013"),
    song("R U Mine?", "Arctic Monkeys", "AM", 202000, 44100, 24, 1082, "Rock", "2013"),
    song("Get Lucky", "Daft Punk", "Random Access Memories", 368000, 96000, 24, 2244, "Электроника", "2013"),
    song("Instant Crush", "Daft Punk", "Random Access Memories", 337000, 96000, 24, 2210, "Электроника", "2013"),
]
BY_UUID = {s["uuid"]: s for s in LIBRARY}

PLAYLISTS = {"Для вечера": ["u1", "u2", "u6"], "Утро": ["u8", "u10"]}
FAVOURITES = ["u1", "u10"]
RECENT = ["u10", "u6"]

# «Файловая система»: путь → список (имя, это_каталог). Пути как у R1:
# диск «a», вложенная папка «a\Джаз».
FS = {
    "a": [("Джаз", True), ("Blue Train.flac", False), ("Live at the Village.cue", False)],
    "a\\Джаз": [("Chet Baker Sings.flac", False), ("Kind of Blue.flac", False)],
}
CUE_TRACKS = [("Live at the Village Pt. 1", "cue_t1", 1), ("Live at the Village Pt. 2", "cue_t2", 2)]


def songs_rows(songs):
    return [[s["name"], s["artist"], s["uuid"], i + 1, s["sr"], 0, s["bits"]]
            for i, s in enumerate(songs)]


def lists_rows(entries, data_of):
    rows = []
    for i, e in enumerate(entries):
        name, uuid = (e, e) if isinstance(e, str) else e
        rows.append([name, uuid, i + 1, data_of(name, uuid)])
    return rows


def albums_entries():
    seen, out = [], []
    for s in LIBRARY:
        if s["album"] not in seen:
            seen.append(s["album"])
            out.append(s["album"])
    return out


def artist_entries():
    seen, out = [], []
    for s in LIBRARY:
        if s["artist"] not in seen:
            seen.append(s["artist"])
            out.append(s["artist"])
    return out


def genre_entries():
    seen, out = [], []
    for s in LIBRARY:
        g = s["genre"]
        if g and g not in seen:
            seen.append(g)
            out.append(g)
    return out


def resolve(uri):
    """uri → ("songs"|"lists", rows) либо None."""
    if len(uri) < 8:
        return None
    depth, kind, cat = int(uri[0]), int(uri[2]), uri[5:7]
    name = uri[8:]
    if cat == "03" and kind == 0 and depth == 3:                    # альбомы артиста
        return "lists", lists_rows(albums_entries()[:2], lambda n, u: 3)
    if cat == "04" and kind == 0 and depth == 3:                    # альбомы жанра
        return "lists", lists_rows(albums_entries()[-2:], lambda n, u: 2)
    if cat == "05" and kind == 0:                                   # все альбомы
        return "lists", lists_rows(albums_entries(),
                                   lambda n, u: sum(1 for s in LIBRARY if s["album"] == n))
    if cat == "05" and kind == 1:                                   # песни альбома
        return "songs", songs_rows([s for s in LIBRARY if s["album"] == name])
    if cat == "03" and kind == 0:                                   # все артисты
        return "lists", lists_rows(artist_entries(),
                                   lambda n, u: sum(1 for s in LIBRARY if s["artist"] == n))
    if cat == "03" and kind == 1:                                   # все песни артиста
        return "songs", songs_rows([s for s in LIBRARY if s["artist"] == name])
    if cat == "04" and kind == 0:                                   # все жанры
        return "lists", lists_rows(
            genre_entries(),
            lambda n, u: sum(1 for s in LIBRARY if s["genre"].lower() == n.lower()))
    if cat == "04" and kind == 1:                                   # песни жанра
        return "songs", songs_rows([s for s in LIBRARY if s["genre"].lower() == name.lower()])
    if cat == "02" and kind == 0:                                   # плейлисты
        return "lists", lists_rows(list(PLAYLISTS), lambda n, u: len(PLAYLISTS.get(n, [])))
    if cat == "02" and kind == 1:                                   # плейлист
        return "songs", songs_rows([BY_UUID[u] for u in PLAYLISTS.get(name, []) if u in BY_UUID])
    if cat == "01" and kind == 1:                                   # все песни
        return "songs", songs_rows(LIBRARY)
    if cat == "00" and kind == 1:                                   # очередь
        return "songs", songs_rows([BY_UUID[u] for u in MOCK.queue_songs if u in BY_UUID])
    if cat == "08" and kind == 1:                                   # избранное
        return "songs", songs_rows([BY_UUID[u] for u in FAVOURITES if u in BY_UUID])
    if cat == "09" and kind == 1:                                   # недавно игравшие
        return "songs", songs_rows([BY_UUID[u] for u in RECENT if u in BY_UUID])
    if cat == "06":                                                 # файлы
        if name == "\\":                                            # корень: накопители
            return "lists", [["a", "32-8", 1, 0], ["b", "8-2", 2, 0]]
        key = name.lstrip("\\").rstrip("\\").replace("/", "\\")
        entries = FS.get(key, [])
        rows = [[n, key + "/" + n, i + 1, 0 if d else 80]
                for i, (n, d) in enumerate(entries)]
        return "lists", rows
    if cat == "07":                                                 # поиск
        if "@" in name:
            query, sub = name.split("@[", 1)
            sub = sub.rstrip("]")
        else:
            query, sub = name, "01"
        q = query.lower()
        if sub == "01" or kind == 1:
            return "songs", songs_rows([s for s in LIBRARY
                                        if q in s["name"].lower() or q in s["artist"].lower()
                                        or q in s["album"].lower()])
        if sub == "05":
            return "lists", lists_rows([a for a in albums_entries() if q in a.lower()],
                                       lambda n, u: 3)
        if sub == "03":
            return "lists", lists_rows([a for a in artist_entries() if q in a.lower()],
                                       lambda n, u: 4)
        if sub == "04":
            return "lists", lists_rows([g for g in genre_entries() if q in g.lower()],
                                       lambda n, u: sum(1 for s in LIBRARY
                                                        if s["genre"].lower() == n.lower()))
    return None


def meta_row(s):
    size = s["dur"] // 1000 * s["kbps"] * 1000 // 8     # байты: секунды × кбит/с
    return [s["name"], s["artist"], s["album"], s["year"], s["genre"], s["path"], "",
            s["dur"], size, s["kbps"], s["sr"], 9, s["bits"], 2, 0]


def pack_struct_rows(sig, rows):
    """u32 count + строки структуры без выравнивания (счётчик включён)."""
    out = struct.pack("<I", len(rows))
    for row in rows:
        out += encode_args(list(zip(sig, row)))[1]
    return out


def frag(sig_t, value):
    s, b = encode_args([(sig_t, value)])
    return s, b


def rows_frag(sig, rows):
    return "a(%s)" % sig, pack_struct_rows(sig, rows)


# -------------------------------------------------------------------- сервер
class MockPlayer:
    def __init__(self):
        self.lock = threading.Lock()
        self.conns = []
        self.play_state = 2          # пауза
        self.play_mode = 2
        self.volume = 30
        self.max_volume = 100
        self.progress = 0
        self.playlist_uri = ""
        self.current = None          # uuid текущего трека
        self.queue_songs = []
        self.msg_id = 11
        self.stream_seq = 11

    # --- отправка
    def _send_msg(self, conn, mtype, msg_id, sig, body):
        with self.lock:
            msg = Message(mtype, msg_id, 1, sig, body)
            for f in frames_for(msg, self.stream_seq):
                conn.sendall(f)
            self.stream_seq += 1

    def push_raw(self, action, sig_rest, body_rest):
        """Сигнал всем подключённым клиентам."""
        sig = "u" + sig_rest
        body = encode_args([("u", action)])[1] + body_rest
        with self.lock:
            self.stream_seq += 1
            dead = []
            for c in list(self.conns):
                try:
                    for f in frames_for(Message(MSG_SIGNAL, self.msg_id, 1, sig, body),
                                        self.stream_seq):
                        c.sendall(f)
                except OSError:
                    dead.append(c)
            for c in dead:
                if c in self.conns:
                    self.conns.remove(c)
            self.msg_id = self.msg_id + 1 if self.msg_id < 0xFFFF else 11

    def push_val(self, action, sig_t, value):
        s, b = encode_args([(sig_t, value)])
        self.push_raw(action, s, b)

    # --- обработка вызова (возвращает список фрагментов (sig, body))
    def on_call(self, action, inputs):
        if action == aid(SVC_SDP, 3) or action == aid(SVC_SDP, 4) or action == aid(SVC_SDP, 5):
            return [frag("i", 0)]                                    # Connect/Disconnect/Discover
        if action // 0x10000 == SVC_DEV_INFO:                        # инфо об устройстве
            values = {0x1001: "HiBy", 0x1002: "R1 (mock)", 0x1003: "M0000",
                      0x1004: "1.0.2-mock", 0x1005: "X1600E", 0x1006: "HiByOS",
                      0x1007: "42", 0x1008: self.max_volume, 0x1009: 1}
            act = action & 0xFFFF
            t = "y" if act in (0x1008, 0x1009) else "s"
            return [frag("i", 0), frag(t, values.get(act, 0))]
        act = action & 0xFFFF
        if action // 0x10000 == SVC_MEDIA_INFO:                      # GET_* → ack + сигнал
            if act == 0x1108:                                        # CurMetaInfo
                s = BY_UUID.get(self.current)
                if s:
                    self.push_raw(aid(SVC_MEDIA_INFO, 0x1108),
                                  "a(%s)" % META_SIG, pack_struct_rows(META_SIG, [meta_row(s)]))
                return [frag("i", 0)]
            signals = {0x1101: ("y", self.play_state), 0x1102: ("y", self.play_mode),
                       0x1103: ("u", self.progress), 0x1104: ("ay", COVER_JPEG),
                       0x1105: ("y", self.volume), 0x1106: ("s", self.playlist_uri),
                       0x1107: ("s", self.current or "")}
            if act in signals:
                t, v = signals[act]
                self.push_val(aid(SVC_MEDIA_INFO, act), t, v)
            return [frag("i", 0)]
        if action // 0x10000 == SVC_MEDIA_CTRL:
            if act == 0x1201:                                        # SetPlayState
                self.play_state = inputs[0]
                if self.play_state == 1 and not self.current:
                    self.start("1#1@[01]", LIBRARY[0]["uuid"])       # «resume»: играем первый трек
                else:
                    self.push_val(aid(SVC_MEDIA_INFO, 0x1101), "y", self.play_state)
                return [frag("i", 0)]
            if act == 0x1202:                                        # SetPlayMode
                self.play_mode = inputs[0]
                self.push_val(aid(SVC_MEDIA_INFO, 0x1102), "y", self.play_mode)
                return [frag("i", 0)]
            if act == 0x1203:                                        # SetVolume
                self.volume = inputs[0]
                self.push_val(aid(SVC_MEDIA_INFO, 0x1105), "y", self.volume)
                return [frag("i", 0)]
            if act == 0x1204:                                        # PlayUuid
                self.start(inputs[0], inputs[1])
                return [frag("i", 0)]
            if act == 0x1205:
                self.skip(-1)
                return [frag("i", 0)]
            if act == 0x1206:
                self.skip(1)
                return [frag("i", 0)]
            if act == 0x1207:                                        # SetProgress
                self.progress = inputs[0]
                self.push_val(aid(SVC_MEDIA_INFO, 0x1103), "u", self.progress)
                return [frag("i", 0)]
            if act == 0x120A:                                        # PlayTrackUuid (CUE)
                self.start(inputs[0], inputs[2])
                return [frag("i", 0)]
            if act == 0x120B:                                        # AddToPlaylist
                target, uuids = inputs[1], inputs[2]
                if target.startswith("1#1@[08]"):                    # избранное
                    added = 0
                    for u in uuids:
                        if u in BY_UUID and u not in FAVOURITES:
                            FAVOURITES.append(u)
                            added += 1
                    return [frag("i", added)]
                name = target[8:] if target.startswith("2#1@[02]") else target
                lst = PLAYLISTS.setdefault(name, [])
                added = 0
                for u in uuids:
                    if u in BY_UUID and u not in lst:
                        lst.append(u)
                        added += 1
                return [frag("i", added)]
            if act == 0x120C:                                        # RemoveFromPlaylist
                target, uuids = inputs[0], inputs[1]
                if target.startswith("1#1@[08]"):                    # избранное
                    removed = 0
                    for u in uuids:
                        if u in FAVOURITES:
                            FAVOURITES.remove(u)
                            removed += 1
                    return [frag("i", removed)]
                name = target[8:] if target.startswith("2#1@[02]") else target
                lst = PLAYLISTS.get(name, [])
                removed = 0
                for u in uuids:
                    if u in lst:
                        lst.remove(u)
                        removed += 1
                return [frag("i", removed)]
            if act == 0x1211:                                        # SetCoverSize
                return [frag("i", 0)]
        if action // 0x10000 == SVC_MEDIA_LIST:
            if act == 0x1301:                                        # размер списка
                r = resolve(inputs[0])
                return [frag("i", len(r[1]) if r else 0)]
            if act in (0x1302, 0x1303):                              # страница списка
                r = resolve(inputs[0])
                if not r:
                    return [frag("i", -2)]
                start, end = inputs[1], inputs[2]
                sig = SONGS_SIG if act == 0x1302 else LISTS_SIG
                rows = r[1][start:end + 1]
                return [frag("i", 0), rows_frag(sig, rows)]
            if act == 0x1304:                                        # теги трека
                s = BY_UUID.get(inputs[1])
                rows = [meta_row(s)] if s else []
                return [frag("i", 0), rows_frag(META_SIG, rows)]
            if act == 0x1305:                                        # CUE/ISO
                rows = CUE_TRACKS if inputs[1].lower().endswith(".cue") else []
                return [frag("i", 0 if rows else -2), rows_frag(TRACKS_SIG, rows)]
        return [frag("i", -1)]

    # --- воспроизведение
    def start(self, uri, uuid):
        s = BY_UUID.get(uuid)
        self.playlist_uri = uri
        if s is not None:
            r = resolve(uri)
            self.queue_songs = [row[2] for row in r[1]] if r and r[0] == "songs" else [uuid]
        else:                                                        # файл по пути
            s = {"name": os.path.basename(uuid), "artist": "", "album": "", "year": "",
                 "genre": "", "path": uuid, "dur": 180000, "sr": 44100, "bits": 16,
                 "kbps": 900}
            self.queue_songs = [uuid]
        self.current = uuid
        self.progress = 0
        self.play_state = 1
        self.push_val(aid(SVC_MEDIA_INFO, 0x1101), "y", 1)
        self.push_val(aid(SVC_MEDIA_INFO, 0x1106), "s", self.playlist_uri)
        self.push_val(aid(SVC_MEDIA_INFO, 0x1107), "s", self.current)
        self.push_raw(aid(SVC_MEDIA_INFO, 0x1108), "a(%s)" % META_SIG,
                      pack_struct_rows(META_SIG, [meta_row(s)]))
        self.push_val(aid(SVC_MEDIA_INFO, 0x1104), "ay", COVER_JPEG)

    def skip(self, delta):
        if not self.queue_songs:
            return
        try:
            i = self.queue_songs.index(self.current or "")
        except ValueError:
            i = 0
        self.start(self.playlist_uri, self.queue_songs[(i + delta) % len(self.queue_songs)])

    def ticker(self):
        while True:
            time.sleep(0.8)
            if self.play_state != 1 or not self.current:
                continue
            s = BY_UUID.get(self.current)
            dur = s["dur"] if s else 180000
            self.progress = min(self.progress + 800, dur)
            if self.progress >= dur:
                self.skip(1)
            else:
                self.push_val(aid(SVC_MEDIA_INFO, 0x1103), "u", self.progress)


MOCK = MockPlayer()


def handle(conn):
    MOCK.conns.append(conn)
    reader = FrameReader()
    try:
        while True:
            data = conn.recv(65536)
            if not data:
                break
            for m in reader.feed(data):
                if m.type != MSG_CALL:
                    continue
                args = decode_args(m.sig, m.body)
                try:
                    results = MOCK.on_call(args[0], args[1:])
                except Exception as e:                    # ошибка мока не должна рвать соединение
                    print("mock on_call error:", e, file=sys.stderr, flush=True)
                    results = [frag("i", -1)]
                sig = "".join(s for s, _b in results)
                body = b"".join(b for _s, b in results)
                MOCK._send_msg(conn, MSG_RETURN, m.id, sig, body)
    except OSError:
        pass
    finally:
        if conn in MOCK.conns:
            MOCK.conns.remove(conn)
        conn.close()


def serve(port, bind="127.0.0.1"):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((bind, port))
    srv.listen(4)
    threading.Thread(target=MOCK.ticker, daemon=True).start()
    print("mock HiByLink player on %s:%d" % (bind, port), file=sys.stderr, flush=True)
    while True:
        conn, _addr = srv.accept()
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("MOCK_PORT", "44001"))
    serve(port)
