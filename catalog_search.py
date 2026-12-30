"""
Швидкий і «розумний» пошук по каталогу постачальників.

- Повнотекстовий індекс SQLite FTS5 (trigram) по назві + артикулу в нижньому регістрі:
  пошук кандидатів займає мілісекунди замість ~0,4 с на запит.
- Розуміє синоніми (ДБЖ = UPS), одиниці (4мп = 4 MP, 5 квт = 5 kW), моделі з іншим суфіксом
  (DS-2CD1043G2-I → DS-2CD1043G2-LIUF), числа в запиті (8 каналів, 27").
- Якщо якогось слова немає в назвах, не повертає порожньо, а показує найближче (м'якший пошук).
- Аксесуари (батарея до ДБЖ, кронштейн для камери) опускаються нижче, коли шукають сам товар.
"""
from __future__ import annotations

import re
from contextlib import contextmanager, nullcontext
from functools import lru_cache
import sqlite3
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

INDEX_TABLE = "search_idx"

STOP = {
    "на", "для", "з", "із", "зі", "і", "й", "та", "в", "у", "під", "над", "по", "від", "до", "або", "чи",
    "the", "for", "with", "and", "or", "of",
    "купити", "ціна", "ціною", "недорого", "дешево", "дешевий", "недорогий", "якийсь", "якась", "якесь", "щось",
    "потрібен", "потрібна", "потрібно", "треба", "хочу", "шт", "штук", "грн", "гривень",
}

# корінь → варіанти (будь-який з них зараховується як збіг)
SYNONYMS: Dict[str, List[str]] = {
    "дбж": ["дбж", "ups", "безперебійн", "бесперебойн"],
    "ups": ["ups", "дбж", "безперебійн"],
    "безперебійн": ["безперебійн", "дбж", "ups"],
    "реєстратор": ["реєстратор", "регистратор", "nvr", "dvr", "xvr"],
    "регистратор": ["регистратор", "реєстратор", "nvr", "dvr", "xvr"],
    "nvr": ["nvr", "реєстратор"],
    "вулиц": ["вуличн", "зовнішн", "outdoor", "уличн"],
    "вуличн": ["вуличн", "зовнішн", "outdoor", "уличн"],
    "зовнішн": ["зовнішн", "вуличн", "outdoor"],
    "двір": ["вуличн", "зовнішн", "outdoor"],
    "двор": ["вуличн", "зовнішн", "outdoor"],
    "приміщен": ["внутрішн", "indoor", "купольн"],
    "внутрішн": ["внутрішн", "indoor"],
    "комутатор": ["комутатор", "коммутатор", "switch"],
    "світч": ["комутатор", "switch"],
    "свіч": ["комутатор", "switch"],
    "switch": ["switch", "комутатор"],
    "роутер": ["роутер", "маршрутизатор", "router"],
    "маршрутизатор": ["маршрутизатор", "роутер", "router"],
    "ноутбук": ["ноутбук", "laptop", "notebook"],
    "акумулятор": ["акумулятор", "акб", "батаре", "battery"],
    "акб": ["акб", "акумулятор", "батаре"],
    "камер": ["камер", "camera"],
    "відеокамер": ["відеокамер", "камер", "camera"],
    "інвертор": ["інвертор", "инвертор", "inverter"],
    "кабел": ["кабел", "cable"],
    "кабель": ["кабел", "cable"],
    "вита": ["utp", "ftp", "вита"],
    "монітор": ["монітор", "монитор", "monitor"],
    "мишк": ["миш", "mouse"],
    "миш": ["миш", "mouse"],
    "клавіатур": ["клавіатур", "keyboard"],
    "принтер": ["принтер", "printer", "бфп", "мфу"],
    "бфп": ["бфп", "мфу", "принтер"],
    "мфу": ["мфу", "бфп", "принтер"],
    "точк": ["точк", "access point"],
    "wi-fi": ["wi-fi", "wifi", "бездротов"],
    "wifi": ["wi-fi", "wifi", "бездротов"],
    "стабілізатор": ["стабілізатор", "стабилизатор"],
    "генератор": ["генератор", "generator"],
    "щит": ["щит", "бокс", "шаф"],
    "шаф": ["шаф", "rack", "стійк"],
    "стійк": ["стійк", "rack", "шаф"],
    "панел": ["панел", "panel"],
    "диск": ["диск", "hdd", "ssd", "накопичувач"],
    "жорстк": ["жорстк", "hdd"],
    "відеокарт": ["відеокарт", "видеокарт", "geforce", "radeon"],
}

