import ctypes
import http.client
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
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

_WINDOW_API = app.WindowApi


def wait_until(predicate, timeout=3.0, interval=0.005):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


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

    def test_clear_bridge_info_does_not_touch_foreign_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app, "data_dir", return_value=Path(tmp)):
                path = Path(tmp) / "bridge.json"
                path.write_text(json.dumps(
                    {"port": 8123, "url": "http://127.0.0.1:8123",
                     "pid": os.getpid() + 1}), encoding="utf-8")
                app.clear_bridge_info(8123)
                self.assertTrue(path.exists())
                app.clear_bridge_info()
                self.assertTrue(path.exists())
                path.write_text(json.dumps({"port": 8123}),
                                encoding="utf-8")
                app.clear_bridge_info(8123)
                self.assertFalse(path.exists())

    def test_read_bridge_info_and_running_bridge_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app, "data_dir", return_value=Path(tmp)):
                path = Path(tmp) / "bridge.json"
                self.assertIsNone(app.read_bridge_info())
                path.write_text("[1, 2]", encoding="utf-8")
                self.assertIsNone(app.read_bridge_info())
                path.write_text("{broken", encoding="utf-8")
                self.assertIsNone(app.read_bridge_info())
                path.write_text(json.dumps({"port": 8234}), encoding="utf-8")
                with mock.patch.object(app, "bridge_alive",
                                       return_value=True) as alive:
                    self.assertEqual(app.running_bridge_url(),
                                     "http://127.0.0.1:8234/")
                    alive.assert_called_once_with(8234)
                with mock.patch.object(app, "bridge_alive",
                                       return_value=False):
                    self.assertIsNone(app.running_bridge_url())
                path.write_text(json.dumps({"port": "8234"}),
                                encoding="utf-8")
                with mock.patch.object(app, "bridge_alive",
                                       return_value=True):
                    self.assertIsNone(app.running_bridge_url())

    def test_bridge_info_includes_token_only_when_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app, "data_dir", return_value=Path(tmp)):
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop("WEB_TOKEN", None)
                    app.write_bridge_info(8123)
                    data = json.loads((Path(tmp) / "bridge.json")
                                      .read_text(encoding="utf-8"))
                    self.assertNotIn("token", data)
                with mock.patch.dict(os.environ, {"WEB_TOKEN": " s3cret "}):
                    app.write_bridge_info(8123)
                    data = json.loads((Path(tmp) / "bridge.json")
                                      .read_text(encoding="utf-8"))
                    self.assertEqual(data["token"], "s3cret")


class BridgeTokenTests(unittest.TestCase):
    class _Resp:
        def __init__(self, body=b'{"connected": false}'):
            self.body = body

        def read(self):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    @staticmethod
    def _header_token(req):
        return {k.lower(): v for k, v in req.header_items()}.get(
            "x-hiby-token", "")

    @staticmethod
    def _http_error(code=401):
        def fail(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, code, "err", None, None)
        return fail

    def test_probe_uses_known_tokens_and_distinguishes_401_and_down(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "data_dir", return_value=Path(tmp)), \
                mock.patch.dict(os.environ, {"WEB_TOKEN": " env-token "},
                                clear=False):
            path = Path(tmp) / "bridge.json"
            path.write_text(json.dumps({"port": 8234,
                                        "token": "file-token"}),
                            encoding="utf-8")
            seen = []

            def urlopen(req, timeout=None):
                token = self._header_token(req)
                seen.append(token)
                if token == "file-token":
                    return self._Resp(b'{"connected": true}')
                return self._Resp(b"not json")

            with mock.patch.object(app.urllib.request, "urlopen",
                                   side_effect=urlopen):
                self.assertEqual(app._bridge_tokens(8234),
                                 ["file-token", "env-token"])
                self.assertEqual(app._bridge_tokens(9999), ["env-token"])
                self.assertEqual(app.bridge_probe(8234), "connected")
                self.assertEqual(seen, ["file-token"])
                self.assertTrue(app.bridge_alive(8234))
                self.assertEqual(seen, ["file-token", "file-token"])

            with mock.patch.object(app.urllib.request, "urlopen",
                                   side_effect=self._http_error(401)) as u:
                self.assertEqual(app.bridge_probe(8234), "unauthorized")
                self.assertEqual(u.call_count, 2)   # оба известных токена
                self.assertFalse(app.bridge_alive(8234))
                self.assertEqual(u.call_count, 4)

            def env_works(req, timeout=None):
                token = self._header_token(req)
                if token == "env-token":
                    return self._Resp(b'{"connected": false}')
                raise urllib.error.HTTPError(
                    req.full_url, 401, "unauth", None, None)

            with mock.patch.object(app.urllib.request, "urlopen",
                                   side_effect=env_works):
                self.assertEqual(app._probe_bridge(8234),
                                 ("connected", "env-token"))
                self.assertEqual(app.bridge_probe(8234), "connected")

            with mock.patch.object(app.urllib.request, "urlopen",
                                   side_effect=OSError("refused")):
                self.assertEqual(app.bridge_probe(8234), "unavailable")
                self.assertFalse(app.bridge_alive(8234))
            with mock.patch.object(app.urllib.request, "urlopen",
                                   side_effect=self._http_error(500)):
                self.assertEqual(app.bridge_probe(8234), "unavailable")
            with mock.patch.object(app.urllib.request, "urlopen",
                                   return_value=self._Resp(b"not json")):
                self.assertEqual(app.bridge_probe(8234), "unavailable")

    def test_wait_ready_waits_for_connected_not_unauthorized(self):
        with mock.patch.object(app, "bridge_probe",
                               side_effect=["unauthorized", "unavailable",
                                            "connected"]) as probe, \
                mock.patch.object(app.time, "sleep") as sleep:
            self.assertTrue(app.wait_ready(8234, timeout=5.0))
        self.assertEqual(probe.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

        with mock.patch.object(app, "bridge_probe",
                               return_value="unauthorized") as probe, \
                mock.patch.object(app.time, "time",
                                  side_effect=[0.0, 0.0, 0.05, 0.2]), \
                mock.patch.object(app.time, "sleep"):
            self.assertFalse(app.wait_ready(8234, timeout=0.1))
        self.assertEqual(probe.call_count, 2)

    def test_running_bridge_url_and_window_url_require_verified_token(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "data_dir", return_value=Path(tmp)), \
                mock.patch.dict(os.environ, {"WEB_TOKEN": "good"},
                                clear=False):
            (Path(tmp) / "bridge.json").write_text(
                json.dumps({"port": 8234, "token": "stale"}),
                encoding="utf-8")
            with mock.patch.object(app, "bridge_probe",
                                   return_value="unauthorized"):
                self.assertIsNone(app.running_bridge_url())
            with mock.patch.object(app, "bridge_alive",
                                   return_value=True) as alive:
                self.assertEqual(app.running_bridge_url(),
                                 "http://127.0.0.1:8234/")
                alive.assert_called_once_with(8234)

            def urlopen(req, timeout=None):
                if self._header_token(req) == "good":
                    return self._Resp(b'{"connected": false}')
                raise urllib.error.HTTPError(
                    req.full_url, 401, "unauth", None, None)

            with mock.patch.object(app.urllib.request, "urlopen",
                                   side_effect=urlopen) as u:
                self.assertEqual(
                    app.bridge_window_url("http://127.0.0.1:8234/"),
                    "http://127.0.0.1:8234/?token=good")
                self.assertEqual(u.call_count, 2)
                self.assertEqual(
                    app.bridge_window_url("http://127.0.0.1:8234/?shell=1",
                                          8234),
                    "http://127.0.0.1:8234/?shell=1&token=good")
            with mock.patch.object(app.urllib.request, "urlopen",
                                   side_effect=self._http_error(401)):
                self.assertEqual(
                    app.bridge_window_url("http://127.0.0.1:8234/", 8234),
                    "http://127.0.0.1:8234/")
            with mock.patch.object(app.urllib.request, "urlopen") as u:
                self.assertEqual(
                    app.bridge_window_url("http://127.0.0.1:8234/?token=x",
                                          8234),
                    "http://127.0.0.1:8234/?token=x")
                u.assert_not_called()

            (Path(tmp) / "bridge.json").unlink()
            with mock.patch.dict(os.environ, {"WEB_TOKEN": ""},
                                 clear=False), \
                    mock.patch.object(app.urllib.request, "urlopen") as u:
                self.assertEqual(
                    app.bridge_window_url("http://127.0.0.1:8234/", 8234),
                    "http://127.0.0.1:8234/")
                u.assert_not_called()

    def test_real_bridge_token_probe_connected_vs_unauthorized(self):
        srv = server.make_server(0, "127.0.0.1")
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(app, "data_dir",
                                      return_value=Path(tmp)), \
                    mock.patch.object(server, "WEB_TOKEN", "good-token"):
                with mock.patch.dict(os.environ,
                                     {"WEB_TOKEN": "wrong-token"},
                                     clear=False):
                    self.assertEqual(app.bridge_probe(port),
                                     "unauthorized")
                    self.assertFalse(app.bridge_alive(port))
                with mock.patch.dict(os.environ,
                                     {"WEB_TOKEN": "good-token"},
                                     clear=False):
                    self.assertEqual(app.bridge_probe(port), "connected")
                    self.assertTrue(app.bridge_alive(port))
                    self.assertTrue(app.wait_ready(port, timeout=1.0))
                    self.assertEqual(
                        app.bridge_window_url(
                            "http://127.0.0.1:%d/" % port, port),
                        "http://127.0.0.1:%d/?token=good-token" % port)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_smoke_test_sends_token_and_checks_state(self):
        fake_srv = mock.Mock()
        calls = []

        def urlopen(req, timeout=None):
            calls.append(req)
            if isinstance(req, str):
                return self._Resp(b"<html><body>ok</body></html>")
            return self._Resp(b'{"connected": false}')

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"WEB_TOKEN": "smoke-secret"},
                                clear=False), \
                mock.patch.object(app, "data_dir", return_value=Path(tmp)), \
                mock.patch.object(app, "start_bridge",
                                  return_value=(fake_srv, 8123)), \
                mock.patch.object(app, "wait_ready",
                                  return_value=True) as ready, \
                mock.patch.object(app.urllib.request, "urlopen",
                                  side_effect=urlopen), \
                mock.patch.object(server.PLAYER, "close") as pclose, \
                mock.patch.object(app, "say") as say:
            self.assertEqual(app.smoke_test(), 0)
        ready.assert_called_once_with(8123)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], "http://127.0.0.1:8123/")
        req = calls[1]
        self.assertEqual(req.full_url, "http://127.0.0.1:8123/api/state")
        self.assertEqual(self._header_token(req), "smoke-secret")
        pclose.assert_called_once_with()
        fake_srv.shutdown.assert_called_once_with()
        fake_srv.server_close.assert_called_once_with()
        self.assertEqual(say.call_count, 1)

    def test_smoke_test_fails_when_bridge_not_ready_and_cleans_up(self):
        fake_srv = mock.Mock()
        with mock.patch.object(app, "start_bridge",
                               return_value=(fake_srv, 8123)), \
                mock.patch.object(app, "wait_ready", return_value=False), \
                mock.patch.object(server.PLAYER, "close") as pclose:
            with self.assertRaises(RuntimeError):
                app.smoke_test()
        pclose.assert_called_once_with()
        fake_srv.shutdown.assert_called_once_with()
        fake_srv.server_close.assert_called_once_with()


class InstanceActivationTests(unittest.TestCase):
    class _Resp:
        def __init__(self, body=b'{"ok": true}', status=200):
            self.status = status
            self._body = body

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def test_activate_running_instance_request_and_statuses(self):
        with mock.patch.object(app.urllib.request, "urlopen",
                               return_value=self._Resp()) as urlopen, \
                mock.patch.object(app, "read_bridge_info",
                                  return_value={"token": "t"}):
            self.assertEqual(
                app.activate_running_instance("http://127.0.0.1:9/",
                                              show=False), "ok")
        req = urlopen.call_args[0][0]
        self.assertEqual(req.full_url,
                         "http://127.0.0.1:9/api/window/activate")
        self.assertEqual(req.get_method(), "POST")
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers.get("content-type"), "application/json")
        self.assertEqual(headers.get("x-hiby-token"), "t")
        self.assertEqual(json.loads(req.data.decode("utf-8")),
                         {"show": False})

        for code, expected in ((404, "unavailable"), (405, "unavailable"),
                               (501, "unavailable"), (503, "unavailable"),
                               (500, "error"), (401, "error")):
            err = urllib.error.HTTPError("http://x/", code, "err", None, None)
            with mock.patch.object(app.urllib.request, "urlopen",
                                   side_effect=err):
                self.assertEqual(app.activate_running_instance("http://x/"),
                                 expected, code)
        with mock.patch.object(app.urllib.request, "urlopen",
                               side_effect=OSError("refused")):
            self.assertEqual(app.activate_running_instance("http://x/"),
                             "error")
        with mock.patch.object(app.urllib.request, "urlopen",
                               return_value=self._Resp(b'{"ok": false}')):
            self.assertEqual(app.activate_running_instance("http://x/"),
                             "unavailable")
        self.assertEqual(app.activate_running_instance(""), "error")

    def test_wake_running_instance_retries_until_activator_ready(self):
        with mock.patch.object(app, "activate_running_instance",
                               side_effect=["unavailable", "ok"]) as act, \
                mock.patch.object(app.time, "sleep") as sleep:
            self.assertTrue(app.wake_running_instance("http://x/",
                                                      show=False, wait=1.0))
        self.assertEqual(act.call_args_list,
                         [mock.call("http://x/", show=False),
                          mock.call("http://x/", show=False)])
        sleep.assert_called_once()

        with mock.patch.object(app, "activate_running_instance",
                               return_value="unavailable") as act, \
                mock.patch.object(app.time, "sleep"):
            self.assertFalse(app.wake_running_instance("http://x/", wait=0))
        act.assert_called_once_with("http://x/", show=True)


class InstanceLockTests(unittest.TestCase):
    def test_lock_is_exclusive_and_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app, "data_dir", return_value=Path(tmp)):
                first = app.acquire_instance_lock()
                self.assertIsNotNone(first)
                try:
                    self.assertIsNone(app.acquire_instance_lock())
                finally:
                    app.release_instance_lock(first)
                # Повторный release безопасен, замок снова свободен.
                app.release_instance_lock(first)
                second = app.acquire_instance_lock()
                self.assertIsNotNone(second)
                app.release_instance_lock(second)

    def test_lock_acquire_failure_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app, "data_dir", return_value=Path(tmp)):
                blocker = open(Path(tmp) / "instance.lock", "a+b")
                try:
                    try:
                        import msvcrt
                        blocker.seek(0)
                        msvcrt.locking(blocker.fileno(), msvcrt.LK_NBLCK, 1)
                    except ImportError:
                        import fcntl
                        fcntl.flock(blocker.fileno(),
                                    fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.assertIsNone(app.acquire_instance_lock())
                finally:
                    app.release_instance_lock(blocker)


class FakeShellEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self):
        return [handler() for handler in list(self.handlers)]


class FakeShellWindow:
    def __init__(self):
        self.events = types.SimpleNamespace(
            shown=FakeShellEvent(), loaded=FakeShellEvent(),
            closing=FakeShellEvent())
        self.scripts = []
        self.kwargs = {}
        self.destroy_calls = 0

    def evaluate_js(self, script):
        self.scripts.append(script)
        return True

    def destroy(self):
        self.destroy_calls += 1


class FakeTray:
    instances = []
    start_ok = True

    def __init__(self, on_show=None, on_exit=None, tooltip=""):
        self.on_show = on_show
        self.on_exit = on_exit
        self.tooltip = tooltip
        self.started = False
        self.stopped = False
        FakeTray.instances.append(self)

    def start(self):
        self.started = self.start_ok
        return self.started

    def stop(self):
        self.stopped = True


class FakeWebview:
    def __init__(self):
        self.windows = []
        self.start_kwargs = None
        self.on_start = None

    def create_window(self, title, url, **kwargs):
        window = FakeShellWindow()
        window.title = title
        window.url = url
        window.kwargs = kwargs
        self.windows.append(window)
        return window

    def start(self, **kwargs):
        self.start_kwargs = kwargs
        callback = self.on_start
        if callable(callback):
            callback(self.windows[0] if self.windows else None)


class FakeWindowApi:
    instances = []

    def __init__(self):
        self._window = None
        self._maximized = False
        self._restore_bounds = None
        self.bounds_calls = []
        self.toggle_calls = 0
        self.native_bounds_calls = 0
        self.hide_calls = 0
        self.show_calls = 0
        FakeWindowApi.instances.append(self)

    def _bind(self, window):
        self._window = window

    def hide_window(self):
        self.hide_calls += 1
        return True

    def show_window(self):
        self.show_calls += 1
        return True

    def _set_maximized_bounds(self):
        self.native_bounds_calls += 1

    def _is_maximized(self):
        return self._maximized

    def toggle_maximize(self):
        self.toggle_calls += 1
        self._maximized = not self._maximized
        return self._maximized

    def apply_bounds(self, bounds):
        self.bounds_calls.append(list(bounds))

    def _bounds(self):
        return [0, 0, 1280, 820]

    def get_settings(self):
        return app.settings_snapshot()

    def set_setting(self, name, value):
        return _WINDOW_API.set_setting(self, name, value)


