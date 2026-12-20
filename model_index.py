"""Candidate index for exact model codes. The existing matcher remains authoritative."""

import re
from decimal import Decimal, ROUND_HALF_UP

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


def model_code(value):
    value = compact(value)
    if (5 <= len(value) <= 64 and value.isascii() and value.isalnum()
            and not value.isalpha() and not value.isdigit()):
        return value


RELATED = re.compile(
    r"\b(?:для|for|compatible(?: with)?|сумісн\w*(?: з| із)?|replacement(?: for)?)\s*[:(\[]?\s*$",
    re.I,
)


def identifier_matcher(model):
    """Use the same identity rule for ranking candidates and comparing their prices."""
    pattern = re.compile(r"(?<![a-z0-9])" + r"[\s_‐‑‒–—−-]*".join(model)
                         + r"(?![a-z0-9]|[_‐‑‒–—−-][a-z0-9])", re.I | re.ASCII)

    def matches(sku, name, chars):
        if compact(sku) == model:
            return True
        # with_models stores independent aliases with spaces around the slash.
        field = model_field(chars)
        if field and any(compact(alias) == model for alias in field.split(" / ")):
            return True
        title = str(name or "").translate(INVISIBLE)
        hit = pattern.search(title.lower().translate(LOOKALIKES))
        return bool(hit and not RELATED.search(SEPARATORS.sub(" ", title[:hit.start()])))

    return matches


def comparison_groups(query, offers):
    """Group before pagination. Never infer identity from fuzzy name matches."""
    import catalog_search

    model = model_code(query)
    matches = identifier_matcher(model) if model else None
    groups = {}
    for i, offer in enumerate(offers):
        key = model_code(offer["sku"])
        if matches and matches(offer["sku"], offer["name"], offer["chars"]):
            key = model
        offer["stock_state"] = catalog_search.stock_state(offer["stock"])
        offer["available"] = offer["stock_state"] in ("available", "low")
        offer["price_cents"] = int((Decimal(str(offer["price"])) * 100).quantize(
            Decimal(1), rounding=ROUND_HALF_UP)) if offer["price"] > 0 else 0
        offer["model"] = key.upper() if key else ""
        groups.setdefault(key or i, []).append(offer)
    for group in groups.values():
        group.sort(key=lambda x: (not x["available"], not x["price_cents"], x["price_cents"]))
        lowest = group[0]["price_cents"]
        for offer in group:
            eligible = len(group) > 1 and offer["available"] and offer["price_cents"] > 0
            offer["delta_cents"] = offer["price_cents"] - lowest if eligible else None
            offer["best"] = offer["delta_cents"] == 0
    return list(groups.values())


def find(conn, model, suffix, values, query, limit, indexed):
    pattern = pattern_for(model)
    conn.create_function("SAME_MODEL", 3, identifier_matcher(model))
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
        + " ORDER BY (PYLOWER(sku)=?) DESC, SAME_MODEL(sku,name,characteristics) DESC, price, id LIMIT ?",
        (*args, *values, query.lower(), limit),
    ).fetchall()