# одиниці: (регулярка числа+одиниці, як записати варіанти)
UNIT_RULES: List[Tuple[re.Pattern, Sequence[str]]] = [
    (re.compile(r"^(\d+(?:[.,]\d+)?)\s*(мп|mp|мпікс|mpx|мегапікс\w*)$"), ("{n}мп", "{n} мп", "{n}mp", "{n} mp", "{n}mpx")),
    (re.compile(r"^(\d+(?:[.,]\d+)?)\s*(квт|kw|кв)$"), ("{n}квт", "{n} квт", "{n}kw", "{n} kw", "{n}кв")),
    (re.compile(r"^(\d+(?:[.,]\d+)?)\s*(вт|w)$"), ("{n}вт", "{n} вт", "{n}w", "{n} w")),
    (re.compile(r"^(\d+(?:[.,]\d+)?)\s*(ва|va|ква|kva)$"), ("{n}va", "{n} va", "{n}ва", "{n} ва", "{n}kva", "{n} kva", "{n}ква")),
    (re.compile(r"^(\d+(?:[.,]\d+)?)\s*(тб|tb)$"), ("{n}tb", "{n} tb", "{n}тб", "{n} тб")),
    (re.compile(r"^(\d+(?:[.,]\d+)?)\s*(гб|gb)$"), ("{n}gb", "{n} gb", "{n}гб", "{n} гб")),
    (re.compile(r"^(\d+(?:[.,]\d+)?)\s*(аг|ah|агод)$"), ("{n}ah", "{n} ah", "{n}аг", "{n} аг", "{n}а*г")),
    (re.compile(r"^(\d+(?:[.,]\d+)?)\s*(в|v)$"), ("{n}v", "{n} v", "{n}в", "{n} в")),
    (re.compile(r"^(\d+)\s*(м|m|метр\w*)$"), ("{n}м", "{n} м", "{n}m", "{n} m")),
    (re.compile(r"^(\d+)\s*(u|ю)$"), ("{n}u", "{n} u")),
    (re.compile(r"^(\d+)\s*(порт\w*|port\w*|p)$"), ("{n}-порт", "{n} порт", "{n}port", "{n}-port", "{n}p", "{n}xge", "{n}ge")),
    (re.compile(r"^(\d+)\s*(канал\w*|ch|кан)$"), ("{n}-канал", "{n} канал", "{n}ch", "{n}-ch", "{n} ch")),
    (re.compile(r"^(\d+)\s*(дюйм\w*|\"|”|inch)$"), ('{n}"', "{n} дюйм", "{n}”", "{n}''")),
]
UNIT_WORDS = {"мп", "mp", "мпікс", "mpx", "квт", "kw", "вт", "w", "ва", "va", "ква", "kva", "тб", "tb", "гб", "gb",
              "аг", "ah", "в", "v", "м", "m", "u", "порт", "порти", "портів", "портами", "port", "ports",
              "канал", "канали", "каналів", "канальний", "ch", "дюйм", "дюйми", "дюймів", "inch", "метр", "метрів"}

# головне слово запиту → назва має з нього починатися (камера, а не «кронштейн для камери»)
CATEGORY_HEADS = {
    "камер": ("камер", "відеокамер", "ip-камер", "ip камер", "відеокамера"),
    "реєстратор": ("реєстратор", "відеореєстратор", "nvr", "dvr", "xvr", "мережевий відеореєстратор", "гібридний"),
    "дбж": ("дбж", "джерело безперебійн", "ups", "безперебійн"),
    "ups": ("дбж", "джерело безперебійн", "ups"),
    "інвертор": ("інвертор", "гібридний інвертор", "сонячний інвертор", "мережевий інвертор"),
    "комутатор": ("комутатор", "некерований", "керований", "poe комутатор", "switch"),
    "роутер": ("роутер", "маршрутизатор", "wi-fi роутер", "4g роутер"),
    "ноутбук": ("ноутбук",),
    "монітор": ("монітор",),
    "акумулятор": ("акумулятор", "акумуляторна батарея", "батарея акумуляторна"),
    "кабел": ("кабель", "кабел"),
    "стабілізатор": ("стабілізатор",),
    "відеокарт": ("відеокарт",),
    "принтер": ("принтер", "бфп", "мфу"),
}
ACCESSORY_PREFIX = (
    "батарея до", "батарея для", "акумулятор до", "акумулятор для", "кронштейн", "кріплення", "тримач", "чохол", "сумка",
    "рюкзак", "кабель для", "кабель до", "блок живлення до", "блок живлення для", "адаптер для", "адаптер до", "перехідник",
    "розгалужувач", "бокс для", "монтажна коробка", "кожух", "підставка", "захисне скло", "плівка", "зарядний пристрій для",
    "запобіжник", "плата", "модуль для", "вентилятор для", "кулер для", "матриця", "клавіатура до", "клавіатура для",
)
ACCESSORY_WORDS = ("кронштейн", "кріплен", "тримач", "чохол", "сумк", "батарея до", "акумулятор до", "блок живлення",
                   "адаптер", "перехідник", "бокс", "коробк", "кабель", "підставк", "запчаст")

