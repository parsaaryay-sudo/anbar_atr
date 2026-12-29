from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl

from app.db import Database, _DB_LOCK
from app.paths import get_exports_dir
from app.utils import (
    grams_to_kg_float,
    kg_to_grams,
    normalize_digits,
    normalize_fa,
    now_tehran,
    now_tehran_iso,
    parse_tehran_dt,
)

EXPECTED_TOTAL_STOCK_G = 1_706_711


def export_backup_excel(db: Database, out_path: Path | None = None) -> Path:
    if out_path is None:
        ts = now_tehran().strftime("%Y%m%d_%H%M%S")
        out_path = get_exports_dir() / f"inventory_{ts}.xlsx"
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws_inv = wb.active
    ws_inv.title = "موجودی"
    ws_inv.append(["id", "name", "brand", "size_ml", "price", "stock", "min_stock", "active"])

    for p in db.list_products(include_inactive=True):
        ws_inv.append([
            int(p["id"]), p["name"], p["brand"], int(p["size_ml"]), int(p["price"]),
            grams_to_kg_float(int(p["stock_g"])), grams_to_kg_float(int(p["min_stock_g"])), bool(p["active"]),
        ])

    ws_hist = wb.create_sheet("تاریخچه")
    ws_hist.append(["id", "name", "brand", "kind", "qty", "stock_after", "price", "note", "created_at"])

    for m in reversed(db.list_movements()):
        ws_hist.append([
            int(m["id"]), m["name"], m["brand"], m["kind"],
            grams_to_kg_float(int(m["qty_g"])), grams_to_kg_float(int(m["stock_after_g"])),
            int(m["price"]), m["note"], m["created_at"],
        ])

    wb.save(str(out_path))
    return out_path


def parse_stock_excel(file_path: Path) -> dict[str, Any]:
    wb = openpyxl.load_workbook(str(file_path), data_only=True)
    ws = wb.active
    rows_out: list[dict[str, Any]] = []
    warnings: list[str] = []

    for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
        if not row or all(v is None or str(v).strip() == "" for v in row):
            continue
        brand = str(row[0] or "").strip()
        model = str(row[1] if len(row) > 1 else "" or "").strip()
        raw_stock = row[2] if len(row) > 2 else None

        if idx == 1 and normalize_fa(brand) in ("برند", "brand") and normalize_fa(model) in ("مدل", "نام", "name", "model"):
            continue
        if not model:
            warnings.append(f"ردیف {idx}: نام/مدل عطر خالی است و نادیده گرفته شد.")
            continue

        try:
            stock_g = kg_to_grams(raw_stock if raw_stock is not None else 0)
            if stock_g < 0:
                warnings.append(f"ردیف {idx} ({model}): موجودی منفی است و به صفر تبدیل شد.")
                stock_g = 0
        except Exception:
            warnings.append(f"ردیف {idx} ({model}): مقدار موجودی نامعتبر است و صفر در نظر گرفته شد.")
            stock_g = 0

        full_name = f"{brand} {model}".strip() if brand and not normalize_fa(model).startswith(normalize_fa(brand)) else model
        rows_out.append({"row": idx, "brand": brand, "model": model, "name": full_name, "stock_g": stock_g, "stock_kg": grams_to_kg_float(stock_g)})

    return {"rows": rows_out, "warnings": warnings, "count": len(rows_out), "total_stock_g": sum(r["stock_g"] for r in rows_out)}


def apply_batch_stock_excel(db: Database, file_path: Path) -> dict[str, Any]:
    parsed = parse_stock_excel(file_path)
    if not parsed["rows"]:
        raise ValueError("هیچ ردیف معتبری در فایل اکسل یافت نشد.")

    backup_path = db.create_backup(prefix="pre_batch")
    ts = now_tehran_iso()
    created = 0
    updated = 0

    with _DB_LOCK:
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for item in parsed["rows"]:
                name = item["name"]
                brand = item["brand"]
                target_g = int(item["stock_g"])
                existing = conn.execute("SELECT * FROM products WHERE name = ?", (name,)).fetchone()
                if existing:
                    pid = int(existing["id"])
                    old_g = int(existing["stock_g"])
                    conn.execute(
                        "UPDATE products SET brand = ?, brand_norm = ?, stock_g = ?, updated_at = ? WHERE id = ?",
                        (brand or existing["brand"], normalize_fa(brand or existing["brand"]), target_g, ts, pid),
                    )
                    diff = target_g - old_g
                    if diff != 0:
                        kind = "IN" if diff > 0 else "OUT"
                        conn.execute(
                            """
                            INSERT INTO movements(product_id, name, brand, kind, qty_g, stock_after_g, price, note, created_at, telegram_sent)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                            """,
                            (pid, name, brand or existing["brand"], kind, abs(diff), target_g, int(existing["price"]), "ورود دسته‌ای اکسل", ts),
                        )
                    updated += 1
                else:
                    cur = conn.execute(
                        """
                        INSERT INTO products(name, name_norm, brand, brand_norm, size_ml, price, stock_g, min_stock_g, active, created_at, updated_at)
                        VALUES (?, ?, ?, ?, 0, 0, ?, 1000, 1, ?, ?)
                        """,
                        (name, normalize_fa(name), brand, normalize_fa(brand), target_g, ts, ts),
                    )
                    pid = int(cur.lastrowid)
                    if target_g > 0:
                        conn.execute(
                            """
                            INSERT INTO movements(product_id, name, brand, kind, qty_g, stock_after_g, price, note, created_at, telegram_sent)
                            VALUES (?, ?, ?, 'IN', ?, ?, 0, 'موجودی اولیه (ورود دسته‌ای اکسل)', ?, 0)
                            """,
                            (pid, name, brand, target_g, target_g, ts),
                        )
                    created += 1
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    return {"ok": True, "backup_file": backup_path.name, "created": created, "updated": updated, "warnings": parsed["warnings"]}


