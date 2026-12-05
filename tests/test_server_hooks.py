import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="hiby-tests-"))
os.environ["HIBY_DISCOVERY"] = "0"
os.environ["HIBY_CONFIG"] = str(_TMP / "config.json")
os.environ["HIBY_COVER_CACHE"] = str(_TMP / "covers")

import app  # noqa: E402
import server  # noqa: E402


class BridgeInfoTests(unittest.TestCase):
    def test_write_and_clear_bridge_info(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app, "data_dir", return_value=Path(tmp)):
                app.write_bridge_info(8123)
                path = Path(tmp) / "bridge.json"
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(data["port"], 8123)
                self.assertEqual(data["url"], "http://127.0.0.1:8123")
                self.assertEqual(data["pid"], os.getpid())

                app.clear_bridge_info(9999)    # чужой порт не трогаем
                self.assertTrue(path.exists())

                app.clear_bridge_info(8123)
                self.assertFalse(path.exists())


class WindowStateTests(unittest.TestCase):
    def test_roundtrip_and_bad_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "window.json"
            with mock.patch.object(app, "window_state_path", return_value=path):
                path.write_text(json.dumps({"bounds": [10, 20, 900, 700],
                                            "maximized": True}),
                                encoding="utf-8")
                self.assertEqual(app.load_window_state(),
                                 {"bounds": [10, 20, 900, 700],
                                  "maximized": True})

                path.write_text('{"bounds": "oops"}', encoding="utf-8")
                self.assertEqual(app.load_window_state(),
                                 {"bounds": None, "maximized": False})

                path.write_text("not json", encoding="utf-8")
                self.assertEqual(app.load_window_state(), {})

    def test_too_small_bounds_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "window.json"
            with mock.patch.object(app, "window_state_path", return_value=path):
                path.write_text(json.dumps({"bounds": [0, 0, 100, 100]}),
                                encoding="utf-8")
                self.assertIsNone(app.load_window_state()["bounds"])


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.cfg = _TMP / ("config-%s.json" % self._testMethodName)
        os.environ["HIBY_CONFIG"] = str(self.cfg)
        if self.cfg.exists():
            self.cfg.unlink()

    def test_config_roundtrip(self):
        server._save_config(host="192.168.1.42")
        self.assertEqual(server._load_config()["host"], "192.168.1.42")

    def test_missing_config_is_empty(self):
        self.assertEqual(server._load_config(), {})

    def test_corrupt_config_is_empty(self):
        self.cfg.write_text("{broken", encoding="utf-8")
        self.assertEqual(server._load_config(), {})

    def test_config_with_utf8_bom(self):
        self.cfg.write_bytes(b'\xef\xbb\xbf{"host": "192.168.1.42"}')
        self.assertEqual(server._load_config()["host"], "192.168.1.42")


class ServerTests(unittest.TestCase):
    def test_make_server_binds_loopback(self):
        srv = server.make_server(0, "127.0.0.1")
        try:
            self.assertEqual(srv.server_address[0], "127.0.0.1")
            self.assertGreater(srv.server_address[1], 0)
        finally:
            srv.server_close()


class FakeSock:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeLink:
    def __init__(self):
        self.sock = FakeSock()
        self.on_close = object()
        self.close_calls = 0

    def close(self):
        self.close_calls += 1

    def call(self, *args, **kwargs):
        raise AssertionError("close must not talk to the player")