_WORD_SUFFIXES = ("ями", "ами", "ові", "еві", "ів", "їв", "ей", "ою", "ею", "ию", "ію", "ах", "ях", "ам", "ям",
                  "ого", "ому", "ими", "іми", "ій", "ий", "ая", "яя", "ое", "ее", "а", "я", "у", "ю", "і", "и",
                  "е", "о", "ь", "ий")


def _stem(w: str) -> str:
    for suf in sorted(_WORD_SUFFIXES, key=len, reverse=True):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)]
    return w


def _is_model(tok: str) -> bool:
    return len(tok) >= 4 and bool(re.search(r"\d", tok)) and bool(re.search(r"[a-zа-я]", tok)) and not _unit_variants(tok)


def _unit_variants(tok: str) -> Optional[List[str]]:
    for rx, fmts in UNIT_RULES:
        m = rx.match(tok)
        if m:
            n = m.group(1).replace(",", ".")
            return list(dict.fromkeys(f.format(n=n) for f in fmts))
    return None


def _model_variants(tok: str) -> List[str]:
    out = [tok]
    parts = re.split(r"([-/.])", tok)
    # DS-2CD1043G2-I → DS-2CD1043G2 ; NVR4108HS-4KS3 → NVR4108HS
    while len(parts) > 2:
        parts = parts[:-2]
        cand = "".join(parts)
        if len(cand) >= 6 and re.search(r"\d", cand):
            out.append(cand)
    # без дефісів: ds2cd1043g2
    flat = tok.replace("-", "")
    if flat != tok and len(flat) >= 5:
        out.append(flat)
    return list(dict.fromkeys(out))


class Query:
    """Розібраний запит: групи (кожна — список варіантів; збіг будь-якого = збіг групи) і числа."""

    def __init__(self, text: str):
        self.text = text
        low = text.lower().replace("ё", "е")
        low = re.sub(r"[«»\"'`’()\[\]{},;:!?|]", " ", low)
        # склеїти число з одиницею: «4 мп» → «4мп», «8 каналів» → «8каналів»
        low = re.sub(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s+(%s)\b" % "|".join(sorted(map(re.escape, UNIT_WORDS), key=len, reverse=True)),
                     r"\1\2", low)
        raw = [t.strip(".-/") for t in low.split()]
        self.groups: List[List[str]] = []   # для індексу (кожен варіант ≥ 3 символи)
        self.labels: List[str] = []         # що шукали (для відладки)
        self.numbers: List[str] = []        # «8», «27» — для підняття точних збігів
        self.unit_groups: List[List[str]] = []
        self.unit_res: List[re.Pattern] = []  # «5квт», але не «15квт»
        self.models: List[str] = []
        self.head: Optional[str] = None     # головне слово (камера, ДБЖ…)
        for t in raw:
            if not t or t in STOP:
                continue
            uv = _unit_variants(t)
            if uv:
                self.unit_groups.append(uv)
                self.unit_res.append(re.compile("|".join(r"(?<![\d.,])" + re.escape(v) for v in uv)))
                self.numbers.append(re.match(r"\d+(?:[.,]\d+)?", t).group(0))
                self.groups.append([v for v in uv if len(v) >= 3] or uv)
                self.labels.append(t)
                continue
            if re.fullmatch(r"\d+(?:[.,]\d+)?", t):
                self.numbers.append(t)
                if len(t) >= 3:
                    self.groups.append([t])
                    self.labels.append(t)
                continue
            if _is_model(t):
                self.models.append(t)
                self.groups.append(_model_variants(t))
                self.labels.append(t)
                continue
            if len(t) < 2:
                continue
            st = _stem(t)
            syn = SYNONYMS.get(st) or SYNONYMS.get(t)
            variants = list(dict.fromkeys((syn or []) + [st]))
            variants = [v for v in variants if len(v) >= 3] or [t]
            if self.head is None:
                for key in CATEGORY_HEADS:
                    if st.startswith(key) or key.startswith(st) and len(st) >= 3:
                        self.head = key
                        break
            self.groups.append(variants)
            self.labels.append(t)
        self.wants_accessory = any(w in low for w in ACCESSORY_WORDS) and not (self.head == "кабел")

    def match_expr(self, groups: Iterable[List[str]]) -> str:
        parts = []
        for g in groups:
            alts = [v for v in g if len(v) >= 3]
            if not alts:
                continue
            parts.append("(" + " OR ".join('"%s"' % v.replace('"', '""') for v in alts) + ")")
        return " AND ".join(parts)