class OpenWindowTests(unittest.TestCase):
    def open(self, saved, bounds_visible=True, minimized=False, tray=False,
             during_start=None):
        FakeWindowApi.instances.clear()
        FakeTray.instances.clear()
        FakeTray.start_ok = True
        webview = FakeWebview()
        webview.on_start = during_start
        patches = [
            mock.patch.object(app, "WindowApi", FakeWindowApi),
            mock.patch.object(app, "TrayIcon", FakeTray),
            mock.patch.object(app, "tray_enabled", return_value=tray),
            mock.patch.object(app, "load_window_state", return_value=saved),
            mock.patch.object(app, "bounds_visible",
                              return_value=bounds_visible),
            mock.patch.object(app, "system_background",
                              return_value="#000"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app, "data_dir",
                                   return_value=Path(tmp)):
                app.open_window(webview, "http://127.0.0.1:8080/", False,
                                minimized)
        return webview, FakeWindowApi.instances[-1]

    def test_maximized_without_saved_bounds_starts_maximized(self):
        webview, api = self.open({"bounds": None, "maximized": True})
        window = webview.windows[0]
        self.assertIn("shell=1", window.url)
        window.events.loaded.fire()
        self.assertEqual(window.scripts, ["setShellMaximized(false)"])
        window.events.shown.fire()
        self.assertEqual(api.toggle_calls, 1)
        self.assertTrue(api._is_maximized())
        self.assertEqual(window.scripts[-1], "setShellMaximized(true)")
        # Повторный shown не применяет геометрию дважды.
        window.events.shown.fire()
        self.assertEqual(api.toggle_calls, 1)

    def test_saved_maximized_bounds_are_applied_on_shown(self):
        saved = {"bounds": [10, 20, 900, 700], "maximized": True}
        webview, api = self.open(saved)
        window = webview.windows[0]
        window.events.shown.fire()
        self.assertEqual(api._restore_bounds, [10, 20, 910, 720])
        self.assertEqual(api.toggle_calls, 1)
        window.events.loaded.fire()
        self.assertEqual(window.scripts[-1], "setShellMaximized(true)")

    def test_saved_normal_bounds_are_applied_and_closing_saves(self):
        saved = {"bounds": [10, 20, 900, 700], "maximized": False}
        webview, api = self.open(saved)
        window = webview.windows[0]
        with mock.patch.object(app, "save_window_state") as save:
            self.assertIsNone(window.events.closing.fire()[0])
            save.assert_not_called()       # окно ещё не показывалось
            window.events.shown.fire()
            self.assertEqual(api.bounds_calls, [[10, 20, 900, 700]])
            self.assertEqual(api.toggle_calls, 0)
            self.assertIsNone(window.events.closing.fire()[0])
            save.assert_called_once_with(api)
        window.events.loaded.fire()
        self.assertEqual(window.scripts[-1], "setShellMaximized(false)")

    def test_offscreen_bounds_are_ignored(self):
        saved = {"bounds": [10, 20, 900, 700], "maximized": False}
        webview, api = self.open(saved, bounds_visible=False)
        window = webview.windows[0]
        self.assertEqual(window.kwargs["width"], 1280)
        self.assertNotIn("hidden", window.kwargs)
        window.events.shown.fire()
        self.assertEqual(api.bounds_calls, [])

    def test_tray_close_hides_and_show_restores_then_exit_stops(self):
        seen = {}

        def during(window):
            api = FakeWindowApi.instances[-1]
            tray = FakeTray.instances[0]
            seen["started"] = tray.started
            window.events.shown.fire()
            with mock.patch.object(app, "save_window_state") as save:
                seen["closing"] = window.events.closing.fire()[0]
                seen["saved"] = save.called
            tray.on_show()
            seen["show_calls"] = api.show_calls
            tray.on_exit()
            seen["stopped"] = tray.stopped
            seen["destroy"] = window.destroy_calls
            seen["hide_calls"] = api.hide_calls

        webview, api = self.open({"bounds": None, "maximized": False},
                                 tray=True, during_start=during)
        window = webview.windows[0]
        self.assertEqual(len(FakeTray.instances), 1)
        self.assertTrue(seen["started"])
        self.assertIs(seen["closing"], False)
        self.assertFalse(seen["saved"])
        self.assertEqual(seen["show_calls"], 1)
        self.assertEqual(seen["hide_calls"], 1)
        self.assertTrue(seen["stopped"])
        self.assertEqual(seen["destroy"], 1)
        self.assertIsNotNone(window)

    def test_runtime_tray_setting_toggles_icon_and_close_behavior(self):
        FakeWindowApi.instances.clear()
        FakeTray.instances.clear()
        FakeTray.start_ok = True
        webview = FakeWebview()
        seen = {}

        def during(window):
            api = FakeWindowApi.instances[-1]
            window.events.shown.fire()
            seen["before"] = len(FakeTray.instances)
            res = api.set_setting("tray", True)
            seen["on_ok"] = res["ok"] and res["tray"]
            seen["after_on"] = len(FakeTray.instances)
            tray = FakeTray.instances[0]
            seen["started"] = tray.started
            seen["closing_on"] = window.events.closing.fire()[0]
            seen["hide_on"] = api.hide_calls
            res = api.set_setting("tray", False)
            seen["off_ok"] = res["ok"] and not res["tray"]
            seen["stopped"] = tray.stopped
            seen["closing_off"] = window.events.closing.fire()[0]
            seen["hide_off"] = api.hide_calls

        webview.on_start = during
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "data_dir", return_value=Path(tmp)), \
                mock.patch.object(app, "WindowApi", FakeWindowApi), \
                mock.patch.object(app, "TrayIcon", FakeTray), \
                mock.patch.object(app, "load_window_state",
                                  return_value={"bounds": None,
                                                "maximized": False}), \
                mock.patch.object(app, "bounds_visible",
                                  return_value=True), \
                mock.patch.object(app, "system_background",
                                  return_value="#000"), \
                mock.patch.object(app, "autostart_enabled",
                                  return_value=False), \
                mock.patch.object(app, "save_window_state") as save:
            app.open_window(webview, "http://127.0.0.1:8080/", False, False)
            self.assertEqual(save.call_count, 1)   # только закрытие после off

        self.assertEqual(seen["before"], 0)
        self.assertTrue(seen["on_ok"])
        self.assertEqual(seen["after_on"], 1)
        self.assertTrue(seen["started"])
        self.assertIs(seen["closing_on"], False)   # закрытие прячет в трей
        self.assertEqual(seen["hide_on"], 1)
        self.assertTrue(seen["off_ok"])
        self.assertTrue(seen["stopped"])
        self.assertIsNone(seen["closing_off"])     # теперь закрытие обычное
        self.assertEqual(seen["hide_off"], 1)

    def test_tray_start_failure_allows_normal_close(self):
        with mock.patch.object(FakeTray, "start_ok", False):
            webview, api = self.open({"bounds": None, "maximized": False},
                                     tray=True)
        window = webview.windows[0]
        window.events.shown.fire()
        with mock.patch.object(app, "save_window_state") as save:
            self.assertIsNone(window.events.closing.fire()[0])
            save.assert_called_once_with(api)
        self.assertEqual(api.hide_calls, 0)

    def test_minimized_starts_hidden_and_reveal_stops_temp_tray(self):
        saved = {"bounds": [10, 20, 900, 700], "maximized": False}
        seen = {}

        def during(window):
            api = FakeWindowApi.instances[-1]
            tray = FakeTray.instances[0]
            seen["started"] = tray.started
            # shown от pywebview при скрытом старте не показывает окно и не
            # применяет геометрию раньше времени.
            window.events.shown.fire()
            seen["bounds_before"] = list(api.bounds_calls)
            seen["show_before"] = api.show_calls
            tray.on_show()
            seen["bounds_after"] = list(api.bounds_calls)
            seen["show_after"] = api.show_calls
            seen["stopped"] = tray.stopped
            # После показа окно закрывается обычно.
            with mock.patch.object(app, "save_window_state") as save:
                seen["closing"] = window.events.closing.fire()[0]
                seen["saved"] = save.called
            seen["hide"] = api.hide_calls

        webview, api = self.open(saved, minimized=True, tray=False,
                                 during_start=during)
        window = webview.windows[0]
        self.assertIs(window.kwargs["hidden"], True)
        self.assertEqual(len(FakeTray.instances), 1)
        self.assertTrue(seen["started"])
        self.assertEqual(seen["bounds_before"], [])
        self.assertEqual(seen["show_before"], 0)
        self.assertEqual(seen["bounds_after"], [[10, 20, 900, 700]])
        self.assertEqual(seen["show_after"], 1)
        self.assertTrue(seen["stopped"])     # трей был временным (настройка off)
        self.assertIsNone(seen["closing"])
        self.assertTrue(seen["saved"])
        self.assertEqual(seen["hide"], 0)

    def test_minimized_with_tray_setting_keeps_tray_for_close(self):
        seen = {}

        def during(window):
            api = FakeWindowApi.instances[-1]
            tray = FakeTray.instances[0]
            window.events.shown.fire()
            tray.on_show()
            seen["show"] = api.show_calls
            seen["stopped"] = tray.stopped
            seen["closing"] = window.events.closing.fire()[0]
            seen["hide"] = api.hide_calls

        self.open({"bounds": None, "maximized": False},
                  minimized=True, tray=True, during_start=during)
        self.assertEqual(seen["show"], 1)
        self.assertFalse(seen["stopped"])
        self.assertIs(seen["closing"], False)
        self.assertEqual(seen["hide"], 1)

    def test_bridge_activator_reveals_window_from_tray(self):
        seen = {}

        def during(window):
            api = FakeWindowApi.instances[-1]
            window.events.shown.fire()
            seen["callable"] = callable(server.WINDOW_ACTIVATOR)
            seen["ok"] = server.WINDOW_ACTIVATOR()
            seen["show"] = api.show_calls

        webview, api = self.open({"bounds": None, "maximized": False},
                                 tray=True, minimized=True,
                                 during_start=during)
        self.assertTrue(seen["callable"])
        self.assertTrue(seen["ok"])
        self.assertEqual(seen["show"], 1)
        self.assertIsNone(server.WINDOW_ACTIVATOR)


class RunFlowTests(unittest.TestCase):
    def test_second_instance_activates_running_window(self):
        fake_webview = types.ModuleType("webview")
        with mock.patch.dict(sys.modules, {"webview": fake_webview}), \
                mock.patch.object(app, "bridge_alive", return_value=False), \
                mock.patch.object(app, "acquire_instance_lock",
                                  return_value=None), \
                mock.patch.object(app, "running_bridge_url",
                                  return_value="http://127.0.0.1:8321/"), \
                mock.patch.object(app, "wake_running_instance",
                                  return_value=True) as wake, \
                mock.patch.object(app, "open_window") as opened, \
                mock.patch.object(app, "start_bridge") as start:
            self.assertEqual(app.run(), 0)
        wake.assert_called_once_with("http://127.0.0.1:8321/", show=True)
        opened.assert_not_called()
        start.assert_not_called()

    def test_running_default_bridge_activation_avoids_second_window(self):
        fake_webview = types.ModuleType("webview")
        with mock.patch.dict(sys.modules, {"webview": fake_webview}), \
                mock.patch.object(app, "bridge_alive", return_value=True), \
                mock.patch.object(app, "wake_running_instance",
                                  return_value=True) as wake, \
                mock.patch.object(app, "acquire_instance_lock") as lock, \
                mock.patch.object(app, "open_window") as opened:
            self.assertEqual(app.run(), 0)
        wake.assert_called_once_with("http://127.0.0.1:8080/", show=True)
        opened.assert_not_called()
        lock.assert_not_called()

    def test_unauthorized_default_bridge_starts_own_instance(self):
        class FakeSrv:
            def serve_forever(self):
                pass

            def shutdown(self):
                pass

            def server_close(self):
                pass

        fake_webview = types.ModuleType("webview")
        lock = object()
        with mock.patch.dict(sys.modules, {"webview": fake_webview}), \
                mock.patch.object(app, "bridge_alive",
                                  return_value=False) as alive, \
                mock.patch.object(app, "wake_running_instance") as wake, \
                mock.patch.object(app, "acquire_instance_lock",
                                  return_value=lock), \
                mock.patch.object(app, "start_bridge",
                                  return_value=(FakeSrv(), 9001)) as start, \
                mock.patch.object(app, "wait_ready",
                                  return_value=True), \
                mock.patch.object(app, "write_bridge_info") as wrote, \
                mock.patch.object(app, "clear_bridge_info"), \
                mock.patch.object(app, "bridge_window_url",
                                  return_value="http://127.0.0.1:9001/?token=tok") as win_url, \
                mock.patch.object(app, "open_window") as opened, \
                mock.patch.object(app, "release_instance_lock") as release, \
                mock.patch.object(server.PLAYER, "close"), \
                mock.patch.object(server.QUEUE, "flush"):
            self.assertEqual(app.run(), 0)
        alive.assert_called_once_with(app.DEFAULT_PORT)
        wake.assert_not_called()
        start.assert_called_once_with()
        wrote.assert_called_once_with(9001)
        win_url.assert_called_once_with("http://127.0.0.1:9001/", 9001)
        opened.assert_called_once_with(
            fake_webview, "http://127.0.0.1:9001/?token=tok", False, False)
        release.assert_called_once_with(lock)

    def test_minimized_second_instance_exits_without_window(self):
        fake_webview = types.ModuleType("webview")
        with mock.patch.dict(sys.modules, {"webview": fake_webview}), \
                mock.patch.object(app, "bridge_alive", return_value=False), \
                mock.patch.object(app, "acquire_instance_lock",
                                  return_value=None), \
                mock.patch.object(app, "running_bridge_url",
                                  return_value="http://127.0.0.1:8321/"), \
                mock.patch.object(app, "wake_running_instance",
                                  return_value=True) as wake, \
                mock.patch.object(app, "open_window") as opened, \
                mock.patch.object(app, "start_bridge") as start:
            self.assertEqual(app.run(minimized=True), 0)
        wake.assert_called_once_with("http://127.0.0.1:8321/", show=False)
        opened.assert_not_called()
        start.assert_not_called()

    def test_minimized_flag_is_passed_to_window(self):
        fake_webview = types.ModuleType("webview")
        with mock.patch.dict(sys.modules, {"webview": fake_webview}), \
                mock.patch.object(app, "bridge_alive", return_value=False), \
                mock.patch.object(app, "acquire_instance_lock",
                                  return_value=None), \
                mock.patch.object(app, "running_bridge_url",
                                  return_value="http://127.0.0.1:8321/"), \
                mock.patch.object(app, "wake_running_instance",
                                  return_value=False) as wake, \
                mock.patch.object(app, "open_window") as opened, \
                mock.patch.object(app, "start_bridge") as start:
            self.assertEqual(app.run(minimized=True), 0)
        wake.assert_called_once_with("http://127.0.0.1:8321/", show=False)
        opened.assert_called_once_with(fake_webview,
                                       "http://127.0.0.1:8321/", False, True)
        start.assert_not_called()

    def test_main_minimized_flag_and_smoke_test(self):
        with mock.patch.object(app, "setup_environment") as env, \
                mock.patch.object(app, "setup_logging") as log, \
                mock.patch.object(app, "run", return_value=0) as run:
            self.assertEqual(app.main(["--minimized"]), 0)
        env.assert_called_once_with(smoke=False)
        log.assert_called_once_with()
        run.assert_called_once_with(debug=False, minimized=True)

        with mock.patch.object(app, "setup_environment"), \
                mock.patch.object(app, "setup_logging") as log, \
                mock.patch.object(app, "smoke_test", return_value=0) as smoke:
            self.assertEqual(app.main(["--smoke-test"]), 0)
        smoke.assert_called_once_with()
        log.assert_not_called()

    def test_first_instance_cleanup_order_on_error(self):
        events = []

        class FakeSrv:
            def serve_forever(self):
                events.append("serve")

            def shutdown(self):
                events.append("shutdown")

            def server_close(self):
                events.append("server_close")

        fake_webview = types.ModuleType("webview")
        lock = object()
        srv = FakeSrv()
        with mock.patch.dict(sys.modules, {"webview": fake_webview}), \
                mock.patch.object(app, "bridge_alive", return_value=False), \
                mock.patch.object(app, "acquire_instance_lock",
                                  return_value=lock), \
                mock.patch.object(app, "release_instance_lock") as release, \
                mock.patch.object(app, "start_bridge",
                                  return_value=(srv, 8123)), \
                mock.patch.object(app, "wait_ready", return_value=True), \
                mock.patch.object(app, "write_bridge_info") as wrote, \
                mock.patch.object(app, "clear_bridge_info") as cleared, \
                mock.patch.object(app, "open_window",
                                  side_effect=RuntimeError("boom")), \
                mock.patch.object(server.QUEUE, "flush",
                                  side_effect=lambda: events.append("flush")), \
                mock.patch.object(server.PLAYER, "close",
                                  side_effect=lambda: events.append("player")):
            with self.assertRaises(RuntimeError):
                app.run()
        wrote.assert_called_once_with(8123)
        cleared.assert_called_once_with(8123)
        self.assertEqual(events, ["serve", "flush", "player", "shutdown",
                                  "server_close"])
        release.assert_called_once_with(lock)

    def test_startup_failure_releases_lock_without_touching_server(self):
        fake_webview = types.ModuleType("webview")
        lock = object()
        with mock.patch.dict(sys.modules, {"webview": fake_webview}), \
                mock.patch.object(app, "bridge_alive", return_value=False), \
                mock.patch.object(app, "acquire_instance_lock",
                                  return_value=lock), \
                mock.patch.object(app, "start_bridge",
                                  side_effect=RuntimeError("no port")), \
                mock.patch.object(app, "release_instance_lock") as release, \
                mock.patch.object(server, "PLAYER") as player, \
                mock.patch.object(server, "QUEUE") as queue:
            with self.assertRaises(RuntimeError):
                app.run()
        release.assert_called_once_with(lock)
        player.close.assert_called_once()
        queue.flush.assert_called_once()


class LoggingTests(unittest.TestCase):
    def test_setup_logging_rotates_and_replaces_bad_chars(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.log"
            path.write_bytes(b"x" * 1_000_001)
            old_out, old_err = sys.stdout, sys.stderr
            stream = None
            try:
                with mock.patch.object(app, "data_dir",
                                       return_value=Path(tmp)):
                    app.setup_logging()
                stream = sys.stdout
                self.assertIs(sys.stderr, stream)
                self.assertTrue((Path(tmp) / "app.log.1").exists())
                stream.write("bad \ud800 ok\n")
                stream.flush()
            finally:
                sys.stdout, sys.stderr = old_out, old_err
                if stream is not None:
                    stream.close()
            text = (Path(tmp) / "app.log").read_text(encoding="utf-8")
            self.assertIn("ok", text)

    def test_exception_hooks_write_traceback_and_ignore_noise(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "app.log"
            old_out, old_err = sys.stdout, sys.stderr
            stream = None
            try:
                with mock.patch.object(app, "data_dir", return_value=Path(tmp)):
                    app.setup_logging()
                stream = sys.stderr
                # Шум отключённых клиентов и Ctrl+C в лог не пишем.
                app._log_exception(KeyboardInterrupt, KeyboardInterrupt(), None)
                app._log_exception(ConnectionAbortedError,
                                   ConnectionAbortedError(10053, "aborted"), None)
                app._log_thread_exception(types.SimpleNamespace(
                    exc_type=ConnectionAbortedError,
                    exc_value=ConnectionAbortedError(10053, "aborted"),
                    exc_traceback=None, thread=None))
                self.assertEqual(path.read_text(encoding="utf-8"), "")

                try:
                    raise ValueError("boom")
                except ValueError:
                    exc_type, exc_value, exc_tb = sys.exc_info()
                    app._log_exception(exc_type, exc_value, exc_tb)
                try:
                    raise RuntimeError("thread boom")
                except RuntimeError:
                    exc_type, exc_value, exc_tb = sys.exc_info()
                    app._log_thread_exception(types.SimpleNamespace(
                        exc_type=exc_type, exc_value=exc_value,
                        exc_traceback=exc_tb,
                        thread=types.SimpleNamespace(name="Worker")))
                text = path.read_text(encoding="utf-8")
                self.assertIn("ValueError: boom", text)
                self.assertIn("Исключение в потоке Worker:", text)
                self.assertIn("RuntimeError: thread boom", text)
            finally:
                sys.stdout, sys.stderr = old_out, old_err
                if stream is not None:
                    stream.close()

    def test_clear_log_truncates_open_log_stream(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "data_dir", return_value=Path(tmp)):
            path = Path(tmp) / "app.log"
            old_out, old_err = sys.stdout, sys.stderr
            stream = None
            try:
                app.setup_logging()
                stream = sys.stderr
                stream.write("old error\n")
                stream.flush()
                self.assertGreater(path.stat().st_size, 0)
                self.assertTrue(app.clear_log_file()["ok"])
                self.assertEqual(path.stat().st_size, 0)
                stream.write("new\n")
                stream.flush()
                self.assertEqual(path.read_text(encoding="utf-8"), "new\n")
            finally:
                sys.stdout, sys.stderr = old_out, old_err
                if stream is not None:
                    stream.close()


class ShellSettingsTests(unittest.TestCase):
    def test_settings_roundtrip_and_bad_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app, "data_dir", return_value=Path(tmp)):
                self.assertEqual(app.load_settings(), {"tray": False})
                self.assertFalse(app.tray_enabled())
                self.assertTrue(app.save_settings({"tray": True}))
                self.assertEqual(app.load_settings(), {"tray": True})
                self.assertTrue(app.tray_enabled())
                path = app.settings_path()
                path.write_bytes(b'\xef\xbb\xbf{"tray": 1, "extra": true}')
                self.assertEqual(app.load_settings(), {"tray": True})
                path.write_text("{broken", encoding="utf-8")
                self.assertEqual(app.load_settings(), {"tray": False})
                path.write_text("[1, 2]", encoding="utf-8")
                self.assertEqual(app.load_settings(), {"tray": False})
                path.write_text('{"tray": 0}', encoding="utf-8")
                self.assertEqual(app.load_settings(), {"tray": False})

    def test_autostart_with_fake_registry(self):
        class FakeKey:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class FakeWinreg:
            HKEY_CURRENT_USER = object()
            KEY_SET_VALUE = 1
            REG_SZ = 1

            def __init__(self):
                self.values = {}

            def CreateKeyEx(self, root, path, reserved, access):
                return FakeKey()

            def OpenKey(self, root, path):
                return FakeKey()

            def SetValueEx(self, key, name, reserved, typ, value):
                self.values[name] = value

            def QueryValueEx(self, key, name):
                if name not in self.values:
                    raise FileNotFoundError(name)
                return self.values[name], self.REG_SZ

            def DeleteValue(self, key, name):
                if name not in self.values:
                    raise FileNotFoundError(name)
                del self.values[name]

        fake = FakeWinreg()
        with mock.patch.dict(sys.modules, {"winreg": fake}):
            self.assertFalse(app.autostart_enabled())
            self.assertTrue(app.set_autostart(True))
            self.assertTrue(app.autostart_enabled())
            command = fake.values[app.AUTOSTART_NAME]
            self.assertIn("--minimized", command)
            self.assertIn("app.py", command)
            self.assertTrue(app.set_autostart(False))
            self.assertFalse(app.autostart_enabled())
            self.assertTrue(app.set_autostart(False))   # повторное удаление safe
        with mock.patch.dict(sys.modules, {"winreg": None}):
            self.assertFalse(app.autostart_enabled())
            self.assertFalse(app.set_autostart(True))

    def test_autostart_command_for_frozen_exe(self):
        with mock.patch.object(app.sys, "frozen", True, create=True), \
                mock.patch.object(app.sys, "executable",
                                  r"C:\Apps\HiByPlayer.exe"):
            self.assertEqual(app.autostart_command(),
                             '"C:\\Apps\\HiByPlayer.exe" --minimized')

    def test_settings_snapshot_has_paths_and_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "settings.json").write_text('{"tray": true}',
                                                  encoding="utf-8")
            with mock.patch.object(app, "data_dir", return_value=Path(tmp)), \
                    mock.patch.object(app, "autostart_enabled",
                                      return_value=True):
                snap = app.settings_snapshot()
        self.assertTrue(snap["ok"])
        self.assertTrue(snap["available"])
        self.assertTrue(snap["tray"])
        self.assertTrue(snap["autostart"])
        self.assertEqual(snap["log_path"], str(Path(tmp) / "app.log"))
        self.assertEqual(snap["log_folder"], str(Path(tmp)))

    def test_window_api_settings_and_log_actions(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "data_dir", return_value=Path(tmp)), \
                mock.patch.object(app, "autostart_enabled",
                                  return_value=False), \
                mock.patch.object(app, "set_autostart",
                                  return_value=True) as autostart, \
                mock.patch.object(app, "open_path", return_value=True) as opener:
            api = app.WindowApi()
            sync = mock.Mock()
            api._tray_sync = sync

            res = api.set_setting("tray", "true")
            self.assertTrue(res["ok"])
            self.assertTrue(res["tray"])
            sync.assert_called_once()
            self.assertTrue(app.load_settings()["tray"])

            res = api.set_setting("tray", 0)
            self.assertTrue(res["ok"])
            self.assertFalse(res["tray"])
            self.assertEqual(sync.call_count, 2)

            res = api.set_setting("autostart", True)
            self.assertTrue(res["ok"])
            autostart.assert_called_once_with(True)

            res = api.set_setting("bogus", True)
            self.assertFalse(res["ok"])
            self.assertIn("error", res)
            self.assertTrue(api.get_settings()["available"])

            log = Path(tmp) / "app.log"
            log.write_text("boom\n", encoding="utf-8")
            self.assertEqual(api.open_log(), {"ok": True})
            opener.assert_any_call(log)
            self.assertEqual(api.open_log_folder(), {"ok": True})
            opener.assert_any_call(Path(tmp))
            self.assertEqual(api.clear_log(), {"ok": True})
            self.assertEqual(log.read_text(encoding="utf-8"), "")

    def test_open_log_creates_missing_file_and_reports_failure(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "data_dir", return_value=Path(tmp)), \
                mock.patch.object(app, "open_path", return_value=False):
            res = app.open_log_file()
            self.assertFalse(res["ok"])
            self.assertIn("error", res)
            self.assertTrue((Path(tmp) / "app.log").exists())
            res = app.open_log_folder()
            self.assertFalse(res["ok"])
            self.assertIn("error", res)

    def test_window_api_reports_setting_failures(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "data_dir", return_value=Path(tmp)), \
                mock.patch.object(app, "save_settings",
                                  return_value=False), \
                mock.patch.object(app, "set_autostart",
                                  return_value=False):
            api = app.WindowApi()
            sync = mock.Mock()
            api._tray_sync = sync
            res = api.set_setting("tray", True)
            self.assertFalse(res["ok"])
            self.assertIn("error", res)
            sync.assert_not_called()
            res = api.set_setting("autostart", True)
            self.assertFalse(res["ok"])
            self.assertIn("error", res)


