from __future__ import annotations

from pathlib import Path
from typing import Any

from app.analytics import build_analytics_data, build_dashboard_data
from app.db import Database
from app.excel_io import apply_batch_stock_excel, export_backup_excel, import_backup_excel, parse_stock_excel, preview_backup_excel
from app.telegram_service import SettingsStore, TelegramService
from app.utils import grams_to_kg_float, kg_to_grams, stock_status, to_jalali_str


class DesktopAPI:
    def __init__(self, db: Database, settings: SettingsStore, tg: TelegramService, window: Any = None):
        self.db = db
        self.settings = settings
        self.tg = tg
        self.window = window
        self.current_user: str | None = None

    def set_window(self, window: Any) -> None:
        self.window = window

    def auth_status(self) -> dict[str, Any]:
        return {"has_user": self.db.has_user(), "logged_in": self.current_user is not None, "username": self.current_user, "settings": self._safe_settings()}

    def register_admin(self, username: str, password: str) -> dict[str, Any]:
        try:
            self.db.create_initial_user(username, password)
            self.current_user = username.strip()
            self.db.maybe_daily_backup()
            return {"ok": True, "username": self.current_user}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def login(self, username: str, password: str) -> dict[str, Any]:
        res = self.db.login(username, password)
        if res.get("ok"):
            self.current_user = res["username"]
            self.db.maybe_daily_backup()
        return res

    def logout(self) -> dict[str, Any]:
        self.current_user = None
        return {"ok": True}

    def change_password(self, old_password: str, new_password: str) -> dict[str, Any]:
        if not self.current_user:
            return {"ok": False, "error": "ابتدا وارد حساب کاربری شوید."}
        return self.db.change_password(self.current_user, old_password, new_password)

    def get_dashboard(self) -> dict[str, Any]:
        return build_dashboard_data(self.db)

    def get_analytics(self, days: int = 30, include_adjustments: bool = False, top_n_stock: int = 15, dormant_days: int = 60, selected_products: list[str] | None = None) -> dict[str, Any]:
        return build_analytics_data(self.db, int(days), bool(include_adjustments), int(top_n_stock), int(dormant_days), selected_products)

    def record_movement(self, product_id: int, kind: str, qty_kg: Any, note: str = "") -> dict[str, Any]:
        try:
            qty_g = kg_to_grams(qty_kg)
            mov = self.db.record_movement(int(product_id), kind, qty_g, note)
            self.tg.enqueue_movement(mov)
            return {"ok": True, "movement": mov}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def recent_movements(self, limit: int = 6) -> list[dict[str, Any]]:
        return [
            {
                "id": r["id"], "time_fa": to_jalali_str(r["created_at"]), "name": r["name"], "brand": r["brand"],
                "kind": r["kind"], "qty_kg": grams_to_kg_float(int(r["qty_g"])),
                "stock_after_kg": grams_to_kg_float(int(r["stock_after_g"])), "note": r["note"], "telegram_sent": bool(r["telegram_sent"]),
            }
            for r in self.db.list_movements(limit=int(limit))
        ]

    def list_products(self, include_inactive: bool = True, query: str = "") -> list[dict[str, Any]]:
        return [
            {
                "id": r["id"], "name": r["name"], "brand": r["brand"], "size_ml": int(r["size_ml"]), "price": int(r["price"]),
                "stock_g": int(r["stock_g"]), "stock_kg": grams_to_kg_float(int(r["stock_g"])),
                "min_stock_g": int(r["min_stock_g"]), "min_stock_kg": grams_to_kg_float(int(r["min_stock_g"])),
                "active": bool(r["active"]), "status": stock_status(int(r["stock_g"]), int(r["min_stock_g"])),
            }
            for r in self.db.list_products(include_inactive=bool(include_inactive), query=query)
        ]

    def add_product(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            res = self.db.add_product(
                name=payload.get("name", ""), brand=payload.get("brand", ""),
                size_ml=int(payload.get("size_ml") or 0), price=int(payload.get("price") or 0),
                stock_g=kg_to_grams(payload.get("stock_kg") or 0), min_stock_g=kg_to_grams(payload.get("min_stock_kg") or 1),
                note=payload.get("note") or "موجودی اولیه",
            )
            return {"ok": True, **res}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def update_product(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            new_stock_g = None
            if payload.get("new_stock_kg") is not None and str(payload.get("new_stock_kg")).strip() != "":
                new_stock_g = kg_to_grams(payload["new_stock_kg"])
            res = self.db.update_product(
                product_id=int(payload["id"]), name=payload.get("name", ""), brand=payload.get("brand", ""),
                size_ml=int(payload.get("size_ml") or 0), price=int(payload.get("price") or 0),
                min_stock_g=kg_to_grams(payload.get("min_stock_kg") or 0), active=bool(payload.get("active", True)),
                new_stock_g=new_stock_g,
            )
            return {"ok": True, **res}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def pick_excel_file(self) -> str | None:
        if not self.window:
            return None
        files = self.window.create_file_dialog(10, allow_multiple=False, file_types=("Excel Files (*.xlsx;*.xls)", "All files (*.*)"))
        return files[0] if files else None

    def preview_batch_excel(self, path: str) -> dict[str, Any]:
        try:
            return {"ok": True, **parse_stock_excel(Path(path))}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def apply_batch_excel(self, path: str) -> dict[str, Any]:
        try:
            return apply_batch_stock_excel(self.db, Path(path))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def preview_backup_excel(self, path: str) -> dict[str, Any]:
        try:
            return {"ok": True, **preview_backup_excel(Path(path))}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def import_backup_excel(self, path: str) -> dict[str, Any]:
        try:
            return import_backup_excel(self.db, Path(path))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def export_excel(self) -> dict[str, Any]:
        try:
            out = export_backup_excel(self.db)
            return {"ok": True, "path": str(out), "name": out.name}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def list_history(self, limit: int = 500, offset: int = 0) -> list[dict[str, Any]]:
        return [
            {
                "id": r["id"], "time_fa": to_jalali_str(r["created_at"]), "name": r["name"], "brand": r["brand"],
                "kind": r["kind"], "qty_kg": grams_to_kg_float(int(r["qty_g"])),
                "stock_after_kg": grams_to_kg_float(int(r["stock_after_g"])), "price": int(r["price"]),
                "note": r["note"], "telegram_sent": bool(r["telegram_sent"]),
            }
            for r in self.db.list_movements(limit=int(limit), offset=int(offset))
        ]

    def create_manual_backup(self) -> dict[str, Any]:
        p = self.db.create_backup(prefix="manual")
        return {"ok": True, "name": p.name, "backups": self.db.list_backups()}

    def list_backups(self) -> list[dict[str, Any]]:
        return self.db.list_backups()

    def restore_backup(self, path: str) -> dict[str, Any]:
        try:
            self.db.restore_backup(Path(path))
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _safe_settings(self) -> dict[str, Any]:
        cfg = self.settings.load()
        return {"branch_name": cfg.get("branch_name", "شعبه پلاتین"), "has_token": bool(self.settings.get_bot_token()), "chat_ids": cfg.get("chat_ids", []), "proxy": cfg.get("proxy", ""), "theme": cfg.get("theme", "light")}

    def save_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = self.settings.load()
        cfg["branch_name"] = (payload.get("branch_name") or "شعبه پلاتین").strip()
        cfg["chat_ids"] = [str(c).strip() for c in (payload.get("chat_ids") or []) if str(c).strip()]
        cfg["proxy"] = (payload.get("proxy") or "").strip()
        if payload.get("theme") in ("light", "dark"):
            cfg["theme"] = payload["theme"]
        self.settings.save(cfg)
        token = payload.get("bot_token")
        if token is not None and str(token).strip() != "":
            self.settings.set_bot_token(str(token).strip())
        return {"ok": True, "settings": self._safe_settings()}

    def test_telegram(self) -> dict[str, Any]:
        return {"ok": True, "results": self.tg.send_test_message()}

    def send_telegram_report(self) -> dict[str, Any]:
        excel_path = export_backup_excel(self.db)
        k = build_dashboard_data(self.db)["kpis"]
        branch = self.settings.load().get("branch_name", "شعبه پلاتین")
        text = (
            f"📊 گزارش کامل انبار عطر — {branch}\n"
            f"کل موجودی: {k['total_stock_kg']:.3f} کیلوگرم\n"
            f"محصول فعال: {k['active_count']}\n"
            f"کم‌موجودی: {k['low_count']} | تمام‌شده: {k['out_count']}\n"
            f"ورود امروز: {k['in_today_kg']:.3f} | خروج امروز: {k['out_today_kg']:.3f}\n"
            f"خروج ۳۰ روز اخیر: {k['out_30d_kg']:.3f} کیلوگرم"
        )
        self.tg.enqueue_full_report(text, excel_path=excel_path)
        return {"ok": True, "excel_name": excel_path.name}

    def retry_unsent_telegram(self) -> dict[str, Any]:
        return {"ok": True, **self.tg.retry_unsent_movements()}
