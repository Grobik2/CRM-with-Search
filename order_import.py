"""
Розбір документів з 1С («Замовлення покупця», «Рахунок», КП) у PDF або Excel.

Повертає позиції з розділами:
    {"section", "name", "code", "qty", "unit", "price", "discount", "sum", "sku"}
і реквізити документа: {"number", "customer", "object"}.
"""
from __future__ import annotations

import re
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from html_price_compare import _ARTICLE_RE

_MONEY = r"\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d{1,2})?"
_ITEM_START = re.compile(r"^(\d{1,4})\s+(?:\d{2}\.\d{2}\.\d{2,4}\s+)?(.*)$")
_ITEM_TAIL = re.compile(
    r"(?P<code>\d{6,12}|[A-Za-zА-Яа-яІіЇїЄєҐґ]{1,4}-\d{4,10})\s+"
    r"(?P<qty>\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d+)?)\s+"
    r"(?P<unit>[A-Za-zА-Яа-яІіЇїЄєҐґ][A-Za-zА-Яа-яІіЇїЄєҐґ0-9./-]{0,9})\s+"
    r"(?P<price>" + _MONEY + r")\s+"
    r"(?:(?P<disc>\d+(?:[.,]\d{1,2})?)\s+)?"
    r"(?P<sum>" + _MONEY + r")\s*$"
)
_SECTION = re.compile(r"^(?P<name>[^\d\s].{1,80}?)\s+(?P<sum>" + _MONEY + r")\s*$")
_STOP = re.compile(r"^(Разом|Всього|Итого|Усього)\b", re.I)


