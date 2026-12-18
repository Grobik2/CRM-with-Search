"""
Шаблони комерційних пропозицій під конкретних замовників.

Шаблон = замовник + набір товарів (з номенклатури 1С) з кількістю, вхідною (закупівельною)
та роздрібною ціною, знижкою/націнкою + вигляд КП в Excel (шапка, текст, умови, підпис, логотип).
Зберігається в окремій базі templates.db. Редагує лише адміністратор CRM.
"""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime

DB_PATH = os.getenv("KP_TEMPLATES_DB", "templates.db")
LOGO_DIR = os.path.join("static", "kp_logos")

SCHEMA = """
CREATE TABLE IF NOT EXISTS kp_templates (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    customer_ref  TEXT DEFAULT '',
    customer_name TEXT DEFAULT '',
    markup_pct    REAL DEFAULT 0,      -- націнка на закупку за замовчуванням
    discount_pct  REAL DEFAULT 0,      -- знижка від роздрібу за замовчуванням
    title         TEXT DEFAULT 'Комерційна пропозиція',
    header_left   TEXT DEFAULT '',
    header_right  TEXT DEFAULT '',
    intro         TEXT DEFAULT '',
    terms         TEXT DEFAULT '',
    signature     TEXT DEFAULT '',
    accent        TEXT DEFAULT '1F4E79',
    show_retail   INTEGER DEFAULT 0,   -- показувати в КП роздрібну ціну і знижку
    logo          TEXT DEFAULT '',
    updated_at    TEXT,
    updated_by    TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS kp_template_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    template_id  INTEGER NOT NULL REFERENCES kp_templates(id) ON DELETE CASCADE,
    sort         INTEGER DEFAULT 0,
    onec_ref     TEXT DEFAULT '',
    code         TEXT DEFAULT '',
    sku          TEXT DEFAULT '',
    name         TEXT NOT NULL,
    unit         TEXT DEFAULT 'шт',
    qty          REAL DEFAULT 1,
    purchase     REAL DEFAULT 0,       -- вхідна ціна (за якою закуповуємо)
    retail       REAL DEFAULT 0,       -- роздрібна ціна
    discount_pct REAL,                 -- знижка від роздрібу (NULL = як у шаблоні)
    markup_pct   REAL,                 -- націнка на закупку (NULL = як у шаблоні)
    client_price REAL                  -- фіксована ціна для замовника (NULL = рахувати)
);
CREATE INDEX IF NOT EXISTS idx_kpti_tpl ON kp_template_items(template_id, sort);
"""

FIELDS = ("name", "customer_ref", "customer_name", "markup_pct", "discount_pct", "title", "header_left",
          "header_right", "intro", "terms", "signature", "accent", "show_retail", "logo")
ITEM_FIELDS = ("onec_ref", "code", "sku", "name", "unit", "qty", "purchase", "retail", "discount_pct",
               "markup_pct", "client_price")
NUM = {"markup_pct", "discount_pct", "qty", "purchase", "retail", "client_price"}


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def _num(v, allow_none=False):
    if v in (None, ""):
        return None if allow_none else 0.0
    try:
        return float(str(v).replace(",", ".").replace(" ", ""))
    except ValueError:
        return None if allow_none else 0.0


def client_price(item: dict, tpl: dict | None = None) -> float:
    """
    Ціна для замовника:
      1) фіксована client_price;
      2) роздріб − знижка (позиції, або шаблону);
      3) закупка + націнка (позиції, або шаблону).
    """
    tpl = tpl or {}
    cp = _num(item.get("client_price"), True)
    if cp is not None and cp > 0:
        return round(cp, 2)
    retail = _num(item.get("retail"))
    if retail > 0:
        d = _num(item.get("discount_pct"), True)
        d = _num(tpl.get("discount_pct")) if d is None else d
        return round(retail * (1 - d / 100.0), 2)
    m = _num(item.get("markup_pct"), True)
    if m is None:
        m = _num(item.get("markup"), True)
    m = _num(tpl.get("markup_pct")) if m is None else m
    return round(_num(item.get("purchase") if item.get("purchase") not in (None, "") else item.get("price"))
                 * (1 + m / 100.0), 2)


