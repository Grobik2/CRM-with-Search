"""
Зв'язок CRM з BAS (1С) через стандартний інтерфейс OData.

Що робить:
  * читає з 1С довідники «Номенклатура» та «Контрагенти» (лише читання, в 1С нічого не пише);
  * зберігає їх у окремій базі onec.db (вона НЕ очищається при оновленні прайсів);
  * зіставляє товари з прайсів з номенклатурою 1С (прив'язка → артикул → назва),
    щоб у 1С не створювались дублікати;
  * шукає покупців/постачальників серед контрагентів 1С (назва, код, ЄДРПОУ/ІПН).

Налаштування — у .env (див. .env.example, блок ONEC_*).
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime
from urllib.parse import quote

import httpx
from crm import partner_index

logger = logging.getLogger(__name__)

_lock = threading.Lock()

SKU_PATTERNS = ["артикул", "sku"]
EDRPOU_PATTERNS = ["єдрпоу", "едрпоу", "окпо", "edrpou"]
IPN_PATTERNS = ["іпн", "ипн", "инн", "ipn"]


# ---------------------------------------------------------------- налаштування
def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, default) or default).strip()


def settings() -> dict:
    return {
        "url": _env("ONEC_ODATA_URL").rstrip("/"),
        "user": _env("ONEC_USER"),
        "password": os.getenv("ONEC_PASSWORD", ""),
        "verify_ssl": _env("ONEC_VERIFY_SSL", "1") != "0",
        "items_entity": _env("ONEC_ENTITY_ITEMS", "Catalog_Номенклатура"),
        "partners_entity": _env("ONEC_ENTITY_PARTNERS", "Catalog_Контрагенти"),
        "field_sku": _env("ONEC_FIELD_SKU"),
        "field_edrpou": _env("ONEC_FIELD_EDRPOU"),
        "field_ipn": _env("ONEC_FIELD_IPN"),
        "mock_file": _env("ONEC_MOCK_FILE"),
        "db_path": _env("ONEC_DB_PATH", "onec.db"),
        "page_size": int(_env("ONEC_PAGE_SIZE", "1000") or 1000),
    }


def configured() -> bool:
    """Є пряме підключення (OData) або тестові дані."""
    s = settings()
    return bool(s["url"] or s["mock_file"])


def has_data() -> bool:
    try:
        conn = connect()
        try:
            return bool(conn.execute(
                "SELECT (SELECT COUNT(*) FROM onec_items) + (SELECT COUNT(*) FROM onec_partners)").fetchone()[0])
        finally:
            conn.close()
    except Exception:
        return False


def enabled() -> bool:
    """Зіставлення працює: або є підключення, або довідники завантажені з файлу."""
    return configured() or has_data()


# ---------------------------------------------------------------- нормалізація
def norm_sku(s) -> str:
    return re.sub(r"[\s\-_./\\]+", "", str(s or "")).lower()


def norm_name(s) -> str:
    s = str(s or "").lower().replace("ё", "е")
    s = re.sub(r"[^\w]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def norm_code(s) -> str:
    return re.sub(r"\D+", "", str(s or ""))


# ---------------------------------------------------------------- база
SCHEMA = """
CREATE TABLE IF NOT EXISTS onec_items (
    ref_key   TEXT PRIMARY KEY,
    code      TEXT,
    name      TEXT,
    sku       TEXT,
    sku_norm  TEXT,
    name_norm TEXT,
    is_folder INTEGER DEFAULT 0,
    deleted   INTEGER DEFAULT 0,
    seen_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_onec_items_sku  ON onec_items(sku_norm);
CREATE INDEX IF NOT EXISTS idx_onec_items_name ON onec_items(name_norm);
CREATE INDEX IF NOT EXISTS idx_onec_items_code ON onec_items(code);

CREATE TABLE IF NOT EXISTS onec_item_rates (
    ref_key TEXT PRIMARY KEY,
    unit TEXT,
    rate REAL
);

CREATE TABLE IF NOT EXISTS onec_partners (
    ref_key   TEXT PRIMARY KEY,
    code      TEXT,
    name      TEXT,
    name_norm TEXT,
    edrpou    TEXT,
    ipn       TEXT,
    is_folder INTEGER DEFAULT 0,
    deleted   INTEGER DEFAULT 0,
    seen_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_onec_partners_name   ON onec_partners(name_norm);
CREATE INDEX IF NOT EXISTS idx_onec_partners_edrpou ON onec_partners(edrpou);

-- ручні прив'язки: «товар постачальника X з артикулом Y = товар 1С»
CREATE TABLE IF NOT EXISTS onec_links (
    supplier   TEXT NOT NULL,
    sku_norm   TEXT NOT NULL,
    ref_key    TEXT NOT NULL,
    created_at TEXT,
    PRIMARY KEY (supplier, sku_norm)
);

CREATE TABLE IF NOT EXISTS onec_meta (key TEXT PRIMARY KEY, value TEXT);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(settings()["db_path"], timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if "details" not in {r[1] for r in conn.execute("PRAGMA table_info(onec_partners)")}:
        conn.execute("ALTER TABLE onec_partners ADD COLUMN details TEXT")
    return conn


def _details_from_odata(r: dict) -> dict:
    """Усі «людські» поля контрагента з OData: без службових ключів і посилань."""
    out = {}
    for k, v in r.items():
        if k.startswith(("odata", "@")) or k.endswith("_Key") or k in ("Ref_Key", "DataVersion", "Predefined", "PredefinedDataName"):
            continue
        if isinstance(v, bool) or v in (None, "", 0) or isinstance(v, (dict, list)):
            continue
        sv = str(v).strip()
        if sv and len(sv) <= 500 and sv != "00000000-0000-0000-0000-000000000000" and not sv.startswith("0001-01-01"):
            out[k] = sv
    return out


def _save_details(conn, pairs):
    conn.executemany("UPDATE onec_partners SET details = ? WHERE ref_key = ?",
                     [(json.dumps(d, ensure_ascii=False), ref) for ref, d in pairs if ref and d])


def _meta_set(conn, key, value):
    conn.execute(
        "INSERT INTO onec_meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value, ensure_ascii=False)),
    )


def _meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM onec_meta WHERE key = ?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except Exception:
        return default


# ---------------------------------------------------------------- читання з 1С
def _pick(row: dict, override: str, patterns: list[str]):
    if override:
        return row.get(override)
    for k, v in row.items():
        lk = k.lower()
        if lk.endswith("_key") or lk.endswith("_type"):
            continue
        if any(p in lk for p in patterns):
            return v
    return None


def _validate_page(entity, rows, seen):
    if not isinstance(rows, list):
        raise ValueError(f"1С не повернула список «{entity}»")
    for row in rows:
        key = row.get("Ref_Key") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"Немає Ref_Key у «{entity}»")
        if key in seen:
            raise ValueError(f"Повторний Ref_Key у «{entity}». Перевірте сторінки OData")
        seen.add(key)
    return rows


def fetch_all(entity: str, client: httpx.Client | None = None) -> list[dict]:
    """Усі записи сутності OData (з посторінковим читанням)."""
    s = settings()
    if s["mock_file"]:
        with open(s["mock_file"], encoding="utf-8") as f:
            return _validate_page(entity, json.load(f).get(entity), set())
    if not s["url"]:
        raise RuntimeError("Не задано ONEC_ODATA_URL у .env")

    own = client is None
    if own:
        client = httpx.Client(
            auth=(s["user"], s["password"]) if s["user"] else None,
            verify=s["verify_ssl"],
            timeout=httpx.Timeout(120.0, connect=20.0),
        )
    try:
        out, seen, size = [], set(), max(50, s["page_size"])
        expected = None
        more = False
        url = f"{s['url']}/{quote(entity)}"
        while True:
            r = client.get(url, params={"$format": "json", "$top": size, "$skip": len(out)})
            if r.status_code == 401:
                raise RuntimeError("1С відхилила логін/пароль (ONEC_USER / ONEC_PASSWORD)")
            if r.status_code == 404:
                raise RuntimeError(
                    f"Об'єкт «{entity}» не знайдено в OData. Перевірте назву в "
                    f"{s['url']}/$metadata і чи ввімкнено його в складі OData"
                )
            r.raise_for_status()
            payload = r.json()
            if not isinstance(payload, dict) or "error" in payload or "odata.error" in payload:
                raise ValueError(f"Помилка у відповіді 1С для «{entity}»")
            page = _validate_page(entity, payload.get("value"), seen)
            count = payload.get("@odata.count", payload.get("odata.count"))
            if count is not None:
                if expected is not None and int(count) != expected:
                    raise ValueError(f"Під час обміну змінився розмір «{entity}»")
                expected = int(count)
            out.extend(page)
            previous_more = more
            more = payload.get("@odata.nextLink") or payload.get("odata.nextLink")
            if (more or previous_more) and not page:
                raise ValueError(f"Порожня проміжна сторінка «{entity}»")
            if len(page) < size and not more:
                if expected is not None and len(out) != expected:
                    raise ValueError(f"Неповний довідник «{entity}»")
                return out
    finally:
        if own:
            client.close()


def _save_item_rates(conn, records):
    """Optional unit and client tariff from the same catalog snapshot."""
    def normalize(v):
        return re.sub(r"[ ._]", "", str(v).casefold())

    def unpack(record):
        fields = {normalize(k): v for k, v in record.items() if v is not None}
        unit = next((fields[k] for k in ("одиницявиміру", "одиниця", "одвим", "од", "единицаизмерения", "единица", "едизм", "unit") if k in fields), "")
        rate = next((fields[k] for k in ("тариф", "розцінка", "цінапослуги", "цінапродажу", "роздрібнаціна", "розничнаяцена", "цінагрн", "ціна", "цена", "price") if k in fields), "")
        raw = re.sub(r"\s+|грн\.?$|₴$", "", str(rate).strip(), flags=re.I).replace(",", ".")
        price = float(raw) if re.fullmatch(r"\d{1,10}(?:\.\d+)?", raw) else None
        return record["Ref_Key"], unit.strip()[:32] if isinstance(unit, str) else "", price

    conn.executemany("INSERT OR REPLACE INTO onec_item_rates(ref_key,unit,rate) VALUES(?,?,?)",
                     (unpack(r) for r in records if r.get("Ref_Key")))


def _item_row(r: dict, s: dict, now: str) -> tuple:
    sku = _pick(r, s["field_sku"], SKU_PATTERNS) or ""
    name = r.get("Description") or ""
    return (
        r.get("Ref_Key"), str(r.get("Code") or "").strip(), name, str(sku).strip(),
        norm_sku(sku), norm_name(name), int(bool(r.get("IsFolder"))),
        int(bool(r.get("DeletionMark"))), now,
    )


def _partner_row(r: dict, s: dict, now: str) -> tuple:
    name = r.get("Description") or ""
    return (
        r.get("Ref_Key"), str(r.get("Code") or "").strip(), name, norm_name(name),
        norm_code(_pick(r, s["field_edrpou"], EDRPOU_PATTERNS)),
        norm_code(_pick(r, s["field_ipn"], IPN_PATTERNS)),
        int(bool(r.get("IsFolder"))), int(bool(r.get("DeletionMark"))), now,
    )


def sync(client: httpx.Client | None = None) -> dict:
    """Повне оновлення довідників з 1С. Повертає підсумок для інтерфейсу."""
    if not _lock.acquire(blocking=False):
        return {"ok": False, "message": "Синхронізація з 1С уже виконується"}
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        s = settings()
        items = fetch_all(s["items_entity"], client)
        partners = fetch_all(s["partners_entity"], client)
        partner_details = [(r.get("Ref_Key"), _details_from_odata(r)) for r in partners]
        now = datetime.now().isoformat(timespec="microseconds")  # мітка цього прогону
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for table, rows, name in (("onec_items", items, "Номенклатура"),
                                      ("onec_partners", partners, "Контрагенти")):
                if not rows and conn.execute(f"SELECT 1 FROM {table} WHERE deleted=0 LIMIT 1").fetchone():
                    raise ValueError(f"1С повернула порожній довідник «{name}». Попередні дані збережено")
            conn.executemany(
                """INSERT INTO onec_items(ref_key, code, name, sku, sku_norm, name_norm, is_folder, deleted, seen_at)
                   VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(ref_key) DO UPDATE SET code=excluded.code, name=excluded.name, sku=excluded.sku,
                     sku_norm=excluded.sku_norm, name_norm=excluded.name_norm, is_folder=excluded.is_folder,
                     deleted=excluded.deleted, seen_at=excluded.seen_at""",
                [_item_row(r, s, now) for r in items if r.get("Ref_Key")],
            )
            _save_item_rates(conn, items)
            conn.executemany(
                """INSERT INTO onec_partners(ref_key, code, name, name_norm, edrpou, ipn, is_folder, deleted, seen_at)
                   VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(ref_key) DO UPDATE SET code=excluded.code, name=excluded.name, name_norm=excluded.name_norm,
                     edrpou=excluded.edrpou, ipn=excluded.ipn, is_folder=excluded.is_folder,
                     deleted=excluded.deleted, seen_at=excluded.seen_at""",
                [_partner_row(r, s, now) for r in partners if r.get("Ref_Key")],
            )
            _save_details(conn, partner_details)
            # записи, раніше завантажені з Excel (ключ «code:…»), замінюємо справжніми з OData за кодом 1С
            conn.execute(
                """UPDATE onec_links SET ref_key = (SELECT i.ref_key FROM onec_items i
                       WHERE i.code = substr(onec_links.ref_key, 6) AND i.ref_key NOT LIKE 'code:%' LIMIT 1)
                   WHERE ref_key LIKE 'code:%' AND EXISTS (SELECT 1 FROM onec_items i
                       WHERE i.code = substr(onec_links.ref_key, 6) AND i.ref_key NOT LIKE 'code:%')""")
            conn.execute("DELETE FROM onec_item_rates WHERE ref_key IN "
                         "(SELECT ref_key FROM onec_items WHERE ref_key LIKE 'code:%' AND code IN "
                         "(SELECT code FROM onec_items WHERE ref_key NOT LIKE 'code:%'))")
            conn.execute("DELETE FROM onec_items WHERE ref_key LIKE 'code:%' AND code IN "
                         "(SELECT code FROM onec_items WHERE ref_key NOT LIKE 'code:%')")
            conn.execute("DELETE FROM onec_partners WHERE ref_key LIKE 'code:%' AND code IN "
                         "(SELECT code FROM onec_partners WHERE ref_key NOT LIKE 'code:%')")
            # записи, яких більше немає в 1С, позначаємо видаленими (не стираємо — на них можуть бути прив'язки)
            conn.execute("UPDATE onec_items SET deleted = 1 WHERE seen_at < ?", (now,))
            conn.execute("UPDATE onec_partners SET deleted = 1 WHERE seen_at < ?", (now,))
            info = {"ok": True, "at": started, "items": len(items), "partners": len(partners), "error": None}
            _meta_set(conn, "last_sync", info)
            partner_index.mark_changed(conn)
            conn.commit()
            partner_index.after_import(conn)
        finally:
            conn.close()
        return {**info, "message": f"1С: отримано {len(items)} записів номенклатури, {len(partners)} контрагентів"}
    except Exception as e:
        logger.exception("1С sync")
        try:
            conn = connect()
            prev = _meta_get(conn, "last_sync", {}) or {}
            _meta_set(conn, "last_sync", {**prev, "ok": False, "error": str(e), "error_at": started})
            conn.commit()
            conn.close()
        except Exception:
            pass
        return {"ok": False, "message": str(e)}
    finally:
        _lock.release()


def status() -> dict:
    if not enabled():
        return {"configured": False, "enabled": False, "file_import": True}
    conn = connect()
    try:
        last = _meta_get(conn, "last_sync", {}) or {}
        n_items = conn.execute("SELECT COUNT(*) FROM onec_items WHERE deleted=0 AND is_folder=0").fetchone()[0]
        n_part = conn.execute("SELECT COUNT(*) FROM onec_partners WHERE deleted=0 AND is_folder=0").fetchone()[0]
        n_links = conn.execute("SELECT COUNT(*) FROM onec_links").fetchone()[0]
    finally:
        conn.close()
    return {"configured": configured(), "enabled": True, "last": last, "items": n_items, "partners": n_part,
            "links": n_links, "mock": bool(settings()["mock_file"]), "file_import": True}


# ---------------------------------------------------------------- імпорт з Excel (файлова база)
# Файл — це список, вивантажений з BAS: «Ще → Вивести список…» → зберегти як .xlsx.
# Ключ запису — код 1С (GUID у такому вивантаженні недоступний).
_H_CODE = ["код"]
_H_NAME = ["найменування", "наименование", "назва", "представлення", "представление", "робоче найменування", "рабочее наименование",
           "повне найменування", "полное наименование", "найменування повне", "найменування для друку"]
_H_NAME_PARTNERS = ["контрагент", "партнер", "клієнт", "клиент", "покупець", "постачальник", "організація"]
_H_NAME_ITEMS = ["номенклатура", "товар"]
_H_SKU = ["артикул"]
_H_EDRPOU = ["єдрпоу", "едрпоу", "окпо"]
_H_IPN = ["іпн", "ипн", "инн", "податковий номер"]
_H_INFO = ["основні відомості", "основные сведения", "реквізити", "реквизиты", "відомості"]
_H_DEL = ["помітка вилучення", "пометка удаления", "помітка на вилучення"]
_H_FOLDER = ["це група", "это группа", "група"]


def _find_col(headers: list[str], keys: list[str], exact_first: bool = True):
    hs = [str(h or "").strip().lower() for h in headers]
    if exact_first:
        for k in keys:
            if k in hs:
                return hs.index(k)
    for i, h in enumerate(hs):
        if any(k in h for k in keys):
            return i
    return None


def _ids_from_text(text) -> tuple[str, str]:
    """ЄДРПОУ (8 цифр) та ІПН (10 цифр) з довільного тексту «Основних відомостей»."""
    t = str(text or "")
    edr = re.search(r"(?:ЄДРПОУ|ЕДРПОУ|ОКПО|EDRPOU)\D{0,15}(\d{8})(?!\d)", t, re.I)
    ipn = re.search(r"(?:ІПН|ИНН|ИПН|податков\w*\s+номер|РНОКПП)\D{0,15}(\d{10,12})(?!\d)", t, re.I)
    e = edr.group(1) if edr else ""
    i = ipn.group(1) if ipn else ""
    if not e:
        m = re.search(r"(?<!\d)(\d{8})(?!\d)", t)
        e = m.group(1) if m else ""
    if not i:
        m = re.search(r"(?<!\d)([1-9]\d{9})(?!\d)", t)  # 10 цифр, не з 0 (щоб не плутати з телефоном)
        i = m.group(1) if m else ""
    return e, i


def _truthy(v) -> bool:
    return str(v or "").strip().lower() in ("1", "так", "да", "true", "истина", "yes", "+")


def import_excel(data: bytes, kind: str) -> dict:
    """kind: 'items' (номенклатура) або 'partners' (контрагенти). Повна заміна списку з файлу."""
    from io import BytesIO
    import openpyxl

    if kind not in ("items", "partners"):
        return {"ok": False, "message": "Невідомий тип довідника"}
    try:
        wb = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception:
        return {"ok": False, "message": "Не вдалося прочитати файл. Збережіть список з 1С у форматі .xlsx"}
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    wb.close()

    # рядок заголовків — перший з колонкою назви серед перших 15 рядків
    extra_names = _H_NAME_ITEMS if kind == "items" else _H_NAME_PARTNERS
    hdr_i = c_name = None
    for i, r in enumerate(rows[:15]):
        hs = [str(h or "").strip().lower() for h in r]
        c = next((hs.index(k) for k in _H_NAME + extra_names if k in hs), None)  # точний збіг
        if c is None:
            c = _find_col(list(r), _H_NAME)  # «Найменування (робоче)» тощо
        if c is not None:
            hdr_i, c_name = i, c
            break
    guessed = None
    if hdr_i is None:
        # заголовок незвичний: рядок заголовків — перший з ≥2 заповненими клітинками,
        # колонка назви — та, де найбільше «текстових» значень з літерами
        for i, r in enumerate(rows[:15]):
            if sum(1 for v in r if str(v or "").strip()) >= 2:
                hdr_i = i
                break
        if hdr_i is None:
            return {"ok": False, "message": "У файлі не знайдено рядка із заголовками колонок"}
        body = rows[hdr_i + 1: hdr_i + 301]
        best, best_score = None, 0.0
        for ci in range(len(rows[hdr_i])):
            vals = [str(rr[ci] or "").strip() for rr in body if ci < len(rr)]
            vals = [v for v in vals if v]
            if not vals:
                continue
            texty = sum(1 for v in vals if re.search(r"[A-Za-zА-Яа-яІіЇїЄєҐґ]{3,}", v) and len(v) > 4)
            score = texty / max(1, len(body)) + 0.001 * (sum(map(len, vals)) / len(vals))
            if score > best_score:
                best, best_score = ci, score
        if best is None or best_score < 0.3:
            heads = ", ".join(f"«{h}»" for h in rows[hdr_i] if str(h or "").strip())
            return {"ok": False, "message": f"Не знайдено колонку з назвою. Колонки у файлі: {heads}"}
        c_name = best
        guessed = str(rows[hdr_i][best] or f"колонка {best + 1}")
    hdr = list(rows[hdr_i])
    # «Код» — саме код 1С, а не «Код за ЄДРПОУ», штрихкод чи УКТЗЕД
    _not_code = ("єдрпоу", "едрпоу", "окпо", "іпн", "инн", "податк", "штрих", "уктзед", "класиф", "кved", "квед")
    hl = [str(h or "").strip().lower() for h in hdr]
    c_code = next((i for i, h in enumerate(hl) if h == "код"), None)
    if c_code is None:
        c_code = next((i for i, h in enumerate(hl) if "код" in h and not any(x in h for x in _not_code)), None)
    c_del = _find_col(hdr, _H_DEL)
    c_fold = _find_col(hdr, _H_FOLDER)
    if kind == "items":
        c_sku = _find_col(hdr, _H_SKU)
    else:
        c_edr = _find_col(hdr, _H_EDRPOU, exact_first=False)
        c_ipn = _find_col(hdr, _H_IPN, exact_first=False)
        c_info = _find_col(hdr, _H_INFO) if (c_edr is None or c_ipn is None) else None

    def _edr_of(r):
        if kind != "partners":
            return ""
        v = norm_code(r[c_edr]) if c_edr is not None else ""
        if not v and c_info is not None:
            v = _ids_from_text(r[c_info])[0]
        return v

    def _ipn_of(r):
        v = norm_code(r[c_ipn]) if c_ipn is not None else ""
        if not v and c_info is not None:
            v = _ids_from_text(r[c_info])[1]
        return v

    now = datetime.now().isoformat(timespec="microseconds")
    out = []
    for r in rows[hdr_i + 1:]:
        r = list(r) + [None] * (len(hdr) - len(r))
        code = str(r[c_code] or "").strip() if c_code is not None else ""
        name = str(r[c_name] or "").strip()
        if not name:
            continue
        # ключ запису: код 1С → артикул → назва (якщо у файлі немає колонки «Код»)
        if code:
            key = "code:" + code
        elif kind == "items" and c_sku is not None and norm_sku(r[c_sku]):
            # різні товари 1С можуть мати однаковий артикул — тому ключ «артикул + назва»
            key = "sku:" + norm_sku(r[c_sku]) + "|" + norm_name(name)
        elif kind == "partners" and _edr_of(r):
            key = "edrpou:" + _edr_of(r) + "|" + norm_name(name)
        else:
            key = "name:" + norm_name(name)
        rec = {"Ref_Key": key, "Code": code, "Description": name,
               "DeletionMark": _truthy(r[c_del]) if c_del is not None else False,
               "IsFolder": _truthy(r[c_fold]) if c_fold is not None else False}
        if kind == "items":
            rec["_rate_fields"] = dict(zip(hdr, r))
            rec["Артикул"] = r[c_sku] if c_sku is not None else ""
        else:
            rec["ЄДРПОУ"] = _edr_of(r)
            rec["ІПН"] = _ipn_of(r)
            rec["_details"] = {str(h).strip(): str(v).strip() for h, v in zip(hdr, r)
                               if str(h or "").strip() and v not in (None, "") and str(v).strip()
                               and len(str(v)) <= 1000}
        out.append(rec)
    if not out:
        return {"ok": False, "message": "У файлі не знайдено жодного рядка з назвою"}

    s = {**settings(), "field_sku": "Артикул" if kind == "items" else "",
         "field_edrpou": "ЄДРПОУ", "field_ipn": "ІПН"}
    conn = connect()
    try:
        # якщо цей код уже прийшов з OData — оновлюємо той самий запис, а не створюємо дубль
        table = "onec_items" if kind == "items" else "onec_partners"
        known = dict(conn.execute(
            f"SELECT code, ref_key FROM {table} WHERE ref_key NOT LIKE 'code:%' AND code <> ''").fetchall())
        for x in out:
            if x["Code"] in known:
                x["Ref_Key"] = known[x["Code"]]
        if kind == "items":
            conn.executemany(
                """INSERT INTO onec_items(ref_key, code, name, sku, sku_norm, name_norm, is_folder, deleted, seen_at)
                   VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(ref_key) DO UPDATE SET code=excluded.code, name=excluded.name, sku=excluded.sku,
                     sku_norm=excluded.sku_norm, name_norm=excluded.name_norm, is_folder=excluded.is_folder,
                     deleted=excluded.deleted, seen_at=excluded.seen_at""",
                [_item_row(x, s, now) for x in out])
            _save_item_rates(conn, (dict(x.pop("_rate_fields"), Ref_Key=x["Ref_Key"]) for x in out))
            conn.execute("UPDATE onec_items SET deleted = 1 WHERE seen_at < ?", (now,))
        else:
            conn.executemany(
                """INSERT INTO onec_partners(ref_key, code, name, name_norm, edrpou, ipn, is_folder, deleted, seen_at)
                   VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(ref_key) DO UPDATE SET code=excluded.code, name=excluded.name, name_norm=excluded.name_norm,
                     edrpou=excluded.edrpou, ipn=excluded.ipn, is_folder=excluded.is_folder,
                     deleted=excluded.deleted, seen_at=excluded.seen_at""",
                [_partner_row(x, s, now) for x in out])
            _save_details(conn, [(x["Ref_Key"], x.get("_details")) for x in out])
            conn.execute("UPDATE onec_partners SET deleted = 1 WHERE seen_at < ?", (now,))
        last = _meta_get(conn, "last_sync", {}) or {}
        last.update({"ok": True, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "error": None,
                     "source": "файл"})
        _meta_set(conn, "last_sync", last)
        partner_index.mark_changed(conn, partner_index.ITEMS if kind == "items" else partner_index.REVISION)
        conn.commit()
        partner_index.after_import(conn)
    finally:
        conn.close()
    what = "товарів" if kind == "items" else "контрагентів"
    uniq = len({x["Ref_Key"] for x in out})
    n_del = sum(1 for x in out if x["DeletionMark"])
    n_fold = sum(1 for x in out if x["IsFolder"])
    extra = f" (назву взято з колонки «{guessed}»)" if guessed else ""
    if uniq < len(out):
        extra += f" (з них {len(out) - uniq} повністю однакових рядків об'єднано)"
    if n_del or n_fold:
        extra += f" (позначених на вилучення: {n_del}, груп: {n_fold} — у пошуку не показуються)"
    if c_code is None:
        extra += (" (колонки «Код» немає — у файлі для 1С код буде порожній; "
                  "щоб був, додайте «Код» у «Вивести список»)")
    if kind == "items" and c_sku is None:
        extra += " (колонки «Артикул» у файлі немає — зіставлення лише за назвою)"
    if kind == "partners":
        n_id = sum(1 for x in out if x["ЄДРПОУ"] or x["ІПН"])
        if c_edr is None and c_ipn is None and c_info is None:
            extra += " (колонок ЄДРПОУ/ІПН у файлі немає — пошук лише за назвою)"
        else:
            extra += f" (ЄДРПОУ/ІПН знайдено у {n_id} з {len(out)})"
    return {"ok": True, "count": len(out), "message": f"Завантажено з файлу: {len(out)} {what}{extra}"}


# ---------------------------------------------------------------- зіставлення
_ITEM_COLS = "ref_key, code, name, sku"
_ALIVE = "deleted = 0 AND is_folder = 0"


def _item(r) -> dict:
    return {"ref_key": r["ref_key"], "code": r["code"], "name": r["name"], "sku": r["sku"]}


def match_items(items: list[dict]) -> list[dict]:
    """
    Для кожної позиції {sku, name, site} повертає:
      status: linked | sku | name | ambiguous | new
      onec:   {ref_key, code, name, sku} або None
      candidates: до 5 варіантів, якщо збіг неоднозначний
    """
    with partner_index.items() as conn:
        out = []
        for p in items:
            if p.get("onec_ref"):  # позицію додано прямо з номенклатури 1С
                row = conn.execute(f"SELECT {_ITEM_COLS} FROM onec_items WHERE ref_key = ? AND {_ALIVE}",
                                   (p["onec_ref"],)).fetchone()
                if row:
                    out.append({"status": "linked", "onec": _item(row), "candidates": []})
                    continue
            sku_n = norm_sku(p.get("sku"))
            name_n = norm_name(p.get("name"))
            site = str(p.get("site") or "")
            res = {"status": "new", "onec": None, "candidates": []}
            if sku_n:
                link = conn.execute(
                    f"SELECT {_ITEM_COLS} FROM onec_items WHERE ref_key = "
                    f"(SELECT ref_key FROM onec_links WHERE supplier = ? AND sku_norm = ?) AND {_ALIVE}",
                    (site, sku_n),
                ).fetchone()
                if link:
                    out.append({"status": "linked", "onec": _item(link), "candidates": []})
                    continue
                rows = conn.execute(
                    f"SELECT {_ITEM_COLS} FROM onec_items WHERE sku_norm = ? AND {_ALIVE} LIMIT 6", (sku_n,)
                ).fetchall()
                if len(rows) == 1:
                    out.append({"status": "sku", "onec": _item(rows[0]), "candidates": []})
                    continue
                if len(rows) > 1:
                    res = {"status": "ambiguous", "onec": None, "candidates": [_item(r) for r in rows[:5]]}
            if res["status"] == "new" and name_n:
                rows = conn.execute(
                    f"SELECT {_ITEM_COLS} FROM onec_items WHERE name_norm = ? AND {_ALIVE} LIMIT 6", (name_n,)
                ).fetchall()
                if len(rows) == 1:
                    res = {"status": "name", "onec": _item(rows[0]), "candidates": []}
                elif len(rows) > 1:
                    res = {"status": "ambiguous", "onec": None, "candidates": [_item(r) for r in rows[:5]]}
            out.append(res)
        return out


def search_items(q: str, limit: int = 20) -> list[dict]:
    """Пошук у номенклатурі 1С: код, артикул (повний або частина), слова назви в будь-якому порядку."""
    q = (q or "").strip()
    if not q:
        return []
    sku_n = norm_sku(q)
    words = [w for w in norm_name(q).split() if len(w) >= 2] or [norm_name(q)]
    name_cond = " AND ".join(["name_norm LIKE ?"] * len(words))
    params = [q, sku_n, f"%{sku_n}%" if len(sku_n) >= 3 else None, *[f"%{w}%" for w in words]]
    with partner_index.items() as conn:
        rows = conn.execute(
            f"""SELECT {_ITEM_COLS} FROM onec_items
                WHERE {_ALIVE} AND (code = ? OR sku_norm = ? OR sku_norm LIKE ? OR ({name_cond}))
                ORDER BY (code = ?) DESC, (sku_norm = ?) DESC, (name_norm LIKE ?) DESC, length(name), name
                LIMIT ?""",
            (*params, q, sku_n, norm_name(q) + "%", limit),
        ).fetchall()
        result = [_item(r) for r in rows]
        if result:
            marks = ",".join("?" for _ in result)
            rates = {r["ref_key"]: r for r in conn.execute(
                f"SELECT ref_key,unit,rate FROM onec_item_rates WHERE ref_key IN ({marks})",
                [item["ref_key"] for item in result])}
            for item in result:
                rate = rates.get(item["ref_key"])
                if rate:
                    item.update(unit=rate["unit"], rate=rate["rate"])
        return result


def link_item(supplier: str, sku: str, ref_key: str) -> dict:
    sku_n = norm_sku(sku)
    if not sku_n:
        return {"ok": False, "message": "У позиції немає артикулу постачальника — прив'язати не можна"}
    conn = connect()
    try:
        row = conn.execute(f"SELECT {_ITEM_COLS} FROM onec_items WHERE ref_key = ? AND {_ALIVE}", (ref_key,)).fetchone()
        if not row:
            return {"ok": False, "message": "Товар 1С не знайдено (оновіть довідники)"}
        conn.execute(
            "INSERT INTO onec_links(supplier, sku_norm, ref_key, created_at) VALUES(?,?,?,?) "
            "ON CONFLICT(supplier, sku_norm) DO UPDATE SET ref_key = excluded.ref_key, created_at = excluded.created_at",
            (str(supplier or ""), sku_n, ref_key, datetime.now().isoformat(timespec="seconds")),
        )
        partner_index.mark_changed(conn, partner_index.LINKS)
        conn.commit()
        partner_index.after_import(conn)
        return {"ok": True, "onec": _item(row)}
    finally:
        conn.close()


def search_partners(q: str, limit: int = 15) -> list[dict]:
    q = (q or "").strip()
    if not q:
        return []
    digits = norm_code(q)
    name = norm_name(q)
    if not name and not digits:
        return []
    conn = connect()
    try:
        return partner_index.query(conn,
            """SELECT ref_key, code, name, edrpou, ipn FROM onec_partners
               WHERE deleted=0 AND is_folder=0 AND (
                   name_norm LIKE ? ESCAPE '!' OR code=? OR (?<>'' AND (edrpou=? OR ipn=?)))
               ORDER BY CASE WHEN code=? THEN 0
                             WHEN ?<>'' AND (edrpou=? OR ipn=?) THEN 1
                             WHEN name_norm=? THEN 2 ELSE 3 END, name,ref_key LIMIT ?""",
            ("%" + name.replace("_","!_") + "%",q,digits,digits,digits,q,digits,digits,digits,name,limit))
    finally:
        conn.close()


def get_partner(ref_key: str) -> dict | None:
    if not ref_key:
        return None
    conn = connect()
    try:
        rows = partner_index.query(conn,
            "SELECT ref_key, code, name, edrpou, ipn, details FROM onec_partners WHERE ref_key = ?", (ref_key,))
        if not rows:
            return None
        d = rows[0]
        try:
            d["details"] = json.loads(d.get("details") or "{}")
        except ValueError:
            d["details"] = {}
        return d
    finally:
        conn.close()


# ---------------------------------------------------------------- автооновлення
def start_auto_sync():
    if not configured():
        print("[1С] не налаштовано (ONEC_ODATA_URL порожній) — синхронізація вимкнена")
        return
    try:
        hours = float(_env("ONEC_SYNC_HOURS", "6") or 6)
    except ValueError:
        hours = 6.0
    if hours <= 0:
        print("[1С] автооновлення вимкнено (ONEC_SYNC_HOURS<=0)")
        return
    sec = max(600, int(hours * 3600))

    def loop():
        time.sleep(30)
        while True:
            from crm import licensing
            if not licensing.writable():
                time.sleep(300)
                continue
            res = sync()
            print(f"[1С] {res.get('message')}")
            time.sleep(sec)

    threading.Thread(target=loop, daemon=True).start()
    print(f"[1С] автооновлення довідників кожні {hours} год")
