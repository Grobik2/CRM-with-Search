"""Масовий пошук товарів з вставленого тексту → Excel."""
from __future__ import annotations

import re
from io import BytesIO
from catalog_search import batch_lookup
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime

from html_price_compare import (
    _ARTICLE_RE,
    _SKIP_NAMES,
    _parse_price_number,
    find_retail_price,
)

# роздільники рядків / списків
_SPLIT = re.compile(r"[\n\r;]+")
_NUM_PREFIX = re.compile(r"^\s*\d{1,4}[.)\-:\s]+\s*")
_QTY_PREFIX = re.compile(
    r"(?:^|\s)(?:x|×|\*)\s*(\d+(?:[.,]\d+)?)\s*$|"
    r"(?:^|\s)(\d+(?:[.,]\d+)?)\s*(?:шт|pcs|x|×)\s*$",
    re.I,
)


def parse_product_lines(text: str, max_items: int = 80) -> List[Dict[str, Any]]:
    """Розбити текст на окремі товари (по рядках / ; )."""
    if not text or not text.strip():
        return []
    products = []
    seen = set()
    for raw in _SPLIT.split(text):
        line = " ".join(raw.split())
        if len(line) < 3:
            continue
        if _SKIP_NAMES.search(line) and len(line) < 40:
            continue
        line = _NUM_PREFIX.sub("", line)
        qty = 1.0
        m_qty = _QTY_PREFIX.search(line)
        if m_qty:
            q = m_qty.group(1) or m_qty.group(2)
            try:
                qty = float(q.replace(",", "."))
            except ValueError:
                qty = 1.0
            line = _QTY_PREFIX.sub("", line).strip(" ,;-")
        sku = ""
        am = _ARTICLE_RE.search(line)
        if am:
            sku = am.group(1)
        name = line[:300]
        if len(name) < 3 and not sku:
            continue
        key = (name.lower()[:90], sku.lower())
        if key in seen:
            continue
        seen.add(key)
        products.append({"name": name or sku, "sku": sku, "qty": qty if qty > 0 else 1, "price_in_file": None})
        if len(products) >= max_items:
            break
    return products


def search_bulk(
    products: List[Dict[str, Any]],
    engine,
    with_retail: bool = False,
    retail_limit: int = 15,
) -> List[Dict[str, Any]]:
    """Пошук у каталозі (+ опційно роздріб для перших N)."""
    with batch_lookup(engine) as lookup:
        return _search_rows(products, lookup, with_retail, retail_limit)


def _search_rows(products, lookup, with_retail, retail_limit):
    rows = []
    for i, p in enumerate(products):
        name = p.get("name") or ""
        sku = p.get("sku") or ""
        suppliers = []
        try:
            hits = []
            if sku:
                hits = list(lookup(sku))
            if len(hits) < 2:
                more = lookup(name[:70])
                for h in more:
                    if h not in hits:
                        hits.append(h)
            for r in hits[:5]:
                rr = list(r) + [None] * 7
                suppliers.append({
                    "sku": rr[0] or "",
                    "name": rr[1] or "",
                    "site": rr[2] or "",
                    "price": float(rr[3] or 0),
                    "stock": rr[4] or "",
                    "url": rr[5] or "",
                })
        except Exception:
            pass

        best = None
        priced = [s for s in suppliers if s["price"] > 0]
        if priced:
            best = min(priced, key=lambda x: x["price"])

        retail = None
        retail_sources = []
        if with_retail and i < retail_limit:
            q = sku if sku else name
            info = find_retail_price(q)
            retail = info.get("price")
            retail_sources = info.get("sources") or []

        rows.append({
            "name": name,
            "sku": sku,
            "qty": p.get("qty") or 1,
            "price_in_file": None,
            "retail_price": retail,
            "retail_sources": retail_sources,
            "suppliers": suppliers,
            "best_supplier": best,
            "found": bool(suppliers),
        })
    return rows


def bulk_rows_to_excel(rows: List[Dict[str, Any]], title: str = "Масовий пошук") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Результати"
    headers = [
        "№", "Запит (з тексту)", "Артикул", "К-сть", "Знайдено",
        "Постачальник", "Назва у каталозі", "Ціна", "Наявність", "Посилання",
        "Роздріб інтернет", "Альт. постачальники",
    ]
    ws.append(headers)
    hf = Font(bold=True, color="FFFFFF")
    fill = PatternFill("solid", fgColor="1A6FD4")
    thin = Border(
        left=Side(style="thin", color="CCCCCC"),
        right=Side(style="thin", color="CCCCCC"),
        top=Side(style="thin", color="CCCCCC"),
        bottom=Side(style="thin", color="CCCCCC"),
    )
    for c in range(1, len(headers) + 1):
        cell = ws.cell(1, c)
        cell.font = hf
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    for i, r in enumerate(rows, 1):
        bs = r.get("best_supplier") or {}
        alts = []
        for s in (r.get("suppliers") or [])[1:4]:
            alts.append(f"{s.get('site')}: {s.get('price')}")
        ws.append([
            i,
            r.get("name") or "",
            r.get("sku") or bs.get("sku") or "",
            r.get("qty") or 1,
            "так" if r.get("found") else "ні",
            bs.get("site") or "",
            bs.get("name") or "",
            bs.get("price") if bs else None,
            bs.get("stock") or "",
            bs.get("url") or "",
            r.get("retail_price"),
            "; ".join(alts),
        ])

    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=len(headers)):
        for cell in row:
            cell.border = thin
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    widths = [5, 40, 14, 8, 10, 14, 40, 12, 14, 30, 12, 30]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:L{ws.max_row}"

    info = wb.create_sheet("Інфо")
    info.append(["Звіт", title])
    info.append(["Дата", datetime.now().strftime("%Y-%m-%d %H:%M")])
    info.append(["Позицій", len(rows)])
    info.append(["Знайдено", sum(1 for r in rows if r.get("found"))])
    info.column_dimensions["A"].width = 12
    info.column_dimensions["B"].width = 50

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.read()