class PlayerTests(unittest.TestCase):
    def test_close_does_not_send_disconnect(self):
        player = server.Player(server.Hub())
        link = FakeLink()
        player.link = link
        player.want_connected = True

        player.close()

        self.assertTrue(link.sock.closed)
        self.assertEqual(link.close_calls, 0)
        self.assertIsNone(player.link)
        self.assertFalse(player.want_connected)

    def test_failed_connect_stops_retries(self):
        player = server.Player(server.Hub())
        player._open = lambda: False

        self.assertFalse(player.connect("127.0.0.1:1"))
        self.assertFalse(player.want_connected)

    def test_startup_attempt_runs_once_then_stops(self):
        class OfflinePlayer(server.Player):
            def __init__(self, *args, **kwargs):
                self.open_calls = 0
                super().__init__(*args, **kwargs)

            def _open(self):
                self.open_calls += 1
                self._update(connected=False, connecting=False, error="offline")
                return False

        player = OfflinePlayer(server.Hub(), default_host="127.0.0.1:1")
        deadline = time.time() + 1.0
        while player.want_connected and time.time() < deadline:
            time.sleep(0.01)

        self.assertGreaterEqual(player.open_calls, 1)
        self.assertFalse(player.want_connected)


class StatusTests(unittest.TestCase):
    ROW = ["Title", "Artist", "Album", "2021", "Rock", "/music/x.flac", "",
           123000, 1000, 900, 44100, 9, 16, 2, 0]

    def test_meta_from_all_wire_shapes(self):
        self.assertEqual(server.meta_from_value([self.ROW])["title"], "Title")
        self.assertEqual(server.meta_from_value([[self.ROW]])["artist"], "Artist")
        self.assertEqual(server.meta_from_value(self.ROW)["album"], "Album")

    def test_device_values_cover_both_shapes(self):
        self.assertEqual(server.dev_value("model", [0, "R1"]), "R1")
        self.assertEqual(server.dev_value("max_volume", [100]), 100)
        self.assertIs(server.dev_value("max_volume", [0]), server._MISSING)

    def test_read_status_uses_live_return_values(self):
        player = server.Player(server.Hub())
        answers = {
            server.A_PLAY_STATE: [2],
            server.A_PLAY_MODE: [4],
            server.A_PROGRESS: [147678],
            server.A_VOLUME: [65],
            server.A_PLAYLIST_NAME: [0, "1#1@[01]"],
            server.A_PLAY_UUID: [0, "<path>/music/x.flac"],
            server.A_META_INFO: [0, [self.ROW]],
        }

        class Link:
            def call(self, act, wait=3.0, with_sig=False):
                vals = answers[act]
                return (vals, "i") if with_sig else vals

        changes = player._read_status(Link())

        self.assertEqual(changes["play_state"], 2)
        self.assertEqual(changes["play_mode"], 4)
        self.assertEqual(changes["progress"], 147678)
        self.assertEqual(changes["volume"], 65)
        self.assertEqual(changes["playlist"], "1#1@[01]")
        self.assertEqual(changes["uuid"], "<path>/music/x.flac")
        self.assertEqual(changes["meta"]["title"], "Title")

    def test_ack_only_returns_do_not_erase_signal_values(self):
        player = server.Player(server.Hub())
        player.state["volume"] = 30
        player.state["progress"] = 5000
        player.state["play_state"] = 1
        answers = {a: [0] for a in (
            server.A_PLAY_STATE, server.A_PLAY_MODE, server.A_PROGRESS,
            server.A_VOLUME, server.A_PLAYLIST_NAME, server.A_PLAY_UUID,
            server.A_META_INFO)}

        class Link:
            def call(self, act, wait=3.0, with_sig=False):
                vals = answers[act]
                return (vals, "i") if with_sig else vals

        changes = player._read_status(Link())

        self.assertNotIn("volume", changes)
        self.assertNotIn("progress", changes)
        self.assertNotIn("play_state", changes)
        self.assertNotIn("meta", changes)


