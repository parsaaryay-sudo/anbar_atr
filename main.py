from __future__ import annotations

import logging
import os
import sys

import webview

from app.api import DesktopAPI
from app.db import Database
from app.paths import ensure_runtime_dirs, get_logs_dir, get_web_index_path
from app.telegram_service import SettingsStore, TelegramService

MUTEX_HANDLE = None


def acquire_single_instance() -> bool:
    global MUTEX_HANDLE
    if sys.platform != "win32":
        return True
    import ctypes

    handle = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\AnbarAtr_SingleInstance_Mutex")
    if ctypes.windll.kernel32.GetLastError() == 183:
        return False
    MUTEX_HANDLE = handle
    return True


def setup_logging() -> None:
    log_file = get_logs_dir() / "app.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[logging.FileHandler(log_file, encoding="utf-8")],
    )


def main() -> None:
    ensure_runtime_dirs()
    setup_logging()
    if not acquire_single_instance():
        return

    db = Database()
    db.maybe_daily_backup()
    settings = SettingsStore()
    tg = TelegramService(db, settings)
    api = DesktopAPI(db, settings, tg)

    window = webview.create_window(
        title="مدیریت انبار عطر",
        url=get_web_index_path().as_uri(),
        js_api=api,
        width=1380,
        height=860,
        min_size=(1120, 700),
        text_select=True,
    )
    api.set_window(window)

    try:
        webview.start(debug=False)
    finally:
        tg.stop()


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    main()
