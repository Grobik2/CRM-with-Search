"""Candidate index for exact model codes. The existing matcher remains authoritative."""

import re

SEPARATORS = re.compile(r"[\s‐‑‒–—−_-]+")
INVISIBLE = str.maketrans("", "", "\u200b\u2060\ufeff\u00ad")
LOOKALIKES = str.maketrans("авсенікомртух", "abcehikomptyx")
PREFIX = "Модель виробника: "


def normalize(value):
    return SEPARATORS.sub(
        " ", str(value or "").translate(INVISIBLE).lower().translate(LOOKALIKES)
    )


def compact(value):
    return normalize(value).replace(" ", "")


def model_field(chars):
    # Only the structured field, never free text such as compatibility lists.
    return (
        chars[len(PREFIX) :].partition(";")[0]
        if isinstance(chars, str) and chars.startswith(PREFIX)
        else ""
    )


def with_models(chars, sku, codes):
    extra = dict.fromkeys(
        str(code).strip()
        for code in codes
        if isinstance(code, (str, int))
        and str(code).strip()
        and str(code).strip() != sku
    )
    if not extra:
        return chars
    return (
        PREFIX + " / ".join(extra).replace(";", "/") + ("; " + chars if chars else "")
    )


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
    conn.execute(
        "CREATE TABLE IF NOT EXISTS model_version(version INTEGER PRIMARY KEY)"
    )
    if (
        not conn.execute("SELECT 1 FROM model_version WHERE version=2").fetchone()
        or conn.execute("SELECT 1 FROM model_dirty").fetchone()
        or conn.execute(
            "SELECT (SELECT count(*) FROM model_codes)<>(SELECT count(*) FROM products)"
        ).fetchone()[0]
    ):
        rebuild(conn)
    conn.commit()


def rebuild(conn):
    conn.execute("DELETE FROM model_codes")
    rows = conn.execute("SELECT id,sku,name,characteristics FROM products")
    conn.executemany(
        "INSERT INTO model_codes(rowid,code) VALUES(?,?)",
        (
            (
                pid,
                compact(sku) + " " + compact(name) + " " + compact(model_field(chars)),
            )
            for pid, sku, name, chars in rows
        ),
    )
    conn.execute("DELETE FROM model_dirty")
    conn.execute("DELETE FROM model_version")
    conn.execute("INSERT INTO model_version VALUES(2)")


def pattern_for(model):
    return re.compile(
        r"(?<![a-z0-9])" + r" *".join(model) + r"(?![a-z0-9])", re.I | re.ASCII
    )


def comparison_groups(query, offers):
    """Group before pagination. Never infer identity from fuzzy name matches."""
    import catalog_search

    def code(value):
        value = compact(value)
        if 5 <= len(value) <= 64 and value.isascii() and value.isalnum() and not value.isalpha() and not value.isdigit():
            return value

    model = code(query)
    pattern = pattern_for(model) if model else None
    groups = {}
    for i, offer in enumerate(offers):
        key = code(offer["sku"])
        if pattern and any(pattern.search(normalize(field)) for field in
                           (offer["sku"], offer["name"], model_field(offer["chars"]))):
            key = model
        offer["available"] = catalog_search._in_stock(offer["stock"])
        offer["model"] = key.upper() if key else ""
        groups.setdefault(key or i, []).append(offer)
    for group in groups.values():
        group.sort(key=lambda x: (not (x["available"] and x["price"] > 0), x["price"] <= 0, x["price"]))
        lowest = group[0]["price"]
        for offer in group:
            offer["best"] = bool(len(group)>1 and offer["available"] and lowest>0 and offer["price"]==lowest)
    return list(groups.values())


def find(conn, model, suffix, values, query, limit, indexed):
    pattern = pattern_for(model)
    conn.create_function(
        "MODEL_MATCH",
        1,
        lambda value: bool(pattern.search(normalize(value))),
    )
    conn.create_function("MODEL_FIELD", 1, model_field)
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
        + "(MODEL_MATCH(sku) OR MODEL_MATCH(name) OR MODEL_MATCH(MODEL_FIELD(characteristics)))"
        + suffix
        + " ORDER BY (PYLOWER(sku)=?) DESC, price, id LIMIT ?",
        (*args, *values, query.lower(), limit),
    ).fetchall()