class FavouriteTests(unittest.TestCase):
    def make_player(self):
        player = server.Player(server.Hub())
        calls = []

        class Link:
            def add_to_playlist(self, source, playlist, uuids):
                calls.append(("add", source, playlist, list(uuids)))
                return [1]

            def remove_from_playlist(self, playlist, uuids):
                calls.append(("remove", playlist, list(uuids)))
                return [1]

            def list_size(self, uri):
                return 5

            def list_page(self, uri, start, end):
                return [{"uuid": "u%d" % i} for i in range(start, end + 1)]

            def call(self, act, wait=3.0, with_sig=False):
                return ([0], "i") if with_sig else [0]

        player.link = Link()
        return player, calls

    def test_string_array_encoding(self):
        sig, body = server.encode_args([("a(s)", ["a", "b"])])
        self.assertEqual(sig, "a(s)")
        self.assertEqual(server.decode_args(sig, body), [["a", "b"]])

    def test_add_favourite_uses_all_songs_list(self):
        player, calls = self.make_player()

        r = player.set_favourite("u1", True)

        self.assertTrue(r["ok"])
        self.assertEqual(calls[0],
                         ("add", server.URI_ALL_SONGS, server.URI_FAVOURITES, ["u1"]))

    def test_remove_favourite(self):
        player, calls = self.make_player()

        r = player.set_favourite("u1", False)

        self.assertTrue(r["ok"])
        self.assertEqual(calls[0], ("remove", server.URI_FAVOURITES, ["u1"]))


