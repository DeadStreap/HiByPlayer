# HiByPlayer Desktop Implementation Plan

> **Ревизия 2026-12-05:** проект переведён на Windows-only. Задачи и проверки для
> macOS из этого плана больше не актуальны (оставлены как история).

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Упаковать существующий веб-пульт HiBy в настольное приложение Windows/macOS, которое само запускает мост, помнит плеер и не трогает дизайн.

**Architecture:** `app.py` на `pywebview` поднимает `server.py` в фоновом потоке и открывает `index.html` в WebView2/WKWebView. `server.py` получает минимальные хуки: запуск HTTP-сервера, путь к статике, конфиг последнего хоста, одноразовую стартовую попытку и тихое закрытие без `A_DISCONNECT`. PyInstaller собирает один `.exe`/`.app`.

**Tech Stack:** Python 3.11–3.13, pywebview 6.x, PyInstaller 6.x, стандартная библиотека.

**Spec:** `docs/superpowers/specs/2026-12-04-hiby-player-desktop-design.md`

## Global Constraints

- Windows-first; macOS — вторичная совместимость.
- Не менять дизайн, протокол и поведение медиатеки.
- Приложение слушает только `127.0.0.1`.
- Закрытие окна не останавливает музыку на R1: не отправлять `A_DISCONNECT`.
- Недоступный сохранённый плеер: одна попытка, затем экран подключения с IP и списком устройств; без фонового спама.
- После успешного подключения обрыв Wi-Fi переподключается автоматически.
- Python для сборки: 3.11–3.13 (рекомендуется 3.12). Не 3.14.

## Review Focus

- Офлайн-старт не должен бесконечно показывать «Подключение…» и писать ошибку каждые 5 секунд.
- Закрытие приложения не должно ставить R1 на паузу.
- Собранное приложение должно находить `index.html` и писать данные в пользовательскую папку, а не во временную.
- WebView2 может отсутствовать на старом Windows — нужен понятный текст, а не молчаливый выход.
- Один экземпляр: второй запуск не должен конфликтовать за порт.

---

### Task 1: Хуки сервера

**Files:**
- Modify: `server.py`
- Create: `tests/test_server_hooks.py`
- Modify: `.gitignore`

**Interfaces:**
- Produces: `make_server(port: int | None = None, bind: str | None = None) -> ThreadingHTTPServer`
- Produces: `Player.close() -> None`
- Produces: `_load_config() -> dict`, `_save_config(**values) -> None`
- `STATIC` читает `HIBY_STATIC`, `DEFAULT_HOST` падает обратно на `config.json`.
- `Player.connect(host) -> bool` сохраняет host при успехе и выключает `want_connected` при неудаче.
- `Player._worker` делает одну стартовую попытку, при неудаче выключает `want_connected`.

- [ ] **Step 1: Написать падающие тесты**

`tests/test_server_hooks.py`:
- `test_config_roundtrip`: временный `HIBY_CONFIG`, `_save_config(host="1.2.3.4")`, `_load_config()["host"] == "1.2.3.4"`.
- `test_make_server_binds_loopback`: `make_server(0, "127.0.0.1")`, `server_address[0] == "127.0.0.1"`, порт > 0, закрыть.
- `test_close_does_not_send_disconnect`: подменить `player.link` фейком с `sock.close`; `player.close()`; сокет закрыт, `link.call` не вызван.
- `test_failed_connect_stops_retries`: `player._open = lambda: False`; `player.connect("127.0.0.1:1") is False`; `player.want_connected is False`.

Перед импортом `server` выставить `HIBY_DISCOVERY=0`, `HIBY_COVER_CACHE` во временную папку.

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `.venv/bin/python -m unittest discover -s tests -v`
Expected: FAIL (нет `make_server`, `Player.close`, конфига).

- [ ] **Step 3: Реализовать хуки в `server.py`**

- `STATIC = Path(os.environ.get("HIBY_STATIC") or str(Path(__file__).resolve().parent))`
- `_config_path()` → `HIBY_CONFIG` или `STATIC/config.json`
- `_load_config()` / `_save_config()` с атомарной записью через `.tmp` + `os.replace`
- `DEFAULT_HOST = env HIBY_HOST или config["host"]`
- `make_server(port=None, bind=None)` с `ThreadingHTTPServer`, `daemon_threads=True`
- `main()` использует `make_server()`
- `Player.connect`: при успехе `_save_config(host=host)`, при неудаче `want_connected=False`
- `Player.close`: отвязать link, закрыть `link.sock`, не вызывать `link.close()`/`A_DISCONNECT`
- `Player._worker`: перед циклом одна попытка `_open()`, при неудаче `want_connected=False`
- `index.html` `errText`: для refused/timeout/unreachable — «Плеер недоступен — включите его и проверьте, что ПК и плеер в одной Wi-Fi сети.»

- [ ] **Step 4: Прогнать тесты**

Run: `.venv/bin/python -m unittest discover -s tests -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add server.py index.html tests .gitignore
git commit -m "feat: add desktop server hooks and offline start behavior"
```

---

### Task 2: Оболочка приложения

**Files:**
- Create: `app.py`
- Create: `requirements.txt`
- Create: `requirements-build.txt`

