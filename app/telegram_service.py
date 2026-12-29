from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable

import requests

from app.db import Database
from app.paths import get_settings_path
from app.security import decrypt_secret, encrypt_secret
from app.utils import grams_to_kg_str, to_jalali_str

MAX_MESSAGE_LEN = 3900
MAX_RETRIES = 3


class SettingsStore:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else get_settings_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        with self._lock:
            if not self.path.exists():
                return {"branch_name": "شعبه پلاتین", "bot_token_enc": "", "chat_ids": [], "proxy": "", "theme": "light"}
            data = json.loads(self.path.read_text(encoding="utf-8"))
            data.setdefault("branch_name", "شعبه پلاتین")
            data.setdefault("bot_token_enc", "")
            data.setdefault("chat_ids", [])
            data.setdefault("proxy", "")
            data.setdefault("theme", "light")
            return data

    def save(self, data: dict[str, Any]) -> None:
        with self._lock:
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def get_bot_token(self) -> str:
        return decrypt_secret(self.load().get("bot_token_enc", ""))

    def set_bot_token(self, plain_token: str) -> None:
        data = self.load()
        data["bot_token_enc"] = encrypt_secret(plain_token.strip()) if plain_token else ""
        self.save(data)


def split_message(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in text.splitlines(keepends=True):
        if cur_len + len(line) > limit and cur:
            chunks.append("".join(cur))
            cur = [line]
            cur_len = len(line)
        else:
            cur.append(line)
            cur_len += len(line)
    if cur:
        chunks.append("".join(cur))
    return chunks


def friendly_tg_error(exc: Exception) -> str:
    msg = str(exc)
    low = msg.lower()
    if "proxy" in low or "socks" in low:
        return "خطا در اتصال به پروکسی تلگرام. نشانی یا نوع پروکسی را بررسی کنید."
    if "timed out" in low or "timeout" in low:
        return "زمان اتصال به تلگرام به پایان رسید. اینترنت یا پروکسی را بررسی کنید."
    if "401" in low or "unauthorized" in low:
        return "توکن ربات تلگرام نامعتبر است."
    if "403" in low or "forbidden" in low or "blocked" in low:
        return "ربات به این Chat ID دسترسی ندارد یا توسط کاربر بلاک شده است."
    if "400" in low or "chat not found" in low:
        return "شناسهٔ Chat ID معتبر نیست یا ربات عضو گروه نیست."
    return f"خطای ارتباط با تلگرام: {msg}"


class TelegramService:
    def __init__(self, db: Database, settings: SettingsStore, transport: Callable[..., Any] | None = None):
        self.db = db
        self.settings = settings
        self._transport = transport or self._default_transport
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._stop_event = threading.Event()
        self._worker = threading.Thread(target=self._loop, name="tg-worker", daemon=True)
        self._worker.start()

    def _default_transport(self, method: str, token: str, payload: dict[str, Any], proxy: str, file_path: Path | None = None) -> dict[str, Any]:
        url = f"https://api.telegram.org/bot{token}/{method}"
        proxies = {"http": proxy, "https": proxy} if proxy else None
        if file_path:
            with open(file_path, "rb") as fh:
                resp = requests.post(url, data=payload, files={"document": (file_path.name, fh)}, proxies=proxies, timeout=25)
        else:
            resp = requests.post(url, json=payload, proxies=proxies, timeout=20)
        data = resp.json()
        if not resp.ok or not data.get("ok"):
            raise RuntimeError(data.get("description") or f"HTTP {resp.status_code}")
        return data

    def _send_with_retry(self, method: str, token: str, payload: dict[str, Any], proxy: str, file_path: Path | None = None) -> tuple[bool, str]:
        last_err = ""
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                self._transport(method, token, payload, proxy, file_path)
                return True, ""
            except Exception as exc:
                last_err = friendly_tg_error(exc)
                if attempt < MAX_RETRIES:
                    time.sleep(0.8 * attempt)
        return False, last_err

    def send_test_message(self) -> list[dict[str, Any]]:
        cfg = self.settings.load()
        token = self.settings.get_bot_token()
        chat_ids = [str(c).strip() for c in cfg.get("chat_ids", []) if str(c).strip()]
        proxy = str(cfg.get("proxy", "") or "").strip()
        if not token:
            return [{"chat_id": "-", "ok": False, "error": "توکن ربات تنظیم نشده است."}]
        if not chat_ids:
            return [{"chat_id": "-", "ok": False, "error": "هیچ Chat ID ثبت نشده است."}]
        text = f"پیام آزمایشی از انبار عطر ({cfg.get('branch_name', 'شعبه پلاتین')}) — اتصال برقرار است."
        return [
            {
                "chat_id": cid,
                **dict(
                    zip(
                        ("ok", "error"),
                        self._send_with_retry(
                            "sendMessage",
                            token,
                            {"chat_id": cid, "text": text},
                            proxy,
                        ),
                    )
                ),
            }
            for cid in chat_ids
        ]


    def enqueue_movement(self, movement: dict[str, Any]) -> None:
        self._queue.put({"type": "movement", "movement": movement})

    def enqueue_full_report(self, report_text: str, excel_path: Path | None = None) -> None:
        self._queue.put({"type": "report", "text": report_text, "excel_path": excel_path})

    def retry_unsent_movements(self) -> dict[str, Any]:
        unsent = self.db.list_unsent_movements()
        if not unsent:
            return {"total": 0, "sent": 0, "failed": 0}
        sent = failed = 0
        for m in unsent:
            if self._send_movement_now(m):
                sent += 1
            else:
                failed += 1
        return {"total": len(unsent), "sent": sent, "failed": failed}

    def _format_movement_message(self, m: dict[str, Any], branch: str) -> str:
        kind_fa = "ورود" if m["kind"] == "IN" else "خروج"
        lines = [
            f"📦 ثبت {kind_fa} عطر — {branch}",
            f"نام: {m['name']}",
            f"برند: {m.get('brand') or '—'}",
            f"مقدار: {grams_to_kg_str(int(m['qty_g']))} کیلوگرم",
            f"موجودی پس از عملیات: {grams_to_kg_str(int(m['stock_after_g']))} کیلوگرم",
            f"زمان: {to_jalali_str(m['created_at'])}",
        ]
        if m.get("note"):
            lines.append(f"توضیح: {m['note']}")
        return "\n".join(lines)

    def _send_movement_now(self, m: dict[str, Any]) -> bool:
        cfg = self.settings.load()
        token = self.settings.get_bot_token()
        chat_ids = [str(c).strip() for c in cfg.get("chat_ids", []) if str(c).strip()]
        proxy = str(cfg.get("proxy", "") or "").strip()
        if not token or not chat_ids:
            return False
        msg = self._format_movement_message(m, cfg.get("branch_name", "شعبه پلاتین"))
        all_ok = True
        for cid in chat_ids:
            for chunk in split_message(msg):
                ok, _ = self._send_with_retry("sendMessage", token, {"chat_id": cid, "text": chunk}, proxy)
                if not ok:
                    all_ok = False
        if all_ok and m.get("id"):
            self.db.mark_movement_sent(int(m["id"]))
        return all_ok

    def _send_report_now(self, text: str, excel_path: Path | None) -> None:
        cfg = self.settings.load()
        token = self.settings.get_bot_token()
        chat_ids = [str(c).strip() for c in cfg.get("chat_ids", []) if str(c).strip()]
        proxy = str(cfg.get("proxy", "") or "").strip()
        if not token or not chat_ids:
            return
        for cid in chat_ids:
            for chunk in split_message(text):
                self._send_with_retry("sendMessage", token, {"chat_id": cid, "text": chunk}, proxy)
            if excel_path and Path(excel_path).exists():
                self._send_with_retry("sendDocument", token, {"chat_id": cid, "caption": f"گزارش اکسل {cfg.get('branch_name', 'شعبه پلاتین')}"}, proxy, file_path=Path(excel_path))

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                job = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if job["type"] == "movement":
                    self._send_movement_now(job["movement"])
                elif job["type"] == "report":
                    self._send_report_now(job["text"], job.get("excel_path"))
            finally:
                self._queue.task_done()

    def stop(self) -> None:
        self._stop_event.set()
