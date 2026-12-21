"""Настольная оболочка HiByPlayer: мост server.py + окно pywebview."""

import argparse
import ctypes
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

APP_NAME = "HiByPlayer"
DEFAULT_PORT = 8080


def resource_dir():
    """Папка с index.html: рядом с исходниками или внутри PyInstaller-бандла."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent


def data_dir():
    """Пользовательские данные: конфиг, кэш обложек, лог, хранилище WebView."""
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    path = base / "HiByPlayer"
    path.mkdir(parents=True, exist_ok=True)
    return path


def bridge_info_path():
    return data_dir() / "bridge.json"


def write_bridge_info(port):
    """Рассказать внешним клиентам (Stream Deck), где слушает мост."""
    path = bridge_info_path()
    try:
        data = {"url": "http://127.0.0.1:%d" % port, "port": port, "pid": os.getpid()}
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
        path = data_dir() / "app.log"
        if path.exists() and path.stat().st_size > 1_000_000:
            path.replace(path.with_name("app.log.1"))
        stream = open(path, "a", encoding="utf-8", errors="replace",
                      buffering=1)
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
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    _USER32 = user32
    return user32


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
        if self._window:
            self._window.destroy()


def open_window(webview, url, debug):
    storage = data_dir() / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    api = WindowApi()
    saved = load_window_state()
    bounds = saved.get("bounds")
    if bounds and not bounds_visible(webview, bounds):
        bounds = None
    x, y, width, height = bounds if bounds else (None, None, 1280, 820)
    maximized = bool(saved.get("maximized"))
    window = webview.create_window(
        APP_NAME, url + ("&" if "?" in url else "?") + "shell=1",
        x=x, y=y, width=width, height=height, min_size=(520, 480),
        frameless=True, easy_drag=False, resizable=True,
        background_color=system_background(), js_api=api)
    api._bind(window)
    state = {"shown": False, "applied": False, "loaded": False}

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

    def on_shown():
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
        # Сохраняем геометрию только у реально показанного окна; возвращаем
        # None, чтобы не отменять закрытие (False в pywebview его отменяет).
        if state["shown"]:
            save_window_state(api)
        return None

    window.events.shown += on_shown
    window.events.loaded += on_loaded
    window.events.closing += on_closing
    webview.start(debug=debug, private_mode=False, storage_path=str(storage))


def run(debug=False):
    import webview

    if bridge_alive(DEFAULT_PORT):        # уже запущенный мост не трогаем
        open_window(webview, "http://127.0.0.1:%d/" % DEFAULT_PORT, debug)
        return 0

    lock = acquire_instance_lock()
    deadline = time.time() + 10.0
    while lock is None:
        # Первый экземпляр мог ещё не поднять мост (или упасть) — ждём его
        # bridge.json и пробуем перехватить блокировку, если он завершился.
        url = running_bridge_url()
        if url:
            open_window(webview, url, debug)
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
        open_window(webview, "http://127.0.0.1:%d/" % port, debug)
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
        with urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=3) as r:
            html = r.read().decode("utf-8", "replace")
        if "<html" not in html.lower():
            raise RuntimeError("index.html не отдан")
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
        show_error("Не удалось запустить HiByPlayer.\n\n%s\n\nЛог: %s"
                   % (e, data_dir() / "app.log"))
        return 1


if __name__ == "__main__":
    sys.exit(main())
