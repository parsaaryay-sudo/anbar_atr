from __future__ import annotations

import sqlite3
from pathlib import Path

import openpyxl
import pytest

from app.db import Database
from app.excel_io import apply_batch_stock_excel, export_backup_excel, import_backup_excel, parse_stock_excel
from app.telegram_service import SettingsStore, TelegramService
from app.utils import grams_to_kg_str, kg_to_grams


def test_decimal_precision():
    assert kg_to_grams("1.234") == 1234
    assert kg_to_grams("۰٫۵۰۵") == 505
    assert grams_to_kg_str(1706711) == "1706.711"


def test_prevent_negative_stock(tmp_path: Path):
    db = Database(tmp_path / "t.db", tmp_path / "bk")
    p = db.add_product("عطر تست", "برند الف", stock_g=500)
    with pytest.raises(ValueError):
        db.record_movement(p["id"], "OUT", 600, "تست منفی")
    assert db.list_products()[0]["stock_g"] == 500


def test_history_is_append_only(tmp_path: Path):
    db = Database(tmp_path / "t.db", tmp_path / "bk")
    p = db.add_product("عطر تغییرناپذیر", "برند ب", stock_g=1000)
    mov = db.record_movement(p["id"], "OUT", 200, "فروش")
    conn = db.connect()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM movements WHERE id = ?", (mov["id"],))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE movements SET qty_g = 999 WHERE id = ?", (mov["id"],))
    finally:
        conn.close()


def test_batch_excel_and_backup_roundtrip(tmp_path: Path):
    db = Database(tmp_path / "t.db", tmp_path / "bk")
    batch_file = tmp_path / "batch.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["برند", "مدل", "موجودی"])
    ws.append(["دیور", "ساواج", 2.5])
    ws.append(["شنل", "بلو", "1.250"])
    wb.save(str(batch_file))

    parsed = parse_stock_excel(batch_file)
    assert parsed["count"] == 2
    res = apply_batch_stock_excel(db, batch_file)
    assert res["created"] == 2

    exp_file = export_backup_excel(db, tmp_path / "export.xlsx")
    db2 = Database(tmp_path / "t2.db", tmp_path / "bk2")
    imp = import_backup_excel(db2, exp_file)
    assert imp["ok"] is True
    assert imp["db_products_count"] == 2
    assert imp["db_total_stock_g"] == 3750
    assert db2.list_unsent_movements() == []


def test_telegram_mock_and_retry(tmp_path: Path):
    db = Database(tmp_path / "t.db", tmp_path / "bk")
    settings = SettingsStore(tmp_path / "settings.json")
    settings.set_bot_token("FAKE_TOKEN")
    cfg = settings.load()
    cfg["chat_ids"] = ["12345", "-10098765"]
    settings.save(cfg)

    def fake_transport(method, token, payload, proxy, file_path=None):
        return {"ok": True}

    tg = TelegramService(db, settings, transport=fake_transport)
    try:
        res = tg.send_test_message()
        assert len(res) == 2
        assert all(r["ok"] for r in res)
    finally:
        tg.stop()
