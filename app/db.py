from __future__ import annotations

import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from app.paths import get_backups_dir, get_db_path
from app.security import hash_password, verify_password
from app.utils import normalize_fa, now_tehran, now_tehran_iso

MAX_BACKUPS = 30
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_SECONDS = 60

_DB_LOCK = threading.RLock()


class Database:
    def __init__(self, db_path: Path | None = None, backups_dir: Path | None = None):
        self.db_path = Path(db_path) if db_path else get_db_path()
        self.backups_dir = Path(backups_dir) if backups_dir else get_backups_dir()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=10000;")
        return conn

    def _init_schema(self) -> None:
        with _DB_LOCK:
            conn = self.connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT UNIQUE NOT NULL,
                        password_hash TEXT NOT NULL,
                        failed_attempts INTEGER NOT NULL DEFAULT 0,
                        locked_until REAL NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS products (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT UNIQUE NOT NULL,
                        name_norm TEXT NOT NULL,
                        brand TEXT NOT NULL DEFAULT '',
                        brand_norm TEXT NOT NULL DEFAULT '',
                        size_ml INTEGER NOT NULL DEFAULT 0,
                        price INTEGER NOT NULL DEFAULT 0,
                        stock_g INTEGER NOT NULL DEFAULT 0 CHECK (stock_g >= 0),
                        min_stock_g INTEGER NOT NULL DEFAULT 1000,
                        active INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_products_name_norm ON products(name_norm);
                    CREATE INDEX IF NOT EXISTS idx_products_brand_norm ON products(brand_norm);
                    CREATE INDEX IF NOT EXISTS idx_products_active ON products(active);

                    CREATE TABLE IF NOT EXISTS movements (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        product_id INTEGER,
                        name TEXT NOT NULL,
                        brand TEXT NOT NULL DEFAULT '',
                        kind TEXT NOT NULL CHECK (kind IN ('IN', 'OUT')),
                        qty_g INTEGER NOT NULL CHECK (qty_g > 0),
                        stock_after_g INTEGER NOT NULL CHECK (stock_after_g >= 0),
                        price INTEGER NOT NULL DEFAULT 0,
                        note TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        telegram_sent INTEGER NOT NULL DEFAULT 0,
                        FOREIGN KEY (product_id) REFERENCES products(id)
                    );

                    CREATE INDEX IF NOT EXISTS idx_movements_created_at ON movements(created_at);
                    CREATE INDEX IF NOT EXISTS idx_movements_name ON movements(name);
                    CREATE INDEX IF NOT EXISTS idx_movements_tg ON movements(telegram_sent);

                    CREATE TRIGGER IF NOT EXISTS trg_movements_no_delete
                    BEFORE DELETE ON movements
                    BEGIN
                        SELECT RAISE(ABORT, 'حذف رکورد از تاریخچه مجاز نیست.');
                    END;

                    CREATE TRIGGER IF NOT EXISTS trg_movements_no_update
                    BEFORE UPDATE ON movements
                    WHEN NEW.id != OLD.id
                      OR NEW.name != OLD.name
                      OR NEW.brand != OLD.brand
                      OR NEW.kind != OLD.kind
                      OR NEW.qty_g != OLD.qty_g
                      OR NEW.stock_after_g != OLD.stock_after_g
                      OR NEW.price != OLD.price
                      OR NEW.note != OLD.note
                      OR NEW.created_at != OLD.created_at
                    BEGIN
                        SELECT RAISE(ABORT, 'ویرایش رکوردهای تاریخچه مجاز نیست.');
                    END;

                    CREATE TABLE IF NOT EXISTS app_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    """
                )
            finally:
                conn.close()

    def has_user(self) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()
            return bool(row and row["c"] > 0)

    def create_initial_user(self, username: str, password: str) -> None:
        username = username.strip()
        if not username or len(password) < 4:
            raise ValueError("نام کاربری الزامی است و رمز عبور باید حداقل ۴ کاراکتر باشد.")
        with _DB_LOCK:
            conn = self.connect()
            try:
                if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
                    raise ValueError("کاربر اولیه قبلاً ساخته شده است.")
                conn.execute(
                    "INSERT INTO users(username, password_hash, created_at) VALUES (?, ?, ?)",
                    (username, hash_password(password), now_tehran_iso()),
                )
            finally:
                conn.close()

    def login(self, username: str, password: str) -> dict[str, Any]:
        username = username.strip()
        now_ts = time.time()
        with _DB_LOCK:
            conn = self.connect()
            try:
                row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
                if not row:
                    return {"ok": False, "error": "نام کاربری یا رمز عبور اشتباه است."}
                if row["locked_until"] > now_ts:
                    remain = int(row["locked_until"] - now_ts) + 1
                    return {
                        "ok": False,
                        "locked": True,
                        "retry_after": remain,
                        "error": f"حساب به مدت {remain} ثانیه قفل است.",
                    }
                if verify_password(password, row["password_hash"]):
                    conn.execute(
                        "UPDATE users SET failed_attempts = 0, locked_until = 0 WHERE id = ?",
                        (row["id"],),
                    )
                    return {"ok": True, "username": row["username"]}
                attempts = int(row["failed_attempts"]) + 1
                if attempts >= MAX_LOGIN_ATTEMPTS:
                    conn.execute(
                        "UPDATE users SET failed_attempts = 0, locked_until = ? WHERE id = ?",
                        (now_ts + LOCKOUT_SECONDS, row["id"]),
                    )
                    return {
                        "ok": False,
                        "locked": True,
                        "retry_after": LOCKOUT_SECONDS,
                        "error": f"پس از {MAX_LOGIN_ATTEMPTS} تلاش ناموفق، ورود به مدت {LOCKOUT_SECONDS} ثانیه قفل شد.",
                    }
                conn.execute("UPDATE users SET failed_attempts = ? WHERE id = ?", (attempts, row["id"]))
                left = MAX_LOGIN_ATTEMPTS - attempts
                return {"ok": False, "error": f"رمز عبور اشتباه است. {left} تلاش باقی مانده."}
            finally:
                conn.close()

    def change_password(self, username: str, old_password: str, new_password: str) -> dict[str, Any]:
        if len(new_password) < 4:
            return {"ok": False, "error": "رمز عبور جدید باید حداقل ۴ کاراکتر باشد."}
        with _DB_LOCK:
            conn = self.connect()
            try:
                row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
                if not row or not verify_password(old_password, row["password_hash"]):
                    return {"ok": False, "error": "رمز عبور فعلی اشتباه است."}
                conn.execute(
                    "UPDATE users SET password_hash = ?, failed_attempts = 0, locked_until = 0 WHERE id = ?",
                    (hash_password(new_password), row["id"]),
                )
                return {"ok": True}
            finally:
                conn.close()

    def list_products(self, include_inactive: bool = True, query: str = "") -> list[dict[str, Any]]:
        qn = normalize_fa(query)
        sql = "SELECT * FROM products WHERE 1=1"
        params: list[Any] = []
        if not include_inactive:
            sql += " AND active = 1"
        if qn:
            sql += " AND (name_norm LIKE ? OR brand_norm LIKE ?)"
            params.extend([f"%{qn}%", f"%{qn}%"])
        sql += " ORDER BY name ASC"
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def add_product(
        self,
        name: str,
        brand: str = "",
        size_ml: int = 0,
        price: int = 0,
        stock_g: int = 0,
        min_stock_g: int = 1000,
        note: str = "موجودی اولیه",
    ) -> dict[str, Any]:
        name = name.strip()
        brand = brand.strip()
        if not name:
            raise ValueError("نام عطر الزامی است.")
        if stock_g < 0:
            raise ValueError("موجودی نمی‌تواند منفی باشد.")
        ts = now_tehran_iso()
        with _DB_LOCK:
            conn = self.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.execute(
                    """
                    INSERT INTO products(name, name_norm, brand, brand_norm, size_ml, price, stock_g, min_stock_g, active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (name, normalize_fa(name), brand, normalize_fa(brand), int(size_ml), int(price), int(stock_g), int(min_stock_g), ts, ts),
                )
                pid = int(cur.lastrowid)
                mov_id = None
                if stock_g > 0:
                    mcur = conn.execute(
                        """
                        INSERT INTO movements(product_id, name, brand, kind, qty_g, stock_after_g, price, note, created_at, telegram_sent)
                        VALUES (?, ?, ?, 'IN', ?, ?, ?, ?, ?, 0)
                        """,
                        (pid, name, brand, int(stock_g), int(stock_g), int(price), note or "موجودی اولیه", ts),
                    )
                    mov_id = int(mcur.lastrowid)
                conn.execute("COMMIT")
                return {"id": pid, "movement_id": mov_id}
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def update_product(
        self,
        product_id: int,
        name: str,
        brand: str,
        size_ml: int,
        price: int,
        min_stock_g: int,
        active: bool,
        new_stock_g: int | None = None,
    ) -> dict[str, Any]:
        name = name.strip()
        brand = brand.strip()
        if not name:
            raise ValueError("نام عطر الزامی است.")
        ts = now_tehran_iso()
        with _DB_LOCK:
            conn = self.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                old = conn.execute("SELECT * FROM products WHERE id = ?", (int(product_id),)).fetchone()
                if not old:
                    raise ValueError("محصول یافت نشد.")
                target_stock = int(old["stock_g"]) if new_stock_g is None else int(new_stock_g)
                if target_stock < 0:
                    raise ValueError("موجودی نمی‌تواند منفی باشد.")
                conn.execute(
                    """
                    UPDATE products
                    SET name = ?, name_norm = ?, brand = ?, brand_norm = ?,
                        size_ml = ?, price = ?, min_stock_g = ?, active = ?,
                        stock_g = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name, normalize_fa(name), brand, normalize_fa(brand),
                        int(size_ml), int(price), int(min_stock_g), 1 if active else 0,
                        target_stock, ts, int(product_id),
                    ),
                )
                mov_id = None
                diff = target_stock - int(old["stock_g"])
                if diff != 0:
                    kind = "IN" if diff > 0 else "OUT"
                    mcur = conn.execute(
                        """
                        INSERT INTO movements(product_id, name, brand, kind, qty_g, stock_after_g, price, note, created_at, telegram_sent)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                        """,
                        (
                            int(product_id), name, brand, kind, abs(diff),
                            target_stock, int(price),
                            f"اصلاح موجودی (از {old['stock_g']/1000:.3f} به {target_stock/1000:.3f})",
                            ts,
                        ),
                    )
                    mov_id = int(mcur.lastrowid)
                conn.execute("COMMIT")
                return {"id": int(product_id), "movement_id": mov_id}
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def record_movement(self, product_id: int, kind: str, qty_g: int, note: str = "") -> dict[str, Any]:
        if kind not in ("IN", "OUT"):
            raise ValueError("نوع عملیات باید IN یا OUT باشد.")
        qty_g = int(qty_g)
        if qty_g <= 0:
            raise ValueError("مقدار باید بزرگ‌تر از صفر باشد.")
        ts = now_tehran_iso()
        with _DB_LOCK:
            conn = self.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                prod = conn.execute("SELECT * FROM products WHERE id = ?", (int(product_id),)).fetchone()
                if not prod:
                    raise ValueError("محصول انتخاب‌شده یافت نشد.")
                cur_stock = int(prod["stock_g"])
                new_stock = cur_stock + qty_g if kind == "IN" else cur_stock - qty_g
                if new_stock < 0:
                    raise ValueError(
                        f"موجودی کافی نیست! موجودی فعلی {cur_stock/1000:.3f} کیلوگرم است."
                    )
                conn.execute(
                    "UPDATE products SET stock_g = ?, updated_at = ? WHERE id = ?",
                    (new_stock, ts, int(product_id)),
                )
                mcur = conn.execute(
                    """
                    INSERT INTO movements(product_id, name, brand, kind, qty_g, stock_after_g, price, note, created_at, telegram_sent)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        int(product_id), prod["name"], prod["brand"], kind, qty_g,
                        new_stock, int(prod["price"]), (note or "").strip(), ts,
                    ),
                )
                mov_id = int(mcur.lastrowid)
                conn.execute("COMMIT")
                return {
                    "id": mov_id,
                    "product_id": int(product_id),
                    "name": prod["name"],
                    "brand": prod["brand"],
                    "kind": kind,
                    "qty_g": qty_g,
                    "stock_after_g": new_stock,
                    "price": int(prod["price"]),
                    "note": (note or "").strip(),
                    "created_at": ts,
                }
            except Exception:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def list_movements(self, limit: int | None = None, offset: int = 0) -> list[dict[str, Any]]:
        sql = "SELECT * FROM movements ORDER BY id DESC"
        params: list[Any] = []
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_unsent_movements(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM movements WHERE telegram_sent = 0 ORDER BY id ASC"
                ).fetchall()
            ]

    def mark_movement_sent(self, movement_id: int) -> None:
        with _DB_LOCK:
            with self.connect() as conn:
                conn.execute("UPDATE movements SET telegram_sent = 1 WHERE id = ?", (int(movement_id),))

    def create_backup(self, prefix: str = "auto") -> Path:
        ts = now_tehran().strftime("%Y%m%d_%H%M%S")
        dest = self.backups_dir / f"anbar_{prefix}_{ts}.db"
        with _DB_LOCK:
            src = self.connect()
            try:
                dst = sqlite3.connect(str(dest))
                try:
                    src.backup(dst)
                finally:
                    dst.close()
            finally:
                src.close()
        self._prune_backups()
        return dest

    def _prune_backups(self) -> None:
        files = sorted(self.backups_dir.glob("anbar_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[MAX_BACKUPS:]:
            try:
                old.unlink()
            except OSError:
                pass

    def maybe_daily_backup(self) -> Path | None:
        today = now_tehran().strftime("%Y-%m-%d")
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM app_meta WHERE key = 'last_daily_backup'").fetchone()
            if row and row["value"] == today:
                return None
        path = self.create_backup(prefix="daily")
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO app_meta(key, value) VALUES ('last_daily_backup', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (today,),
            )
        return path

    def list_backups(self) -> list[dict[str, Any]]:
        files = sorted(self.backups_dir.glob("anbar_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        return [
            {"name": p.name, "path": str(p), "size_kb": round(p.stat().st_size / 1024, 1)}
            for p in files
        ]

    def restore_backup(self, backup_path: Path) -> None:
        backup_path = Path(backup_path)
        if not backup_path.exists():
            raise FileNotFoundError("فایل پشتیبان یافت نشد.")
        with _DB_LOCK:
            self.create_backup(prefix="pre_restore")
            shutil.copy2(backup_path, self.db_path)