class QueueTests(unittest.TestCase):
    def make_queue(self):
        queue = server.Queue(lead_ms=300)
        queue.add([
            {"uuid": "u1", "name": "One", "uri": "list-a"},
            {"uuid": "u2", "name": "Two", "uri": "list-b"},
        ], "end")
        return queue

    def test_add_next_inserts_after_current_and_arms_queue(self):
        queue = self.make_queue()
        queue.play_index(0)
        queue.add([{"uuid": "ux", "name": "Next"}], "next")

        snapshot = queue.full()

        self.assertEqual([item["uuid"] for item in snapshot["items"]],
                         ["u1", "ux", "u2"])
        self.assertTrue(snapshot["owner"])

    def test_next_releases_queue_after_last_item(self):
        queue = self.make_queue()
        queue.play_index(0)

        self.assertEqual(queue.next_item()["uuid"], "u2")
        self.assertIsNone(queue.next_item())
        self.assertFalse(queue.snapshot()["owner"])

    def test_prev_at_first_keeps_queue_armed(self):
        queue = self.make_queue()
        queue.play_index(0)

        self.assertIsNone(queue.prev_item())
        self.assertEqual(queue.snapshot()["pos"], -1)
        self.assertTrue(queue.snapshot()["owner"])
        self.assertEqual(queue.next_item()["uuid"], "u1")

    def test_remove_current_moves_cursor_to_predecessor(self):
        queue = server.Queue(lead_ms=300)
        queue.add([
            {"uuid": "u1", "name": "One"},
            {"uuid": "u2", "name": "Two"},
            {"uuid": "u3", "name": "Three"},
        ], "end")
        queue.play_index(1)
        queue.add([{"uuid": "u4", "name": "Four"}], "next")

        current = queue.full()["items"][1]
        queue.remove(current["id"])

        self.assertEqual(queue.snapshot()["pos"], 0)
        self.assertEqual(queue.next_item()["uuid"], "u4")

    def test_tick_starts_next_queue_track_before_end(self):
        queue = server.Queue(lead_ms=300)
        queue.add([
            {"uuid": "u1", "name": "One", "uri": "a"},
            {"uuid": "u2", "name": "Two", "uri": "b"},
        ], "end")
        queue.play_index(0)
        queue.note_uuid("u1")
        played = []

        class FakePlayer:
            def snapshot(self):
                return {"uuid": "u1", "play_state": 1, "progress": 1000,
                        "progress_at": time.time(), "meta": {"duration": 1200}}

            def play(self, body, from_queue=False):
                played.append((body, from_queue))
                return {"ok": True}

        self.assertTrue(queue.tick(FakePlayer()))
        self.assertEqual(played[0][0]["uuid"], "u2")
        self.assertTrue(played[0][1])

    def test_snapshot_is_compact_and_version_grows(self):
        queue = self.make_queue()
        before = queue.snapshot()

        queue.play_index(0)
        after = queue.snapshot()

        self.assertEqual(before["count"], 2)
        self.assertNotIn("items", before)      # /api/state не таскает весь список
        self.assertGreater(after["version"], before["version"])
        self.assertEqual(len(queue.full()["items"]), 2)

    def test_cue_track_is_accepted_without_uuid(self):
        queue = server.Queue(lead_ms=300)
        added = queue.add([{"track": "tr-3", "dir": "D:\\Music",
                            "file": "album.cue", "name": "Track 3"}], "end")

        item = queue.full()["items"][0]
        self.assertEqual(added, 1)
        self.assertEqual(item["uuid"], "tr-3")
        self.assertEqual(item["track"], "tr-3")
        self.assertEqual(item["file"], "album.cue")

    def test_manual_track_change_syncs_queue_cursor(self):
        queue = self.make_queue()
        queue.play_index(0)
        queue.note_uuid("u1")          # свой трек подтверждён
        queue.note_uuid("u2")          # плеер сам перешёл вперёд

        self.assertEqual(queue.snapshot()["pos"], 1)
        self.assertTrue(queue.snapshot()["owner"])

    def test_track_outside_queue_disables_owner(self):
        queue = self.make_queue()
        queue.play_index(0)
        queue.note_uuid("u1")
        queue.note_uuid("from-another-list")

        self.assertFalse(queue.snapshot()["owner"])

    def test_stale_uuid_while_pending_is_ignored(self):
        queue = self.make_queue()
        queue.play_index(0)            # ждём u1
        queue.next_item()              # ждём u2, курсор уже на 1
        queue.note_uuid("u1")          # запоздавшее событие старого трека

        self.assertEqual(queue.snapshot()["pos"], 1)
        self.assertTrue(queue.snapshot()["owner"])

    def test_tick_waits_for_fresh_progress_after_transition(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1", "name": "One"},
                   {"uuid": "u2", "name": "Two"}], "end")
        queue.play_index(0)
        queue.note_uuid("u1")

        class FakePlayer:
            def play(self, body, from_queue=False):
                return {"ok": True}

        queue.play_item(FakePlayer(), queue.next_item())
        stale = time.time() - 10

        class StalePlayer:
            def snapshot(self):
                return {"uuid": "u2", "play_state": 1, "progress": 1000,
                        "progress_at": stale, "meta": {"duration": 1200}}

        self.assertFalse(queue.tick(StalePlayer()))    # снимает pending
        self.assertFalse(queue.tick(StalePlayer()))    # прогресс ещё старый
        self.assertEqual(queue.snapshot()["pos"], 1)

    def test_next_after_dormant_queue_fires_at_foreign_track_end(self):
        queue = self.make_queue()
        queue.play_index(1)            # очередь играла u2
        queue.deactivate()             # пользователь включил сторонний трек
        queue.add([{"uuid": "ux", "name": "Next", "uri": "x"}], "next")
        played = []

        class FakePlayer:
            def snapshot(self):
                return {"uuid": "foreign", "play_state": 1, "progress": 1000,
                        "progress_at": time.time(), "meta": {"duration": 1200}}

            def play(self, body, from_queue=False):
                played.append(body)
                return {"ok": True}

        self.assertTrue(queue.tick(FakePlayer()))
        self.assertEqual(played[0]["uuid"], "ux")

    def test_shuffle_reorders_upcoming_and_restores_original(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 8)], "end")
        queue.play_index(1)            # u2 играет
        before = [item["uuid"] for item in queue.full()["items"]]

        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            self.assertTrue(queue.set_shuffle(True))
        after = [item["uuid"] for item in queue.full()["items"]]

        self.assertEqual(after[:2], before[:2])      # история и текущий на месте
        self.assertEqual(after[2:], list(reversed(before[2:])))
        self.assertTrue(queue.full()["shuffle"])

        self.assertTrue(queue.set_shuffle(False))
        self.assertEqual([item["uuid"] for item in queue.full()["items"]], before)
        self.assertFalse(queue.full()["shuffle"])

    def test_shuffle_keeps_nearest_track_for_next(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 6)], "end")
        queue.play_index(0)
        queue.add([{"uuid": "ux", "name": "Next"}], "next")

        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True, keep_first=True)

        order = [item["uuid"] for item in queue.full()["items"]]
        self.assertEqual(order[:2], ["u1", "ux"])   # «следующим» остаётся первым
        self.assertEqual(sorted(order[2:]), ["u2", "u3", "u4", "u5"])

    def test_shuffle_does_not_move_current_or_repeat(self):
        queue = self.make_queue()
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            self.assertTrue(queue.set_shuffle(True))
            self.assertFalse(queue.set_shuffle(True))   # уже включено
        self.assertEqual(queue.full()["items"][0]["uuid"], "u1")
        self.assertEqual(queue.full()["pos"], 0)

    def test_shuffle_cycle_keeps_played_and_unplayed_tracks(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 7)], "end")
        queue.play_index(0)                   # u1 играет
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)           # предстоящие: u6..u2
        queue.play_index(1)                   # сыграли u6
        queue.play_index(2)                   # сыграли u5, он теперь текущий

        queue.set_shuffle(False)              # вышли из режима 4

        order = [item["uuid"] for item in queue.full()["items"]]
        self.assertEqual(order[:3], ["u1", "u6", "u5"])   # история не тронута
        self.assertEqual(sorted(order[3:]), ["u2", "u3", "u4"])  # никто не пропал
        self.assertEqual(queue.full()["pos"], 2)
        self.assertEqual(queue.next_item()["uuid"], "u2")

        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)           # следующий цикл — снова только хвост

        order = [item["uuid"] for item in queue.full()["items"]]
        self.assertEqual(order[:3], ["u1", "u6", "u5"])
        self.assertEqual(sorted(order[3:]), ["u2", "u3", "u4"])


        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1", "name": "One"},
                   {"uuid": "u2", "name": "Two"},
                   {"uuid": "u3", "name": "Three"}], "end")
        queue.play_index(1)            # играет u2

        current = queue.full()["items"][1]
        queue.move(current["id"], 2)   # перетащили текущий в конец

        snapshot = queue.full()
        self.assertEqual(snapshot["pos"], 2)
        self.assertEqual(snapshot["items"][2]["uuid"], "u2")
        self.assertEqual([it["uuid"] for it in snapshot["items"]],
                         ["u1", "u3", "u2"])
        self.assertEqual(queue.prev_item()["uuid"], "u3")   # шаг назад по новому порядку