def preview_backup_excel(file_path: Path) -> dict[str, Any]:
    wb = openpyxl.load_workbook(str(file_path), data_only=True)
    if "موجودی" not in wb.sheetnames or "تاریخچه" not in wb.sheetnames:
        raise ValueError("فایل باید شامل هر دو شیت «موجودی» و «تاریخچه» باشد.")

    ws_inv = wb["موجودی"]
    inv_rows = 0
    total_stock_g = 0
    for r in ws_inv.iter_rows(min_row=2, values_only=True):
        if not r or not r[1]:
            continue
        inv_rows += 1
        stock_raw = r[5] if len(r) > 5 else 0
        total_stock_g += max(0, kg_to_grams(normalize_digits(stock_raw) or 0))

    ws_hist = wb["تاریخچه"]
    hist_rows = sum(1 for r in ws_hist.iter_rows(min_row=2, values_only=True) if r and r[1])

    return {
        "products_count": inv_rows,
        "history_count": hist_rows,
        "total_stock_g": total_stock_g,
        "total_stock_kg": grams_to_kg_float(total_stock_g),
        "matches_expected_1706_711": total_stock_g == EXPECTED_TOTAL_STOCK_G,
    }


def import_backup_excel(db: Database, file_path: Path) -> dict[str, Any]:
    preview = preview_backup_excel(file_path)
    backup_path = db.create_backup(prefix="pre_restore_xlsx")

    wb = openpyxl.load_workbook(str(file_path), data_only=True)
    ws_inv = wb["موجودی"]
    ws_hist = wb["تاریخچه"]
    ts_now = now_tehran_iso()

    imported_products = 0
    imported_history = 0

    with _DB_LOCK:
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for r in ws_inv.iter_rows(min_row=2, values_only=True):
                if not r or not str(r[1] or "").strip():
                    continue
                name = str(r[1]).strip()
                brand = str(r[2] or "").strip()
                size_ml = int(float(normalize_digits(r[3]) or 0)) if len(r) > 3 and r[3] is not None else 0
                price = int(float(normalize_digits(r[4]) or 0)) if len(r) > 4 and r[4] is not None else 0
                stock_g = max(0, kg_to_grams(normalize_digits(r[5]) or 0)) if len(r) > 5 else 0
                min_stock_g = max(0, kg_to_grams(normalize_digits(r[6]) or 1)) if len(r) > 6 and r[6] is not None else 1000
                active_val = r[7] if len(r) > 7 else True
                active = 0 if str(active_val).strip().lower() in ("false", "0", "no", "inactive") else 1

                conn.execute(
                    """
                    INSERT INTO products(name, name_norm, brand, brand_norm, size_ml, price, stock_g, min_stock_g, active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        brand = excluded.brand, brand_norm = excluded.brand_norm,
                        size_ml = excluded.size_ml, price = excluded.price,
                        stock_g = excluded.stock_g, min_stock_g = excluded.min_stock_g,
                        active = excluded.active, updated_at = excluded.updated_at
                    """,
                    (name, normalize_fa(name), brand, normalize_fa(brand), size_ml, price, stock_g, min_stock_g, active, ts_now, ts_now),
                )
                imported_products += 1

            prod_map = {row["name"]: int(row["id"]) for row in conn.execute("SELECT id, name FROM products").fetchall()}
            existing_sigs = {
                (row["name"], row["kind"], int(row["qty_g"]), int(row["stock_after_g"]), row["created_at"])
                for row in conn.execute("SELECT name, kind, qty_g, stock_after_g, created_at FROM movements").fetchall()
            }

            for r in ws_hist.iter_rows(min_row=2, values_only=True):
                if not r or not str(r[1] or "").strip():
                    continue
                name = str(r[1]).strip()
                brand = str(r[2] or "").strip()
                kind = str(r[3] or "IN").strip().upper()
                if kind not in ("IN", "OUT"):
                    kind = "IN"
                qty_g = max(1, kg_to_grams(normalize_digits(r[4]) or 0.001))
                stock_after_g = max(0, kg_to_grams(normalize_digits(r[5]) or 0))
                price = int(float(normalize_digits(r[6]) or 0)) if len(r) > 6 and r[6] is not None else 0
                note = str(r[7] or "").strip() if len(r) > 7 else ""
                created_at = parse_tehran_dt(r[8] if len(r) > 8 else ts_now).replace(tzinfo=None).isoformat(sep=" ", timespec="milliseconds")

                sig = (name, kind, qty_g, stock_after_g, created_at)
                if sig in existing_sigs:
                    continue

                pid = prod_map.get(name)
                conn.execute(
                    """
                    INSERT INTO movements(product_id, name, brand, kind, qty_g, stock_after_g, price, note, created_at, telegram_sent)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (pid, name, brand, kind, qty_g, stock_after_g, price, note, created_at),
                )
                existing_sigs.add(sig)
                imported_history += 1

            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    prods = db.list_products(include_inactive=True)
    active_prods = [p for p in prods if p["active"]]
    actual_total_g = sum(int(p["stock_g"]) for p in active_prods)
    actual_hist_count = len(db.list_movements())

    return {
        "ok": True,
        "backup_file": backup_path.name,
        "imported_products": imported_products,
        "imported_history": imported_history,
        "db_products_count": len(prods),
        "db_history_count": actual_hist_count,
        "db_total_stock_g": actual_total_g,
        "db_total_stock_kg": grams_to_kg_float(actual_total_g),
        "excel_total_stock_kg": preview["total_stock_kg"],
        "matches_excel_total": actual_total_g == preview["total_stock_g"],
    }
