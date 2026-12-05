import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="hiby-tests-"))
os.environ["HIBY_DISCOVERY"] = "0"
os.environ["HIBY_CONFIG"] = str(_TMP / "config.json")
os.environ["HIBY_COVER_CACHE"] = str(_TMP / "covers")

import server  # noqa: E402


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
