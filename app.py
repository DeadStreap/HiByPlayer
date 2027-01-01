"""Настольная оболочка HiByPlayer: мост server.py + окно pywebview."""

import argparse
import ctypes
import json
import os
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

APP_NAME = "HiByPlayer"
DEFAULT_PORT = 8080
SETTINGS_FILE = "settings.json"
AUTOSTART_NAME = "HiByPlayer"
AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def resource_dir():
    """Папка с index.html: рядом с исходниками или внутри PyInstaller-бандла."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent


def icon_path():
    return resource_dir() / "assets" / "icon.ico"


def data_dir():
    """Пользовательские данные: конфиг, кэш обложек, лог, хранилище WebView."""
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    path = base / "HiByPlayer"
    path.mkdir(parents=True, exist_ok=True)
    return path


def settings_path():
    return data_dir() / SETTINGS_FILE


def log_path():
    return data_dir() / "app.log"


def load_settings():
    """Настройки оболочки (сейчас: сворачивать ли окно в трей)."""
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    return {"tray": bool(raw.get("tray"))}


def save_settings(settings):
    data = {"tray": bool((settings or {}).get("tray"))}
    path = settings_path()
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def tray_enabled():
    return bool(load_settings().get("tray"))


def autostart_command():
    if getattr(sys, "frozen", False):
        return '"%s" --minimized' % sys.executable
    exe = sys.executable
    try:
        pythonw = Path(exe).with_name("pythonw.exe")
        if pythonw.is_file():
            exe = str(pythonw)
    except OSError:
        pass
    script = Path(__file__).resolve()
    return '"%s" "%s" --minimized' % (exe, script)


def autostart_enabled():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, AUTOSTART_NAME)
        return bool(str(value).strip())
    except (OSError, ImportError):
        return False


def set_autostart(enabled):
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ,
                                  autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        return True
    except (OSError, ImportError):
        return False


def settings_snapshot():
    return {
        "ok": True,
        "available": True,
        "tray": tray_enabled(),
        "autostart": autostart_enabled(),
        "log_path": str(log_path()),
        "log_folder": str(data_dir()),
    }


def open_path(path):
    try:
        starter = getattr(os, "startfile", None)
        if starter is None:
            return False
        starter(str(path))
        return True
    except OSError:
        return False


def open_log_file():
    path = log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
    except OSError as e:
        return {"ok": False, "error": str(e)}
    if open_path(path):
        return {"ok": True}
    return {"ok": False, "error": "Не удалось открыть лог"}


def open_log_folder():
    folder = data_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"ok": False, "error": str(e)}
    if open_path(folder):
        return {"ok": True}
    return {"ok": False, "error": "Не удалось открыть папку с логом"}


def clear_log_file():
    path = log_path()
    try:
        stream = sys.stderr
        name = getattr(stream, "name", None) if stream is not None else None
        if stream is not None and name is not None and Path(name) == path:
            stream.flush()
            stream.seek(0)
            stream.truncate(0)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8"):
                pass
        return {"ok": True}
    except (OSError, ValueError) as e:
        return {"ok": False, "error": str(e)}


def bridge_info_path():
    return data_dir() / "bridge.json"


def write_bridge_info(port):
    """Рассказать внешним клиентам (Stream Deck), где слушает мост."""
    path = bridge_info_path()
    try:
        data = {"url": "http://127.0.0.1:%d" % port, "port": port, "pid": os.getpid()}
        token = os.environ.get("WEB_TOKEN", "").strip()
        if token:
            data["token"] = token
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def clear_bridge_info(port=None):
    """Убрать файл, если он указывает на этот процесс и порт."""
    path = bridge_info_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    if port is not None and data.get("port") != port:
        return
    pid = data.get("pid")
    if pid is not None and pid != os.getpid():
        return
    try:
        path.unlink()
    except OSError:
        pass


def read_bridge_info():
    """Содержимое bridge.json или None, если файла нет/он испорчен."""
    try:
        data = json.loads(bridge_info_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def running_bridge_url():
    """URL работающего моста по bridge.json (для второго экземпляра)."""
    info = read_bridge_info()
    port = info.get("port") if info else None
    if (isinstance(port, int) and not isinstance(port, bool)
            and 0 < port < 65536 and bridge_alive(port)):
        return "http://127.0.0.1:%d/" % port
    return None


def activate_running_instance(url, show=True, timeout=1.5):
    """Попросить запущенный экземпляр показать своё окно.

    Возвращает "ok" (окно поднято), "unavailable" (мост без окна: standalone
    server.py или старый exe) или "error" (мост не ответил).
    """
    if not url:
        return "error"
    info = read_bridge_info() or {}
    token = info.get("token") or os.environ.get("WEB_TOKEN", "").strip()
    req = urllib.request.Request(
        url.rstrip("/") + "/api/window/activate",
        data=json.dumps({"show": bool(show)}).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"})
    if token:
        req.add_header("X-HiBy-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8") or "{}")
            if r.status == 200 and isinstance(body, dict) and body.get("ok"):
                return "ok"
            return "unavailable"
    except urllib.error.HTTPError as e:
        if e.code in (404, 405, 501, 503):
            return "unavailable"
        return "error"
    except (OSError, ValueError):
        return "error"


def wake_running_instance(url, show=True, wait=0.8):
    """Поднять окно запущенного приложения; True, если оно уже есть.

    Коротко повторяем запрос на случай, если первый экземпляр только что
    записал bridge.json, но ещё не зарегистрировал окно.
    """
    deadline = time.time() + wait
    while True:
        res = activate_running_instance(url, show=show)
        if res == "ok":
            return True
        if res != "unavailable" or time.time() >= deadline:
            return False
        time.sleep(0.1)


def instance_lock_path():
    return data_dir() / "instance.lock"


def acquire_instance_lock():
    """Неблокирующе занять instance.lock; вернуть дескриптор или None."""
    try:
        fh = open(instance_lock_path(), "a+b")
    except OSError:
        return None
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            fh.close()
        except OSError:
            pass
        return None
    try:
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()).encode("ascii"))
        fh.flush()
    except OSError:
        pass
    return fh


def release_instance_lock(fh):
    if fh is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except (OSError, ValueError):
                pass
        else:
            import fcntl
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except (OSError, ValueError):
                pass
    finally:
        try:
            fh.close()
        except (OSError, ValueError):
            pass


def window_state_path():
    return data_dir() / "window.json"


def load_window_state():
    """Сохранённые размер/положение окна (нормальные, не развёрнутые)."""
    try:
        data = json.loads(window_state_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    bounds = data.get("bounds")
    try:
        x, y, w, h = (int(v) for v in bounds)
    except (TypeError, ValueError):
        bounds = None
    else:
        bounds = ([x, y, w, h] if w >= WindowApi.MIN_WIDTH and h >= WindowApi.MIN_HEIGHT
                  else None)
    return {"bounds": bounds, "maximized": bool(data.get("maximized"))}


def bounds_to_rect(bounds):
    """[x, y, w, h] → [left, top, right, bottom] для Win32."""
    x, y, w, h = bounds
    return [x, y, x + w, y + h]


def bounds_visible(webview, bounds):
    """Не возвращать окно на отключённый монитор."""
    x, y, w, h = bounds
    cx, cy = x + w / 2, y + h / 2
    try:
        screens = webview.screens
    except Exception:
        return True
    return any(s.x <= cx < s.x + s.width and s.y <= cy < s.y + s.height
               for s in screens)


def save_window_state(api):
    """Запомнить геометрию окна перед закрытием в виде [x, y, w, h]."""
    maximized = api._is_maximized()
    rect = api._restore_bounds if maximized else api._bounds()
    if not rect:
        rect = api._bounds()
    if not rect:
        return
    x, y, right, bottom = rect
    bounds = [int(x), int(y), int(right - x), int(bottom - y)]
    path = window_state_path()
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"bounds": bounds,
                                   "maximized": maximized}),
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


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
    try:
        path = log_path()
        if path.exists() and path.stat().st_size > 1_000_000:
            path.replace(path.with_name("app.log.1"))
        stream = open(path, "a", encoding="utf-8", errors="replace",
                      buffering=1)
    except OSError:
        return
    sys.stdout = stream
    sys.stderr = stream
    sys.excepthook = _log_exception
    threading.excepthook = _log_thread_exception


def _log_exception(exc_type, exc_value, exc_tb):
    if issubclass(exc_type, KeyboardInterrupt):
        return
    # Обрыв HTTP-соединения клиентом - штатное событие, не засоряем лог.
    if isinstance(exc_value, ConnectionAbortedError):
        return
    try:
        stream = sys.stderr
        if stream is not None:
            traceback.print_exception(exc_type, exc_value, exc_tb, file=stream)
            stream.flush()
    except Exception:
        pass


def _log_thread_exception(args):
    if issubclass(args.exc_type, KeyboardInterrupt):
        return
    if isinstance(args.exc_value, ConnectionAbortedError):
        return
    try:
        stream = sys.stderr
        if stream is not None:
            thread_name = getattr(args.thread, "name", "") if args.thread else ""
            stream.write("Исключение в потоке %s:\n" % thread_name)
            traceback.print_exception(args.exc_type, args.exc_value,
                                      args.exc_traceback, file=stream)
            stream.flush()
    except Exception:
        pass


def _bridge_tokens(port):
    """Токены для запроса к мосту: из bridge.json этого порта и WEB_TOKEN."""
    tokens = []
    info = read_bridge_info()
    if isinstance(info, dict):
        saved_port = info.get("port")
        token = info.get("token")
        if (isinstance(saved_port, int) and not isinstance(saved_port, bool)
                and saved_port == port and isinstance(token, str)):
            token = token.strip()
            if token:
                tokens.append(token)
    env_token = os.environ.get("WEB_TOKEN", "").strip()
    if env_token and env_token not in tokens:
        tokens.append(env_token)
    return tokens


def _probe_bridge(port, timeout=1.0):
    """Проверить мост на port: (состояние, подошедший токен).

    401 означает, что мост жив, но не принял известный нам токен; это не
    сетевая недоступность. Токен берём из bridge.json (для этого порта) и
    из WEB_TOKEN. Возвращаем именно тот токен, с которым получен 200.
    """
    tokens = _bridge_tokens(port)
    unauthorized = False
    for token in (tokens or [""]):
        req = urllib.request.Request("http://127.0.0.1:%d/api/state" % port)
        if token:
            req.add_header("X-HiBy-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                try:
                    data = json.loads(r.read().decode("utf-8"))
                except ValueError:
                    return "unavailable", ""
                if isinstance(data, dict) and "connected" in data:
                    return "connected", token
                return "unavailable", ""
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                e.close()
            except Exception:
                pass
            if code == 401:
                unauthorized = True
                continue
            return "unavailable", ""
        except (OSError, ValueError):
            return "unavailable", ""
    return ("unauthorized" if unauthorized else "unavailable"), ""


def bridge_probe(port, timeout=1.0):
    """Состояние моста на port: 'connected', 'unauthorized' или 'unavailable'."""
    return _probe_bridge(port, timeout=timeout)[0]


def bridge_alive(port):
    """Наш мост на port отвечает с известным токеном (не 401 и не чужой)."""
    return bridge_probe(port) == "connected"


def wait_ready(port, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if bridge_probe(port) == "connected":
            return True
        time.sleep(0.1)
    return False


def bridge_window_url(url, port=None):
    """Добавить ?token=... к адресу окна, если мост защищён WEB_TOKEN.

    Берём только проверенный токен: тот, с которым мост на port ответил 200.
    """
    if "token=" in (url or ""):
        return url
    if port is None:
        try:
            port = urllib.parse.urlsplit(url).port
        except ValueError:
            port = None
    token = ""
    if port is not None and _bridge_tokens(port):
        state, token = _probe_bridge(port)
        if state != "connected":
            token = ""
    if not token:
        return url
    sep = "&" if "?" in url else "?"
    return url + sep + "token=" + urllib.parse.quote(token, safe="")


def start_bridge(port=DEFAULT_PORT):
    """Занять port, а если он занят - любой свободный. Возвращает (server, port)."""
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
    """У оконного exe stdout/stderr могут быть None - печать не должна падать."""
    stream = stream or sys.stdout
    if stream is None:
        return
    try:
        print(text, file=stream, flush=True)
    except Exception:
        pass


def show_error(text):
    say(text, sys.stderr)
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)
    except Exception:
        pass


def system_background():
    """Фон окна до загрузки страницы: совпадает с тёмной/светлой темой Windows."""
    try:
        import winreg
        path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            light, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return "#f5f5f7" if light else "#0d0d0f"
    except (OSError, ImportError):
        return "#0d0d0f"


class _Rect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("rcMonitor", _Rect),
                ("rcWork", _Rect), ("dwFlags", ctypes.c_uint)]


_USER32 = None


def _win32():
    """user32 с явными типами: без них ctypes падает на float/IntPtr."""
    global _USER32
    if _USER32 is not None:
        return _USER32
    user32 = ctypes.windll.user32
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.SetWindowPos.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = ctypes.c_bool
    user32.GetCursorPos.argtypes = [ctypes.c_void_p]
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.IsZoomed.argtypes = [ctypes.c_void_p]
    user32.IsZoomed.restype = ctypes.c_bool
    user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.ShowWindow.restype = ctypes.c_bool
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.SetForegroundWindow.restype = ctypes.c_bool
    user32.IsIconic.argtypes = [ctypes.c_void_p]
    user32.IsIconic.restype = ctypes.c_bool
    # GetModuleHandleW живёт в kernel32, а не в user32: на user32 ctypes
    # падает с AttributeError и роняет всю настройку Win32 (ресайз, трей).
    kernel32 = ctypes.windll.kernel32
    kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                  ctypes.c_uint, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_uint]
    user32.LoadImageW.restype = ctypes.c_void_p
    user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.LoadIconW.restype = ctypes.c_void_p
    user32.DestroyIcon.argtypes = [ctypes.c_void_p]
    user32.DestroyIcon.restype = ctypes.c_bool
    user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
    user32.RegisterClassW.restype = ctypes.c_ushort
    user32.UnregisterClassW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p]
    user32.UnregisterClassW.restype = ctypes.c_bool
    user32.CreateWindowExW.argtypes = [
        ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    user32.CreateWindowExW.restype = ctypes.c_void_p
    user32.DestroyWindow.argtypes = [ctypes.c_void_p]
    user32.DestroyWindow.restype = ctypes.c_bool
    user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                      ctypes.c_size_t, ctypes.c_ssize_t]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                    ctypes.c_size_t, ctypes.c_ssize_t]
    user32.PostMessageW.restype = ctypes.c_bool
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.GetMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_uint, ctypes.c_uint]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.c_void_p]
    user32.TranslateMessage.restype = ctypes.c_bool
    user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = ctypes.c_void_p
    user32.AppendMenuW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                   ctypes.c_size_t, ctypes.c_wchar_p]
    user32.AppendMenuW.restype = ctypes.c_bool
    user32.TrackPopupMenu.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_void_p, ctypes.c_void_p]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.DestroyMenu.argtypes = [ctypes.c_void_p]
    user32.DestroyMenu.restype = ctypes.c_bool
    user32.GetCursorPos.argtypes = [ctypes.c_void_p]
    user32.GetCursorPos.restype = ctypes.c_bool
    _USER32 = user32
    return user32


class _MSG(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p),
                ("message", ctypes.c_uint),
                ("wParam", ctypes.c_size_t),
                ("lParam", ctypes.c_ssize_t),
                ("time", ctypes.c_uint),
                ("pt", _Point)]


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("hWnd", ctypes.c_void_p),
        ("uID", ctypes.c_uint),
        ("uFlags", ctypes.c_uint),
        ("uCallbackMessage", ctypes.c_uint),
        ("hIcon", ctypes.c_void_p),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", ctypes.c_uint),
        ("dwStateMask", ctypes.c_uint),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", ctypes.c_uint),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", ctypes.c_uint),
        ("guidItem", _GUID),
        ("hBalloonIcon", ctypes.c_void_p),
    ]


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", ctypes.c_uint),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
    ]


def _wndproc_type():
    factory = getattr(ctypes, "WINFUNCTYPE", None)
    if factory is None:
        return ctypes.c_void_p
    return factory(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                   ctypes.c_size_t, ctypes.c_ssize_t)


_WNDPROC = _wndproc_type()


class TrayIcon:
    """Значок в системном трее Windows через Win32 (без зависимостей)."""

    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    WM_NULL = 0x0000
    WM_APP = 0x8000
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    NIM_ADD = 0x00000000
    NIM_DELETE = 0x00000002
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004
    MF_STRING = 0x00000000
    MF_SEPARATOR = 0x00000800
    TPM_RIGHTBUTTON = 0x0002
    TPM_NONOTIFY = 0x0080
    TPM_RETURNCMD = 0x0100

    def __init__(self, on_show, on_exit, tooltip=APP_NAME):
        self._on_show = on_show
        self._on_exit = on_exit
        self._tooltip = (str(tooltip or APP_NAME))[:127]
        self._callback_msg = self.WM_APP + 1
        self._thread = None
        self._ready = threading.Event()
        self._hwnd = None
        self._nid = None
        self._icon = None
        self._own_icon = False
        self._wndproc_ref = None
        self._ok = False

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return True
        try:
            _win32()
        except Exception:
            return False
        self._ready.clear()
        self._ok = False
        self._thread = threading.Thread(target=self._run,
                                        name="HiByPlayerTray", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self._ok

    def stop(self):
        hwnd = self._hwnd
        thread = self._thread
        if hwnd:
            try:
                _win32().PostMessageW(ctypes.c_void_p(hwnd), self.WM_CLOSE,
                                      0, 0)
            except Exception:
                pass
        if thread is not None and thread.is_alive() \
                and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._thread = None
        self._hwnd = None
        self._ok = False

    def _fire(self, callback):
        try:
            if callable(callback):
                callback()
        except Exception:
            pass

    def _spawn(self, callback):
        threading.Thread(target=self._fire, args=(callback,), daemon=True,
                         name="HiByPlayerTrayAction").start()

    def _wndproc(self, hwnd, msg, wparam, lparam):
        user32 = _win32()
        try:
            if msg == self._callback_msg:
                event = int(lparam) & 0xFFFF
                if event in (self.WM_LBUTTONUP, self.WM_LBUTTONDBLCLK):
                    self._spawn(self._on_show)
                elif event == self.WM_RBUTTONUP:
                    self._show_menu(hwnd)
                return 0
            if msg in (self.WM_CLOSE, self.WM_DESTROY):
                # WM_CLOSE только останавливает цикл: окно и значок убирает
                # finally, пока hwnd ещё действителен для NIM_DELETE.
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self, hwnd):
        user32 = _win32()
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, self.MF_STRING, 1, "Открыть HiByPlayer")
            user32.AppendMenuW(menu, self.MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, self.MF_STRING, 2, "Выход")
            pt = _Point()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(
                menu, self.TPM_RETURNCMD | self.TPM_RIGHTBUTTON
                | self.TPM_NONOTIFY, pt.x, pt.y, 0, hwnd, None)
            user32.PostMessageW(hwnd, self.WM_NULL, 0, 0)
            if cmd == 1:
                self._spawn(self._on_show)
            elif cmd == 2:
                self._spawn(self._on_exit)
        finally:
            user32.DestroyMenu(menu)

    def _load_icon(self, user32):
        try:
            path = icon_path()
            if path.is_file():
                handle = user32.LoadImageW(None, str(path), 1, 0, 0,
                                           0x10 | 0x40)  # IMAGE_ICON, FROMFILE
                if handle:
                    self._own_icon = True
                    return handle
        except Exception:
            pass
        try:
            return user32.LoadIconW(None, ctypes.c_void_p(32512))
        except Exception:
            return None

    def _run(self):
        user32 = _win32()
        shell32 = ctypes.windll.shell32
        shell32.Shell_NotifyIconW.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        shell32.Shell_NotifyIconW.restype = ctypes.c_bool
        hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
        cls_name = "HiByPlayerTray_%d_%x" % (os.getpid(), id(self))
        self._wndproc_ref = _WNDPROC(self._wndproc)
        wc = _WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        hwnd = None
        try:
            atom = user32.RegisterClassW(ctypes.byref(wc))
            if not atom:
                return
            hwnd = user32.CreateWindowExW(0, cls_name, APP_NAME, 0,
                                          0, 0, 0, 0, None, None, hinst, None)
            if not hwnd:
                return
            self._hwnd = hwnd
            icon = self._icon = self._load_icon(user32)
            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = 1
            nid.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
            nid.uCallbackMessage = self._callback_msg
            nid.hIcon = icon
            nid.szTip = self._tooltip
            if not shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(nid)):
                return
            self._nid = nid
            self._ok = True
            self._ready.set()
            msg = _MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            pass
        finally:
            try:
                if self._nid is not None:
                    shell32.Shell_NotifyIconW(self.NIM_DELETE,
                                              ctypes.byref(self._nid))
            except Exception:
                pass
            self._nid = None
            self._ok = False
            self._hwnd = None
            if self._icon:
                try:
                    if self._own_icon:
                        user32.DestroyIcon(ctypes.c_void_p(self._icon))
                except Exception:
                    pass
            self._icon = None
            self._own_icon = False
            if hwnd:
                try:
                    user32.DestroyWindow(ctypes.c_void_p(hwnd))
                except Exception:
                    pass
            try:
                user32.UnregisterClassW(cls_name, hinst)
            except Exception:
                pass
            self._ready.set()


class WindowApi:
    """Кнопки, края и перетаскивание frameless-окна через Win32."""

    MIN_WIDTH = 520
    MIN_HEIGHT = 480
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010
    SWP_SHOWWINDOW = 0x0040

    def __init__(self):
        self._window = None
        self._maximized = False
        self._restore_bounds = None
        self._dragging = threading.Lock()
        self._tray_sync = None
        self._close_handler = None

    def _bind(self, window):
        self._window = window

    def _native(self):
        return getattr(self._window, "native", None) if self._window else None

    def _hwnd(self):
        native = self._native()
        return native.Handle.ToInt64() if native is not None else None

    def _bounds(self):
        """Прямоугольник окна в физических пикселях: [left, top, right, bottom]."""
        hwnd = self._hwnd()
        if not hwnd:
            return None
        rect = _Rect()
        _win32().GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect))
        return [rect.left, rect.top, rect.right, rect.bottom]

    def apply_bounds(self, bounds):
        """Поставить окно ровно по сохранённому прямоугольнику [x, y, w, h].

        create_window(width=) задаёт размер до снятия системной рамки, поэтому
        окно выходит на несколько пикселей меньше. SetWindowPos по готовому
        HWND даёт точный размер без накопления расхождения между запусками.
        """
        hwnd = self._hwnd()
        if not hwnd or not bounds:
            return
        x, y, w, h = bounds
        _win32().SetWindowPos(
            ctypes.c_void_p(hwnd), None, int(x), int(y), int(w), int(h),
            self.SWP_NOZORDER | self.SWP_NOACTIVATE)

    def _is_maximized(self):
        hwnd = self._hwnd()
        if hwnd and _win32().IsZoomed(ctypes.c_void_p(hwnd)):
            return True
        return self._maximized

    def _set_maximized_bounds(self):
        """Ограничить нативную максимизацию (Win+Up, меню задач) рабочей областью."""
        native = self._native()
        if native is None:
            return
        try:
            from webview.platforms.winforms import WinForms
            native.MaximizedBounds = WinForms.Screen.FromControl(native).WorkingArea
        except Exception:
            pass

    def _min_size(self):
        native = self._native()
        size = getattr(native, "MinimumSize", None) if native is not None else None
        try:
            if size is not None and int(size.Width) > 1 and int(size.Height) > 1:
                return int(size.Width), int(size.Height)
        except Exception:
            pass
        return self.MIN_WIDTH, self.MIN_HEIGHT

    def _work_area(self, hwnd):
        user32 = _win32()
        monitor = user32.MonitorFromWindow(ctypes.c_void_p(hwnd), 2)
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info))
        r = info.rcWork
        return [r.left, r.top, r.right, r.bottom]

    def minimize(self):
        if self._window:
            self._window.minimize()

    def hide_window(self):
        hwnd = self._hwnd()
        if hwnd:
            _win32().ShowWindow(ctypes.c_void_p(hwnd), 0)   # SW_HIDE
            return True
        window = self._window
        hide = getattr(window, "hide", None) if window is not None else None
        if callable(hide):
            try:
                hide()
                return True
            except Exception:
                pass
        return False

    def show_window(self):
        window = self._window
        show = getattr(window, "show", None) if window is not None else None
        if callable(show):
            try:
                show()
            except Exception:
                pass
        hwnd = self._hwnd()
        if hwnd:
            user32 = _win32()
            handle = ctypes.c_void_p(hwnd)
            user32.ShowWindow(handle, 9 if user32.IsIconic(handle) else 5)
            user32.SetForegroundWindow(handle)
            return True
        return callable(show)

    # ---- настройки оболочки и лог ----
    def get_settings(self):
        return settings_snapshot()

    def set_setting(self, name, value):
        key = str(name or "")
        if isinstance(value, str):
            value = value.strip().lower() in ("1", "true", "yes", "on")
        else:
            value = bool(value)
        if key == "tray":
            settings = load_settings()
            settings["tray"] = value
            if not save_settings(settings):
                return {"ok": False, "error": "Не удалось сохранить настройку"}
            sync = getattr(self, "_tray_sync", None)
            if callable(sync):
                try:
                    sync()
                except Exception:
                    pass
            return settings_snapshot()
        if key == "autostart":
            if not set_autostart(value):
                return {"ok": False, "error": "Не удалось изменить автозапуск"}
            return settings_snapshot()
        return {"ok": False, "error": "Неизвестная настройка"}

    def open_log(self):
        return open_log_file()

    def open_log_folder(self):
        return open_log_folder()

    def clear_log(self):
        return clear_log_file()

    def toggle_maximize(self):
        hwnd = self._hwnd()
        if not hwnd:
            return False
        user32 = _win32()
        handle = ctypes.c_void_p(hwnd)
        if self._is_maximized():
            if user32.IsZoomed(handle):
                user32.ShowWindow(handle, 9)  # SW_RESTORE
            bounds = self._restore_bounds
            if bounds:
                user32.SetWindowPos(handle, None, bounds[0], bounds[1],
                                    bounds[2] - bounds[0], bounds[3] - bounds[1],
                                    self.SWP_NOZORDER | self.SWP_NOACTIVATE)
            self._restore_bounds = None
            self._maximized = False
            return False
        current = self._bounds()
        if not current:
            return False
        work = self._work_area(hwnd)
        if not self._restore_bounds:      # при старте размер уже восстановлен
            self._restore_bounds = current
        user32.SetWindowPos(handle, None, work[0], work[1],
                            work[2] - work[0], work[3] - work[1],
                            self.SWP_NOZORDER | self.SWP_NOACTIVATE | self.SWP_SHOWWINDOW)
        user32.SetForegroundWindow(handle)
        self._maximized = True
        return True

    def begin_drag(self, mode):
        """Начать перетаскивание/ресайз: цикл опрашивает курсор и двигает окно."""
        if not self._window or self._is_maximized():
            return False
        if not self._dragging.acquire(blocking=False):
            return False
        threading.Thread(target=self._drag_loop, args=(str(mode),), daemon=True).start()
        return True

    def _drag_loop(self, mode):
        try:
            user32 = _win32()
            start = _Point()
            user32.GetCursorPos(ctypes.byref(start))
            bounds = self._bounds()
            if not bounds:
                return
            x0, y0, right, bottom = bounds
            w0, h0 = right - x0, bottom - y0
            min_w, min_h = self._min_size()
            hwnd = self._hwnd()
            moved = False
            while user32.GetAsyncKeyState(0x01) & 0x8000:  # VK_LBUTTON ещё зажата
                point = _Point()
                user32.GetCursorPos(ctypes.byref(point))
                dx, dy = point.x - start.x, point.y - start.y
                if not moved and abs(dx) + abs(dy) < 2:
                    time.sleep(0.01)
                    continue
                moved = True
                x, y, w, h = x0, y0, w0, h0
                if mode == "move":
                    x, y = x0 + dx, y0 + dy
                else:
                    if "left" in mode:
                        x, w = x0 + dx, w0 - dx
                    if "right" in mode:
                        w = w0 + dx
                    if "top" in mode:
                        y, h = y0 + dy, h0 - dy
                    if "bottom" in mode:
                        h = h0 + dy
                    if w < min_w:
                        if "left" in mode:
                            x = x0 + w0 - min_w
                        w = min_w
                    if h < min_h:
                        if "top" in mode:
                            y = y0 + h0 - min_h
                        h = min_h
                user32.SetWindowPos(
                    ctypes.c_void_p(hwnd), None, int(x), int(y), int(w), int(h),
                    self.SWP_NOZORDER | self.SWP_NOACTIVATE)
                time.sleep(0.014)
        finally:
            self._dragging.release()

    def close(self):
        handler = getattr(self, "_close_handler", None)
        if callable(handler):
            try:
                if handler():
                    return
            except Exception:
                pass
        if self._window:
            self._window.destroy()


def open_window(webview, url, debug, minimized=False):
    storage = data_dir() / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    api = WindowApi()
    saved = load_window_state()
    bounds = saved.get("bounds")
    if bounds and not bounds_visible(webview, bounds):
        bounds = None
    x, y, width, height = bounds if bounds else (None, None, 1280, 820)
    maximized = bool(saved.get("maximized"))
    options = dict(
        x=x, y=y, width=width, height=height, min_size=(520, 480),
        frameless=True, easy_drag=False, resizable=True,
        background_color=system_background(), js_api=api)
    if minimized:
        options["hidden"] = True
    window = webview.create_window(
        APP_NAME, url + ("&" if "?" in url else "?") + "shell=1",
        **options)
    api._bind(window)
    state = {"shown": False, "applied": False, "loaded": False,
             "quitting": False, "revealed": not minimized,
             "tray": None, "tray_on": bool(tray_enabled())}

    def sync_js_maximized():
        """Сообщить странице состояние окна (кнопка и класс maximized)."""
        if not state["loaded"]:
            return
        script = "setShellMaximized(%s)" % (
            "true" if api._is_maximized() else "false")
        try:
            window.evaluate_js(script)
        except Exception:
            pass

    def apply_saved_bounds():
        if state["applied"]:
            return
        state["applied"] = True
        if maximized and bounds:
            # Разворачиваем сами после показа: нативная максимизация pywebview,
            # совмещённая с MaximizedBounds, оставляла окно сдвинутым вправо-вниз.
            api._restore_bounds = bounds_to_rect(bounds)
        if maximized:
            api._set_maximized_bounds()
            api.toggle_maximize()
        elif bounds:
            api.apply_bounds(bounds)
        sync_js_maximized()

    def quit_app():
        """Выход из меню трея: закрываем окно без сворачивания."""
        state["quitting"] = True
        tray = state.get("tray")
        state["tray"] = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        try:
            window.destroy()
        except Exception:
            # Окно ещё не показывалось (старт в трей) - закрываем через Win32.
            hwnd = None
            getter = getattr(api, "_hwnd", None)
            if callable(getter):
                try:
                    hwnd = getter()
                except Exception:
                    hwnd = None
            if hwnd:
                try:
                    _win32().PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0)
                except Exception:
                    pass

    def sync_tray():
        state["tray_on"] = bool(tray_enabled())
        want = bool(state["tray_on"]
                    or (minimized and not state["revealed"]))
        tray = state["tray"]
        if want and tray is None:
            tray = TrayIcon(on_show=reveal, on_exit=quit_app, tooltip=APP_NAME)
            if tray.start():
                state["tray"] = tray
        elif not want and tray is not None:
            state["tray"] = None
            try:
                tray.stop()
            except Exception:
                pass

    def reveal():
        """Показать окно из трея и применить отложенную геометрию."""
        if state["quitting"]:
            return
        state["revealed"] = True
        if (bounds or maximized) and not state["applied"]:
            apply_saved_bounds()
        state["shown"] = True
        sync_tray()
        show = getattr(api, "show_window", None)
        if callable(show):
            try:
                show()
            except Exception:
                pass

    def activate_window():
        """Второй экземпляр просит показать это окно (в т.ч. из трея)."""
        if state["quitting"]:
            return False
        reveal()
        return True

    def request_close():
        """Кнопка X или Alt+F4: при включённом трее прячем окно."""
        if state["quitting"] or not state["tray_on"]:
            return False
        if state["tray"] is None:
            return False
        hide = getattr(api, "hide_window", None)
        if not callable(hide):
            return False
        try:
            return bool(hide())
        except Exception:
            return False

    api._tray_sync = sync_tray
    api._close_handler = request_close

    # Локальный HTTP-мост зовёт activate_window из потока запроса, когда
    # пользователь запускает exe второй раз (Stream Deck, ярлык, автозапуск).
    server_mod = sys.modules.get("server")
    if server_mod is not None:
        server_mod.WINDOW_ACTIVATOR = activate_window

    def on_shown():
        if minimized and not state["revealed"]:
            return
        state["shown"] = True
        if bounds or maximized:
            apply_saved_bounds()
        else:
            sync_js_maximized()

    def on_loaded():
        state["loaded"] = True
        api._set_maximized_bounds()
        sync_js_maximized()

    def on_closing():
        if request_close():
            # Свернули в трей - закрытие окна отменяем (False в pywebview).
            return False
        # Сохраняем геометрию только у реально показанного окна; возвращаем
        # None, чтобы не отменять закрытие (False в pywebview его отменяет).
        if state["shown"]:
            save_window_state(api)
        return None

    window.events.shown += on_shown
    window.events.loaded += on_loaded
    window.events.closing += on_closing
    events = window.events
    if hasattr(events, "before_show"):
        events.before_show += sync_tray
    else:
        sync_tray()                 # тестовые окна без before_show
    try:
        webview.start(debug=debug, private_mode=False,
                      storage_path=str(storage))
    finally:
        if (server_mod is not None
                and getattr(server_mod, "WINDOW_ACTIVATOR", None)
                is activate_window):
            server_mod.WINDOW_ACTIVATOR = None
        tray = state.get("tray")
        state["tray"] = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass


def run(debug=False, minimized=False):
    import webview

    def existing_instance(url):
        """Поднять окно уже запущенного приложения, не создавая второе.

        При --minimized только проверяем, что экземпляр с окном жив: окно
        из трея не показываем, а тихо выходим.
        """
        return wake_running_instance(url, show=not minimized)

    if bridge_alive(DEFAULT_PORT):        # уже запущенный мост не трогаем
        url = "http://127.0.0.1:%d/" % DEFAULT_PORT
        if existing_instance(url):
            return 0
        open_window(webview, bridge_window_url(url, DEFAULT_PORT),
                    debug, minimized)
        return 0

    lock = acquire_instance_lock()
    deadline = time.time() + 10.0
    while lock is None:
        # Первый экземпляр мог ещё не поднять мост (или упасть) - ждём его
        # bridge.json и пробуем перехватить блокировку, если он завершился.
        url = running_bridge_url()
        if url:
            if existing_instance(url):
                return 0
            open_window(webview, bridge_window_url(url), debug, minimized)
            return 0
        lock = acquire_instance_lock()
        if lock is not None:
            break
        if time.time() >= deadline:
            raise RuntimeError("HiByPlayer уже запущен, но его мост не отвечает")
        time.sleep(0.1)

    import server
    srv = None
    port = None
    try:
        srv, port = start_bridge()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        if not wait_ready(port):
            raise RuntimeError("мост не ответил на 127.0.0.1:%d" % port)
        write_bridge_info(port)           # Stream Deck ищет мост по этому файлу
        open_window(webview, bridge_window_url("http://127.0.0.1:%d/" % port,
                                               port), debug, minimized)
    finally:
        try:
            if port is not None:
                clear_bridge_info(port)
            try:
                server.QUEUE.flush()      # очередь переживает закрытие окна
            finally:
                server.PLAYER.close()     # без A_DISCONNECT: музыка на R1 играет
        finally:
            try:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
            finally:
                release_instance_lock(lock)
    return 0


def smoke_test():
    """Проверка упаковки без GUI: мост отвечает, index.html отдаётся."""
    import server

    srv, port = start_bridge(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        if not wait_ready(port):
            raise RuntimeError("мост не ответил")
        base = "http://127.0.0.1:%d" % port
        with urllib.request.urlopen(base + "/", timeout=3) as r:
            html = r.read().decode("utf-8", "replace")
        if "<html" not in html.lower():
            raise RuntimeError("index.html не отдан")
        req = urllib.request.Request(base + "/api/state")
        token = os.environ.get("WEB_TOKEN", "").strip()
        if token:
            req.add_header("X-HiBy-Token", token)
        with urllib.request.urlopen(req, timeout=3) as r:
            state = json.loads(r.read().decode("utf-8"))
        if not isinstance(state, dict) or "connected" not in state:
            raise RuntimeError("состояние моста не получено")
    finally:
        server.PLAYER.close()
        srv.shutdown()
        srv.server_close()
    say("smoke: OK")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--smoke-test", action="store_true",
                        help="проверить мост и статику без окна")
    parser.add_argument("--debug", action="store_true", help="отладка WebView")
    parser.add_argument("--minimized", action="store_true",
                        help="запустить свёрнутым в системный трей")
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
        return run(debug=args.debug, minimized=args.minimized)
    except Exception as e:
        show_error("Не удалось запустить HiByPlayer.\n\n%s\n\nЛог: %s"
                   % (e, data_dir() / "app.log"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
