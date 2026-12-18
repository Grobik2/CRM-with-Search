"""
Шаблони комерційних пропозицій під конкретних замовників.

Шаблон = замовник + набір товарів (з номенклатури 1С) з кількістю, вхідною (закупівельною)
та роздрібною ціною, знижкою/націнкою + вигляд КП в Excel (шапка, текст, умови, підпис, логотип).
Зберігається в окремій базі templates.db. Редагує лише адміністратор CRM.
"""
from __future__ import annotations

import os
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
