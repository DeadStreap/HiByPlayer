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


if __name__ == "__main__":
    unittest.main()
