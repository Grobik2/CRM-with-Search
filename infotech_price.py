"""
Прайс Infotech (infotech.ua) у JSON: {"date_generation": "...", "products": [{name, partNumber, price,
currency, category, subcategory, description, productUrl, manufacture, QNT, QNTNBD}, ...]}.

Для старих вивантажень перевіряємо кратність цін 40,5 або 45.
Копійки вказуйте явно через INFOTECH_PRICE_DIVISOR=100, гривні — через 1.
"""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path

SITE = "Infotech"
CANDIDATES = (40.5, 45.0)


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def is_infotech(path) -> bool:
    try:
        d = _load(path)
    except Exception:
        return False
    items = d.get("products") if isinstance(d, dict) else None
    if not items or not isinstance(items, list) or not isinstance(items[0], dict):
        return False
    first = items[0]
    return "partNumber" in first and ("infotech" in str(first.get("productUrl", "")) or "QNT" in first)


def detect_divisor(prices: list[float]) -> float:
    env = os.getenv("INFOTECH_PRICE_DIVISOR", "").strip().replace(",", ".")
    if env:
        divisor = float(env)
        if not math.isfinite(divisor) or divisor <= 0:
            raise ValueError("Перевірте INFOTECH_PRICE_DIVISOR")
        return divisor
    ps = sorted(p for p in prices if p > 0)
    if len(set(ps)) < 3:
        return 1.0
    median = ps[len(ps) // 2]
    if median < 20000:  # звичайні ціни — нічого не ділимо
        return 1.0
    for d in CANDIDATES:
        # Every whole hryvnia amount divides evenly into hundredths by 100.
        # Only infer legacy factors from repeated whole-unit multiples.
        ok = sum(1 for p in ps if abs(round(p / d) - p / d) < 1e-6)
        if ok >= 0.8 * len(ps):
            return d
    return 1.0


def _stock(qnt, qnt2) -> str:
    s = str(qnt if qnt is not None else "").strip()
    s2 = str(qnt2 if qnt2 is not None else "").strip()
    def quantity(value):
        if not re.fullmatch(r"[+-]?[0-9]+(?:[.,]0+)?", value):
            return value
        n = int(re.split(r"[.,]", value)[0])
        if n <= 0:
            return "Немає в наявності"
        return f"Закінчується ({n} шт)" if n <= 3 else f"В наявності ({n} шт)"

    primary = quantity(s)
    if (not primary or primary.lower().startswith("немає")) and s2:
        return f"{quantity(s2)} (інший склад)"
    return primary or "Під замовлення"


def _price(value):
    raw = re.sub(r"\s+", "", str(value or "")).replace(",", ".")
    price = float(raw or 0)
    if not math.isfinite(price) or price < 0:
        raise ValueError("Некоректна ціна Infotech")
    return price


def parse(path) -> dict:
    d = _load(path)
    items = d.get("products") or []
    prices = [_price(x.get("price")) for x in items]
    div = detect_divisor(prices)
    rows = []
    for x, raw in zip(items, prices):
        name = str(x.get("name") or "").strip()
        if not name:
            continue
        price = round(raw / div, 2) if raw else 0.0
        chars = []
        if x.get("manufacture"):
            chars.append(f"Виробник: {x['manufacture']}")
        if x.get("partNumber"):
            chars.append(f"Код Infotech: {x['partNumber']}")
        desc = re.sub(r"\s+", " ", str(x.get("description") or "")).strip()
        if desc:
            chars.append(desc[:400])
        if d.get("date_generation"):
            chars.append(f"Прайс від {str(d['date_generation'])[:10]}")
        cat = " / ".join(s for s in (str(x.get("category") or "").strip(), str(x.get("subcategory") or "").strip()) if s)
        rows.append((str(x.get("partNumber") or "").strip(), name, SITE, price,
                     _stock(x.get("QNT"), x.get("QNTNBD")), str(x.get("productUrl") or "").strip(),
                     " · ".join(chars), cat))
    return {"date": str(d.get("date_generation") or "")[:10], "divisor": div, "rows": rows}


def newest(paths: list) -> Path | None:
    paths = [Path(p) for p in paths]
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None