class Win32SetupTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Win32 API доступен только на Windows")
    def test_win32_configures_real_functions(self):
        old = app._USER32
        try:
            app._USER32 = None
            user32 = app._win32()
            self.assertTrue(callable(user32.GetWindowRect))
            self.assertTrue(callable(user32.SetWindowPos))
            hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
            self.assertTrue(hinst)
        finally:
            app._USER32 = old


class TrayIconTests(unittest.TestCase):
    def test_tooltip_is_truncated(self):
        tray = app.TrayIcon(lambda: None, lambda: None, tooltip="x" * 200)
        self.assertEqual(len(tray._tooltip), 127)

    def test_start_fails_without_win32(self):
        tray = app.TrayIcon(lambda: None, lambda: None)
        with mock.patch.object(app, "_win32", side_effect=OSError("no")):
            self.assertFalse(tray.start())
        tray.stop()

    def test_click_callback_dispatches_and_destroy_quits_loop(self):
        shown = threading.Event()
        tray = app.TrayIcon(shown.set, lambda: None)

        class FakeUser32:
            def __init__(self):
                self.quit = None

            def PostQuitMessage(self, code):
                self.quit = code

            def DefWindowProcW(self, *args):
                return 42

        fake = FakeUser32()
        with mock.patch.object(app, "_win32", return_value=fake):
            self.assertEqual(
                tray._wndproc(None, tray._callback_msg, 0, tray.WM_LBUTTONUP),
                0)
            self.assertTrue(shown.wait(2.0))
            self.assertEqual(tray._wndproc(None, tray.WM_DESTROY, 0, 0), 0)
            self.assertEqual(fake.quit, 0)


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
            self.assertIsInstance(srv, server.BoundedThreadingHTTPServer)
            self.assertGreater(srv.max_threads, server.Hub.MAX_CLIENTS)
        finally:
            srv.server_close()

    def test_host_allowlist_blocks_dns_rebinding_names(self):
        self.assertTrue(server._host_header_allowed(
            "127.0.0.1:8080", "127.0.0.1"))
        self.assertTrue(server._host_header_allowed(
            "localhost:%d" % 8080, "127.0.0.1"))
        self.assertTrue(server._host_header_allowed(
            "[::1]:8080", "::1"))
        self.assertFalse(server._host_header_allowed(
            "evil.example:8080", "127.0.0.1"))
        self.assertFalse(server._host_header_allowed(
            "127.0.0.1.evil.example", "127.0.0.1"))
        self.assertFalse(server._host_header_allowed(
            "192.168.1.5:8080", "127.0.0.1"))
        self.assertTrue(server._host_header_allowed(
            "192.168.1.5:8080", "0.0.0.0"))
        self.assertFalse(server._host_header_allowed(
            "evil.example:8080", "0.0.0.0"))
        self.assertFalse(server._host_header_allowed("", "127.0.0.1"))
        self.assertFalse(server._host_header_allowed(None, "127.0.0.1"))
        with mock.patch.object(server, "EXTRA_HOST_NAMES",
                               frozenset({"player.local"})):
            self.assertTrue(server._host_header_allowed(
                "player.local:8080", "127.0.0.1"))

    def test_host_port_parser_and_player_target_validation(self):
        self.assertEqual(server.split_host_port("192.168.1.5:4001"),
                         ("192.168.1.5", 4001))
        self.assertEqual(server.split_host_port("[fe80::1]:4002"),
                         ("fe80::1", 4002))
        self.assertEqual(server.split_host_port("hiby", 4001),
                         ("hiby", 4001))
        for bad in ("", "host:", "host:0", "host:70000", "host:abc",
                    "a b:4001", "http://host", "::1", "[::1]:"):
            with self.assertRaises(ValueError):
                server.split_host_port(bad)
        for bad in ("8.8.8.8", "8.8.8.8:4001", "0.0.0.0", "224.0.0.1",
                    "example.com:4001", "bad_host"):
            with self.assertRaises(ValueError):
                server.validate_player_host(bad)
        for good in ("127.0.0.1", "192.168.1.42:4001", "localhost",
                     "hiby-player", "player.local:4002",
                     "[fe80::1]:4001", "[::1]"):
            self.assertEqual(server.validate_player_host(good), good)