class QueuePersistenceTests(unittest.TestCase):
    def make_path(self, tmp):
        return Path(tmp) / "queue.json"

    def test_queue_survives_restart_with_cursor_and_shuffle(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i,
                        "uri": "list-%d" % i} for i in range(1, 6)], "end")
            queue.play_index(1)
            queue.note_uuid("u2")
            with mock.patch.object(server.random, "shuffle",
                                   lambda items: items.reverse()):
                self.assertTrue(queue.set_shuffle(True))
            expected = queue.full()
            self.assertTrue(queue.flush())

            restored = server.Queue(lead_ms=300, path=path)
            self.assertTrue(restored.load())
            actual = restored.full()

            self.assertEqual([it["id"] for it in actual["items"]],
                             [it["id"] for it in expected["items"]])
            self.assertEqual([it["uuid"] for it in actual["items"]],
                             [it["uuid"] for it in expected["items"]])
            self.assertEqual(actual["pos"], 1)
            self.assertTrue(actual["owner"])
            self.assertTrue(actual["shuffle"])
            self.assertEqual(restored.next_item()["uuid"],
                             expected["items"][2]["uuid"])

    def test_cleared_queue_stays_empty_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u1", "name": "One"}], "end")
            self.assertTrue(queue.flush())
            queue.clear()
            self.assertTrue(queue.flush())

            restored = server.Queue(lead_ms=300, path=path)
            self.assertFalse(restored.load())
            self.assertEqual(restored.snapshot()["count"], 0)

    def test_corrupt_queue_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            path.write_text("{broken", encoding="utf-8")

            queue = server.Queue(lead_ms=300, path=path)
            self.assertFalse(queue.load())
            self.assertEqual(queue.snapshot()["count"], 0)

    def test_queue_without_path_is_memory_only(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1", "name": "One"}], "end")

        self.assertFalse(queue.flush())

    def test_unstarted_queue_restores_at_minus_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u1", "name": "One"}], "end")
            queue.flush()

            restored = server.Queue(lead_ms=300, path=path)
            restored.load()

            self.assertEqual(restored.snapshot()["count"], 1)
            self.assertEqual(restored.snapshot()["pos"], -1)
            self.assertFalse(restored.snapshot()["owner"])

    def test_restored_queue_waits_for_its_own_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u1", "name": "One"},
                       {"uuid": "u2", "name": "Two"}], "end")
            queue.play_index(0)
            queue.flush()

            restored = server.Queue(lead_ms=300, path=path)
            restored.load()
            self.assertTrue(restored.snapshot()["owner"])

            class ForeignPlayer:
                def snapshot(self):
                    return {"uuid": "foreign", "play_state": 1,
                            "progress": 1000, "progress_at": time.time(),
                            "meta": {"duration": 1200}}

            # Плеер играет чужой трек: очередь не должна перескакивать.
            self.assertFalse(restored.tick(ForeignPlayer()))
            restored.note_uuid("foreign")
            self.assertFalse(restored.snapshot()["owner"])

    def test_restored_queue_continues_after_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u1", "name": "One"},
                       {"uuid": "u2", "name": "Two"}], "end")
            queue.play_index(0)
            queue.flush()

            restored = server.Queue(lead_ms=300, path=path)
            restored.load()
            restored.note_uuid("u1")      # R1 всё ещё на треке очереди
            played = []

            class FakePlayer:
                def snapshot(self):
                    return {"uuid": "u1", "play_state": 1,
                            "progress": 1000, "progress_at": time.time(),
                            "meta": {"duration": 1200}}

                def play(self, body, from_queue=False):
                    played.append(body)
                    return {"ok": True}

            self.assertTrue(restored.tick(FakePlayer()))
            self.assertEqual(played[0]["uuid"], "u2")


