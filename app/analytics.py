from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from typing import Any

from app.db import Database
from app.utils import grams_to_kg_float, is_real_movement, now_tehran, parse_tehran_dt, stock_status, to_jalali_str

PERSIAN_WEEKDAYS = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"]


def _weekday_sat_to_fri(dt) -> int:
    return (dt.weekday() + 2) % 7


def _group_top_with_other(items: list[tuple[str, float]], limit: int = 8) -> list[dict[str, Any]]:
    sorted_items = sorted(items, key=lambda x: x[1], reverse=True)
    top = sorted_items[:limit]
    rest = sorted_items[limit:]
    out = [{"name": k, "value": round(v, 3)} for k, v in top if v > 0]
    other_sum = sum(v for _, v in rest if v > 0)
    if other_sum > 0:
        out.append({"name": "سایر", "value": round(other_sum, 3), "is_other": True})
    return out


def build_dashboard_data(db: Database) -> dict[str, Any]:
    products = [p for p in db.list_products(include_inactive=True) if p["active"]]
    movements = db.list_movements()
    now_dt = now_tehran()
    today_key = now_dt.strftime("%Y-%m-%d")
    cutoff_30 = now_dt - timedelta(days=30)

    total_stock_g = sum(int(p["stock_g"]) for p in products)
    low_items, out_items = [], []
    brand_stock_g: dict[str, int] = defaultdict(int)
    total_value = 0

    for p in products:
        sg, mg, price = int(p["stock_g"]), int(p["min_stock_g"]), int(p["price"])
        brand = p["brand"] or "بدون برند"
        brand_stock_g[brand] += sg
        total_value += int(round((sg / 1000.0) * price))
        st = stock_status(sg, mg)
        if st == "تمام‌شده":
            out_items.append({"id": p["id"], "name": p["name"], "brand": brand, "stock_kg": grams_to_kg_float(sg)})
        elif st == "کم‌موجودی":
            low_items.append({"id": p["id"], "name": p["name"], "brand": brand, "stock_kg": grams_to_kg_float(sg)})

    in_today_g = out_today_g = out_30d_g = 0
    days_14 = [(now_dt - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(13, -1, -1)]
    flow_14 = {d: {"in_g": 0, "out_g": 0} for d in days_14}

    for m in movements:
        if not is_real_movement(m["note"]):
            continue
        dt = parse_tehran_dt(m["created_at"])
        d_key = dt.strftime("%Y-%m-%d")
        qty_g = int(m["qty_g"])
        if m["kind"] == "IN":
            if d_key == today_key:
                in_today_g += qty_g
            if d_key in flow_14:
                flow_14[d_key]["in_g"] += qty_g
        else:
            if d_key == today_key:
                out_today_g += qty_g
            if dt >= cutoff_30:
                out_30d_g += qty_g
            if d_key in flow_14:
                flow_14[d_key]["out_g"] += qty_g

    recent_8 = [
        {
            "id": m["id"], "time_fa": to_jalali_str(m["created_at"]), "name": m["name"], "brand": m["brand"],
            "kind": m["kind"], "qty_kg": grams_to_kg_float(int(m["qty_g"])),
            "stock_after_kg": grams_to_kg_float(int(m["stock_after_g"])), "note": m["note"], "telegram_sent": bool(m["telegram_sent"]),
        }
        for m in movements[:8]
    ]

    flow_series = [
        {
            "date": to_jalali_str(d, include_time=False)[5:],
            "in_kg": grams_to_kg_float(flow_14[d]["in_g"]),
            "out_kg": grams_to_kg_float(flow_14[d]["out_g"]),
            "net_kg": round(grams_to_kg_float(flow_14[d]["in_g"]) - grams_to_kg_float(flow_14[d]["out_g"]), 3),
        }
        for d in days_14
    ]

    return {
        "kpis": {
            "total_stock_kg": grams_to_kg_float(total_stock_g), "active_count": len(products),
            "low_count": len(low_items), "out_count": len(out_items),
            "in_today_kg": grams_to_kg_float(in_today_g), "out_today_kg": grams_to_kg_float(out_today_g),
            "out_30d_kg": grams_to_kg_float(out_30d_g), "total_value": total_value if total_value > 0 else None,
        },
        "flow_14d": flow_series,
        "brand_share": _group_top_with_other([(b, grams_to_kg_float(g)) for b, g in brand_stock_g.items()], limit=7),
        "recent_8": recent_8,
        "out_items": out_items[:20],
        "low_items": low_items[:20],
    }


def build_analytics_data(db: Database, days: int = 30, include_adjustments: bool = False, top_n_stock: int = 15, dormant_days: int = 60, selected_products: list[str] | None = None) -> dict[str, Any]:
    products = [p for p in db.list_products(include_inactive=True) if p["active"]]
    movements = list(reversed(db.list_movements()))
    now_dt = now_tehran()
    cutoff = None if days <= 0 else now_dt - timedelta(days=days)
    cutoff_30 = now_dt - timedelta(days=30)
    cutoff_dormant = now_dt - timedelta(days=dormant_days)

    status_counts = {"عادی": 0, "کم‌موجودی": 0, "تمام‌شده": 0}
    brand_stock_g: dict[str, int] = defaultdict(int)
    brand_value: dict[str, int] = defaultdict(int)
    stock_bars: list[dict[str, Any]] = []
    treemap_brands: dict[str, list[dict[str, Any]]] = defaultdict(list)

    out_30d_by_product_g: dict[str, int] = defaultdict(int)
    out_count_by_product: dict[str, int] = defaultdict(int)
    last_out_dt_by_product: dict[str, Any] = {}

    for m in movements:
        if not is_real_movement(m["note"]) and not include_adjustments:
            continue
        dt = parse_tehran_dt(m["created_at"])
        if m["kind"] == "OUT":
            name = m["name"]
            out_count_by_product[name] += 1
            if dt >= cutoff_30:
                out_30d_by_product_g[name] += int(m["qty_g"])
            prev = last_out_dt_by_product.get(name)
            if prev is None or dt > prev:
                last_out_dt_by_product[name] = dt

    days_to_empty, dormant_items = [], []
    for p in products:
        sg, mg, price = int(p["stock_g"]), int(p["min_stock_g"]), int(p["price"])
        brand = p["brand"] or "بدون برند"
        st = stock_status(sg, mg)
        status_counts[st] += 1
        brand_stock_g[brand] += sg
        brand_value[brand] += int(round((sg / 1000.0) * price))
        stock_bars.append({"name": p["name"], "brand": brand, "stock_kg": grams_to_kg_float(sg), "status": st})
        treemap_brands[brand].append({"name": p["name"], "value": max(0.001, grams_to_kg_float(sg))})

        out30_g = out_30d_by_product_g.get(p["name"], 0)
        if sg > 0 and out30_g > 0:
            days_to_empty.append({"name": p["name"], "brand": brand, "stock_kg": grams_to_kg_float(sg), "days_left": round(sg / (out30_g / 30.0), 1)})

        last_out = last_out_dt_by_product.get(p["name"])
        if sg > 0 and (last_out is None or last_out < cutoff_dormant):
            dormant_items.append({"name": p["name"], "brand": brand, "stock_kg": grams_to_kg_float(sg), "last_out": to_jalali_str(last_out, include_time=False) if last_out else "هرگز"})

    stock_bars.sort(key=lambda x: x["stock_kg"], reverse=True)
    stock_bars = stock_bars[: max(1, int(top_n_stock))]
    treemap = [{"name": b, "value": round(sum(c["value"] for c in children), 3), "children": children[:25]} for b, children in sorted(treemap_brands.items(), key=lambda kv: sum(c["value"] for c in kv[1]), reverse=True)[:20]]

    daily_flow: dict[str, dict[str, int]] = defaultdict(lambda: {"in_g": 0, "out_g": 0})
    product_out_g: dict[str, int] = defaultdict(int)
    brand_out_g: dict[str, int] = defaultdict(int)
    heatmap = [[0 for _ in range(24)] for _ in range(7)]
    total_trend: list[dict[str, Any]] = []
    product_series_map: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for m in movements:
        dt = parse_tehran_dt(m["created_at"])
        qty_g = int(m["qty_g"])
        include_m = include_adjustments or is_real_movement(m["note"])
        in_range = cutoff is None or dt >= cutoff
        if include_m and in_range:
            d_key = dt.strftime("%Y-%m-%d")
            if m["kind"] == "IN":
                daily_flow[d_key]["in_g"] += qty_g
            else:
                daily_flow[d_key]["out_g"] += qty_g
                product_out_g[m["name"]] += qty_g
                brand_out_g[m["brand"] or "بدون برند"] += qty_g
                heatmap[_weekday_sat_to_fri(dt)][dt.hour] += 1
        if in_range:
            total_trend.append({"time": to_jalali_str(dt), "stock_after_kg": grams_to_kg_float(int(m["stock_after_g"]))})
            product_series_map[m["name"]].append({"time": to_jalali_str(dt), "stock_kg": grams_to_kg_float(int(m["stock_after_g"]))})

    daily_series = [{"date": to_jalali_str(d_key, include_time=False), "in_kg": grams_to_kg_float(daily_flow[d_key]["in_g"]), "out_kg": grams_to_kg_float(daily_flow[d_key]["out_g"]), "net_kg": round(grams_to_kg_float(daily_flow[d_key]["in_g"]) - grams_to_kg_float(daily_flow[d_key]["out_g"]), 3)} for d_key in sorted(daily_flow.keys())]
    top_products_out = [{"name": k, "value": grams_to_kg_float(v)} for k, v in sorted(product_out_g.items(), key=lambda x: x[1], reverse=True)[:10]]
    top_brands_out = [{"name": k, "value": grams_to_kg_float(v)} for k, v in sorted(brand_out_g.items(), key=lambda x: x[1], reverse=True)[:10]]
    days_to_empty.sort(key=lambda x: x["days_left"])
    default_selected = [k for k, _ in sorted(out_count_by_product.items(), key=lambda x: x[1], reverse=True)[:3]]
    chosen = selected_products if selected_products else default_selected
    heatmap_data = [[h, d_idx, heatmap[d_idx][h]] for d_idx in range(7) for h in range(24) if heatmap[d_idx][h] > 0]

    return {
        "status_counts": status_counts, "stock_bars": stock_bars,
        "brand_share": _group_top_with_other([(b, grams_to_kg_float(g)) for b, g in brand_stock_g.items()], 8),
        "treemap": treemap,
        "brand_values": [{"name": b, "value": v} for b, v in sorted(brand_value.items(), key=lambda x: x[1], reverse=True) if v > 0],
        "daily_flow": daily_series, "stock_step_trend": total_trend[-250:],
        "top_products_out": top_products_out, "top_brands_out": top_brands_out,
        "heatmap": {"days": PERSIAN_WEEKDAYS, "data": heatmap_data},
        "days_to_empty": days_to_empty[:10],
        "available_products": [p["name"] for p in products], "selected_products": chosen,
        "product_trends": {name: product_series_map.get(name, []) for name in chosen},
        "dormant_items": dormant_items[:50],
    }