class HubTests(unittest.TestCase):
    def test_subscribers_are_limited(self):
        hub = server.Hub()
        hub.MAX_CLIENTS = 2
        first = hub.subscribe()
        second = hub.subscribe()
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNone(hub.subscribe())
        hub.unsubscribe(first)
        third = hub.subscribe()
        self.assertIsNotNone(third)
        hub.unsubscribe(second)
        hub.unsubscribe(third)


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

    def test_set_favourite_uses_cache_without_rereading_player_list(self):
        player = server.Player(server.Hub())
        calls = []

        class Link:
            def add_to_playlist(self, source, playlist, uuids):
                calls.append("add")
                return [1]

            def remove_from_playlist(self, playlist, uuids):
                calls.append("remove")
                return [1]

            def list_size(self, uri):
                calls.append("list_size")
                return 3

            def list_page(self, uri, start, end):
                calls.append("list_page")
                return [{"uuid": "u%d" % i} for i in range(start, end + 1)]

        player.link = Link()
        player.fav_cache = {"uuids": ["u1"], "at": time.time()}
        with mock.patch.object(player, "_sync_favourites"):
            r = player.set_favourite("u2", True)
        self.assertTrue(r["ok"])
        self.assertEqual(r["uuids"], ["u1", "u2"])
        self.assertEqual(calls, ["add"])

        with mock.patch.object(player, "_sync_favourites"):
            r = player.set_favourite("u1", False)
        self.assertEqual(r["uuids"], ["u2"])
        self.assertEqual(calls, ["add", "remove"])

    def test_set_favourite_without_cache_does_not_read_list(self):
        player, _calls = self.make_player()
        list_calls = []
        link = player.link

        def size(uri):
            list_calls.append("size")
            return 3

        def page(uri, start, end):
            list_calls.append("page")
            return []

        link.list_size = size
        link.list_page = page
        player.fav_cache = None
        with mock.patch.object(player, "_sync_favourites"):
            r = player.set_favourite("u1", True)
        self.assertTrue(r["ok"])
        self.assertEqual(r["uuids"], [])
        self.assertEqual(list_calls, [])
        self.assertIsNone(player.fav_cache)

    def test_favourites_parallel_requests_read_player_once(self):
        player = server.Player(server.Hub())
        started, release = threading.Event(), threading.Event()
        calls = []

        class Link:
            def list_size(self, uri):
                calls.append(("size", uri))
                started.set()
                release.wait(5)
                return 2

            def list_page(self, uri, start, end):
                calls.append(("page", uri, start, end))
                return [{"uuid": "u%d" % i} for i in range(start, end + 1)]

        player.link = Link()
        out = []
        threads = [threading.Thread(target=lambda: out.append(player.favourites()))
                   for _ in range(3)]
        for t in threads:
            t.start()
        self.assertTrue(started.wait(3))
        time.sleep(0.05)          # остальные потоки успевают встать в ожидание
        release.set()
        for t in threads:
            t.join(3)
            self.assertFalse(t.is_alive())
        self.assertEqual(out, [["u0", "u1"]] * 3)
        self.assertEqual([c[0] for c in calls], ["size", "page"])

    def test_stale_favourites_response_does_not_override_local_change(self):
        player = server.Player(server.Hub())
        started, release = threading.Event(), threading.Event()

        class Link:
            def list_size(self, uri):
                started.set()
                release.wait(5)
                return 1

            def list_page(self, uri, start, end):
                return [{"uuid": "old"}]

            def add_to_playlist(self, source, playlist, uuids):
                return [1]

        player.link = Link()
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("fav", player.favourites()))
        t.start()
        self.assertTrue(started.wait(3))
        with mock.patch.object(player, "_sync_favourites"):
            player.fav_cache = {"uuids": ["old"], "at": time.time()}
            player.set_favourite("new", True)
        release.set()
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertEqual(out["fav"], ["old", "new"])
        self.assertEqual(player.favourites(), ["old", "new"])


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

    def test_next_at_last_wraps_queue(self):
        queue = self.make_queue()
        queue.play_index(0)

        self.assertEqual(queue.next_item()["uuid"], "u2")
        self.assertEqual(queue.next_item()["uuid"], "u1")
        self.assertTrue(queue.snapshot()["owner"])
        self.assertEqual(queue.snapshot()["pos"], 0)

    def test_prev_at_first_wraps_to_last(self):
        queue = self.make_queue()
        queue.play_index(0)

        self.assertEqual(queue.prev_item()["uuid"], "u2")
        self.assertEqual(queue.snapshot()["pos"], 1)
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

    def test_add_next_on_dormant_queue_only_fills_list(self):
        queue = self.make_queue()
        queue.play_index(0)
        queue.deactivate()             # очередь выключена, курсор сохранён

        queue.add([{"uuid": "ux", "name": "Next", "uri": "x"}], "next")

        snapshot = queue.full()
        self.assertEqual([item["uuid"] for item in snapshot["items"]],
                         ["u1", "ux", "u2"])
        self.assertEqual(snapshot["pos"], 0)
        self.assertFalse(snapshot["owner"])

    def test_shuffle_reorders_upcoming_and_off_keeps_order(self):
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
        self.assertEqual([item["uuid"] for item in queue.full()["items"]],
                         after)
        self.assertEqual(queue.full()["mode"], 1)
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
        self.assertEqual([item["uuid"] for item in queue.full()["items"]],
                         ["u1", "u6", "u5", "u4", "u3", "u2"])
        queue.play_index(1)                   # сыграли u6
        queue.play_index(2)                   # сыграли u5, он теперь текущий

        queue.set_shuffle(False)              # порядок остаётся как есть

        self.assertEqual([item["uuid"] for item in queue.full()["items"]],
                         ["u1", "u6", "u5", "u4", "u3", "u2"])
        self.assertEqual(queue.full()["pos"], 2)
        self.assertEqual(queue.next_item()["uuid"], "u4")

        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)           # новый цикл - снова только хвост
        order = [item["uuid"] for item in queue.full()["items"]]
        self.assertEqual(order[:4], ["u1", "u6", "u5", "u4"])
        self.assertEqual(sorted(order[4:]), ["u2", "u3"])

    def test_move_current_track_keeps_cursor_on_it(self):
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

    def test_clear_resets_queue_mode_order_and_pending(self):
        queue = self.make_queue()
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)
        self.assertTrue(queue.full()["shuffle"])

        queue.clear()

        snapshot = queue.full()
        self.assertEqual(snapshot["count"], 0)
        self.assertEqual(snapshot["pos"], -1)
        self.assertFalse(snapshot["owner"])
        self.assertEqual(snapshot["mode"], 1)
        self.assertFalse(snapshot["shuffle"])
        self.assertIsNone(queue.pending)

        queue.add([{"uuid": "ux", "name": "Next"}], "next")
        self.assertFalse(queue.full()["owner"])   # добавление не запускает очередь

    def test_queue_modes_cycle_keep_shuffled_order(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 7)], "end")
        queue.play_index(0)
        queue.note_uuid("u1")
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            self.assertTrue(queue.set_mode(4))
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u6", "u5", "u4", "u3", "u2"])
        self.assertEqual(queue.full()["mode"], 4)

        self.assertTrue(queue.set_mode(2))        # выходим из шаффла в повтор всех
        self.assertEqual(queue.full()["mode"], 2)
        self.assertFalse(queue.full()["shuffle"])
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u6", "u5", "u4", "u3", "u2"])

        self.assertTrue(queue.set_mode(3))        # повтор текущего
        self.assertEqual(queue.full()["mode"], 3)
        self.assertEqual(queue.next_item(auto=True)["uuid"], "u1")
        self.assertEqual(queue.full()["pos"], 0)
        self.assertEqual(queue.next_item()["uuid"], "u6")   # ручной next идёт дальше
        self.assertEqual(queue.full()["pos"], 1)

    def test_shuffle_history_survives_repeated_mode_switches(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 6)], "end")
        queue.play_index(0)
        queue.note_uuid("u1")
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_mode(4)                     # u1, u5, u4, u3, u2
            self.assertEqual(queue.next_item()["uuid"], "u5")
            self.assertEqual(queue.next_item()["uuid"], "u4")
            queue.set_mode(1)                     # порядок не меняется
            order = [it["uuid"] for it in queue.full()["items"]]
            self.assertEqual(order, ["u1", "u5", "u4", "u3", "u2"])
            queue.set_mode(2)
            queue.set_mode(3)
            queue.set_mode(4)                     # снова только непрослушанный хвост
            order = [it["uuid"] for it in queue.full()["items"]]
            self.assertEqual(order, ["u1", "u5", "u4", "u2", "u3"])
            self.assertEqual(queue.next_item()["uuid"], "u2")
            queue.set_mode(1)
            self.assertEqual(queue.next_item()["uuid"], "u3")
            # Ни один уже сыгранный трек не вернулся в предстоящие.
            self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                             ["u1", "u5", "u4", "u2", "u3"])

    def test_shuffle_start_new_cycle_without_repeats(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 5)], "end")
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_mode(4)
            seen = ["u1"]
            for _ in range(3):
                seen.append(queue.next_item()["uuid"])
        self.assertEqual(sorted(seen), ["u1", "u2", "u3", "u4"])
        self.assertEqual(queue.full()["pos"], 3)

    def test_prev_wrap_keeps_current_order_after_shuffle_off(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 5)], "end")
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)           # u1, u4, u3, u2
        queue.play_index(1)                   # u4
        queue.set_shuffle(False)              # u1, u4, u3, u2
        self.assertEqual(queue.prev_item()["uuid"], "u1")

        self.assertEqual(queue.prev_item()["uuid"], "u2")
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u4", "u3", "u2"])
        self.assertEqual(queue.full()["pos"], 3)

    def test_shuffle_off_keeps_order_and_wraps_current_order(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 7)], "end")
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)           # u1, u6, u5, u4, u3, u2
        queue.play_index(1)                   # сыграли u6
        queue.play_index(2)                   # сыграли u5
        queue.set_shuffle(False)

        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u6", "u5", "u4", "u3", "u2"])
        self.assertEqual(queue.next_item()["uuid"], "u4")
        self.assertEqual(queue.next_item()["uuid"], "u3")
        self.assertEqual(queue.next_item()["uuid"], "u2")
        # Круг закончился - обычный режим зацикливает текущий порядок.
        self.assertEqual(queue.next_item()["uuid"], "u1")
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u6", "u5", "u4", "u3", "u2"])
        self.assertEqual(queue.full()["pos"], 0)
        self.assertEqual(queue.next_item()["uuid"], "u6")

    def test_shuffle_cycle_wrap_reshuffles_full_list(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 6)], "end")
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)           # u1, u5, u4, u3, u2
            for expected in ("u5", "u4", "u3", "u2"):
                self.assertEqual(queue.next_item()["uuid"], expected)
            # Зацикливание в шаффле начинает новый перемешанный круг,
            # не повторяя только что игравший трек первым.
            self.assertEqual(queue.next_item()["uuid"], "u1")
            self.assertEqual(queue.full()["pos"], 0)
            self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                             ["u1", "u3", "u4", "u5", "u2"])
            self.assertTrue(queue.set_shuffle(False))

        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u3", "u4", "u5", "u2"])
        self.assertEqual(queue.next_item()["uuid"], "u3")

    def test_queue_mutations_keep_shuffled_order(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 5)], "end")
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)           # u1, u4, u3, u2
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u4", "u3", "u2"])
        queue.add([{"uuid": "ux", "name": "X"}], "end")
        queue.add([{"uuid": "uy", "name": "Y"}], "next")
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "uy", "u4", "u3", "u2", "ux"])
        self.assertEqual(queue.full()["pos"], 0)
        self.assertEqual(queue.full()["mode"], 4)

        uy_id = queue.items[1]["id"]
        self.assertTrue(queue.remove(uy_id))
        ux_id = queue.items[-1]["id"]
        self.assertTrue(queue.move(ux_id, 0))
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["ux", "u1", "u4", "u3", "u2"])
        self.assertEqual(queue.items[queue.pos]["uuid"], "u1")
        self.assertEqual(queue.full()["pos"], 1)

    def test_move_in_shuffled_tail_keeps_cursor_and_order(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 5)], "end")
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)           # u1, u4, u3, u2
        queue.play_index(1)                   # u4
        queue.set_shuffle(False)              # u1, u4, u3, u2
        items = queue.full()["items"]
        u2_id = next(it["id"] for it in items if it["uuid"] == "u2")

        self.assertTrue(queue.move(u2_id, 2))  # u1, u4, u2, u3
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u4", "u2", "u3"])
        self.assertEqual(queue.full()["pos"], 1)
        self.assertEqual(queue.next_item()["uuid"], "u2")
        self.assertEqual(queue.next_item()["uuid"], "u3")
        self.assertEqual(queue.next_item()["uuid"], "u1")

    def test_reshuffle_pending_reorders_upcoming_only(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 5)], "end")
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)           # u1, u4, u3, u2
        queue.add([{"uuid": "ux", "name": "X"},
                   {"uuid": "uy", "name": "Y"}], "end")
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            self.assertTrue(queue.reshuffle_pending())
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "uy", "ux", "u2", "u3", "u4"])
        self.assertEqual(queue.full()["mode"], 4)

        self.assertTrue(queue.set_mode(1))
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "uy", "ux", "u2", "u3", "u4"])

    def test_move_is_allowed_while_shuffle_active(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(1, 4)], "end")
        queue.play_index(0)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()):
            queue.set_shuffle(True)
        order = [it["uuid"] for it in queue.full()["items"]]
        self.assertEqual(order, ["u1", "u3", "u2"])
        item_id = queue.full()["items"][1]["id"]

        self.assertTrue(queue.move(item_id, 2))
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u2", "u3"])
        self.assertEqual(queue.full()["pos"], 0)

    def test_manual_change_during_pending_cancels_transition(self):
        queue = self.make_queue()
        queue.play_index(1)            # ждём u2
        queue.note_uuid("foreign")     # пользователь сам переключил плеер
        self.assertFalse(queue.snapshot()["owner"])
        self.assertIsNone(queue.pending)
        played = []

        class FakePlayer:
            def snapshot(self):
                return {"uuid": "foreign", "play_state": 1, "progress": 1000,
                        "progress_at": time.time(), "meta": {"duration": 1200}}

            def play(self, body, from_queue=False):
                played.append(body)
                return {"ok": True}

        self.assertFalse(queue.tick(FakePlayer()))
        self.assertEqual(played, [])

    def test_pending_timeout_does_not_start_next_over_foreign(self):
        queue = self.make_queue()
        queue.play_index(0)
        queue.next_item()              # ждём u2, но на плеере оказался чужой трек
        queue.pending["until"] = time.time() - 1
        played = []

        class FakePlayer:
            def snapshot(self):
                return {"uuid": "foreign", "play_state": 1, "progress": 1000,
                        "progress_at": time.time(), "meta": {"duration": 1200}}

            def play(self, body, from_queue=False):
                played.append(body)
                return {"ok": True}

        self.assertFalse(queue.tick(FakePlayer()))
        self.assertFalse(queue.snapshot()["owner"])
        self.assertEqual(played, [])

    def test_pending_expects_target_and_ignores_only_previous_track(self):
        queue = self.make_queue()
        queue.play_index(0)
        queue.next_item()              # цель u2, прошлый u1
        queue.note_uuid("u1")          # запоздавший сигнал прошлого трека
        self.assertEqual(queue.snapshot()["pos"], 1)
        self.assertIsNotNone(queue.pending)
        queue.note_uuid("u2")          # цель подтверждена
        self.assertIsNone(queue.pending)
        self.assertTrue(queue.snapshot()["owner"])

    def test_removed_current_track_keeps_detached_uuid_as_origin(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1", "name": "One"},
                   {"uuid": "u2", "name": "Two"},
                   {"uuid": "u3", "name": "Three"}], "end")
        queue.play_index(1)            # ждём u2
        queue.note_uuid("u2")          # u2 играет
        current = queue.full()["items"][1]
        queue.remove(current["id"])

        self.assertEqual(queue.detached_uuid, "u2")
        self.assertEqual(queue.snapshot()["pos"], 0)

        nxt = queue.next_item()        # шаг вперёд - u3, а не предшественник u1
        self.assertEqual(nxt["uuid"], "u3")
        self.assertEqual(queue.pending["from"], "u2")
        self.assertIsNone(queue.pending["from_id"])
        queue.note_uuid("u2")          # запоздавший сигнал удалённого трека
        self.assertIsNotNone(queue.pending)
        self.assertTrue(queue.snapshot()["owner"])
        queue.note_uuid("u3")          # цель подтверждена
        self.assertIsNone(queue.pending)
        self.assertIsNone(queue.detached_uuid)
        self.assertTrue(queue.snapshot()["owner"])

    def test_removed_current_track_prev_steps_back_from_predecessor(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1", "name": "One"},
                   {"uuid": "u2", "name": "Two"},
                   {"uuid": "u3", "name": "Three"}], "end")
        queue.play_index(1)
        queue.note_uuid("u2")
        queue.remove(queue.full()["items"][1]["id"])

        prev = queue.prev_item()
        self.assertEqual(prev["uuid"], "u1")
        self.assertEqual(queue.pending["from"], "u2")
        self.assertIsNone(queue.pending["from_id"])

    def test_tick_with_detached_track_uses_deleted_uuid_as_origin(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1", "name": "One", "uri": "a"},
                   {"uuid": "u2", "name": "Two", "uri": "b"},
                   {"uuid": "u3", "name": "Three", "uri": "c"}], "end")
        queue.play_index(1)
        queue.note_uuid("u2")
        queue.remove(queue.full()["items"][1]["id"])   # играет удалённый u2

        class FakePlayer:
            def __init__(self, uuid):
                self.uuid = uuid
                self.played = []

            def snapshot(self):
                return {"uuid": self.uuid, "play_state": 1, "progress": 1000,
                        "progress_at": time.time(),
                        "meta": {"duration": 1200}}

            def play(self, body, from_queue=False):
                self.played.append(body)
                return {"ok": True}

        player = FakePlayer("u2")
        self.assertTrue(queue.tick(player))
        self.assertEqual(player.played[0]["uuid"], "u3")
        self.assertEqual(queue.pending["from"], "u2")
        self.assertIsNone(queue.pending["from_id"])
        self.assertEqual(queue.detached_uuid, "u2")

        # Пока плеер ещё на удалённом треке, ожидание не сбрасывается.
        self.assertFalse(queue.tick(player))
        self.assertIsNotNone(queue.pending)
        self.assertTrue(queue.snapshot()["owner"])
        self.assertEqual(queue.detached_uuid, "u2")

        player.uuid = "u3"
        self.assertFalse(queue.tick(player))
        self.assertIsNone(queue.pending)
        self.assertIsNone(queue.detached_uuid)

    def test_note_detached_uuid_without_pending_keeps_owner(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1", "name": "One"},
                   {"uuid": "u2", "name": "Two"},
                   {"uuid": "u3", "name": "Three"}], "end")
        queue.play_index(1)
        queue.note_uuid("u2")
        queue.remove(queue.full()["items"][1]["id"])

        queue.note_uuid("u2")          # подтверждение всё ещё играющего u2
        self.assertTrue(queue.snapshot()["owner"])
        self.assertEqual(queue.detached_uuid, "u2")
        self.assertEqual(queue.snapshot()["pos"], 0)

    def test_removing_cursor_does_not_overwrite_detached_uuid(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1", "name": "One"},
                   {"uuid": "u2", "name": "Two"},
                   {"uuid": "u3", "name": "Three"}], "end")
        queue.play_index(1)
        queue.note_uuid("u2")
        queue.remove(queue.full()["items"][1]["id"])   # detached u2, курсор на u1
        cursor = queue.full()["items"][0]
        queue.remove(cursor["id"])                     # удалили предшественника

        self.assertEqual(queue.snapshot()["pos"], -1)
        self.assertEqual(queue.detached_uuid, "u2")
        self.assertTrue(queue.snapshot()["owner"])
        nxt = queue.next_item()
        self.assertEqual(nxt["uuid"], "u3")
        self.assertEqual(queue.pending["from"], "u2")
        self.assertIsNone(queue.pending["from_id"])

    def test_unknown_queue_mode_is_rejected(self):
        queue = self.make_queue()
        queue.play_index(0)
        self.assertFalse(queue.set_mode(0))
        self.assertFalse(queue.set_mode(9))
        self.assertFalse(queue.set_mode("bogus"))
        self.assertEqual(queue.full()["mode"], 1)
        self.assertTrue(queue.lock_device(99))
        self.assertEqual(queue.restore_device_mode(), 1)
        self.assertEqual(queue.set_mode(1), False)

    def test_control_rejects_unknown_mode(self):
        class FakeLink:
            def __init__(self):
                self.calls = []

            def call(self, act, args=None, wait=3.0, with_sig=False):
                self.calls.append(act)
                return [1]

        player = server.Player(server.Hub())
        player.auto_reconnect = False
        player.link = FakeLink()
        with self.assertRaises(ValueError):
            player.control("mode", 9)
        with self.assertRaises(ValueError):
            player.control("mode", "x")
        self.assertEqual(player.link.calls, [])

    def test_clear_next_keeps_history_current_and_owner(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "T%d" % i}
                   for i in range(1, 5)], "end")
        queue.play_index(1)
        before = queue.snapshot()["version"]

        removed = queue.clear_next()

        self.assertEqual(removed, 2)
        full = queue.full()
        self.assertEqual([i["uuid"] for i in full["items"]], ["u1", "u2"])
        self.assertEqual(full["pos"], 1)
        self.assertTrue(full["owner"])
        self.assertGreater(full["version"], before)
        self.assertEqual(queue.clear_next(), 0)

    def test_clear_next_on_unstarted_queue_removes_everything(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1"}, {"uuid": "u2"}], "end")

        self.assertEqual(queue.clear_next(), 2)
        full = queue.full()
        self.assertEqual(full["items"], [])
        self.assertEqual(full["pos"], -1)
        self.assertFalse(full["owner"])

    def test_restore_snapshot_keeps_ids_pos_mode_and_owner(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "T%d" % i}
                   for i in range(1, 5)], "end")
        queue.play_index(1)
        queue.set_mode(2)
        snap = queue.full()
        ids = [i["id"] for i in snap["items"]]
        uuids = [i["uuid"] for i in snap["items"]]

        queue.clear()
        self.assertTrue(queue.restore(snap))

        full = queue.full()
        self.assertEqual([i["id"] for i in full["items"]], ids)
        self.assertEqual([i["uuid"] for i in full["items"]], uuids)
        self.assertEqual(full["pos"], 1)
        self.assertEqual(full["mode"], 2)
        self.assertTrue(full["owner"])
        queue.add([{"uuid": "u5"}], "end")
        self.assertGreater(queue.full()["items"][-1]["id"], max(ids))

    def test_restore_rejects_garbage_and_clamps_invalid_entries(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1"}, {"uuid": "u2"}], "end")

        self.assertFalse(queue.restore(None))
        self.assertFalse(queue.restore("nope"))
        self.assertTrue(queue.restore({
            "items": [{"uuid": "u1"}, "bad", {"name": "no uuid"}],
            "pos": 99, "mode": 42, "owner": True,
        }))
        full = queue.full()
        self.assertEqual([i["uuid"] for i in full["items"]], ["u1"])
        self.assertEqual(full["pos"], -1)
        self.assertEqual(full["mode"], 1)
        self.assertFalse(full["owner"])

    def test_play_next_action_moves_item_after_current(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i} for i in range(1, 5)], "end")
        queue.play_index(0)
        items = queue.full()["items"]
        u4 = items[3]["id"]

        self.assertTrue(queue.move_next(u4))
        self.assertEqual([i["uuid"] for i in queue.full()["items"]],
                         ["u1", "u4", "u2", "u3"])
        self.assertEqual(queue.snapshot()["pos"], 0)
        self.assertFalse(queue.move_next(u4))          # уже следующий
        self.assertFalse(queue.move_next(items[0]["id"]))  # текущий

    def test_play_next_moves_item_from_before_current_block(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i} for i in range(1, 5)], "end")
        queue.play_index(2)
        first = queue.full()["items"][0]["id"]

        self.assertTrue(queue.move_next(first))

        full = queue.full()
        self.assertEqual([i["uuid"] for i in full["items"]],
                         ["u2", "u3", "u1", "u4"])
        self.assertEqual(full["items"][full["pos"]]["uuid"], "u3")
        self.assertEqual(full["items"][full["pos"] + 1]["uuid"], "u1")

    def test_play_next_on_unstarted_queue_moves_to_front(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u1"}, {"uuid": "u2"}, {"uuid": "u3"}], "end")
        last = queue.full()["items"][2]["id"]

        self.assertTrue(queue.move_next(last))
        self.assertEqual([i["uuid"] for i in queue.full()["items"]],
                         ["u3", "u1", "u2"])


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

    def test_source_survives_restart_and_clears_when_inactive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                       for i in range(1, 4)], "end")
            queue.play_index(0)
            queue.set_source("home")
            self.assertEqual(queue.snapshot()["source"], "home")
            self.assertTrue(queue.flush())

            restored = server.Queue(lead_ms=300, path=path)
            self.assertTrue(restored.load())
            self.assertEqual(restored.full()["source"], "home")
            self.assertEqual(restored.snapshot()["source"], "home")

            self.assertTrue(restored.deactivate())
            self.assertEqual(restored.snapshot()["source"], "")
            self.assertEqual(restored.full()["source"], "")
            self.assertEqual(restored.snapshot()["owner"], False)

            # Снимок Undo тоже возвращает источник очереди.
            restored.restore(queue.full())
            self.assertEqual(restored.full()["source"], "home")

    def test_partial_shuffle_restore_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u%d" % i, "name": "Track %d" % i}
                       for i in range(1, 5)], "end")
            queue.play_index(0)
            with mock.patch.object(server.random, "shuffle",
                                   lambda items: items.reverse()):
                queue.set_shuffle(True)       # u1, u4, u3, u2
            queue.play_index(1)               # u4
            queue.set_shuffle(False)          # u1, u4, u3, u2
            self.assertTrue(queue.flush())

            restored = server.Queue(lead_ms=300, path=path)
            self.assertTrue(restored.load())
            self.assertEqual(restored.full()["mode"], 1)
            self.assertEqual([it["uuid"] for it in restored.full()["items"]],
                             ["u1", "u4", "u3", "u2"])
            self.assertEqual(restored.full()["pos"], 1)

            self.assertEqual(restored.next_item()["uuid"], "u3")
            self.assertEqual(restored.next_item()["uuid"], "u2")
            self.assertEqual(restored.next_item()["uuid"], "u1")
            self.assertEqual(restored.next_item()["uuid"], "u4")

    def test_shuffle_mode_without_saved_order_loads_as_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            raw = {
                "version": 2,
                "items": [
                    {"id": 1, "uuid": "u1", "name": "One"},
                    {"id": 2, "uuid": "u2", "name": "Two"},
                ],
                "pos": 0, "owner": True, "mode": 4, "seq": 2,
            }
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

            restored = server.Queue(lead_ms=300, path=path)
            self.assertTrue(restored.load())
            self.assertEqual(restored.full()["mode"], 4)
            self.assertEqual([it["uuid"] for it in restored.full()["items"]],
                             ["u1", "u2"])
            self.assertTrue(restored.set_mode(1))
            self.assertEqual([it["uuid"] for it in restored.full()["items"]],
                             ["u1", "u2"])

    def test_legacy_order_fields_are_ignored_on_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            raw = {
                "version": 2, "order_version": 2,
                "items": [
                    {"id": 11, "uuid": "u3", "name": "Three",
                     "uri": "1#1@[01]", "album": ""},
                    {"id": 12, "uuid": "u1", "name": "One",
                     "uri": "1#1@[01]", "album": ""},
                    {"id": 13, "uuid": "u4", "name": "Four",
                     "uri": "1#1@[01]", "album": ""},
                    {"id": 14, "uuid": "u2", "name": "Two",
                     "uri": "1#1@[01]", "album": ""},
                ],
                "pos": 1, "owner": True, "mode": 4,
                "saved_order": [12, 14, 11, 13], "seq": 14,
                "device_locked": True, "device_mode": 2,
            }
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

            queue = server.Queue(lead_ms=300, path=path)
            self.assertTrue(queue.load())
            full = queue.full()
            self.assertEqual([it["uuid"] for it in full["items"]],
                             ["u3", "u1", "u4", "u2"])
            self.assertEqual(full["pos"], 1)
            self.assertEqual(full["mode"], 4)
            self.assertTrue(full["owner"])
            self.assertEqual(queue.restore_device_mode(), 2)
            self.assertFalse(hasattr(queue, "saved_order"))
            self.assertFalse(hasattr(queue, "needs_order_repair"))

            self.assertTrue(queue.set_mode(1))
            self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                             ["u3", "u1", "u4", "u2"])
            self.assertTrue(queue.flush())
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["mode"], 1)
            self.assertNotIn("saved_order", saved)
            self.assertNotIn("order_version", saved)
            self.assertTrue(saved["device_locked"])
            self.assertEqual(saved["device_mode"], 2)

    def test_flush_writes_current_order_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u1", "name": "One"},
                       {"uuid": "u2", "name": "Two"}], "end")
            queue.play_index(0)
            queue.lock_device(2)
            self.assertTrue(queue.flush())
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], 2)
            self.assertEqual(saved["mode"], 1)
            self.assertTrue(saved["device_locked"])
            self.assertEqual(saved["device_mode"], 2)
            self.assertNotIn("saved_order", saved)
            self.assertNotIn("order_version", saved)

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

    def test_restored_cursor_is_not_moved_to_other_track_playing_on_player(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u1", "name": "One"},
                       {"uuid": "u2", "name": "Two"},
                       {"uuid": "u3", "name": "Three"}], "end")
            queue.play_index(0)            # сохранённый курсор - u1
            queue.flush()

            restored = server.Queue(lead_ms=300, path=path)
            restored.load()
            # Через пару дней на плеере играет другой трек из того же списка:
            # курсор очереди должен остаться на сохранённом u1, а очередь - отпустить.
            restored.note_uuid("u3")

            self.assertFalse(restored.snapshot()["owner"])
            self.assertEqual(restored.snapshot()["pos"], 0)
            restored.note_uuid("u2")       # дальше статусные сигналы курсор не двигают
            self.assertEqual(restored.snapshot()["pos"], 0)

    def test_device_mode_lock_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u1", "name": "One"}], "end")
            queue.play_index(0)
            queue.lock_device(3)           # до очереди R1 был в «повторе трека»
            self.assertTrue(queue.flush())

            restored = server.Queue(lead_ms=300, path=path)
            restored.load()
            self.assertEqual(restored.restore_device_mode(), 3)
            self.assertTrue(restored.snapshot()["owner"])

    def test_legacy_queue_file_migrates_shuffle_without_device_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            raw = {
                "version": 1,
                "items": [
                    {"id": 1, "uuid": "u1", "name": "One"},
                    {"id": 2, "uuid": "u2", "name": "Two"},
                    {"id": 3, "uuid": "u3", "name": "Three"},
                ],
                "pos": 0,
                "owner": True,
                "shuffle": True,
                "saved_order": [1, 2, 3],
                "seq": 3,
            }
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

            restored = server.Queue(lead_ms=300, path=path)
            self.assertTrue(restored.load())
            self.assertEqual(restored.full()["mode"], 4)
            self.assertEqual(restored.full()["pos"], 0)
            self.assertTrue(restored.full()["owner"])
            self.assertFalse(restored.device_locked)
            self.assertIsNone(restored.restore_device_mode())
            self.assertTrue(restored.awaiting_confirm)
            self.assertEqual([it["uuid"] for it in restored.full()["items"]],
                             ["u1", "u2", "u3"])

    def test_invalid_modes_in_file_fall_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.make_path(tmp)
            raw = {
                "version": 2,
                "items": [{"id": 1, "uuid": "u1", "name": "One"}],
                "pos": 0, "owner": True, "mode": 9, "device_locked": True,
                "device_mode": 42, "seq": 1,
            }
            path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

            restored = server.Queue(lead_ms=300, path=path)
            self.assertTrue(restored.load())
            self.assertEqual(restored.full()["mode"], 1)
            self.assertEqual(restored.device_mode, 1)
            self.assertTrue(restored.device_locked)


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

    def test_cover_before_meta_is_not_linked_or_saved(self):
        player = server.Player(server.Hub())
        player.state["uuid"] = "u1"
        fresh = b"\xff\xd8\xff" + b"x" * 9000
        with mock.patch.object(server, "COVERSTORE") as store, \
                mock.patch.object(player, "_request_cover_async") as req:
            player._on_signal(server.A_COVER, [fresh])

        self.assertIsNone(player.cover)
        self.assertIsNone(player.cover_uuid)
        self.assertEqual(player.state["cover_version"], 0)
        self.assertFalse(store.save_player_cover.called)
        req.assert_called_once()

    def test_cover_with_meta_is_saved_for_current_track(self):
        player = server.Player(server.Hub())
        meta = {"title": "Song", "artist": "Artist", "album": "Album"}
        player.state.update(uuid="u1", meta=meta)
        player.meta_uuid = "u1"
        fresh = b"\xff\xd8\xff" + b"x" * 9000
        with mock.patch.object(server, "COVERSTORE") as store:
            player._on_signal(server.A_COVER, [fresh])
            self.assertTrue(wait_until(
                lambda: store.save_player_cover.call_count == 1))

        self.assertEqual(player.cover, fresh)
        self.assertEqual(player.cover_uuid, "u1")
        self.assertEqual(player.state["cover_version"], 1)
        store.save_player_cover.assert_called_once_with(fresh, meta,
                                                        uuid="u1")

    def test_meta_arriving_after_cover_resaves_cover_with_new_tags(self):
        player = server.Player(server.Hub())
        old = {"title": "Old Song", "artist": "Old Artist", "album": "Old"}
        player.state.update(uuid="u1", meta=old)
        player.meta_uuid = "u1"
        fresh = b"\xff\xd8\xff" + b"z" * 9000
        player.cover, player.cover_uuid = fresh, "u1"
        row = ["New Song", "New Artist", "New Album", "2020", "Rock",
               "/music/new.flac", "", 1234, "", "", "", "", "", "", ""]
        with mock.patch.object(server, "COVERSTORE") as store:
            player._on_signal(server.A_META_INFO, [row])
            self.assertTrue(wait_until(
                lambda: store.save_player_cover.call_count == 1))

        self.assertEqual(player.state["meta"]["album"], "New Album")
        self.assertEqual(player.state["meta"]["artist"], "New Artist")
        store.save_player_cover.assert_called_once()
        data, meta = store.save_player_cover.call_args[0]
        self.assertEqual(data, fresh)
        self.assertEqual(meta["album"], "New Album")
        self.assertEqual(meta["title"], "New Song")

    def test_cover_signal_does_not_wait_for_slow_save(self):
        player = server.Player(server.Hub())
        meta = {"title": "Song", "artist": "Artist", "album": "Album"}
        player.state.update(uuid="u1", meta=meta)
        player.meta_uuid = "u1"
        fresh = b"\xff\xd8\xff" + b"x" * 9000
        newer = b"\xff\xd8\xff" + b"y" * 9000
        started, release, finished = (threading.Event(), threading.Event(),
                                      threading.Event())

        def slow_save(*args, **kwargs):
            started.set()
            release.wait(5)
            finished.set()

        with mock.patch.object(server, "COVERSTORE") as store:
            store.save_player_cover.side_effect = slow_save
            t0 = time.time()
            player._on_signal(server.A_COVER, [fresh])
            self.assertLess(time.time() - t0, 0.5)
            self.assertTrue(started.wait(2))
            # Пока идёт медленная запись, сигналы не ждут её и коалесцируются.
            t0 = time.time()
            player._on_signal(server.A_COVER, [newer])
            player._on_signal(server.A_COVER, [newer])
            self.assertLess(time.time() - t0, 0.5)
            release.set()
            self.assertTrue(finished.wait(2))
            self.assertTrue(wait_until(
                lambda: store.save_player_cover.call_count == 2))
            time.sleep(0.05)
            self.assertEqual(store.save_player_cover.call_count, 2)
            self.assertEqual(store.save_player_cover.call_args[0][0], newer)

    def test_meta_signal_does_not_wait_for_slow_save(self):
        player = server.Player(server.Hub())
        meta = {"title": "New", "artist": "Artist", "album": "Album"}
        player.state.update(uuid="u1", meta=meta)
        player.meta_uuid = "u1"
        player.cover, player.cover_uuid = b"\xff\xd8\xff" + b"c" * 9000, "u1"
        started, release = threading.Event(), threading.Event()

        def slow_save(*args, **kwargs):
            started.set()
            release.wait(5)

        row = ["New", "Artist", "Album", "2020", "Rock", "/music/new.flac",
               "", 1234, "", "", "", "", "", "", ""]
        with mock.patch.object(server, "COVERSTORE") as store:
            store.save_player_cover.side_effect = slow_save
            t0 = time.time()
            player._on_signal(server.A_META_INFO, [row])
            self.assertLess(time.time() - t0, 0.5)
            self.assertTrue(started.wait(2))
            release.set()
            self.assertTrue(wait_until(
                lambda: store.save_player_cover.call_count == 1))

    def test_unconfirmed_cover_is_not_saved(self):
        player = server.Player(server.Hub())
        player.state.update(uuid="u1", meta={"album": "A", "artist": "B",
                                             "title": "T"})
        player.cover = b"\xff\xd8\xff" + b"q" * 9000
        player.cover_uuid = "u1"
        player.meta_uuid = None
        with mock.patch.object(server, "COVERSTORE") as store:
            player._save_current_cover()

        self.assertFalse(store.save_player_cover.called)

    def test_stale_status_cover_does_not_overwrite_newer_signal_cover(self):
        player = server.Player(server.Hub())
        link = object()
        player.link = link
        meta = {"title": "Song", "artist": "Artist", "album": "Album"}
        player.state.update(uuid="u1", meta=meta)
        player.meta_uuid = "u1"
        old_cover = b"\xff\xd8\xff" + b"O" * 9000
        new_cover = b"\xff\xd8\xff" + b"N" * 9000

        def fake_read(_link, cover=False):
            # Пока GET в пути, сигнал приносит более свежую обложку.
            with player.lock:
                player.cover = new_cover
                player.cover_uuid = "u1"
                player._cover_epoch += 1
                player.state["cover_version"] += 1
            return {"uuid": "u1", "meta": meta, "_cover": old_cover}

        with mock.patch.object(player, "_read_status", side_effect=fake_read), \
                mock.patch.object(server, "COVERSTORE") as store:
            try:
                player.request_status(link=link, cover=True)
                self.assertTrue(wait_until(
                    lambda: store.save_player_cover.call_count == 1))
            finally:
                player.link = None

        self.assertEqual(player.cover, new_cover)
        self.assertEqual(player.state["cover_version"], 1)
        store.save_player_cover.assert_called_once_with(new_cover, meta,
                                                        uuid="u1")

    def test_read_status_rechecks_uuid_and_meta_around_cover(self):
        row_old = ["Old", "Artist A", "Old Album", "2020", "Rock",
                   "/old.flac", "", 1000, "", "", "", "", "", "", ""]
        row_new = ["New", "Artist B", "New Album", "2021", "Pop",
                   "/new.flac", "", 2000, "", "", "", "", "", "", ""]
        old_cover = b"\xff\xd8\xff" + b"O" * 9000
        new_cover = b"\xff\xd8\xff" + b"N" * 9000

        class RaceLink:
            def __init__(self):
                self.new = False
                self.cover_calls = 0

            def call(self, act, args=None, wait=3.0, with_sig=False):
                if not with_sig:
                    return [1]
                if act == server.A_PLAY_STATE:
                    return ([1], "y")
                if act == server.A_PLAY_MODE:
                    return ([1], "y")
                if act == server.A_PROGRESS:
                    return ([1234], "u")
                if act == server.A_VOLUME:
                    return ([50], "y")
                if act == server.A_PLAYLIST_NAME:
                    return (["1#1@[01]"], "s")
                if act == server.A_PLAY_UUID:
                    return (["u-new" if self.new else "u-old"], "s")
                if act == server.A_META_INFO:
                    return ([row_new if self.new else row_old], "a")
                if act == server.A_COVER:
                    self.cover_calls += 1
                    if not self.new:
                        # Пока читали обложку старого трека, трек сменился.
                        self.new = True
                        return ([old_cover], "ay")
                    return ([new_cover], "ay")
                raise AssertionError("неожиданный запрос %r" % act)

        player = server.Player(server.Hub())
        changes = player._read_status(RaceLink(), cover=True)

        self.assertEqual(changes["uuid"], "u-new")
        self.assertEqual(changes["meta"]["album"], "New Album")
        self.assertEqual(changes["_cover"], new_cover)

    def test_read_status_drops_cover_if_track_keeps_changing(self):
        old_cover = b"\xff\xd8\xff" + b"O" * 9000

        class FlippingLink:
            def __init__(self):
                self.version = 0

            def call(self, act, args=None, wait=3.0, with_sig=False):
                if not with_sig:
                    return [1]
                if act == server.A_PLAY_STATE:
                    return ([1], "y")
                if act == server.A_PLAY_MODE:
                    return ([1], "y")
                if act == server.A_PROGRESS:
                    return ([0], "u")
                if act == server.A_VOLUME:
                    return ([50], "y")
                if act == server.A_PLAYLIST_NAME:
                    return (["1#1@[01]"], "s")
                if act == server.A_PLAY_UUID:
                    return (["u%d" % self.version], "s")
                if act == server.A_META_INFO:
                    row = ["T%d" % self.version, "A", "Alb", "2020", "Rock",
                           "/p", "", 1000, "", "", "", "", "", "", ""]
                    return ([row], "a")
                if act == server.A_COVER:
                    self.version += 1       # после обложки трек уже другой
                    return ([old_cover], "ay")
                raise AssertionError("неожиданный запрос %r" % act)

        player = server.Player(server.Hub())
        changes = player._read_status(FlippingLink(), cover=True)

        self.assertNotIn("_cover", changes)
        self.assertEqual(changes["uuid"], "u2")

    def test_refresh_command_fetches_and_saves_cover(self):
        player = server.Player(server.Hub())
        link = object()
        player.link = link
        meta = {"title": "Song", "artist": "Artist", "album": "Album"}
        player.state.update(uuid="u1", meta=meta, play_state=1, play_mode=1)
        player.meta_uuid = "u1"
        fresh = b"\xff\xd8\xff" + b"R" * 9000
        with mock.patch.object(player, "_read_status",
                               return_value={"uuid": "u1", "meta": meta,
                                             "_cover": fresh}) as read, \
                mock.patch.object(server, "COVERSTORE") as store, \
                mock.patch.object(server, "QUEUE",
                                  mock.Mock(awaiting_confirm=False,
                                            snapshot=lambda: {})):
            try:
                t0 = time.time()
                result = player.control("refresh")
                self.assertLess(time.time() - t0, 0.5)
                self.assertEqual(result, {"ok": True, "pending": True,
                                          "updated": False,
                                          "cover_version": 0})
                self.assertTrue(wait_until(
                    lambda: store.save_player_cover.call_count == 1))
                self.assertTrue(wait_until(
                    lambda: player.state["cover_version"] == 1))
            finally:
                player.link = None

        read.assert_called_once_with(link, True)
        self.assertEqual(player.cover, fresh)
        self.assertEqual(player.cover_uuid, "u1")
        store.save_player_cover.assert_called_once_with(fresh, meta,
                                                        uuid="u1")

    def test_refresh_command_reports_when_player_sent_no_cover(self):
        player = server.Player(server.Hub())
        link = object()
        player.link = link
        meta = {"title": "Song", "artist": "Artist", "album": "Album"}
        player.state.update(uuid="u1", meta=meta, cover_version=4)
        player.meta_uuid = "u1"
        with mock.patch.object(player, "_read_status",
                               return_value={"uuid": "u1", "meta": meta}) as read, \
                mock.patch.object(server, "COVERSTORE") as store, \
                mock.patch.object(server, "QUEUE",
                                  mock.Mock(awaiting_confirm=False,
                                            snapshot=lambda: {})):
            try:
                result = player.control("refresh")
                self.assertTrue(wait_until(lambda: read.call_count == 1))
                time.sleep(0.05)
            finally:
                player.link = None

        self.assertEqual(result, {"ok": True, "pending": True,
                                  "updated": False, "cover_version": 4})
        read.assert_called_once_with(link, True)
        self.assertEqual(player.state["cover_version"], 4)
        self.assertIsNone(player.cover)
        store.save_player_cover.assert_not_called()

    def test_request_status_does_not_wait_for_slow_cover_save(self):
        player = server.Player(server.Hub())
        link = object()
        player.link = link
        meta = {"title": "Song", "artist": "Artist", "album": "Album"}
        player.state.update(uuid="u1", meta=meta)
        player.meta_uuid = "u1"
        fresh = b"\xff\xd8\xff" + b"T" * 9000
        started, release = threading.Event(), threading.Event()

        def slow_save(*args, **kwargs):
            started.set()
            release.wait(3)

        with mock.patch.object(
                player, "_read_status",
                return_value={"uuid": "u1", "meta": meta, "_cover": fresh}), \
                mock.patch.object(server, "COVERSTORE") as store:
            store.save_player_cover.side_effect = slow_save
            try:
                t0 = time.time()
                player.request_status(link=link, cover=True)
                self.assertLess(time.time() - t0, 0.5)
                self.assertTrue(started.wait(2))
                release.set()
                self.assertTrue(wait_until(
                    lambda: store.save_player_cover.call_count == 1))
            finally:
                release.set()
                player.link = None

        self.assertEqual(player.cover, fresh)
        self.assertEqual(player.state["cover_version"], 1)

    def test_request_async_coalesces_while_status_in_flight(self):
        player = server.Player(server.Hub())
        link = object()
        player.link = link
        started, release = threading.Event(), threading.Event()
        calls = []

        def fake_read(lnk, cover=False):
            calls.append((lnk, cover))
            if len(calls) == 1:
                started.set()
                release.wait(3)
            return {}

        try:
            with mock.patch.object(player, "_read_status", side_effect=fake_read):
                for _ in range(5):
                    player.request_refresh()
                self.assertTrue(started.wait(2))
                for _ in range(5):
                    player.request_refresh()
                release.set()
                self.assertTrue(wait_until(lambda: len(calls) >= 2))
                time.sleep(0.05)
                self.assertEqual(len(calls), 2)
                self.assertTrue(all(lnk is link for lnk, _ in calls))
        finally:
            release.set()
            player.link = None

    def test_request_refresh_runs_in_background(self):
        player = server.Player(server.Hub())
        link = object()
        player.link = link
        started, release = threading.Event(), threading.Event()
        calls = []

        def fake_apply(lnk, cover=False):
            calls.append((lnk, cover))
            started.set()
            release.wait(2)

        try:
            with mock.patch.object(player, "_apply_status", side_effect=fake_apply):
                t0 = time.time()
                player.request_refresh(cover=True)
                self.assertLess(time.time() - t0, 0.5)
                self.assertTrue(started.wait(2))
                release.set()
                self.assertTrue(wait_until(lambda: len(calls) == 1))
        finally:
            release.set()
            player.link = None
        self.assertEqual(calls, [(link, True)])


