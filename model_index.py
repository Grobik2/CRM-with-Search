"""Candidate index for exact model codes. The existing matcher remains authoritative."""

import re

SEPARATORS = re.compile(r"[\s‐‑–—-]+")


def compact(value):
    return SEPARATORS.sub("", str(value or "")).lower()


def prepare(conn):
    # Call only after SQLite's trigram support was established. A dirty index
    # must never exclude new rows, even for imports outside the sync engine.
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS model_codes USING fts5(code,tokenize='trigram case_sensitive 1')"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS model_dirty(id INTEGER PRIMARY KEY)")
    for action in ("INSERT", "DELETE", "UPDATE"):
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS models_{action}
            AFTER {action} ON products BEGIN
            INSERT OR IGNORE INTO model_dirty(id) VALUES(1); END""")
    if (
        conn.execute("SELECT 1 FROM model_dirty").fetchone()
        or conn.execute(
            "SELECT (SELECT count(*) FROM model_codes)<>(SELECT count(*) FROM products)"
        ).fetchone()[0]
    ):
        rebuild(conn)
    conn.commit()


def rebuild(conn):
    conn.execute("DELETE FROM model_codes")
    rows = conn.execute("SELECT id,sku,name FROM products")
    conn.executemany(
        "INSERT INTO model_codes(rowid,code) VALUES(?,?)",
        ((pid, compact(sku) + " " + compact(name)) for pid, sku, name in rows),
    )
    conn.execute("DELETE FROM model_dirty")


def find(conn, model, suffix, values, query, limit, indexed):
    pattern = re.compile(
        r"(?<![a-z0-9])" + r"[\s‐‑–—-]*".join(model) + r"(?![a-z0-9])", re.I | re.ASCII
    )
    conn.create_function(
        "MODEL_MATCH",
        1,
        lambda value: bool(pattern.search(str(value or "").replace("\u00a0", " "))),
    )
    # Keep the dirty check and product lookup on the same database snapshot.
    if indexed and not conn.in_transaction:
        conn.execute("BEGIN")
    candidates = ""
    args = []
    if indexed and not conn.execute("SELECT 1 FROM model_dirty").fetchone():
        candidates = (
            "id IN (SELECT rowid FROM model_codes WHERE model_codes MATCH ?) AND "
        )
        args.append('"' + model.lower() + '"')
    return conn.execute(
        "SELECT sku,name,site_name,price,in_stock,url,characteristics,category "
        "FROM products WHERE "
        + candidates
        + "(MODEL_MATCH(sku) OR MODEL_MATCH(name))"
        + suffix
        + " ORDER BY (PYLOWER(sku)=?) DESC, price, id LIMIT ?",
        (*args, *values, query.lower(), limit),
    ).fetchall()