**Interfaces:**
- Produces: `resource_dir() -> Path`, `data_dir() -> Path`
- Produces: `start_bridge(port: int = 8080) -> tuple[ThreadingHTTPServer, int]`
- Produces: `wait_ready(port: int, timeout: float = 5.0) -> bool`
- Produces: `main() -> int`, `--smoke-test`, `--debug`
- `app.py` не импортирует `webview` в smoke-режиме.

- [ ] **Step 1: Написать smoke-тест**

`app.py --smoke-test`: поднять мост на свободном порту, GET `/api/state`, GET `/`, проверить `<html`, выйти 0. При ошибке — 1.

- [ ] **Step 2: Убедиться, что падает**

Run: `.venv/bin/python app.py --smoke-test`
Expected: FAIL (нет `app.py`).

- [ ] **Step 3: Реализовать `app.py`**

- `setup_environment(smoke)`: `HIBY_STATIC`, `HIBY_CONFIG`, `HIBY_COVER_CACHE`, `WEB_BIND=127.0.0.1`, `HIBY_DISCOVERY=0` в smoke.
- `setup_logging`: `app.log` в `data_dir`, ротация при >1 МБ.
- `existing_bridge(8080)`: GET `/api/state`, JSON с ключом `connected` → переиспользовать.
- `start_bridge`: `server.make_server(port, "127.0.0.1")`, при занятом 8080 — порт 0.
- `run`: окно 1280×820, min 920×600, фон `#f5f5f7`; после закрытия `PLAYER.close()`, `srv.shutdown()`.
- `show_error`: MessageBoxW на Windows, osascript на macOS.
- `requirements.txt`: `pywebview>=6,<7`; `requirements-build.txt`: `-r requirements.txt`, `pyinstaller>=6.10`.

- [ ] **Step 4: Прогнать smoke**

Run: `.venv/bin/python app.py --smoke-test`
Expected: `smoke: OK`.

- [ ] **Step 5: Проверить окно вручную**

Run: `.venv/bin/python app.py`
Expected: открывается окно «HiByPlayer», экран подключения, закрытие завершает процесс.

- [ ] **Step 6: Commit**

```bash
git add app.py requirements.txt requirements-build.txt
git commit -m "feat: add pywebview desktop shell"
```

---

### Task 3: Иконка и сборка

**Files:**
- Create: `assets/icon.svg`, `assets/icon.png`, `assets/icon.ico`, `assets/icon.icns`
- Create: `HiByPlayer.spec`
- Create: `build_windows.bat`, `build_macos.sh`

**Interfaces:**
- `HiByPlayer.spec` собирает `dist/HiByPlayer.exe` (Windows) и `dist/HiByPlayer.app` (macOS).
- `datas`: `index.html`, `assets`.
- hidden imports: `server`, `webview`, платформенные модули; `collect_all("webview")`; на Windows — `collect_all("pythonnet")`.

- [ ] **Step 1: Сгенерировать иконку**

`assets/icon.svg` — скруглённый квадрат, градиент `#3a8ffe → #8a5cf5`, белая нота. Из него: PNG 1024, ICO 16–256, ICNS.

- [ ] **Step 2: Написать spec и скрипты сборки**

- onefile, `console=False`, `upx=False`, иконка.
- macOS: `BUNDLE` с `CFBundleDisplayName=HiByPlayer`.
- Windows: `build_windows.bat` создаёт venv Python 3.12 (fallback 3.11/3), ставит `requirements-build.txt`, запускает PyInstaller.
- macOS: `build_macos.sh` использует `python3.11`/`python3.12`/`python3`.

- [ ] **Step 3: Собрать macOS**

Run: `./build_macos.sh`
Expected: `dist/HiByPlayer.app`.

- [ ] **Step 4: Smoke собранного приложения**

Run: `dist/HiByPlayer.app/Contents/MacOS/HiByPlayer --smoke-test`
Expected: exit 0.

- [ ] **Step 5: Commit**

```bash
git add assets HiByPlayer.spec build_windows.bat build_macos.sh
git commit -m "build: add app icon and PyInstaller packaging"
```

---

### Task 4: CI и документация

**Files:**
- Create: `.github/workflows/build.yml`
- Modify: `README.md`
- Modify: `.gitignore`

- [ ] **Step 1: CI**

Windows и macOS: Python 3.12, `pip install -r requirements-build.txt`, `pyinstaller --noconfirm HiByPlayer.spec`, smoke-тест собранного приложения, upload artifacts. Триггеры: `workflow_dispatch`, теги `v*`.

- [ ] **Step 2: README**

Раздел «Приложение»: сборка Windows/macOS, где лежат `config.json`, `cover_cache`, `app.log`, что закрытие окна не останавливает музыку, что для доступа с телефона остаётся `server.py`.

- [ ] **Step 3: Commit**

```bash
git add .github README.md .gitignore
git commit -m "docs: document desktop build and CI"
```

---

### Task 5: Проверка на живом R1

- [ ] Подключить R1, проверить discovery, подключение, медиатеку, CUE/ISO, обложки.
- [ ] Закрыть окно во время воспроизведения: музыка продолжается, процесс завершается.
- [ ] Выключить плеер, перезапустить приложение: одна попытка, экран подключения с IP и списком устройств.
- [ ] Включить плеер, подключиться, выдернуть Wi-Fi: автопереподключение после успешного сеанса.
- [ ] Зафиксировать найденные отличия протокола и поправить точечно.