class QueueDeviceModeTests(unittest.TestCase):
    class FakeLink:
        def __init__(self):
            self.sock = FakeSock()
            self.on_close = object()
            self.calls = []
            self.modes = []
            self.played = []

        def call(self, act, args=None, wait=3.0, with_sig=False):
            self.calls.append(act)
            if with_sig:
                return ([], "i")
            if act == server.A_SET_PLAY_MODE:
                self.modes.append(args[0][1] if args else None)
                return [1]
            return [1]

        def play_uuid(self, uri, uuid):
            self.played.append((uri, uuid))
            return [1]

    def make(self, device_mode=1):
        link = self.FakeLink()
        player = server.Player(server.Hub())
        player.auto_reconnect = False
        player.host = "test"
        player.link = link
        player.state["play_mode"] = device_mode
        player.state["connected"] = True
        queue = server.Queue(lead_ms=300)
        patcher = mock.patch.object(server, "QUEUE", queue)
        patcher.start()
        self.addCleanup(patcher.stop)
        return player, link, queue

    def test_queue_forces_order_and_restores_device_mode(self):
        player, link, queue = self.make(device_mode=3)
        queue.add([{"uuid": "u1", "name": "One"},
                   {"uuid": "u2", "name": "Two"}], "end")
        item = queue.play_index(0)
        self.assertTrue(player.play_item(item))

        self.assertTrue(queue.full()["owner"])
        self.assertTrue(queue.device_locked)
        self.assertEqual(queue.device_mode, 3)
        self.assertEqual(link.modes, [1])
        self.assertEqual(player.state["play_mode"], 1)

        # Пока очередь активна, кнопка режима меняет только режим очереди.
        for value in (4, 2, 3):
            r = player.control("mode", value)
            self.assertTrue(r["ok"])
            self.assertTrue(r["queue"])
            self.assertEqual(queue.full()["mode"], value)
        self.assertEqual(link.modes, [1])      # R1 не получил 2/3/4

        # Запуск другого трека выключает очередь и возвращает режим R1.
        r = player.play({"uri": "other", "uuid": "foreign"})
        self.assertTrue(r["ok"])
        self.assertFalse(queue.full()["owner"])
        self.assertFalse(queue.device_locked)
        self.assertEqual(link.modes, [1, 3])
        self.assertEqual(player.state["play_mode"], 3)
        self.assertEqual(link.played[-1], ("other", "foreign"))

    def test_clear_restores_device_mode(self):
        player, link, queue = self.make(device_mode=2)
        queue.add([{"uuid": "u1", "name": "One"}], "end")
        player.play_item(queue.play_index(0))
        self.assertEqual(link.modes, [1])

        queue.clear()
        player.sync_queue_device()

        self.assertEqual(link.modes, [1, 2])
        self.assertFalse(queue.device_locked)
        self.assertEqual(player.state["play_mode"], 2)

    def test_device_shuffle_before_queue_does_not_shuffle_queue(self):
        player, link, queue = self.make(device_mode=4)
        queue.add([{"uuid": "u1", "name": "One"},
                   {"uuid": "u2", "name": "Two"}], "end")
        player.play_item(queue.play_index(0))

        self.assertEqual(queue.full()["mode"], 1)
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u1", "u2"])
        self.assertEqual(link.modes, [1])
        self.assertEqual(queue.device_mode, 4)

    def test_inactive_mode_controls_device_only(self):
        player, link, queue = self.make(device_mode=2)
        queue.add([{"uuid": "u1", "name": "One"}], "end")

        r = player.control("mode", 4)

        self.assertTrue(r["ok"])
        self.assertNotIn("queue", r)
        self.assertEqual(link.modes, [4])
        self.assertEqual(player.state["play_mode"], 4)
        self.assertEqual(queue.full()["mode"], 1)
        self.assertFalse(queue.full()["owner"])

    def test_play_with_requested_mode_applies_it_after_deactivation(self):
        player, link, queue = self.make(device_mode=2)
        queue.add([{"uuid": "u1", "name": "One"}], "end")
        player.play_item(queue.play_index(0))
        self.assertEqual(link.modes, [1])

        r = player.play({"uri": "list", "uuid": "x", "mode": 4})

        self.assertTrue(r["ok"])
        self.assertFalse(queue.full()["owner"])
        self.assertEqual(link.modes, [1, 2, 4])
        self.assertEqual(player.state["play_mode"], 4)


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

    def test_add_random_shuffles_and_mode_one_keeps_order(self):
        library = [{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(5)]
        queue = server.Queue(lead_ms=300)
        sent = {}

        class Dummy:
            def _json_body(self):
                return {"action": "add_random"}

            def _send(self, code, payload):
                sent["code"], sent["payload"] = code, payload

        fake_player = mock.Mock()
        with mock.patch.object(server, "queue_items_from_uri",
                               lambda uri: [dict(x) for x in library]), \
                mock.patch.object(server.random, "shuffle",
                                  lambda items: items.reverse()), \
                mock.patch.object(server, "QUEUE", queue), \
                mock.patch.object(server, "PLAYER", fake_player):
            server.Handler._queue(Dummy(), None)

        self.assertEqual(sent["code"], 200)
        self.assertTrue(sent["payload"]["ok"])
        self.assertEqual(sent["payload"]["added"], 5)
        self.assertEqual(queue.full()["mode"], 4)
        self.assertTrue(queue.full()["shuffle"])
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u4", "u3", "u2", "u1", "u0"])
        fake_player.sync_queue_device.assert_called_once()
        fake_player.publish.assert_called_once()

        # Переключение на «Подряд» продолжает текущий порядок списка.
        self.assertTrue(queue.set_mode(1))
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u4", "u3", "u2", "u1", "u0"])

    def test_play_shuffled_handler_starts_shuffled_queue(self):
        library = [{"uuid": "u%d" % i, "name": "Track %d" % i}
                   for i in range(4)]
        queue = server.Queue(lead_ms=300)
        sent = {}
        played = []

        class Dummy:
            def _json_body(self):
                return {"action": "play_shuffled", "items": library,
                        "source": "home"}

            def _send(self, code, payload):
                sent["code"], sent["payload"] = code, payload

        fake_player = mock.Mock()
        fake_player.lock = threading.RLock()
        fake_player.state = {"uuid": "old"}
        fake_player.play_item.side_effect = lambda item: (
            played.append(item) or True)
        with mock.patch.object(server.random, "shuffle",
                               lambda items: items.reverse()), \
                mock.patch.object(server, "QUEUE", queue), \
                mock.patch.object(server, "PLAYER", fake_player):
            server.Handler._queue(Dummy(), None)

        self.assertEqual(sent["code"], 200)
        self.assertTrue(sent["payload"]["ok"])
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u3", "u2", "u1", "u0"])
        self.assertEqual(queue.full()["mode"], 4)
        self.assertTrue(queue.full()["owner"])
        self.assertEqual(queue.full()["pos"], 0)
        self.assertEqual(queue.full()["source"], "home")
        self.assertEqual(queue.snapshot()["source"], "home")
        self.assertEqual(sent["payload"]["queue"]["source"], "home")
        self.assertEqual([it["uuid"] for it in played], ["u3"])
        fake_player.sync_queue_device.assert_called_once()
        fake_player.publish.assert_called_once()

    def test_play_shuffled_without_items_uses_whole_library(self):
        library = [{"uuid": "u1", "name": "One"},
                   {"uuid": "u2", "name": "Two"}]
        queue = server.Queue(lead_ms=300)
        sent = {}

        class Dummy:
            def _json_body(self):
                return {"action": "play_shuffled"}

            def _send(self, code, payload):
                sent["code"], sent["payload"] = code, payload

        seen = []
        fake_player = mock.Mock()
        fake_player.lock = threading.RLock()
        fake_player.state = {"uuid": "old"}
        with mock.patch.object(server, "queue_items_from_uri",
                               lambda uri: (seen.append(uri) or
                                            [dict(x) for x in library])), \
                mock.patch.object(server.random, "shuffle",
                                  lambda items: items.reverse()), \
                mock.patch.object(server, "QUEUE", queue), \
                mock.patch.object(server, "PLAYER", fake_player):
            server.Handler._queue(Dummy(), None)

        self.assertEqual(sent["code"], 200)
        self.assertEqual(seen, [server.URI_ALL_SONGS])
        self.assertEqual([it["uuid"] for it in queue.full()["items"]],
                         ["u2", "u1"])
        self.assertEqual(queue.full()["mode"], 4)
        self.assertEqual(queue.snapshot()["count"], 2)

    def test_album_list_items_carry_album_name(self):
        class Link:
            def list_size(self, uri):
                return 2

            def list_page(self, uri, start, end):
                rows = [{"uuid": "u1", "name": "One", "artist": "Artist"},
                        {"uuid": "u2", "name": "Two", "artist": "Artist"}]
                return rows[start:end + 1]

        fake = mock.Mock()
        fake.require.return_value = Link()
        with mock.patch.object(server, "PLAYER", fake):
            album_items = server.queue_items_from_uri("2#1@[05]Kind of Blue")
            other_items = server.queue_items_from_uri("1#1@[01]")

        self.assertEqual([item["album"] for item in album_items],
                         ["Kind of Blue", "Kind of Blue"])
        self.assertEqual([item["album"] for item in other_items], ["", ""])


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

    def test_revision_grows_on_cover_write_and_snapshot_exposes_it(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            self.assertEqual(store.revision(), 0)
            key = store.key_of("Rev Album", "Rev Artist")
            store._write(key, b"\xff\xd8\xff" + b"r" * 300)
            first = store.revision()
            self.assertGreater(first, 0)
            store._write(key, b"")                     # промах не ревизию
            self.assertEqual(store.revision(), first)
            store._write(key, b"\xff\xd8\xff" + b"s" * 300)
            self.assertGreater(store.revision(), first)

            fake = mock.Mock()
            fake.rev = 7
            fake.revision.return_value = 7
            with mock.patch.object(server, "COVERSTORE", fake):
                snap = server.Player(server.Hub()).snapshot()
            self.assertEqual(snap["covers_version"], 7)
            plain = types.SimpleNamespace()            # без ревизии - 0
            with mock.patch.object(server, "COVERSTORE", plain):
                snap = server.Player(server.Hub()).snapshot()
            self.assertEqual(snap["covers_version"], 0)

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

    def test_latest_player_cover_updates_album_and_own_song_only(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            first = b"\xff\xd8\xff" + b"1" * 9000
            second = b"\xff\xd8\xff" + b"2" * 9000
            store.save_player_cover(first, {
                "album": "Shared Album", "artist": "Artist", "title": "First"})
            store.save_player_cover(second, {
                "album": "Shared Album", "artist": "Artist", "title": "Second"})

            self.assertEqual(store.get("Shared Album", "Artist"), second)
            self.assertEqual(store.get_song("First", "Artist"), first)
            self.assertEqual(store.get_song("Second", "Artist"), second)

    def test_player_cover_propagates_to_folder_album_and_all_tracks(self):
        def song(path, name):
            return {"name": name, "artist": "tag artist",
                    "uuid": "<path>%s<cue_id>-1<name>%s" % (path, name)}

        songs = [
            song(r"a:\Miles Davis\(2020) - Kind of Blue\01 - So What.flac",
                 "So What"),
            song(r"a:\Miles Davis\(2020) - Kind of Blue\02 - Freddie.flac",
                 "Freddie Freeloader"),
        ]
        data = server.build_catalog_index(songs, ["(2020) - Kind of Blue"])
        fresh = b"\xff\xd8\xff" + b"K" * 9000
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)), \
                mock.patch.object(server, "CATALOG",
                                  {"data": data, "host": "h", "at": 1.0}):
            store = server.CoverStore()
            # Играет второй трек альбома, а не первый.
            store.save_player_cover(fresh, {
                "album": "Kind of Blue", "artist": "Miles Davis",
                "title": "Freddie Freeloader"}, uuid=songs[1]["uuid"])

            self.assertEqual(store.get("Kind of Blue", "Miles Davis"), fresh)
            self.assertEqual(store.get("(2020) - Kind of Blue", "Miles Davis"),
                             fresh)
            self.assertEqual(store.get_song("Freddie Freeloader",
                                            "Miles Davis"), fresh)
            # Строка/карточка другого трека того же альбома тоже обновилась.
            self.assertEqual(store.get_song("So What", "Miles Davis"), fresh)

    def test_player_cover_propagates_to_loose_artist_group(self):
        songs = [
            {"name": "So What", "artist": "Miles Davis", "uuid": "u1"},
            {"name": "Freddie Freeloader", "artist": "Miles Davis",
             "uuid": "u2"},
        ]
        data = server.build_catalog_index(songs)
        loose = next(a for a in data["albums"]
                     if a["folder"] == "" and a["artist"] == "Miles Davis")
        self.assertEqual(loose["cover_song"], "So What")
        fresh = b"\xff\xd8\xff" + b"L" * 9000
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)), \
                mock.patch.object(server, "CATALOG",
                                  {"data": data, "host": "h", "at": 1.0}):
            store = server.CoverStore()
            # Играет не первый трек loose-группы: карточка группы (cover_song
            # = «So What») и остальные её треки должны получить ту же обложку.
            store.save_player_cover(fresh, {
                "album": "", "artist": "Miles Davis",
                "title": "Freddie Freeloader"}, uuid="u2")

            self.assertEqual(store.get_song("So What", "Miles Davis"), fresh)
            self.assertEqual(store.get_song("Freddie Freeloader",
                                            "Miles Davis"), fresh)
            self.assertEqual(store.get(server.LOOSE_ALBUM, "Miles Davis"),
                             fresh)

    def test_player_cover_uses_album_from_path_without_catalog(self):
        fresh = b"\xff\xd8\xff" + b"P" * 9000
        uuid = "<path>a:\\Folder Artist\\(2021) - Path Album\\01.flac<cue_id>-1"
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)), \
                mock.patch.object(server, "CATALOG",
                                  {"data": None, "host": None, "at": 0.0}):
            store = server.CoverStore()
            store.save_player_cover(fresh, {
                "album": "Tag Album", "artist": "Tag Artist",
                "title": "Track"}, uuid=uuid)

            self.assertEqual(store.get("Tag Album", "Tag Artist"), fresh)
            self.assertEqual(store.get("Path Album", "Folder Artist"), fresh)
            self.assertEqual(store.get("(2021) - Path Album",
                                       "Folder Artist"), fresh)
            self.assertEqual(store.get_song("Track", "Tag Artist"), fresh)

    def test_hints_and_artist_variants_find_player_cover(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            fresh = b"\xff\xd8\xff" + b"h" * 9000
            store.save_player_cover(fresh, {
                "album": "(2020) - Collab Album",
                "artist": "Main Artist feat. Guest",
                "title": "Joint Song"})

            self.assertEqual(store.get("Collab Album", "Main Artist"), fresh)
            self.assertEqual(store.get("(2020) - Collab Album", "Main Artist"),
                             fresh)
            # Подсказка от тегов играющего трека важнее артиста из папки.
            self.assertEqual(store.get("Collab Album", "Folder Artist"), fresh)
            self.assertEqual(store.get_song("Joint Song", "Folder Artist"),
                             fresh)
            store.learn("Collab Album", "Fresh Hint")
            self.assertEqual(store._hint("Collab Album"), "Fresh Hint")

    def test_explicit_unknown_artist_does_not_take_empty_alias(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            fresh = b"\xff\xd8\xff" + b"e" * 9000
            store.save_player_cover(fresh, {
                "album": "Shared Album", "artist": "Artist A", "title": "Song"})
            store.hints.clear()
            store.song_hints.clear()

            with mock.patch.object(store, "_resolve_album",
                                   return_value=None) as resolve:
                self.assertIsNone(store.get("Shared Album", "Artist B"))
                self.assertTrue(wait_until(lambda: not store.inflight))
                self.assertTrue(resolve.called)
            with mock.patch.object(store, "_player_artist",
                                   return_value=None) as artist:
                self.assertEqual(store.get("Shared Album"), fresh)
                artist.assert_not_called()

    def test_external_result_cannot_overwrite_honest_cover(self):
        external = b"\xff\xd8\xff" + b"E" * 9000
        for result in (None, external):
            with self.subTest(result=bool(result)), \
                    tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(server, "COVERS_DIR", Path(tmp)):
                store = server.CoverStore()
                covers = Path(tmp)
                meta = {"album": "Race Album", "artist": "Race Artist",
                        "title": "Track"}
                key = store.key_of("Race Album", "Race Artist")
                fresh = b"\xff\xd8\xff" + b"F" * 9000
                started, release = threading.Event(), threading.Event()
                out = {}

                def resolve():
                    started.set()
                    self.assertTrue(release.wait(5))
                    return result

                def worker():
                    out["data"] = store._through([key], resolve)

                thread = threading.Thread(target=worker)
                thread.start()
                self.assertTrue(started.wait(5))
                store.save_player_cover(fresh, meta)   # честная пришла во время поиска
                release.set()
                thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertEqual(out.get("data"), fresh)
                self.assertEqual(store.get("Race Album", "Race Artist"), fresh)
                files = list(covers.glob(key + ".*"))
                self.assertEqual(len(files), 1)
                self.assertEqual(files[0].read_bytes(), fresh)
                self.assertFalse((covers / (key + ".miss")).exists())
                self.assertEqual(store.mem.get(key), fresh)

    def test_resolver_exception_does_not_cache_miss_or_drop_honest(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            covers = Path(tmp)
            store = server.CoverStore()
            key = store.key_of("Album", "Artist")

            def broken():
                raise RuntimeError("network down")

            with mock.patch.object(server, "log"):
                self.assertIsNone(store._through([key], broken))
            self.assertNotIn(key, store.mem)
            self.assertFalse(list(covers.glob(key + ".*")))

            fresh = b"\xff\xd8\xff" + b"S" * 9000
            meta = {"album": "Album", "artist": "Artist", "title": "Song"}
            started, release = threading.Event(), threading.Event()
            out = {}

            def resolve_then_fail():
                started.set()
                self.assertTrue(release.wait(5))
                raise RuntimeError("late failure")

            def worker():
                with mock.patch.object(server, "log"):
                    out["data"] = store._through([key], resolve_then_fail)

            thread = threading.Thread(target=worker)
            thread.start()
            self.assertTrue(started.wait(5))
            store.save_player_cover(fresh, meta)
            release.set()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(store.get("Album", "Artist"), fresh)
            self.assertEqual(store.mem.get(key), fresh)
            self.assertEqual((covers / (key + ".jpg")).read_bytes(), fresh)
            self.assertFalse((covers / (key + ".miss")).exists())

    def test_miss_on_one_alias_does_not_block_resolving_other(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            first = store.key_of("Album", "Artist A")
            second = store.key_of("Album", "Artist B")
            store.mem[first] = None
            fresh = b"\xff\xd8\xff" + b"M" * 9000
            calls = []

            def resolve():
                calls.append(1)
                return fresh

            self.assertEqual(store._through([first, second], resolve), fresh)
            self.assertEqual(calls, [1])
            self.assertEqual(store.mem.get(second), fresh)

    def test_pick_does_not_accept_title_only_from_other_artist(self):
        wrong = [("Other Artist", "Song", "http://wrong")]
        self.assertIsNone(server.CoverStore._pick(
            wrong, "Right Artist", "Song"))
        self.assertEqual(server.CoverStore._pick(wrong, "", "Song"),
                         "http://wrong")
        both = [("Right Artist", "Other", "http://other"),
                ("Right Artist", "Song", "http://right")]
        self.assertEqual(server.CoverStore._pick(
            both, "Right Artist", "Song"), "http://right")

    def test_pick_matches_reordered_title_tokens(self):
        url = "http://ok"
        cands = [("Right Artist", "The Song (Remastered)", url)]
        self.assertEqual(server.CoverStore._pick(
            cands, "Artist Right", "Song Remastered"), url)

    def test_through_waiter_gets_result_not_cached_miss(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            miss_key = store.key_of("Missing", "Artist")
            good_key = store.key_of("Album", "Artist")
            store.mem[miss_key] = None
            started, release = threading.Event(), threading.Event()
            fresh = b"\xff\xd8\xff" + b"W" * 9000

            def resolve():
                started.set()
                self.assertTrue(release.wait(5))
                return fresh

            out = {}
            owner = threading.Thread(
                target=lambda: out.setdefault(
                    "owner", store._through([good_key], resolve)))
            owner.start()
            self.assertTrue(started.wait(3))
            waiter = threading.Thread(
                target=lambda: out.setdefault(
                    "waiter", store._through([miss_key, good_key], resolve)))
            waiter.start()
            time.sleep(0.05)
            release.set()
            owner.join(3)
            waiter.join(3)
            self.assertFalse(owner.is_alive())
            self.assertFalse(waiter.is_alive())
            self.assertEqual(out.get("owner"), fresh)
            self.assertEqual(out.get("waiter"), fresh)

    def test_concurrent_writes_use_unique_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            key = "k" * 40
            datas = [b"\xff\xd8\xff" + bytes([i]) * 9000 for i in range(1, 5)]
            barrier = threading.Barrier(len(datas))
            errors = []

            def writer(data):
                try:
                    barrier.wait(3)
                    store._write(key, data, force=True)
                except Exception as e:       # pragma: no cover - диагностика
                    errors.append(e)

            threads = [threading.Thread(target=writer, args=(d,))
                       for d in datas]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
            self.assertEqual(errors, [])
            files = list(Path(tmp).iterdir())
            self.assertFalse(any(p.name.endswith(".part") for p in files))
            self.assertEqual([p.name for p in files], [key + ".jpg"])
            self.assertIn(files[0].read_bytes(), datas)

    def test_local_index_walk_does_not_hold_store_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Artist" / "Album").mkdir(parents=True)
            store = server.CoverStore()
            started, release = threading.Event(), threading.Event()
            real_walk = os.walk

            def slow_walk(*args, **kwargs):
                started.set()
                release.wait(5)
                return real_walk(*args, **kwargs)

            out = {}
            with mock.patch.object(server, "LOCAL_MUSIC_DIR", tmp), \
                    mock.patch.object(server.os, "walk", side_effect=slow_walk):
                t = threading.Thread(
                    target=lambda: out.setdefault("idx", store._local_index()))
                t.start()
                self.assertTrue(started.wait(3))
                self.assertTrue(store.lock.acquire(blocking=False))
                store.lock.release()
                release.set()
                t.join(3)
                self.assertFalse(t.is_alive())
            self.assertIn(store._dir_key("Album"), out["idx"])
            self.assertIn(store._dir_key("Artist"), out["idx"])

    def test_local_index_refreshes_after_ttl(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "New Album").mkdir()
            store = server.CoverStore()
            store.dir_index = {}
            store.dir_index_at = time.time()
            with mock.patch.object(server, "LOCAL_MUSIC_DIR", tmp):
                self.assertEqual(store._local_index(), {})
                store.dir_index_at = time.time() - store.DIR_INDEX_TTL - 1
                self.assertIn(store._dir_key("New Album"),
                              store._local_index())

    def test_background_lookup_returns_fast_dedups_and_bumps_once(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            changes = []
            store.on_change = lambda: changes.append(store.revision())
            before = store.revision()
            fresh = b"\xff\xd8\xff" + b"G" * 9000
            keys = store._album_keys("Background Album", "Artist feat. Guest")
            self.assertGreaterEqual(len(keys), 2)
            started, release = threading.Event(), threading.Event()
            calls = []

            def resolve():
                calls.append(1)
                started.set()
                self.assertTrue(release.wait(5))
                return fresh

            t0 = time.monotonic()
            self.assertIsNone(store._through(keys, resolve, background=True))
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertTrue(started.wait(3))
            t0 = time.monotonic()
            self.assertIsNone(store._through(keys, resolve, background=True))
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertEqual(calls, [1])
            release.set()
            self.assertTrue(wait_until(
                lambda: not store.inflight and len(changes) == 1))
            self.assertEqual(store.revision(), before + 1)
            self.assertEqual(changes, [before + 1])
            for key in keys:
                self.assertEqual(store.mem.get(key), fresh)

    def test_player_artist_and_external_lookup_run_in_background(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            started, release = threading.Event(), threading.Event()
            seen = []
            fresh = b"\xff\xd8\xff" + b"B" * 4096

            def player_artist(album):
                started.set()
                self.assertTrue(release.wait(5))
                return "Player Artist"

            def resolve(album, artist):
                seen.append((album, artist))
                return fresh

            before = store.revision()
            with mock.patch.object(store, "_player_artist",
                                   side_effect=player_artist), \
                    mock.patch.object(store, "_resolve_album",
                                      side_effect=resolve):
                t0 = time.monotonic()
                self.assertIsNone(store.get("Unknown Album"))
                self.assertLess(time.monotonic() - t0, 0.5)
                self.assertTrue(started.wait(3))
                release.set()
                self.assertTrue(wait_until(lambda: not store.inflight))
                self.assertEqual(seen, [("Unknown Album", "Player Artist")])
                self.assertEqual(
                    store.get("Unknown Album", "Player Artist"), fresh)
            self.assertGreater(store.revision(), before)

    def test_cached_cover_on_disk_answers_without_resolver(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            first = server.CoverStore()
            key = first.key_of("Disk Album", "Artist")
            data = b"\xff\xd8\xff" + b"D" * 9000
            self.assertTrue(first._write(key, data))
            second = server.CoverStore()
            with mock.patch.object(second, "_resolve_album") as resolve:
                self.assertEqual(second.get("Disk Album", "Artist"), data)
                resolve.assert_not_called()

    def test_memory_cache_lru_limits_items_and_bytes(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            store.MEM_MAX_ITEMS = 2
            store.MEM_MAX_BYTES = 10_000
            with store.lock:
                store._mem_put_locked("a", b"a" * 100)
                store._mem_put_locked("b", b"b" * 100)
                self.assertEqual(store._mem_hit_locked(["a"]), b"a" * 100)
                store._mem_put_locked("c", b"c" * 100)
            self.assertIn("a", store.mem)
            self.assertNotIn("b", store.mem)
            self.assertIn("c", store.mem)
            self.assertEqual(len(store.mem), 2)
            self.assertEqual(store._mem_bytes, 200)

            store.MEM_MAX_ITEMS = 10
            store.MEM_MAX_BYTES = 250
            with store.lock:
                store.mem.clear()
                store.miss_at.clear()
                store._recount_mem_locked()
                store._mem_put_locked("x", b"x" * 100)
                store._mem_put_locked("y", b"y" * 100)
                self.assertEqual(store._mem_hit_locked(["x"]), b"x" * 100)
                store._mem_put_locked("z", b"z" * 100)
            self.assertIn("x", store.mem)
            self.assertNotIn("y", store.mem)
            self.assertIn("z", store.mem)
            self.assertLessEqual(store._mem_bytes, 250)

            with store.lock:
                store.mem.clear()
                store.miss_at.clear()
                store._recount_mem_locked()
                store._mem_put_locked("big", b"B" * 400)
            self.assertEqual(list(store.mem), ["big"])

    def test_prune_disk_cleans_misses_parts_and_protects_keep(self):
        with tempfile.TemporaryDirectory() as tmp:
            covers = Path(tmp)
            now = time.time()

            def put(name, data, age):
                path = covers / name
                path.write_bytes(data)
                os.utime(path, (now - age, now - age))
                return path

            keep = put("keep.jpg", b"k" * 100, 300)
            b = put("b.jpg", b"b" * 100, 200)
            c = put("c.jpg", b"c" * 100, 100)
            old_miss = put("old.miss", b"", 150)
            m1 = put("m1.miss", b"", 20)
            m2 = put("m2.miss", b"", 10)
            stale_part = put("x.jpg.dead.part", b"p" * 10, 7200)
            fresh_part = put("y.jpg.beef.part", b"p" * 10, 5)
            with mock.patch.object(server, "COVERS_DIR", covers):
                store = server.CoverStore()
                store.DISK_MAX_FILES = 2
                store.DISK_MAX_BYTES = 10_000
                store.MISS_MAX_FILES = 1
                store.MISS_TTL = 100
                store._prune_disk(keep="keep")
            self.assertTrue(keep.exists())       # keep не удаляется даже старым
            self.assertFalse(b.exists())
            self.assertFalse(c.exists())
            self.assertFalse(old_miss.exists())  # TTL .miss
            self.assertFalse(m1.exists())        # лимит .miss
            self.assertTrue(m2.exists())
            self.assertFalse(stale_part.exists())
            self.assertTrue(fresh_part.exists())

    def test_prune_disk_enforces_byte_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            covers = Path(tmp)
            now = time.time()
            files = []
            for idx, age in enumerate((300, 200, 100)):
                path = covers / ("img%d.jpg" % idx)
                path.write_bytes(bytes([65 + idx]) * 100)
                os.utime(path, (now - age, now - age))
                files.append(path)
            with mock.patch.object(server, "COVERS_DIR", covers):
                store = server.CoverStore()
                store.DISK_MAX_FILES = 100
                store.DISK_MAX_BYTES = 150
                store._prune_disk()
            self.assertFalse(files[0].exists())
            self.assertFalse(files[1].exists())
            self.assertTrue(files[2].exists())

    def test_expired_misses_are_rechecked_in_memory_and_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            covers = Path(tmp)
            store = server.CoverStore()
            store.MISS_TTL = 10
            mem_key = "memkey"
            store.mem[mem_key] = None
            store.miss_at[mem_key] = time.time() - 20
            fresh = b"\xff\xd8\xff" + b"T" * 4096
            calls = []

            def resolve():
                calls.append(1)
                return fresh

            self.assertEqual(store._through([mem_key], resolve), fresh)
            self.assertEqual(calls, [1])
            self.assertEqual(store.mem.get(mem_key), fresh)

            warm_key = "warmkey"
            store.mem[warm_key] = None
            store.miss_at[warm_key] = time.time()
            self.assertIsNone(store._through([warm_key], resolve))
            self.assertEqual(calls, [1])

            disk_key = store.key_of("Disk", "Artist")
            miss = covers / (disk_key + ".miss")
            miss.write_bytes(b"")
            old = time.time() - server.CoverStore.MISS_TTL - 10
            os.utime(miss, (old, old))
            self.assertIsNone(store._disk(disk_key))
            self.assertFalse(miss.exists())

    def test_external_queue_overflow_skips_lookup_and_cleans_inflight(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            store.EXTERNAL_WORKERS = 1
            store.EXTERNAL_QUEUE_MAX = 1
            started, release = threading.Event(), threading.Event()
            calls = []
            fresh = b"\xff\xd8\xff" + b"Q" * 4096

            def slow():
                calls.append(1)
                started.set()
                self.assertTrue(release.wait(5))
                return fresh

            k1 = store.key_of("One", "Artist")
            k2 = store.key_of("Two", "Artist")
            try:
                self.assertIsNone(store._through([k1], slow, background=True))
                self.assertTrue(started.wait(3))
                with mock.patch.object(server, "log"):
                    self.assertIsNone(
                        store._through([k2], slow, background=True))
                self.assertNotIn(k2, store.inflight)
                self.assertEqual(calls, [1])
                self.assertEqual(store._pending_external, 1)
            finally:
                release.set()
            self.assertTrue(wait_until(
                lambda: store._pending_external == 0))
            self.assertNotIn(k1, store.inflight)
            self.assertEqual(calls, [1])

    def test_http_circuit_breaker_opens_backs_off_and_recovers(self):
        store = server.CoverStore()
        store.CB_FAILURES = 2
        store.CB_COOLDOWN = 10.0
        store.CB_MAX_COOLDOWN = 30.0
        store.NICE_GAP = 0
        host = "api.deezer.com"
        url = "https://api.deezer.com/test"
        with mock.patch.object(server.urllib.request, "urlopen",
                               side_effect=OSError("down")) as urlopen, \
                mock.patch.object(server, "log"):
            for _ in range(2):
                with self.assertRaises(OSError):
                    store._http(url)
            self.assertEqual(urlopen.call_count, 2)
            with self.assertRaises(OSError) as ctx:
                store._http(url)
            self.assertIn("временно отключён", str(ctx.exception))
            self.assertEqual(urlopen.call_count, 2)
            self.assertFalse(store._cb_check(host))

        with mock.patch.object(server.time, "time", return_value=1000.0):
            first = store._cb_failure(host)
            self.assertEqual(first["open_until"], 1020.0)
        with mock.patch.object(server.time, "time", return_value=1001.0):
            second = store._cb_failure(host)
            self.assertEqual(second["open_until"], 1031.0)
        with mock.patch.object(server.time, "time", return_value=2000.0):
            self.assertTrue(store._cb_check(host))
        store._cb_success(host)
        self.assertNotIn(host, store._cb)

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b"ok"

        with mock.patch.object(server.urllib.request, "urlopen",
                               return_value=Resp()):
            self.assertEqual(store._http("https://itunes.apple.com/x"), b"ok")

    def test_write_failure_does_not_bump_revision_or_notify(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "not-a-dir"
            blocker.write_text("x", encoding="utf-8")
            with mock.patch.object(server, "COVERS_DIR", blocker / "covers"), \
                    mock.patch.object(server, "log"):
                store = server.CoverStore()
                changes = []
                store.on_change = lambda: changes.append(1)
                self.assertFalse(
                    store._write("k", b"\xff\xd8\xff" + b"x" * 200))
                self.assertEqual(store.revision(), 0)
                self.assertEqual(changes, [])

    def test_player_cover_bumps_revision_once_for_all_aliases(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(server, "COVERS_DIR", Path(tmp)):
            store = server.CoverStore()
            changes = []
            store.on_change = lambda: changes.append(store.revision())
            fresh = b"\xff\xd8\xff" + b"A" * 9000
            store.save_player_cover(fresh, {
                "album": "Batch Album", "artist": "Batch Artist",
                "title": "Batch Song"})
            self.assertEqual(store.revision(), 1)
            self.assertEqual(changes, [1])

    def test_dir_index_is_scheduled_in_background_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Artist" / "Album").mkdir(parents=True)
            started, release = threading.Event(), threading.Event()
            real_walk = os.walk
            calls = []

            def slow_walk(*args, **kwargs):
                calls.append(1)
                started.set()
                release.wait(5)
                return real_walk(*args, **kwargs)

            with mock.patch.object(server, "LOCAL_MUSIC_DIR", tmp), \
                    mock.patch.object(server.os, "walk",
                                      side_effect=slow_walk):
                try:
                    store = server.CoverStore()
                    self.assertTrue(started.wait(3))
                    store._schedule_dir_index()
                    release.set()
                    self.assertTrue(wait_until(
                        lambda: store.dir_index is not None))
                finally:
                    release.set()
                self.assertEqual(calls, [1])
                self.assertIn(store._dir_key("Album"), store.dir_index)
                self.assertFalse(store._dir_refreshing)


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

    def test_genres_collected_deduped_and_sorted(self):
        data = server.build_catalog_index([], None, [
            "Rock", {"name": "Jazz", "data": 5}, "rock", "  ",
            {"name": "Электроника", "data": "2"},
            {"name": "Без счёта", "data": "x"},
            {"name": "Минус", "data": -4},
        ])
        self.assertEqual(data["genres"], [
            {"name": "Jazz", "key": "jazz", "tracks": 5},
            {"name": "Rock", "key": "rock"},
            {"name": "Без счёта", "key": "без счёта"},
            {"name": "Минус", "key": "минус", "tracks": 0},
            {"name": "Электроника", "key": "электроника", "tracks": 2},
        ])

    def test_catalog_genres_empty_by_default(self):
        self.assertEqual(server.build_catalog_index([])["genres"], [])


class CatalogIndexTests(unittest.TestCase):
    class SlowLink:
        def __init__(self):
            self.started = threading.Event()
            self.release = threading.Event()
            self.calls = []

        def list_size(self, uri):
            self.calls.append(uri)
            if uri == server.URI_ALL_SONGS:
                self.started.set()
                self.release.wait(5)
                return 1
            return 0

        def list_page(self, uri, start, end):
            self.calls.append((uri, start, end))
            if uri == server.URI_ALL_SONGS and start == 0:
                return [{"name": "One", "artist": "Artist", "uuid": "u1"}]
            return []

    @staticmethod
    def fake_player(link):
        player = mock.Mock()
        player.host = "h"
        player.require.return_value = link
        return player

    def test_network_fetch_does_not_hold_catalog_lock(self):
        link = self.SlowLink()
        with mock.patch.object(server, "PLAYER", self.fake_player(link)), \
                mock.patch.dict(server.CATALOG,
                                {"host": None, "at": 0.0, "data": None}):
            out = {}
            t = threading.Thread(
                target=lambda: out.setdefault("data", server.catalog_index()))
            t.start()
            try:
                self.assertTrue(link.started.wait(3))
                # Пока идёт сетевой запрос, кеш каталога не заблокирован.
                self.assertTrue(server.CATALOG_LOCK.acquire(blocking=False))
                server.CATALOG_LOCK.release()
            finally:
                link.release.set()
                t.join(3)
            self.assertFalse(t.is_alive())
            self.assertTrue(out["data"]["ready"])
            self.assertEqual(out["data"]["host"], "h")

    def test_parallel_catalog_requests_fetch_library_once(self):
        link = self.SlowLink()
        with mock.patch.object(server, "PLAYER", self.fake_player(link)), \
                mock.patch.dict(server.CATALOG,
                                {"host": None, "at": 0.0, "data": None}):
            out = []
            threads = [threading.Thread(
                target=lambda: out.append(server.catalog_index()))
                for _ in range(3)]
            for t in threads:
                t.start()
            self.assertTrue(link.started.wait(3))
            time.sleep(0.05)
            link.release.set()
            for t in threads:
                t.join(3)
                self.assertFalse(t.is_alive())
        self.assertEqual(len(out), 3)
        self.assertTrue(all(d["ready"] for d in out))
        self.assertEqual(
            sum(1 for c in link.calls if c == server.URI_ALL_SONGS), 1)

    def test_catalog_index_includes_genres_from_player(self):
        calls = []

        def fetch(link, uri):
            calls.append(uri)
            if uri == server.URI_ALL_SONGS:
                return [{"name": "So What", "artist": "Miles Davis",
                         "uuid": "u1"}]
            if uri == server.URI_ALBUMS:
                return [{"name": "(2020) - Kind of Blue"}]
            if uri == server.URI_GENRES:
                return [{"name": "Jazz", "data": 5},
                        {"name": "Rock", "data": "4"}]
            return []

        with mock.patch.object(server, "PLAYER", self.fake_player(object())), \
                mock.patch.object(server, "_fetch_list", side_effect=fetch), \
                mock.patch.dict(server.CATALOG,
                                {"host": None, "at": 0.0, "data": None}):
            data = server.catalog_index()
        self.assertIn(server.URI_GENRES, calls)
        self.assertEqual(data["songs"], 1)
        self.assertEqual(data["genres"], [
            {"name": "Jazz", "key": "jazz", "tracks": 5},
            {"name": "Rock", "key": "rock", "tracks": 4},
        ])

    def test_catalog_index_survives_unavailable_genre_list(self):
        def fetch(link, uri):
            if uri == server.URI_GENRES:
                raise RuntimeError("нет списка жанров")
            if uri == server.URI_ALL_SONGS:
                return [{"name": "So What", "artist": "Miles Davis",
                         "uuid": "u1"}]
            return []

        with mock.patch.object(server, "PLAYER", self.fake_player(object())), \
                mock.patch.object(server, "_fetch_list", side_effect=fetch), \
                mock.patch.object(server, "log") as log_mock, \
                mock.patch.dict(server.CATALOG,
                                {"host": None, "at": 0.0, "data": None}):
            data = server.catalog_index()
        self.assertTrue(data["ready"])
        self.assertEqual(data["songs"], 1)
        self.assertEqual(data["genres"], [])
        self.assertTrue(any("жанров" in str(c) for c in
                            log_mock.call_args_list))


class FrameReaderTests(unittest.TestCase):
    @staticmethod
    def frame(seq, payload=b"", idx=0, remaining=None):
        flen = server.FRAME_HDR + len(payload)
        if remaining is None:
            remaining = flen
        tail = struct.pack("<HIIII", server.FRAME_VERSION, flen, idx, seq,
                           remaining) + payload
        return struct.pack("<IH", server.FRAME_MAGIC,
                           server.crc16(tail)) + tail

    @staticmethod
    def message(msg_id=7, sig="s", body=b""):
        return server.Message(server.MSG_SIGNAL, msg_id, 0, sig, body)

    def test_fragmented_message_roundtrip(self):
        body = struct.pack("<I", 5) + b"hello\0" + b"x" * 5000
        msg = self.message(body=body)
        reader = server.FrameReader()
        wire = b"".join(server.frames_for(msg, 123))
        got = []
        for i in range(0, len(wire), 137):
            got += reader.feed(wire[i:i + 137])
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].type, server.MSG_SIGNAL)
        self.assertEqual(got[0].id, msg.id)
        self.assertEqual(got[0].sig, "s")
        self.assertEqual(got[0].body, body)

    def test_pending_limit_drops_oldest_and_keeps_receiving(self):
        reader = server.FrameReader()
        reader.MAX_PENDING = 2
        for seq in (1, 2, 3):
            self.assertEqual(reader.feed(
                self.frame(seq, b"x", remaining=100)), [])
        self.assertEqual(set(reader.pending), {2, 3})
        msg = self.message(msg_id=9)
        out = reader.feed(b"".join(server.frames_for(msg, 4)))
        self.assertEqual([m.id for m in out], [9])
        self.assertNotIn(4, reader.pending)

    def test_too_many_parts_drops_message_but_reader_recovers(self):
        reader = server.FrameReader()
        reader.MAX_PARTS = 2
        for idx in range(3):
            self.assertEqual(reader.feed(
                self.frame(5, b"x", idx=idx, remaining=1000)), [])
        self.assertNotIn(5, reader.pending)
        self.assertEqual(reader._pending_bytes, 0)
        msg = self.message(msg_id=11)
        out = reader.feed(b"".join(server.frames_for(msg, 12)))
        self.assertEqual([m.id for m in out], [11])

    def test_pending_bytes_limit_drops_oversized_message(self):
        reader = server.FrameReader()
        reader.MAX_PENDING_BYTES = 10
        self.assertEqual(reader.feed(
            self.frame(6, b"12345678", remaining=1000)), [])
        self.assertIn(6, reader.pending)
        self.assertEqual(reader.feed(
            self.frame(6, b"abcdefgh", idx=1, remaining=1000)), [])
        self.assertNotIn(6, reader.pending)
        self.assertEqual(reader._pending_bytes, 0)
        # Возвращаем рабочий лимит и проверяем, что чтение восстановилось.
        reader.MAX_PENDING_BYTES = 8 << 20
        msg = self.message(msg_id=13)
        out = reader.feed(b"".join(server.frames_for(msg, 14)))
        self.assertEqual([m.id for m in out], [13])

    def test_oversized_garbage_buffer_is_trimmed(self):
        reader = server.FrameReader()
        reader.MAX_BUF = 64
        reader.feed(b"\x01" * 500)
        self.assertLessEqual(len(reader.buf), 64)
        msg = self.message(msg_id=15)
        out = reader.feed(b"".join(server.frames_for(msg, 16)))
        self.assertEqual([m.id for m in out], [15])


class DiscoveryTests(unittest.TestCase):
    def test_parse_beacon_json_cannot_override_source(self):
        info = server.parse_beacon(
            json.dumps({"name": "R1", "source": "evil"}).encode("utf-8"),
            "10.0.0.5")
        self.assertEqual(info["source"], "10.0.0.5")
        self.assertEqual(info["name"], "R1")

        bad = server.parse_beacon(b"\xff\xfe", "1.2.3.4")
        self.assertEqual(bad["source"], "1.2.3.4")
        self.assertEqual(bad["raw_hex"], "fffe")

        arr = server.parse_beacon(b"[1, 2]", "1.2.3.4")
        self.assertEqual(arr["source"], "1.2.3.4")
        self.assertEqual(arr["raw_hex"], b"[1, 2]".hex())

        odd = server.parse_beacon(
            json.dumps({"name": 123, "deviceName": "Dev"}).encode("utf-8"),
            "1.2.3.4")
        self.assertEqual(odd["name"], "")
        self.assertEqual(odd["deviceName"], "Dev")

    def test_list_handles_odd_names_and_expired_devices(self):
        disco = server.Discovery(enabled=False)
        now = time.time()
        with disco.lock:
            disco.devices["b"] = {"host": "b", "name": "Zeta", "seen": now}
            disco.devices["a"] = {"host": "a", "name": "Alpha", "seen": now}
            disco.devices["c"] = {"host": "c", "name": 5, "seen": now}
            disco.devices["d"] = {"host": "d", "name": None, "seen": now}
            disco.devices["old"] = {"host": "old", "name": "Old",
                                    "seen": now - disco.TTL - 1}
        items = disco.list()
        hosts = [d["host"] for d in items]
        self.assertNotIn("old", hosts)
        expected = sorted(hosts, key=lambda h: str(
            {"a": "Alpha", "b": "Zeta", "c": 5, "d": "d"}.get(h, "")))
        self.assertEqual(hosts, expected)

    def test_listen_loop_errors_are_locked_and_socket_closed(self):
        class BadSock:
            def __init__(self):
                self.closed = False

            def recvfrom(self, n):
                raise OSError("boom")

            def close(self):
                self.closed = True

        class TestDiscovery(server.Discovery):
            def __init__(self, sock=None, fail=False):
                super().__init__(enabled=False)
                self._sock = sock
                self._fail = fail

            def _open_socket(self, kind):
                if self._fail:
                    raise OSError("no socket")
                return self._sock

        sock = BadSock()
        disco = TestDiscovery(sock)
        disco._listen_loop("bcast")
        self.assertTrue(sock.closed)

        bad = TestDiscovery(fail=True)
        bad._listen_loop("mcast")
        self.assertEqual(bad.errors_snapshot(), ["mcast: no socket"])
        self.assertEqual(bad.errors, ["mcast: no socket"])


class LinkLifecycleTests(unittest.TestCase):
    class FakeSock:
        def __init__(self):
            self.closed = threading.Event()
            self.sent = []

        def recv(self, n):
            self.closed.wait(2)
            return b""

        def sendall(self, data):
            self.sent.append(data)

        def close(self):
            self.closed.set()

    def test_fire_and_forget_does_not_leak_pending(self):
        link = server.Link(self.FakeSock())
        try:
            link.call(server.A_PROGRESS, wait=0)
            self.assertEqual(link.pending, {})
            self.assertTrue(link.sock.sent)
        finally:
            link.sock.close()

    def test_timeout_clears_pending(self):
        link = server.Link(self.FakeSock())
        try:
            with self.assertRaises(TimeoutError):
                link.call(server.A_PLAY_STATE, wait=0.05)
            self.assertEqual(link.pending, {})
        finally:
            link.sock.close()

    def test_close_clears_pending_and_wakes_waiters(self):
        link = server.Link(self.FakeSock())
        errors = []

        def waiter():
            try:
                link.call(server.A_PLAY_STATE, wait=5)
            except Exception as e:
                errors.append(e)

        thread = threading.Thread(target=waiter)
        thread.start()
        deadline = time.time() + 1
        while not link.pending and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(link.pending), 1)
        link.sock.close()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(link.pending, {})
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ConnectionError)

    def test_next_msg_id_skips_pending(self):
        link = server.Link(self.FakeSock())
        try:
            link.pending[11] = (threading.Event(), [])
            with link.lock:
                self.assertEqual(link._next_msg_id_locked(), 12)
        finally:
            link.sock.close()

    def test_rx_survives_handler_errors_and_cleans_up(self):
        class ScriptedSock:
            def __init__(self, chunks):
                self.chunks = list(chunks)
                self.ready = threading.Event()
                self.sent = []
                self.index = 0

            def recv(self, n):
                if not self.ready.wait(2):
                    return b""
                idx = self.index
                self.index += 1
                if idx < len(self.chunks):
                    return self.chunks[idx]
                return b""

            def sendall(self, data):
                self.sent.append(data)

            def close(self):
                self.ready.set()

        def signal(action, value):
            sig, body = server.encode_args([("u", action), ("u", value)])
            msg = server.Message(server.MSG_SIGNAL, 1, 1, sig, body)
            return b"".join(server.frames_for(msg, value))

        sock = ScriptedSock([signal(server.A_VOLUME, 50)
                             + signal(server.A_VOLUME, 60), b""])
        link = server.Link(sock)
        seen, closed_cb = [], threading.Event()

        def on_signal(action, vals):
            seen.append(vals[0])
            if vals[0] == 50:
                raise RuntimeError("сбой обработчика")

        def on_close():
            closed_cb.set()
            raise RuntimeError("сбой закрытия")

        link.on_signal = on_signal
        link.on_close = on_close
        ev = threading.Event()
        with link.lock:
            link.pending[777] = (ev, [])
        sock.ready.set()

        self.assertTrue(wait_until(lambda: link.closed))
        self.assertTrue(closed_cb.wait(2))
        self.assertTrue(ev.is_set())
        self.assertEqual(link.pending, {})
        self.assertEqual(seen, [50, 60])

    def test_rx_cleans_up_if_frame_parser_raises(self):
        class ScriptedSock:
            def __init__(self):
                self.ready = threading.Event()
                self.chunks = [b"x"]

            def recv(self, n):
                if not self.ready.wait(2):
                    return b""
                if self.chunks:
                    return self.chunks.pop(0)
                return b""

            def sendall(self, data):
                pass

            def close(self):
                self.ready.set()

        sock = ScriptedSock()
        link = server.Link(sock)
        closed_cb = threading.Event()
        link.on_close = closed_cb.set
        link.reader.feed = mock.Mock(side_effect=RuntimeError("битый поток"))
        ev = threading.Event()
        with link.lock:
            link.pending[888] = (ev, [])
        sock.ready.set()

        self.assertTrue(wait_until(lambda: link.closed))
        self.assertTrue(closed_cb.wait(2))
        self.assertTrue(ev.is_set())
        self.assertEqual(link.pending, {})

    @staticmethod
    def _sent_messages(sock):
        reader = server.FrameReader()
        messages = []
        for chunk in list(sock.sent):
            messages.extend(reader.feed(chunk))
        return messages

    def test_parallel_calls_are_sent_in_id_and_seq_order(self):
        class SlowSock(self.FakeSock):
            def sendall(self, data):
                time.sleep(0.002)
                super().sendall(data)

        link = server.Link(SlowSock())
        try:
            barrier = threading.Barrier(6)
            errors = []

            def worker():
                try:
                    barrier.wait(2)
                    link.call(server.A_PLAY_STATE, wait=0)
                except Exception as e:
                    errors.append(e)

            threads = [threading.Thread(target=worker) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(3)
                self.assertFalse(t.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(len(link.sock.sent), 12)
            seqs = [struct.unpack_from("<I", f, 16)[0]
                    for f in link.sock.sent]
            self.assertEqual(seqs, [11, 11, 12, 12, 13, 13,
                                    14, 14, 15, 15, 16, 16])
            messages = self._sent_messages(link.sock)
            self.assertEqual([m.id for m in messages], list(range(11, 17)))
            self.assertEqual(link.msg_id, 17)
            self.assertEqual(link.stream_seq, 17)
            self.assertEqual(link.pending, {})
        finally:
            link.sock.close()

    def test_call_times_out_waiting_for_send_lock(self):
        link = server.Link(self.FakeSock())
        try:
            self.assertTrue(link._send_lock.acquire())
            try:
                t0 = time.monotonic()
                with self.assertRaises(TimeoutError):
                    link.call(server.A_PLAY_STATE, wait=0.05)
                elapsed = time.monotonic() - t0
            finally:
                link._send_lock.release()
            self.assertGreaterEqual(elapsed, 0.03)
            self.assertLess(elapsed, 1.0)
            self.assertEqual(link.pending, {})
            self.assertFalse(link.closed)
            self.assertEqual(link.sock.sent, [])
            self.assertEqual(link.msg_id, 11)
        finally:
            link.sock.close()

    def test_send_error_closes_transport_and_wakes_waiters(self):
        class FailSock(self.FakeSock):
            def __init__(self):
                super().__init__()
                self.fail = False

            def sendall(self, data):
                if self.fail:
                    raise OSError("broken pipe")
                super().sendall(data)

        sock = FailSock()
        link = server.Link(sock)
        closes = []
        link.on_close = lambda: closes.append(1)
        results = []

        def waiter():
            try:
                link.call(server.A_PLAY_STATE, wait=5)
            except Exception as e:
                results.append(e)

        try:
            thread = threading.Thread(target=waiter)
            thread.start()
            self.assertTrue(wait_until(lambda: len(link.pending) == 1))
            sent_before = len(sock.sent)
            sock.fail = True
            with self.assertRaises(OSError):
                link.call(server.A_VOLUME, wait=1)
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(results), 1)
            self.assertIsInstance(results[0], ConnectionError)
            self.assertTrue(sock.closed.is_set())
            self.assertTrue(link.closed)
            self.assertEqual(link.pending, {})
            self.assertTrue(wait_until(lambda: len(closes) == 1))
            time.sleep(0.05)
            self.assertEqual(closes, [1])

            with self.assertRaises(ConnectionError):
                link.call(server.A_PLAY_STATE, wait=0.1)
            self.assertEqual(len(sock.sent), sent_before)
        finally:
            sock.close()

    def test_send_deadline_includes_sendall_time(self):
        class SlowSendSock(self.FakeSock):
            def sendall(self, data):
                time.sleep(0.08)
                super().sendall(data)

        link = server.Link(SlowSendSock())
        try:
            t0 = time.monotonic()
            with self.assertRaises(TimeoutError):
                link.call(server.A_PLAY_STATE, wait=0.04)
            elapsed = time.monotonic() - t0
            self.assertGreaterEqual(elapsed, 0.06)
            self.assertLess(elapsed, 1.0)
            self.assertEqual(link.pending, {})
            self.assertFalse(link.closed)
        finally:
            link.sock.close()

    def test_fail_pending_and_late_dispatch_do_not_break(self):
        link = server.Link(self.FakeSock())
        try:
            ev, slot = threading.Event(), []
            with link.lock:
                link.pending[11] = (ev, slot)
            link._fail_pending()
            self.assertTrue(ev.is_set())
            self.assertTrue(link.closed)
            sig, body = server.encode_args([("u", 0)])
            link._dispatch(server.Message(server.MSG_RETURN, 11, 1,
                                          sig, body))
            self.assertEqual(slot, [])
            self.assertEqual(link.pending, {})
        finally:
            link.sock.close()


class PlayerStateResetTests(unittest.TestCase):
    def test_signal_from_old_link_is_ignored(self):
        player = server.Player(server.Hub())
        old, new = object(), object()
        player.link = new
        player._on_signal(old, server.A_VOLUME, [55])
        self.assertIsNone(player.state["volume"])
        player._on_signal(new, server.A_VOLUME, [55])
        self.assertEqual(player.state["volume"], 55)

    def test_track_change_clears_stale_meta_progress_and_error(self):
        player = server.Player(server.Hub())
        player.state.update(uuid="u1", cover_version=2,
                            meta={"title": "Old", "duration": 1000},
                            progress=900, progress_at=time.time() - 5,
                            play_error=3)
        with mock.patch.object(server.QUEUE, "note_uuid") as note:
            player._on_signal(server.A_PLAY_UUID, ["u2"])

        self.assertEqual(player.state["uuid"], "u2")
        self.assertIsNone(player.state["meta"])
        self.assertEqual(player.state["progress"], 0)
        self.assertIsNone(player.state["play_error"])
        self.assertEqual(player.state["cover_version"], 3)
        note.assert_called_once_with("u2")

    def test_zero_play_error_signal_clears_error_instead_of_storing(self):
        player = server.Player(server.Hub())
        player.state["play_error"] = 2
        player._on_signal(server.A_PLAY_ERROR, [0])
        self.assertIsNone(player.state["play_error"])

    def test_positive_play_error_signal_is_stored(self):
        player = server.Player(server.Hub())
        player._on_signal(server.A_PLAY_ERROR, [3])
        self.assertEqual(player.state["play_error"], 3)

    def test_invalid_play_error_signal_is_ignored(self):
        player = server.Player(server.Hub())
        player._on_signal(server.A_PLAY_ERROR, ["bad"])
        self.assertIsNone(player.state["play_error"])

    def test_disconnect_clears_playback_state(self):
        class Link:
            def __init__(self):
                self.on_signal = object()
                self.on_close = object()

            def close(self):
                pass

        player = server.Player(server.Hub())
        link = Link()
        player.link = link
        player.state.update(uuid="u1", meta={"title": "Old"},
                            progress=500, progress_at=time.time(),
                            play_state=1, device={"model": "R1"},
                            cover_version=4)
        player.cover, player.cover_uuid = b"art", "u1"

        player.disconnect()

        self.assertIsNone(player.link)
        self.assertIsNone(link.on_signal)
        self.assertIsNone(link.on_close)
        self.assertIsNone(player.cover)
        self.assertIsNone(player.cover_uuid)
        self.assertFalse(player.state["connected"])
        self.assertIsNone(player.state["uuid"])
        self.assertIsNone(player.state["meta"])
        self.assertIsNone(player.state["progress"])
        self.assertEqual(player.state["device"], {})
        self.assertEqual(player.state["cover_version"], 5)

    def test_on_close_ignores_old_link(self):
        player = server.Player(server.Hub())
        old, new = object(), object()
        player.link = new
        player.state.update(uuid="u1", meta={"title": "Still here"})

        player._on_close(old)
        self.assertIs(player.link, new)
        self.assertEqual(player.state["meta"], {"title": "Still here"})

        player._on_close(new)
        self.assertIsNone(player.link)
        self.assertIsNone(player.state["meta"])
        self.assertFalse(player.state["connected"])
        self.assertIn("закрыл", player.state["error"])


class PlayerInputValidationTests(unittest.TestCase):
    def make_player(self):
        class Link:
            def __init__(self):
                self.calls = []

            def call(self, act, args=None, wait=3.0, with_sig=False):
                self.calls.append((act, args))
                return [0]

        player = server.Player(server.Hub())
        player.auto_reconnect = False
        player.link = Link()
        return player

    def test_volume_and_seek_validation(self):
        player = self.make_player()
        for bad in (-1, 101, "abc", None, 1000):
            with self.assertRaises(ValueError):
                player.control("volume", bad)
        with self.assertRaises(ValueError):
            player.control("seek", -5)
        with self.assertRaises(ValueError):
            player.control("seek", "x")
        self.assertEqual(player.link.calls, [])

        self.assertTrue(player.control("volume", 50)["ok"])
        self.assertEqual(player.state["volume"], 50)
        self.assertTrue(player.control("seek", 1234)["ok"])
        self.assertEqual(player.state["progress"], 1234)

    def test_play_rejects_bad_requests(self):
        player = self.make_player()
        for body in ("not a dict", {"index": -1, "uri": "x"},
                     {"index": 0}, {"track": "1"},
                     {"uuid": "   "}):
            with self.assertRaises(ValueError):
                player.play(body)
        self.assertEqual(player.link.calls, [])

    def test_control_errors_do_not_update_state(self):
        player = self.make_player()

        def fail(act, args=None, wait=3.0, with_sig=False):
            player.link.calls.append((act, args))
            return [-1]

        player.link.call = fail
        player.state["volume"] = 30
        player.state["progress"] = 100
        result = player.control("volume", 60)
        self.assertFalse(result["ok"])
        self.assertEqual(player.state["volume"], 30)
        result = player.control("seek", 500)
        self.assertFalse(result["ok"])
        self.assertEqual(player.state["progress"], 100)


class QueuePauseAndConfirmTests(unittest.TestCase):
    def make_queue(self):
        queue = server.Queue(lead_ms=300)
        queue.add([
            {"uuid": "u1", "name": "One", "uri": "a"},
            {"uuid": "u2", "name": "Two", "uri": "b"},
        ], "end")
        return queue

    def test_pause_then_resume_does_not_skip_on_stale_progress(self):
        queue = self.make_queue()
        queue.play_index(0)
        queue.note_uuid("u1")
        played = []

        class Player:
            def __init__(self):
                self.state = {"uuid": "u1", "play_state": 2, "progress": 900,
                              "progress_at": time.time() - 30,
                              "meta": {"duration": 1000}}

            def snapshot(self):
                return dict(self.state)

            def play(self, body, from_queue=False):
                played.append(body)
                return {"ok": True}

        player = Player()
        self.assertFalse(queue.tick(player))       # пауза
        player.state["play_state"] = 1             # возобновили, прогресс старый
        self.assertFalse(queue.tick(player))
        self.assertEqual(played, [])
        player.state["progress_at"] = time.time()  # пришёл свежий прогресс
        self.assertTrue(queue.tick(player))
        self.assertEqual(played[0]["uuid"], "u2")

    def test_stale_progress_while_playing_waits_for_refresh(self):
        queue = self.make_queue()
        queue.play_index(0)
        queue.note_uuid("u1")
        played = []

        class Player:
            def snapshot(self):
                return {"uuid": "u1", "play_state": 1, "progress": 1000,
                        "progress_at": time.time() - 30,
                        "meta": {"duration": 1000}}

            def play(self, body, from_queue=False):
                played.append(body)
                return {"ok": True}

        self.assertFalse(queue.tick(Player()))
        self.assertEqual(played, [])
        self.assertEqual(queue.snapshot()["pos"], 0)

    def test_dormant_queue_play_ignores_old_track_signal(self):
        queue = self.make_queue()
        queue.play_index(0, from_uuid="old-track")
        queue.note_uuid("old-track")               # запоздавший сигнал прошлого
        self.assertTrue(queue.snapshot()["owner"])
        self.assertIsNotNone(queue.pending)
        queue.note_uuid("u1")
        self.assertIsNone(queue.pending)
        self.assertTrue(queue.snapshot()["owner"])
        self.assertEqual(queue.snapshot()["pos"], 0)

    def test_restored_queue_gives_up_after_confirm_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "queue.json"
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u1", "name": "One"},
                       {"uuid": "u2", "name": "Two"}], "end")
            queue.play_index(0)
            queue.flush()

            restored = server.Queue(lead_ms=300, path=path)
            restored.load()
            self.assertTrue(restored.snapshot()["awaiting_confirm"])
            restored.awaiting_since = time.time() - restored.CONFIRM_TIMEOUT - 1

            class IdlePlayer:
                def snapshot(self):
                    return {"uuid": None, "play_state": 3}

            self.assertFalse(restored.tick(IdlePlayer()))
            self.assertFalse(restored.snapshot()["owner"])
            self.assertFalse(restored.snapshot()["awaiting_confirm"])
            self.assertEqual(restored.snapshot()["pos"], 0)

    def test_arm_confirm_timeout_restarts_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "queue.json"
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "u1", "name": "One"}], "end")
            queue.play_index(0)
            queue.flush()

            restored = server.Queue(lead_ms=300, path=path)
            restored.load()
            restored.awaiting_since = time.time() - restored.CONFIRM_TIMEOUT - 1
            restored.arm_confirm_timeout()

            class IdlePlayer:
                def snapshot(self):
                    return {"uuid": None, "play_state": 3}

            restored.tick(IdlePlayer())
            self.assertTrue(restored.snapshot()["owner"])
            self.assertTrue(restored.snapshot()["awaiting_confirm"])

    def test_concurrent_flush_keeps_valid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "queue.json"
            queue = server.Queue(lead_ms=300, path=path)
            queue.add([{"uuid": "base", "name": "Base"}], "end")
            barrier = threading.Barrier(4)
            errors = []

            def worker(n):
                try:
                    barrier.wait(2)
                    for i in range(5):
                        queue.add([{"uuid": "w%d-%d" % (n, i),
                                    "name": "W"}], "end")
                        queue.flush()
                except Exception as e:
                    errors.append(e)

            threads = [threading.Thread(target=worker, args=(n,))
                       for n in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
            self.assertEqual(errors, [])
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(len(data["items"]), 21)


class HandlerHttpTests(unittest.TestCase):
    def setUp(self):
        self.srv = server.make_server(0, "127.0.0.1")
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def post(self, path, data, headers=None):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.port, path), data=data,
            method="POST", headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8")
            return e.code, json.loads(body) if body else {}

    def raw(self, method, path, headers=None, body=None, timeout=3):
        conn = http.client.HTTPConnection("127.0.0.1", self.port,
                                          timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            return r.status, r.read()
        finally:
            conn.close()

    def test_rejects_foreign_host_header(self):
        for host in ("evil.example", "evil.example:8080",
                     "127.0.0.1.evil.example", "", "192.168.1.50"):
            status, _ = self.raw("GET", "/api/state", {"Host": host})
            self.assertEqual(status, 403, host)
        status, _ = self.raw("GET", "/api/state",
                             {"Host": "localhost:%d" % self.port})
        self.assertEqual(status, 200)

    def test_api_token_required_when_configured(self):
        with mock.patch.object(server, "WEB_TOKEN", "s3cret"):
            status, _ = self.raw("GET", "/api/state")
            self.assertEqual(status, 401)
            status, _ = self.raw("GET", "/api/state",
                                 {"X-HiBy-Token": "s3cret"})
            self.assertEqual(status, 200)
            status, _ = self.raw("GET", "/api/state?token=s3cret")
            self.assertEqual(status, 200)
            status, _ = self.raw("GET", "/api/state",
                                 {"Authorization": "Bearer s3cret"})
            self.assertEqual(status, 200)
            # Статическая страница грузится без токена, чтобы UI мог его спросить.
            status, body = self.raw("GET", "/")
            self.assertEqual(status, 200)
            self.assertIn(b"<html", body.lower())
            headers = {"Content-Type": "application/json",
                       "Origin": "http://127.0.0.1:%d" % self.port}
            status, _ = self.raw("POST", "/api/queue", headers,
                                 b'{"action":"bogus"}')
            self.assertEqual(status, 401)
            headers["X-HiBy-Token"] = "s3cret"
            status, _ = self.raw("POST", "/api/queue", headers,
                                 b'{"action":"bogus"}')
            self.assertEqual(status, 400)

    def test_post_rejects_null_and_port_mismatched_origin(self):
        headers = {"Content-Type": "application/json"}
        status, _ = self.raw("POST", "/api/queue",
                             dict(headers, Origin="null"),
                             b'{"action":"bogus"}')
        self.assertEqual(status, 403)
        status, _ = self.raw("POST", "/api/queue",
                             dict(headers,
                                  Origin="http://127.0.0.1:%d" % (self.port + 1)),
                             b'{"action":"bogus"}')
        self.assertEqual(status, 403)

    def test_connect_rejects_nonlocal_or_malformed_targets(self):
        origin = "http://127.0.0.1:%d" % self.port
        for host in ("http://evil", "8.8.8.8", "8.8.8.8:4001",
                     "127.0.0.1:99999", "127.0.0.1:", "example.com:4001",
                     "::1", "0.0.0.0", "224.0.0.1", "127.0.0.1:abc"):
            code, body = self.post(
                "/api/connect", json.dumps({"host": host}).encode("utf-8"),
                {"Content-Type": "application/json", "Origin": origin})
            self.assertEqual(code, 400, host)
            self.assertIn("error", body)
        with mock.patch.object(server.PLAYER, "connect",
                               return_value=True) as connect:
            code, body = self.post(
                "/api/connect", b'{"host":"127.0.0.1:44001"}',
                {"Content-Type": "application/json", "Origin": origin})
        self.assertEqual(code, 200)
        connect.assert_called_once_with("127.0.0.1:44001")

    def test_body_read_times_out_for_slow_client(self):
        with mock.patch.object(server, "HTTP_BODY_TIMEOUT", 0.15):
            sock = socket.create_connection(("127.0.0.1", self.port),
                                            timeout=2)
            try:
                sock.sendall(
                    ("POST /api/queue HTTP/1.1\r\n"
                     "Host: 127.0.0.1:%d\r\n"
                     "Content-Type: application/json\r\n"
                     "Content-Length: 10\r\n\r\n{" % self.port).encode())
                data = b""
                while b"\r\n" not in data:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                self.assertTrue(data.startswith(b"HTTP/1.1 400"), data)
            finally:
                sock.close()

    def test_oversized_content_length_rejected_quickly(self):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=2)
        try:
            sock.sendall(
                ("POST /api/queue HTTP/1.1\r\n"
                 "Host: 127.0.0.1:%d\r\n"
                 "Content-Type: application/json\r\n"
                 "Content-Length: %d\r\n\r\n"
                 % (self.port, server.MAX_BODY + 1)).encode())
            data = b""
            while b"\r\n" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
            self.assertTrue(data.startswith(b"HTTP/1.1 400"), data)
        finally:
            sock.close()

    def test_503_when_connection_slots_are_exhausted(self):
        srv = server.make_server(0, "127.0.0.1")
        port = srv.server_address[1]
        srv._slots = threading.BoundedSemaphore(1)
        srv._slots.acquire()
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=2)
            try:
                sock.sendall(
                    ("GET /api/state HTTP/1.1\r\n"
                     "Host: 127.0.0.1:%d\r\n"
                     "Connection: close\r\n\r\n" % port).encode())
                data = b""
                while b"\r\n" not in data:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                self.assertTrue(data.startswith(b"HTTP/1.1 503"), data)
            finally:
                sock.close()
        finally:
            srv.shutdown()
            srv.server_close()
            srv._slots.release()

    def test_window_activate_calls_activator_and_supports_show_false(self):
        calls = []

        def activate():
            calls.append(1)
            return True

        headers = {"Content-Type": "application/json"}
        with mock.patch.object(server, "WINDOW_ACTIVATOR", None):
            code, body = self.post("/api/window/activate", b"{}", headers)
        self.assertEqual(code, 503)
        self.assertFalse(body["ok"])
        with mock.patch.object(server, "WINDOW_ACTIVATOR", activate):
            code, body = self.post("/api/window/activate",
                                   b'{"show": false}', headers)
            self.assertEqual(code, 200)
            self.assertEqual(body, {"ok": True})
            self.assertEqual(calls, [])
            code, body = self.post("/api/window/activate",
                                   b'{"show": true}', headers)
            self.assertEqual(code, 200)
            self.assertEqual(calls, [1])
        with mock.patch.object(server, "WINDOW_ACTIVATOR",
                               lambda: False):
            code, body = self.post("/api/window/activate", b"{}", headers)
        self.assertEqual(code, 503)
        with mock.patch.object(server, "WINDOW_ACTIVATOR",
                               mock.Mock(side_effect=RuntimeError("boom"))):
            code, body = self.post("/api/window/activate", b"{}", headers)
        self.assertEqual(code, 503)

    def test_post_requires_json_content_type(self):
        code, body = self.post("/api/queue", b'{"action":"bogus"}',
                               {"Content-Type": "text/plain"})
        self.assertEqual(code, 415)
        self.assertIn("error", body)

    def test_post_rejects_foreign_origin(self):
        code, _ = self.post(
            "/api/queue", b'{"action":"bogus"}',
            {"Content-Type": "application/json",
             "Origin": "http://evil.example"})
        self.assertEqual(code, 403)

    def test_invalid_json_body_returns_400(self):
        for data in (b"{broken", b"[]"):
            code, body = self.post("/api/queue", data,
                                   {"Content-Type": "application/json"})
            self.assertEqual(code, 400)
            self.assertIn("error", body)

    def test_bad_queue_play_index_returns_400(self):
        code, body = self.post(
            "/api/queue", b'{"action":"play","index":-1}',
            {"Content-Type": "application/json",
             "Origin": "http://127.0.0.1:%d" % self.port})
        self.assertEqual(code, 400)
        self.assertIn("error", body)

    def test_add_random_without_uri_uses_whole_library(self):
        queue = server.Queue(lead_ms=300)
        seen = []

        def fake_items(uri):
            seen.append(uri)
            if not uri:
                raise ValueError("нужен uri")
            return [{"uri": uri, "uuid": "u1", "name": "One"},
                    {"uri": uri, "uuid": "u2", "name": "Two"}]

        with mock.patch.object(server, "QUEUE", queue), \
                mock.patch.object(server, "queue_items_from_uri", fake_items):
            code, body = self.post(
                "/api/queue", b'{"action":"add_random"}',
                {"Content-Type": "application/json",
                 "Origin": "http://127.0.0.1:%d" % self.port})
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["added"], 2)
        self.assertEqual(seen, [server.URI_ALL_SONGS])
        self.assertTrue(queue.shuffle)
        self.assertEqual(queue.snapshot()["count"], 2)

    def test_queue_endpoint_clear_next_restore_and_play_next(self):
        queue = server.Queue(lead_ms=300)
        queue.add([{"uuid": "u%d" % i, "name": "T%d" % i}
                   for i in range(1, 5)], "end")
        queue.play_index(1)
        origin = "http://127.0.0.1:%d" % self.port
        headers = {"Content-Type": "application/json", "Origin": origin}
        with mock.patch.object(server, "QUEUE", queue):
            # «Играть следующим» для последнего трека.
            last_id = queue.full()["items"][-1]["id"]
            code, body = self.post("/api/queue", json.dumps(
                {"action": "play_next", "id": last_id}).encode("utf-8"),
                headers)
            self.assertEqual(code, 200)
            self.assertEqual([i["uuid"] for i in body["queue"]["items"]],
                             ["u1", "u2", "u4", "u3"])

            snap = body["queue"]
            code, body = self.post("/api/queue", b'{"action":"clear_next"}',
                                   headers)
            self.assertEqual(code, 200)
            self.assertEqual(body["removed"], 2)
            self.assertEqual([i["uuid"] for i in body["queue"]["items"]],
                             ["u1", "u2"])

            code, body = self.post("/api/queue", json.dumps(
                {"action": "restore", "snapshot": snap}).encode("utf-8"),
                headers)
            self.assertEqual(code, 200)
            self.assertEqual([i["uuid"] for i in body["queue"]["items"]],
                             ["u1", "u2", "u4", "u3"])
            self.assertEqual(body["queue"]["pos"], 1)

            code, _ = self.post(
                "/api/queue", b'{"action":"restore","snapshot":"bad"}',
                headers)
            self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