# ---------------- індекс ----------------

def ensure_index(conn: sqlite3.Connection) -> bool:
    """Створити індекс, якщо його немає. False — якщо FTS5 недоступний у цій збірці SQLite."""
    try:
        conn.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS {INDEX_TABLE} USING fts5(txt, tokenize='trigram case_sensitive 1')")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sku_nocase ON products(sku COLLATE NOCASE)")
        # ASCII-only SKUs cannot match a non-ASCII lower-case query.
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sku_unicode ON products(id) WHERE sku GLOB '*[^ -~]*'")
        conn.commit()
        return True
    except sqlite3.OperationalError:
        return False


def index_is_stale(conn: sqlite3.Connection) -> bool:
    try:
        n_idx = conn.execute(f"SELECT count(*) FROM {INDEX_TABLE}").fetchone()[0]
        n = conn.execute("SELECT count(*) FROM products").fetchone()[0]
        return n_idx != n
    except sqlite3.OperationalError:
        return True


def rebuild_index(conn: sqlite3.Connection, *, atomic=False) -> int:
    if not atomic and not ensure_index(conn):
        return 0
    conn.execute(f"DELETE FROM {INDEX_TABLE}")
    cur = conn.execute("SELECT id, IFNULL(name,''), IFNULL(sku,''), IFNULL(category,'') FROM products")
    batch = []
    n = 0
    for pid, name, sku, cat in cur:
        batch.append((pid, f"{name} {sku}".lower().replace("ё", "е")))
        if len(batch) >= 20000:
            conn.executemany(f"INSERT INTO {INDEX_TABLE}(rowid, txt) VALUES(?,?)", batch)
            n += len(batch)
            batch = []
    if batch:
        conn.executemany(f"INSERT INTO {INDEX_TABLE}(rowid, txt) VALUES(?,?)", batch)
        n += len(batch)
    if not atomic:
        conn.commit()
    return n


# ---------------- пошук ----------------

RANK_COLS = "id, sku, name, site_name, price, in_stock, category"


def _fetch(conn, ids: List[int], columns: str):
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        marks = ",".join("?" * len(chunk))
        yield from conn.execute(f"SELECT {columns} FROM products WHERE id IN ({marks})", chunk)


def stock_state(stock):
    """One classification for filters, comparison and labels."""
    sl = str(stock if stock is not None else "").strip().lower()
    if (re.search(r"\(\s*0\s*шт|^0(?:\s*шт\.?)?$|\bнема\b", sl)
            or any(word in sl for word in ("немає", "відсутн", "not available", "unavailable",
                                           "out of stock", "нет в наличии", "закінчився"))):
        return "out"
    if sl.startswith("закінчується") or "менше 5" in sl:
        return "low"
    if sl in ("10+", "50+", "available", "in stock") or sl.startswith(("в наявності", "у наявності")):
        return "available"
    return "unknown"


def _in_stock(stock: str) -> bool:
    return stock_state(stock) in ("available", "low")


