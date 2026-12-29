from __future__ import annotations

import sys
from pathlib import Path

APP_NAME = "AnbarAtr"


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_resource_dir() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    d = get_base_dir() / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_backups_dir() -> Path:
    d = get_base_dir() / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_exports_dir() -> Path:
    d = get_base_dir() / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_logs_dir() -> Path:
    d = get_base_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_db_path() -> Path:
    return get_data_dir() / "anbar_atr.db"


def get_settings_path() -> Path:
    return get_data_dir() / "settings.json"


def get_web_index_path() -> Path:
    return get_resource_dir() / "web" / "index.html"


def ensure_runtime_dirs() -> None:
    get_data_dir()
    get_backups_dir()
    get_exports_dir()
    get_logs_dir()
