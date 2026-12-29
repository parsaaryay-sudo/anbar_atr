from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import jdatetime

try:
    from zoneinfo import ZoneInfo

    TEHRAN_TZ = ZoneInfo("Asia/Tehran")
except Exception:
    TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30), name="Asia/Tehran")

_FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_EN_TO_FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")

NON_MOVEMENT_PREFIXES = ("موجودی اولیه", "اصلاح موجودی")


def normalize_digits(value: object) -> str:
    if value is None:
        return ""
    s = str(value).translate(_FA_DIGITS)
    s = s.replace("٫", ".").replace("٬", "").replace(",", "")
    return s.strip()


def normalize_fa(text: object) -> str:
    if text is None:
        return ""
    s = str(text).translate(_FA_DIGITS)
    s = s.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک").replace("ة", "ه")
    s = s.replace("\u200c", " ")
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def to_fa_digits(value: object) -> str:
    return str(value).translate(_EN_TO_FA)


def kg_to_grams(value: object) -> int:
    s = normalize_digits(value)
    if not s:
        raise ValueError("مقدار عددی خالی است.")
    try:
        dec = Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"مقدار عددی نامعتبر است: {value}") from exc
    grams = (dec * Decimal("1000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(grams)


def grams_to_kg_float(grams: int) -> float:
    return float((Decimal(int(grams)) / Decimal("1000")).quantize(Decimal("0.001")))


def grams_to_kg_str(grams: int, fa_digits: bool = False) -> str:
    d = (Decimal(int(grams)) / Decimal("1000")).quantize(Decimal("0.001"))
    s = f"{d:.3f}"
    if fa_digits:
        return to_fa_digits(s.replace(".", "٫"))
    return s


def now_tehran() -> datetime:
    return datetime.now(TEHRAN_TZ)


def now_tehran_iso() -> str:
    return now_tehran().replace(tzinfo=None).isoformat(sep=" ", timespec="milliseconds")


def parse_tehran_dt(value: object) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=TEHRAN_TZ) if value.tzinfo is None else value.astimezone(TEHRAN_TZ)
    s = normalize_digits(value).replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s[:26], fmt)
            return dt.replace(tzinfo=TEHRAN_TZ)
        except ValueError:
            continue
    return now_tehran()


def to_jalali_str(dt_value: object, include_time: bool = True) -> str:
    dt = parse_tehran_dt(dt_value)
    jdt = jdatetime.datetime.fromgregorian(datetime=dt.replace(tzinfo=None))
    if include_time:
        return jdt.strftime("%Y/%m/%d %H:%M")
    return jdt.strftime("%Y/%m/%d")


def is_real_movement(note: str | None) -> bool:
    n = normalize_fa(note or "")
    for prefix in NON_MOVEMENT_PREFIXES:
        if n.startswith(normalize_fa(prefix)):
            return False
    return True


def stock_status(stock_g: int, min_stock_g: int) -> str:
    if stock_g <= 0:
        return "تمام‌شده"
    if stock_g <= min_stock_g:
        return "کم‌موجودی"
    return "عادی"