def search(conn: sqlite3.Connection, text: str, limit: int = 10, price_min: float = 0, price_max: float = 0,
           site: Optional[str] = None, in_stock_only: bool = False, soft: bool = False,
           cat_frags: Sequence[str] = (), negative: Sequence[str] = (), stock_filter: str = "") -> List[tuple]:
    text = (text or "").strip()
    if not text:
        return []
    q = Query(text)

    # 1) точний артикул
    exact = conn.execute(f"SELECT {RANK_COLS} FROM products WHERE sku = ? COLLATE NOCASE LIMIT ?",
                         (text, max(limit, 20))).fetchall()

    groups = [g for g in q.groups if any(len(v) >= 3 for v in g)]
    cand: Dict[int, int] = {}  # id → скільки груп не збіглося (0 = усі)
    cap = 4000
    if groups:
        expr = q.match_expr(groups)
        for (rid,) in conn.execute(f"SELECT rowid FROM {INDEX_TABLE} WHERE {INDEX_TABLE} MATCH ? LIMIT ?", (expr, cap)):
            cand[rid] = 0
        # 2) м'якший пошук: без однієї з груп (якщо строгий дав мало)
        if (len(cand) < max(limit, 10) or soft) and len(groups) > 1:
            for i in range(len(groups)):
                rest = groups[:i] + groups[i + 1:]
                for (rid,) in conn.execute(f"SELECT rowid FROM {INDEX_TABLE} WHERE {INDEX_TABLE} MATCH ? LIMIT ?",
                                           (q.match_expr(rest), cap // 2)):
                    cand.setdefault(rid, 1)
        # 3) зовсім м'який: будь-яка «важлива» група (модель або головне слово)
        if not cand and (soft or len(groups) > 2):
            keep = [g for g, lbl in zip(q.groups, q.labels) if lbl in q.models] or groups[:1]
            for (rid,) in conn.execute(f"SELECT rowid FROM {INDEX_TABLE} WHERE {INDEX_TABLE} MATCH ? LIMIT ?",
                                       (q.match_expr(keep), cap // 2)):
                cand.setdefault(rid, 2)
    if not (cand or exact):
        return []

    def candidates():
        yield from _fetch(conn, list(cand), RANK_COLS)
        yield from (r for r in exact if r[0] not in cand)

    site_f = (site or "").strip().lower()
    num_res = [re.compile(r"(?<![\d.,])%s(?![\d.,])" % re.escape(n)) for n in q.numbers]
    heads = CATEGORY_HEADS.get(q.head or "", ())
    # Cache only repeated availability labels inside this single request.
    classify = lru_cache(maxsize=128)(stock_state)
    unit_set = {id(g) for g in q.unit_groups}
    terms = [g for g in q.groups if id(g) not in unit_set]
    models = [(m, _model_variants(m)[1:]) for m in q.models]
    text_low = text.lower()
    scored = []
    for pid, sku, name, site_name, price, stock, category in candidates():
        price = price or 0
        if site_f and site_f not in (site_name or "").lower():
            continue
        if stock_filter and classify(stock) != stock_filter:
            continue
        if in_stock_only and classify(stock) not in ("available", "low"):
            continue
        if price_min and price < price_min:
            continue
        if price_max and price > price_max:
            continue

        name_low = (name or "").lower().replace("ё", "е")
        sku_low = (sku or "").lower()
        txt = f"{name_low} {sku_low}"
        cat_low = (category or "").lower() if cat_frags else ""
        score = 0.0
        matched = 0
        for g in terms:
            if any(v in txt for v in g):
                score += 12
                matched += 1
        for rx in q.unit_res:  # одиниці — з межею числа: «5 квт» ≠ «15 квт»
            if rx.search(txt):
                score += 20
                matched += 1
        missing = len(q.groups) - matched
        score -= 25 * missing
        for rx in num_res:
            if rx.search(name_low):
                score += 9
        for m, variants in models:
            if m in txt:
                score += 40
            elif any(v in txt for v in variants):
                score += 22
        if sku and sku_low == text_low:
            score += 100
        if heads:
            if name_low.startswith(heads):
                score += 22
            elif any(h in name_low[:40] for h in heads):
                score += 8
        if cat_frags and any(c in cat_low for c in cat_frags):
            score += 15
        if not q.wants_accessory:
            if name_low.startswith(ACCESSORY_PREFIX):
                score -= 35
            if negative and any(n in name_low for n in negative):
                score -= 30
        if classify(stock) in ("available", "low"):
            score += 6
        if price <= 0:
            score -= 50
        scored.append((-score, price if price > 0 else 1e12, pid))

    # Keep the stable order of ties. Fetch long descriptions only for winners.
    scored.sort(key=lambda x: x[:2])
    ids = [pid for _, _, pid in scored[:limit]]
    selected = {r[0]: r[1:] for r in _fetch(
        conn, ids, "id, sku, name, site_name, price, in_stock, url, characteristics")}
    return [selected[pid] for pid in ids]

@contextmanager
def batch_lookup(engine, **filters):
    """Cache hits and misses only within one document or pasted list."""
    session = (engine.search_session() if hasattr(type(engine), "search_session")
               else nullcontext(engine.search_product))
    with session as search_product:
        @lru_cache(maxsize=400)
        def lookup(query):
            return tuple(search_product(query, limit=5, **filters) or ())

        try:
            yield lookup
        finally:
            lookup.cache_clear()