def num(v) -> Optional[float]:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    s = re.sub(r"[^\d.\-]", "", s)
    if not s or s in (".", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _model_from_name(name: str) -> str:
    m = _ARTICLE_RE.search(name or "")
    return m.group(1) if m else ""


def _clean_name(name: str) -> str:
    return " ".join((name or "").split()).strip(" ,;")


# ---------------- PDF ----------------

def parse_1c_text(text: str) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    meta = _meta_from_text(text)
    lines = [ln.strip() for ln in text.splitlines()]
    items: List[Dict[str, Any]] = []
    section = ""
    in_table = False
    buf: Optional[str] = None

    for ln in lines:
        if not ln:
            continue
        if "Товари (роботи" in ln or re.match(r"^№\s+(Дата\s+)?(Товар|Назва|Найменування)", ln):
            in_table = True
            continue
        if not in_table:
            continue
        if buf is None and _STOP.match(ln):
            in_table = False
            continue
        if buf is not None:
            buf = f"{buf} {ln}"
        else:
            m = _ITEM_START.match(ln)
            if m and not _SECTION.match(ln):
                buf = m.group(2)
            elif m and _ITEM_TAIL.search(ln):
                buf = m.group(2)
            else:
                sm = _SECTION.match(ln)
                if sm:
                    section = sm.group("name").strip()
                continue
        t = _ITEM_TAIL.search(buf)
        if t:
            name = _clean_name(buf[:t.start()])
            qty = num(t.group("qty")) or 1
            price = num(t.group("price")) or 0
            items.append({
                "section": section,
                "name": name,
                "code": t.group("code"),
                "qty": qty,
                "unit": t.group("unit").strip("."),
                "price": price,
                "discount": num(t.group("disc")) or 0,
                "sum": num(t.group("sum")),
                "sku": _model_from_name(name),
            })
            buf = None
        elif len(buf) > 600:  # щось пішло не так — не накопичувати нескінченно
            buf = None
    return items, meta


def _meta_from_text(text: str) -> Dict[str, str]:
    meta = {"number": "", "customer": "", "customer_full": "", "object": ""}
    m = re.search(r"(?:Замовлення покупця|Рахунок на оплату|Рахунок|Комерційна пропозиція)\s*№\s*([\w/-]+)", text)
    if m:
        meta["number"] = m.group(1)
    m = re.search(r"Замовник:\s*\n?\s*(.+)", text)
    if m:
        full = " ".join(m.group(1).split()).strip(" ,")
        meta["customer_full"] = full
        meta["customer"] = re.split(r",\s*(?:ІПН|ЄДРПОУ|код)", full)[0].strip(' ,')
    m = re.search(r"(?:Замовлення|Об['’]єкт|Проєкт|Проект):\s*(.+)", text)
    if m:
        meta["object"] = " ".join(m.group(1).split())
    return meta


def parse_1c_pdf(data: bytes) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise RuntimeError("Для читання PDF встановіть пакет: pip install pypdf") from e
    reader = PdfReader(BytesIO(data))
    text = "\n".join((p.extract_text() or "") for p in reader.pages)
    if not text.strip():
        raise RuntimeError("У PDF немає тексту (схоже на скан). Збережіть документ з 1С у PDF або Excel ще раз.")
    return parse_1c_text(text)


# ---------------- Excel з 1С ----------------

_H = {
    "name": ("товари", "товар", "найменування", "назва", "послуг"),
    "code": ("код", "артикул"),
    "qty": ("кіл", "к-сть", "кільк", "кол-во", "qty"),
    "unit": ("од.", "од", "одиниц"),
    "price": ("ціна", "цена", "price"),
    "disc": ("знижк", "скидк"),
    "sum": ("сума", "сумма", "всього"),
}


def _find_header(rows: List[List[Any]]) -> Optional[Tuple[int, Dict[str, int]]]:
    for i, row in enumerate(rows[:60]):
        low = [str(c).strip().lower() if c is not None else "" for c in row]
        cols: Dict[str, int] = {}
        for j, cell in enumerate(low):
            if not cell or len(cell) > 40:
                continue
            for key, keys in _H.items():
                if key in cols:
                    continue
                if key == "unit":
                    if cell in ("од.", "од", "од. вим.", "од.вим.", "одиниця") or cell.startswith("одиниц"):
                        cols[key] = j
                elif any(k in cell for k in keys):
                    if key == "sum" and ("ціна" in cell):
                        continue
                    cols[key] = j
                    break
        if "name" in cols and "qty" in cols:
            return i, cols
    return None


def parse_1c_xlsx(data: bytes) -> Optional[Tuple[List[Dict[str, Any]], Dict[str, str]]]:
    """Excel-вивантаження з 1С. None — якщо файл не схожий на документ 1С."""
    from openpyxl import load_workbook
    wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
    best: Optional[Tuple[List[Dict[str, Any]], Dict[str, str]]] = None
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        found = _find_header(rows)
        if not found:
            continue
        h, cols = found
        top_text = "\n".join(" ".join(str(c) for c in r if c not in (None, "")) for r in rows[:h])
        meta = _meta_from_text(top_text)
        items: List[Dict[str, Any]] = []
        section = ""

        def cell(row, key):
            j = cols.get(key)
            return row[j] if j is not None and j < len(row) else None

        for row in rows[h + 1:]:
            if not any(c not in (None, "") for c in row):
                continue
            texts = [str(c).strip() for c in row if isinstance(c, str) and c.strip()]
            first = texts[0] if texts else ""
            if first and _STOP.match(first):
                break
            name = cell(row, "name")
            name = _clean_name(str(name)) if name not in (None, "") else ""
            qty = num(cell(row, "qty"))
            if name and qty:
                price = num(cell(row, "price")) or 0
                items.append({
                    "section": section,
                    "name": name,
                    "code": str(cell(row, "code") or "").strip(),
                    "qty": qty,
                    "unit": str(cell(row, "unit") or "шт").strip() or "шт",
                    "price": price,
                    "discount": num(cell(row, "disc")) or 0,
                    "sum": num(cell(row, "sum")),
                    "sku": _model_from_name(name),
                })
            elif first and not qty:
                # рядок розділу: текст без кількості (часто з підсумком справа)
                cand = name or first
                if 2 <= len(cand) <= 80 and not re.match(r"^\d+([.,]\d+)?$", cand):
                    section = _clean_name(cand)
        if items and (best is None or len(items) > len(best[0])):
            best = (items, meta)
    wb.close()
    return best
