"""Настольная оболочка HiBy Пульт: мост server.py + окно pywebview."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

APP_NAME = "HiBy Пульт"
DEFAULT_PORT = 8080


def resource_dir():
    """Папка с index.html: рядом с исходниками или внутри PyInstaller-бандла."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent


def data_dir():
    """Пользовательские данные: конфиг, кэш обложек, лог, хранилище WebView."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    path = base / "HiByPlayer"
    path.mkdir(parents=True, exist_ok=True)
    return path


def setup_environment(smoke=False):
    """Выставить env до импорта server.py: он читает их при загрузке модуля."""
    os.environ["HIBY_STATIC"] = str(resource_dir())
    os.environ["WEB_BIND"] = "127.0.0.1"
    if smoke:
        tmp = Path(tempfile.mkdtemp(prefix="hiby-smoke-"))
        os.environ["HIBY_CONFIG"] = str(tmp / "config.json")
        os.environ["HIBY_COVER_CACHE"] = str(tmp / "covers")
        os.environ["HIBY_DISCOVERY"] = "0"
        os.environ.pop("HIBY_HOST", None)
    else:
        data = data_dir()
        os.environ["HIBY_CONFIG"] = str(data / "config.json")
        os.environ["HIBY_COVER_CACHE"] = str(data / "cover_cache")


def setup_logging():
    """Без консоли (оконный exe) весь вывод server.py уходит в app.log."""
    path = data_dir() / "app.log"
    try:
        if path.exists() and path.stat().st_size > 1_000_000:
            path.replace(path.with_name("app.log.1"))
        stream = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    sys.stdout = stream
    sys.stderr = stream


def bridge_alive(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % port,
                                    timeout=1) as r:
            return "connected" in json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError):
        return False


def wait_ready(port, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if bridge_alive(port):
            return True
        time.sleep(0.1)
    return False


def start_bridge(port=DEFAULT_PORT):
    """Занять port, а если он занят — любой свободный. Возвращает (server, port)."""
    import server

    candidates = (port, 0) if port else (0,)
    for candidate in candidates:
        try:
            srv = server.make_server(candidate, "127.0.0.1")
        except OSError:
            continue
        return srv, srv.server_address[1]
    raise RuntimeError("не удалось занять локальный порт")


def say(text, stream=None):
    """У оконного exe stdout/stderr могут быть None — печать не должна падать."""
    stream = stream or sys.stdout
    if stream is None:
        return
    try:
        print(text, file=stream, flush=True)
    except OSError:
        pass


def show_error(text):
    say(text, sys.stderr)
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)
        elif sys.platform == "darwin":
            script = 'display alert "%s" message %s as critical' % (APP_NAME, json.dumps(text))
            subprocess.run(["osascript", "-e", script], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def open_window(webview, url, debug):
    webview.create_window(APP_NAME, url, width=1280, height=820,
                          min_size=(920, 600), background_color="#f5f5f7")
    webview.start(debug=debug, private_mode=False,
                  storage_path=str(data_dir() / "webview"))


def run(debug=False):
    import webview

    if bridge_alive(DEFAULT_PORT):        # второй запуск: чужой мост не трогаем
        open_window(webview, "http://127.0.0.1:%d/" % DEFAULT_PORT, debug)
        return 0

    import server
    srv, port = start_bridge()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        if not wait_ready(port):
            raise RuntimeError("мост не ответил на 127.0.0.1:%d" % port)
        open_window(webview, "http://127.0.0.1:%d/" % port, debug)
    finally:
        server.PLAYER.close()             # без A_DISCONNECT: музыка на R1 играет
        srv.shutdown()
    return 0


def smoke_test():
    """Проверка упаковки без GUI: мост отвечает, index.html отдаётся."""
    import server

    srv, port = start_bridge(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        if not wait_ready(port):
            raise RuntimeError("мост не ответил")
        with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=3) as r:
            html = r.read().decode("utf-8", "replace")
        if "<html" not in html.lower():
            raise RuntimeError("index.html не отдан")
    finally:
        server.PLAYER.close()
        srv.shutdown()
    say("smoke: OK")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--smoke-test", action="store_true",
                        help="проверить мост и статику без окна")
    parser.add_argument("--debug", action="store_true", help="отладка WebView")
    args = parser.parse_args(argv)

    setup_environment(smoke=args.smoke_test)
    if args.smoke_test:
        try:
            return smoke_test()
        except Exception as e:
            say("smoke: FAIL: %s" % e, sys.stderr)
            return 1

    setup_logging()
    try:
        return run(debug=args.debug)
    except Exception as e:
        show_error("Не удалось запустить HiBy Пульт.\n\n%s\n\nЛог: %s"
                   % (e, data_dir() / "app.log"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