class PlayerCoverTests(unittest.TestCase):
    def test_previous_track_cover_is_not_served(self):
        player = server.Player(server.Hub())
        player.cover = b"art"
        player.cover_uuid = "u1"
        player.state["uuid"] = "u1"

        self.assertEqual(player.current_cover(), b"art")

        player.state["uuid"] = "u2"
        self.assertIsNone(player.current_cover())

        player.cover_uuid = "u2"
        self.assertEqual(player.current_cover(), b"art")

    def test_blank_player_cover_is_not_served(self):
        player = server.Player(server.Hub())
        player.cover = b"\xff\xd8\xff" + b"\0" * 4200
        player.cover_uuid = player.state["uuid"] = "u1"

        self.assertIsNone(player.current_cover())

    def test_track_change_bumps_cover_version(self):
        player = server.Player(server.Hub())
        player.state.update(uuid="u1", cover_version=5)
        player.cover, player.cover_uuid = b"art", "u1"

        player._on_signal(server.A_PLAY_UUID, ["u2"])

        self.assertEqual(player.state["uuid"], "u2")
        self.assertEqual(player.state["cover_version"], 6)
        self.assertIsNone(player.current_cover())


class RandomQueueTests(unittest.TestCase):
    def test_random_items_shuffle_the_whole_list(self):
        library = [{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(5)]
        with mock.patch.object(server, "queue_items_from_uri",
                               lambda uri: list(library)), \
                mock.patch.object(server.random, "shuffle",
                                  lambda items: items.reverse()):
            items = server.random_queue_items()
        self.assertEqual([item["uuid"] for item in items],
                         ["u4", "u3", "u2", "u1", "u0"])


class CoverStoreTests(unittest.TestCase):
    def test_player_cover_replaces_cached_album_and_song(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            covers = Path(tmp)
            store = server.CoverStore()
            meta = {"album": "Honest Album", "artist": "Honest Artist",
                    "title": "Honest Song"}
            album_key = store.key_of("Honest Album", "Honest Artist")
            old = b"old" * 100
            fresh = b"\xff\xd8\xff" + b"new" * 4000
            store._write(album_key, old)
            store.mem[album_key] = old
            (covers / (album_key + ".miss")).touch()

            store.save_player_cover(fresh, meta)

            self.assertEqual(store.get("Honest Album", "Honest Artist"), fresh)
            self.assertEqual(store.get_song("Honest Song", "Honest Artist"),
                             fresh)
            self.assertFalse((covers / (album_key + ".miss")).exists())
            self.assertEqual(len(list(covers.glob(album_key + ".*"))), 1)

    def test_blank_player_cover_is_not_cached(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            meta = {"album": "Silent", "artist": "Nobody", "title": "Empty"}
            blank = b"\xff\xd8\xff" + b"\0" * 4200

            store.save_player_cover(blank, meta)

            self.assertNotIn(store.key_of("Silent", "Nobody"), store.mem)
            self.assertNotIn(store.key_of("\x02song:Empty", "Nobody"), store.mem)
            self.assertFalse(list(Path(tmp).glob("*")))

    def test_cached_blank_cover_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            path = Path(tmp) / "blank.jpg"
            path.write_bytes(b"\xff\xd8\xff" + b"\0" * 4200)

            self.assertIsNone(server.CoverStore._read(path))
            self.assertTrue(server.is_blank_cover(path.read_bytes()))
            self.assertFalse(server.is_blank_cover(b"\xff\xd8\xff" + b"x" * 9000))


class CatalogTests(unittest.TestCase):
    @staticmethod
    def song(path, name, artist="tag artist"):
        return {"name": name, "artist": artist,
                "uuid": "<path>%s<cue_id>-1<name>%s" % (path, name)}

    def test_groups_by_folders_and_strips_year(self):
        songs = [
            self.song(r"a:\BOOKER\(2020) - X\02 - Two.flac", "Two", "BOOKER, Metox"),
            self.song(r"a:\BOOKER\(2020) - X\01 - One.flac", "One", "BOOKER"),
            self.song(r"a:\BOOKER\Loose.flac", "Loose"),
            self.song(r"a:\Metox\Album\Solo.flac", "Solo", "Metox"),
        ]
        data = server.build_catalog_index(songs, ["X", "Album"])
        self.assertEqual(data["songs"], 4)
        self.assertEqual([a["name"] for a in data["artists"]], ["BOOKER", "Metox"])
        booker = next(a for a in data["artists"] if a["name"] == "BOOKER")
        self.assertEqual(booker["tracks"], 3)
        self.assertEqual(booker["albums"], 2)
        self.assertEqual(booker["cover_album"], "X")   # первый настоящий альбом
        album = next(a for a in data["albums"] if a["name"] == "X")
        self.assertEqual(album["key"], "booker\x1f" + "x")
        self.assertEqual(album["year"], 2020)
        self.assertEqual(album["tracks"], 2)
        self.assertEqual(album["device"], "X")
        self.assertEqual(album["cover_album"], "X")
        # «BOOKER, Metox» из тегов не стал отдельным артистом
        self.assertNotIn("BOOKER, Metox", [a["name"] for a in data["artists"]])

    def test_album_names_merge_case_insensitively(self):
        songs = [
            self.song(r"a:\Artist\Album\1.flac", "1"),
            self.song(r"a:\artist\album\2.flac", "2"),
        ]
        data = server.build_catalog_index(songs)
        self.assertEqual(len(data["artists"]), 1)
        self.assertEqual(len(data["albums"]), 1)
        self.assertEqual(data["albums"][0]["tracks"], 2)


if __name__ == "__main__":
    unittest.main()
