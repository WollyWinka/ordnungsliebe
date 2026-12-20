"""Startpunkt: öffnet das Programmfenster."""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from pathlib import Path


def _setup_logging() -> None:
    from . import paths
    log_dir = paths.local_dir() / "protokolle"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(log_dir / "ordnungsliebe.log", maxBytes=2_000_000,
                                                   backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    if not getattr(sys, "frozen", False):
        root.addHandler(logging.StreamHandler())


def _single_instance() -> bool:
    """Nur ein Fenster gleichzeitig (Windows). Gibt False zurück, wenn schon eins läuft."""
    if not sys.platform.startswith("win"):
        return True
    import ctypes
    ctypes.windll.kernel32.CreateMutexW(None, False, "Ordnungsliebe-EinzigeInstanz")  # type: ignore[attr-defined]
    already = ctypes.windll.kernel32.GetLastError() == 183  # type: ignore[attr-defined]
    if already:
        ctypes.windll.user32.MessageBoxW(  # type: ignore[attr-defined]
            None, "Ordnungsliebe ist bereits geöffnet.", "Ordnungsliebe", 0x40)
    return not already


def _load_webview():
    import webview  # als echte Anweisung, damit PyInstaller es mitpackt
    return webview


def _load_api():
    from .api import Api, make_bridge
    return Api, make_bridge


def _import_with_retry(load, attempts: int = 12, pause: float = 1.5):
    """Lädt Programmteile; wartet kurz, wenn Windows eine Programmdatei gerade festhält.

    Direkt nach einem Update prüft oft der Virenscanner die neuen Dateien. Solange er das tut,
    meldet Windows „DLL load failed … von einem anderen Prozess verwendet“. Nach ein paar
    Sekunden ist die Datei wieder frei."""
    import time
    log = logging.getLogger(__name__)
    for i in range(attempts):
        try:
            return load()
        except ImportError as e:
            if "DLL load failed" not in str(e) or i == attempts - 1:
                raise
            log.warning("Programmdatei noch gesperrt (%s) – neuer Versuch in %.1f s", e, pause)
            time.sleep(pause)


def _show_start_error(exc: BaseException) -> None:
    """Statt der englischen Fehlermeldung von Windows ein verständlicher Hinweis."""
    logging.getLogger(__name__).exception("Start fehlgeschlagen", exc_info=exc)
    text = ("Ordnungsliebe konnte gerade nicht starten.\n\n"
            "Meist hilft es, eine Minute zu warten und Ordnungsliebe dann noch einmal zu öffnen. "
            "Klappt es danach immer noch nicht, starte bitte den Computer neu.\n\n"
            f"Technische Angabe: {type(exc).__name__}: {exc}")
    if sys.platform.startswith("win"):
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "Ordnungsliebe", 0x30)  # type: ignore[attr-defined]
    else:
        print(text, file=sys.stderr)


def run() -> None:
    try:
        main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 – letzte Stelle, an der wir freundlich melden können
        _show_start_error(e)
        sys.exit(1)


def _free_port() -> int:
    """Jedes Mal eine neue lokale Adresse: so kann die Anzeige nie eine alte Oberfläche aus dem
    Zwischenspeicher zeigen (z. B. nach einem Update)."""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _clear_view_cache(storage: "Path") -> None:
    """Zwischenspeicher der Anzeige (WebView2) leeren – Einstellungen liegen ohnehin im Programm."""
    import shutil
    if not storage.is_dir():
        return
    for name in ("Cache", "Code Cache", "GPUCache", "Service Worker"):
        for d in storage.rglob(name):
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)


def main() -> None:
    _setup_logging()
    if not _single_instance():
        return
    webview = _import_with_retry(_load_webview)

    from . import APP_NAME, paths
    Api, make_bridge = _import_with_retry(_load_api)

    api = Api()
    s = api.settings_store.get()
    dark = s.theme == "dunkel"
    window = webview.create_window(
        APP_NAME, url=str(paths.ui_dir() / "index.html"), js_api=make_bridge(api),
        width=1280, height=880, min_size=(960, 680),
        background_color="#17161D" if dark else "#F6F5FA", text_select=False)
    api.set_window(window)
    window.events.loaded += api.start_background
    window.events.closed += api.shutdown
    gui = "edgechromium" if sys.platform.startswith("win") else None
    storage = paths.local_dir() / "webview"
    try:
        _clear_view_cache(storage)
    except Exception:
        logging.getLogger(__name__).exception("Anzeige-Zwischenspeicher nicht geleert")
    webview.start(gui=gui, debug=bool(os.environ.get("ORDNUNGSLIEBE_DEBUG")), private_mode=False,
                  storage_path=str(storage), http_port=_free_port())


if __name__ == "__main__":
    main()