def list_templates() -> list[dict]:
    conn = connect()
    try:
        rows = conn.execute(
            """SELECT t.id, t.name, t.customer_name, t.customer_ref, t.updated_at, t.updated_by,
                      (SELECT COUNT(*) FROM kp_template_items i WHERE i.template_id = t.id) AS n_items
               FROM kp_templates t ORDER BY t.customer_name, t.name"""
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_template(tid: int) -> dict | None:
    conn = connect()
    try:
        t = conn.execute("SELECT * FROM kp_templates WHERE id = ?", (tid,)).fetchone()
        if not t:
            return None
        out = dict(t)
        out["items"] = [dict(r) for r in conn.execute(
            "SELECT * FROM kp_template_items WHERE template_id = ? ORDER BY sort, id", (tid,))]
        return out
    finally:
        conn.close()


def save_template(data: dict, user: str = "") -> dict:
    name = str(data.get("name") or "").strip()
    if not name:
        return {"ok": False, "message": "Вкажіть назву шаблону"}
    vals = {}
    for f in FIELDS:
        v = data.get(f)
        if f in NUM:
            vals[f] = _num(v)
        elif f == "show_retail":
            vals[f] = 1 if v in (True, 1, "1", "true", "on") else 0
        elif f == "accent":
            v = str(v or "1F4E79").strip().lstrip("#")
            vals[f] = v.upper() if len(v) == 6 and all(c in "0123456789abcdefABCDEF" for c in v) else "1F4E79"
        else:
            vals[f] = str(v or "").strip()
    vals["name"] = name
    vals["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    vals["updated_by"] = user
    items = []
    for i, it in enumerate(data.get("items") or []):
        if not isinstance(it, dict) or not str(it.get("name") or "").strip():
            continue
        row = {}
        for f in ITEM_FIELDS:
            v = it.get(f)
            if f in NUM:
                row[f] = _num(v, allow_none=f in ("discount_pct", "markup_pct", "client_price"))
            else:
                row[f] = str(v or "").strip()
        if not row["unit"]:
            row["unit"] = "шт"
        if not row["qty"] or row["qty"] <= 0:
            row["qty"] = 1
        row["sort"] = i
        items.append(row)

    conn = connect()
    try:
        tid = data.get("id")
        if tid:
            if not conn.execute("SELECT 1 FROM kp_templates WHERE id = ?", (tid,)).fetchone():
                return {"ok": False, "message": "Шаблон не знайдено"}
            conn.execute(f"UPDATE kp_templates SET {', '.join(f + ' = ?' for f in vals)} WHERE id = ?",
                         (*vals.values(), tid))
            conn.execute("DELETE FROM kp_template_items WHERE template_id = ?", (tid,))
        else:
            cur = conn.execute(f"INSERT INTO kp_templates({', '.join(vals)}) VALUES({', '.join('?' * len(vals))})",
                               tuple(vals.values()))
            tid = cur.lastrowid
        cols = ("template_id", "sort") + ITEM_FIELDS
        conn.executemany(
            f"INSERT INTO kp_template_items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})",
            [(tid, r["sort"], *(r[f] for f in ITEM_FIELDS)) for r in items])
        conn.commit()
        return {"ok": True, "id": tid, "items": len(items)}
    finally:
        conn.close()


def delete_template(tid: int) -> dict:
    conn = connect()
    try:
        conn.execute("DELETE FROM kp_templates WHERE id = ?", (tid,))
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def logo_path(tpl: dict | None) -> str | None:
    if not tpl or not tpl.get("logo"):
        return None
    p = os.path.join(LOGO_DIR, os.path.basename(tpl["logo"]))
    return p if os.path.isfile(p) else None


# ---------------------------------------------------------------- імпорт погодженої КП з Excel
_COLS = {
    "name": ["найменування", "назва", "наименование", "товар", "опис", "найменування товару", "назва товару",
             "найменування товарів", "номенклатура", "description", "name", "item description", "product", "article description", "найменування товарів (робіт, послуг)", "товари (роботи, послуги)"],
    "qty": ["к-сть", "кількість", "кол-во", "количество", "к-ть", "qty", "кіл-ть", "кільк", "q-ty", "q'ty", "quantity", "кол.", "к-во", "кількість, шт"],
    "unit": ["од. вим.", "од.вим.", "од", "од.", "ед.", "ед. изм.", "одиниця", "одиниця виміру", "unit"],
    "price": ["ціна", "ціна, грн.", "ціна, грн", "ціна з пдв", "ціна клієнту", "цена", "price", "ціна за од.",
              "ціна за одиницю", "ціна, грн з пдв", "unit price", "price per unit", "ціна за шт", "ціна, грн з пдв", "ціна без пдв"],
    "sum": ["сума", "сума, грн.", "сума, грн", "сума з пдв", "сумма", "всього", "total", "amount", "total price", "сума з пдв, грн"],
    "sku": ["артикул", "модель", "part number", "p/n", "pn", "код товару", "артикул постачальника"],
    "code": ["код 1с", "код"],
    "retail": ["роздріб", "роздрібна", "роздрібна ціна", "ррц", "rrp", "розница", "розничная цена"],
    "discount": ["знижка", "знижка %", "знижка, %", "скидка", "скидка %", "discount"],
    "purchase": ["закупка", "вхідна", "вхідна ціна", "закупівельна", "закупівля", "собівартість", "закупочная"],
}
_SKIP_WORDS = ("разом", "всього", "итого", "усього", "пдв", "в тому числі", "у тому числі", "total", "сума прописом")


def _norm_h(h) -> str:
    return re.sub(r"\s+", " ", str(h or "").strip().lower().replace("\n", " "))


def _map_header(row) -> dict:
    hs = [_norm_h(h) for h in row]
    found = {}
    # спершу точні збіги для всіх колонок, потім «починається з» (напр. «Ціна, грн. з ПДВ»),
    # щоб «Unit price» не забрала колонка «Од.» (unit) раніше, ніж «Ціна» (unit price)
    for key, names in _COLS.items():
        idx = next((i for i, h in enumerate(hs) if h in names and i not in found.values()), None)
        if idx is not None:
            found[key] = idx
    for key, names in _COLS.items():
        if key in found:
            continue
        # найдовша назва, з якої починається заголовок — найточніший збіг
        best = None
        for i, h in enumerate(hs):
            if not h or i in found.values():
                continue
            ln = max((len(n) for n in names if h.startswith(n)), default=0)
            if ln and (best is None or ln > best[0]):
                best = (ln, i)
        if best:
            found[key] = best[1]
    # «Код» не плутати з «Кодом за ЄДРПОУ», УКТЗЕД тощо
    if "code" in found and any(x in hs[found["code"]] for x in ("єдрпоу", "уктзед", "штрих")):
        del found["code"]
    return found


def _from_order(items: list, meta: dict, source: str) -> dict:
    """Позиції з order_import (документ 1С) → формат шаблону: ціна 1С = роздріб, знижка 1С = знижка від роздробу."""
    out = []
    for it in items:
        qty = it.get("qty") or 1
        price = it.get("price") or 0
        disc = it.get("discount") or 0
        pct = round(disc / (price * qty) * 100, 6) if price and qty and disc else None
        out.append({"name": it["name"], "qty": qty, "unit": it.get("unit") or "шт", "sku": it.get("sku") or "",
                    "code": it.get("code") or "", "section": it.get("section") or "",
                    "price": round(price * (1 - (pct or 0) / 100), 2) if price else None,
                    "retail": price or None, "discount_pct": pct, "purchase": None})
    return {"ok": True, "customer": meta.get("customer") or "", "sheet": source, "header_row": None, "items": out,
            "columns": {"name": "Товари (роботи, послуги)", "qty": "Кіл-ть", "price": "Ціна", "discount": "Знижка"}}


def _preview_rows(data: bytes) -> str:
    """Короткий опис перших рядків файлу — щоб у помилці було видно, що програма бачить."""
    from io import BytesIO
    import openpyxl
    try:
        wb = openpyxl.load_workbook(BytesIO(data), data_only=True, read_only=True)
        lines = []
        for ws in wb.worksheets[:3]:
            n = 0
            for r in ws.iter_rows(values_only=True):
                cells = [str(v).strip()[:25] for v in r if v not in (None, "")]
                if len(cells) >= 3:
                    lines.append(f"«{ws.title}»: " + " | ".join(cells[:8]))
                    n += 1
                if n >= 3:
                    break
        wb.close()
        return "\n".join(lines[:6])
    except Exception:
        return ""


def parse_excel(data: bytes) -> dict:
    """Розбирає погоджену КП / специфікацію (Excel або PDF з 1С). Повертає рядки з назвою, к-стю, цінами, знижкою."""
    from io import BytesIO
    import openpyxl
    if data[:4] == b"%PDF":
        try:
            from order_import import parse_1c_pdf
            items, meta = parse_1c_pdf(data)
        except Exception as e:
            return {"ok": False, "message": f"Не вдалося прочитати PDF: {e}"}
        if not items:
            return {"ok": False, "message": "У PDF не знайдено таблиці товарів (підтримуються документи з 1С)"}
        return _from_order(items, meta, "PDF")
    if data[:4] == b"\xd0\xcf\x11\xe0":
        return {"ok": False, "message": "Це старий формат Excel (.xls). Відкрийте файл в Excel і збережіть як «Книга Excel (.xlsx)»."}
    try:
        wb = openpyxl.load_workbook(BytesIO(data), data_only=True, read_only=True)
    except Exception:
        return {"ok": False, "message": "Не вдалося прочитати файл. Потрібен .xlsx або PDF з 1С"}
    best, customer = None, ""
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        if not customer:  # «Замовник: ТОВ …» у шапці файлу
            for r in rows[:25]:
                cells = [str(v).strip() for v in r if v not in (None, "")]
                for ci, v in enumerate(cells):
                    m = re.match(r"^(замовник|покупець|заказчик|покупатель)\s*:?\s*(.*)$", v, re.I)
                    if m:
                        customer = (m.group(2) or (cells[ci + 1] if ci + 1 < len(cells) else "")).strip()
                        break
                if customer:
                    break
        for hi, r in enumerate(rows[:80]):
            cols = _map_header(r)
            if ("name" not in cols or not ({"qty", "price", "sum"} & set(cols))) and hi + 1 < len(rows):
                # шапка у двох рядках (об'єднані клітинки): склеюємо з наступним рядком
                nxt = rows[hi + 1] + [None] * (len(r) - len(rows[hi + 1]))
                merged = [" ".join(str(x).strip() for x in (a, b) if x not in (None, "")) for a, b in zip(r + [None] * (len(nxt) - len(r)), nxt)]
                cols2 = _map_header(merged)
                if "name" in cols2 and {"qty", "price", "sum"} & set(cols2):
                    cols, r, hi = cols2, merged, hi + 1
            if "name" not in cols or not ({"qty", "price", "sum"} & set(cols)):
                continue
            items = []
            for rr in rows[hi + 1:]:
                rr = rr + [None] * (len(r) - len(rr))
                name = str(rr[cols["name"]] or "").strip()
                if not name or len(name) < 2 or name.replace(".", "").isdigit():
                    continue
                low = name.lower()
                if any(low.startswith(w) for w in _SKIP_WORDS):
                    continue
                g = lambda k: _num(rr[cols[k]], True) if k in cols else None
                qty, price, total = g("qty"), g("price"), g("sum")
                retail, disc, purchase = g("retail"), g("discount"), g("purchase")
                if qty is None and price is None:
                    continue  # заголовок розділу (у 1С тут може стояти сума розділу)
                qty = qty if qty and qty > 0 else 1
                if (price is None or price == 0) and total:
                    price = round(total / qty, 2)
                gross = (qty * price) if price else 0
                if (disc and disc >= 1 and total and gross - total > 0.005
                        and abs(gross - disc - total) <= max(0.05, total * 0.0005)):
                    # «Знижка» в гривнях, як у 1С: ціна × к-сть − знижка = сума → ціна стає роздробом, знижка — у %
                    retail = retail or price
                    disc = round(disc / (qty * price) * 100, 6)
                    price = round(total / qty, 2)
                elif disc is not None and 0 < disc < 1:  # 0.1 у відсотковому форматі Excel
                    disc = round(disc * 100, 4)
                if retail and price and disc is None and retail > price:
                    disc = round((1 - price / retail) * 100, 2)
                items.append({
                    "name": name, "qty": qty, "unit": str(rr[cols["unit"]] or "шт").strip() if "unit" in cols else "шт",
                    "sku": str(rr[cols["sku"]] or "").strip() if "sku" in cols else "",
                    "code": str(rr[cols["code"]] or "").strip() if "code" in cols else "",
                    "price": price, "retail": retail, "discount_pct": disc, "purchase": purchase,
                })
            score = len(items) * 10 + len(cols)
            if items and (best is None or score > best["score"]):
                best = {"score": score, "sheet": ws.title, "header_row": hi + 1, "items": items,
                        "columns": {k: str(r[i] or "") for k, i in cols.items()}}
            break  # заголовок на цьому аркуші знайдено
    wb.close()
    if not best:
        # запасний варіант — розбір документів 1С з «Проєкту з Excel» (ширший пошук колонок і розділів)
        try:
            from order_import import parse_1c_xlsx
            parsed = parse_1c_xlsx(data)
        except Exception:
            parsed = None
        if parsed and parsed[0]:
            return _from_order(parsed[0], parsed[1], "Excel 1С")
        preview = _preview_rows(data)
        return {"ok": False, "message": "Не знайдено таблицю з колонками «Назва» та «Кількість»/«Ціна»."
                + (f"\nОсь що видно на початку файлу:\n{preview}" if preview else " Файл порожній або без тексту.")}
    customer = "" if set(customer) <= set("_ ") else customer
    return {"ok": True, "customer": customer, **{k: best[k] for k in ("sheet", "header_row", "items", "columns")}}
