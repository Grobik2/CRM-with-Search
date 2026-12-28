import math
from contextlib import closing, contextmanager
import sqlite3
import os
import sys
import glob
import logging
import re

if sys.platform == "win32":
    os.environ.setdefault("PYTHONUTF8", "1")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import openpyxl
import brain_api
import cms_price
import catalog_search
import model_index
import xml.etree.ElementTree as ET
import httpx
from dotenv import load_dotenv

if not os.getenv("CVIT_PRIMARY_ENV"):
    load_dotenv()
logger = logging.getLogger(__name__)

DB_PATH = os.getenv("CATALOG_DB_PATH", "partner_prices.db")
PRICES_DIR = "prices"

AI_MODEL = "openai/gpt-oss-120b"
AI_URL = "https://api.groq.com/openai/v1/chat/completions"
MEGATECH_URL = "https://megatech.odoo.com/client_connect"
AI_VISION_MODEL = "qwen/qwen3.6-27b"  # multimodal; fallback list in code

# Ключові слова запиту -> фрагменти category у БД (специфічніше вище)
CATEGORY_RULES = [
    (["ptz", "поворотн"], ["ptz"]),
    (["тепловіз", "тепловиз", "thermal"], ["тепловізійн"]),
    (["реєстратор", "регистратор", "nvr", "dvr", "xvr"], ["реєстратор"]),
    (["об'єктив", "обєктив", "объектив"], ["об'єктив"]),
    (["мікрофон", "микрофон"], ["мікрофон"]),
    (["комплект відео", "комплект видеонаблюд"], ["комплект"]),
    (["камера", "відеокамер", "видеокамер"], ["камер"]),
    (["сонячн панел", "сонячна панель", "solar panel"], ["сонячн"]),
    (["кабель для соняч", "сонячн кабель", "pv кабель"], ["кабель для соняч"]),
    (["кріплен для соняч", "сонячн кріплен"], ["кріплення для соняч"]),
    (["інвертор", "инвертор", "inverter"], ["інвертор"]),
    (["mppt", "pwm"], ["контролер"]),
    (["генератор"], ["генератор"]),
    (["літієв", "lifepo", "li-ion"], ["літієв"]),
    (["свинцев", "agm"], ["свинцев"]),
    (["акумулятор", "акб", "battery"], ["акумулятор", "літієв", "свинцев"]),
    (["дбж", "ups", "безперебійн", "стабілізатор"], ["дбж", "безперебійн", "стабілізатор"]),
    (["зарядн станц", "зарядна станція"], ["зарядн станц"]),
    (["повербанк", "powerbank"], ["повербанк"]),
    (["блок живл", "адаптер живл", "power supply"], ["блок живл"]),
    (["кабель"], ["кабель"]),
    (["кріплен", "кронштейн"], ["кріплен", "аксесуар"]),
    (["ноутбук", "laptop", "notebook"], ["ноутбук"]),
    (["відеокарт", "видеокарт", "geforce", "radeon"], ["відеокарт", "видеокарт"]),
    (["монітор", "монитор", "monitor"], ["монітор", "монитор"]),
    (["процесор", "processor", "cpu"], ["процесор"]),
    (["ssd", "nvme"], ["ssd", "накопичувач", "твердотел"]),
    (["hdd", "жорстк диск"], ["hdd", "жорстк", "накопичувач"]),
    (["оперативн", "озу", "ddr4", "ddr5", "sodimm"], ["пам'ят", "оперативн"]),
    (["принтер", "мфу", "сканер"], ["принтер", "мфу", "сканер"]),
    (["роутер", "router", "маршрутизатор", "комутатор"], ["роутер", "маршрутизатор", "комутатор", "мереж"]),
    (["планшет", "tablet"], ["планшет"]),
    (["смартфон", "телефон"], ["смартфон", "телефон"]),
]

ACCESSORY_CATEGORY_HINTS = (
    "аксесуар", "кабель", "кріплен", "кронштейн", "блок живл", "адаптер",
    "об'єктив", "мікрофон", "пульт",
)

# Якщо запит про основний товар — відсікаємо такі слова в НАЗВІ
NEGATIVE_NAME_HINTS = {
    "відеокарт": ["тримач", "брекет", "кронштейн", "вентилятор", "кулер", "водоблок",
                  "backplate", "бекплейт", "до відеокарт", "для відеокарт", "радіатор"],
    "ноутбук": ["сумк", "рюкзак", "чохол", "модуль пам", "sodimm", "зарядн", "акумулятор до",
                "батарея до", "матриц", "клавіатура для", "підставк", "охолод"],
    "камер": ["кронштейн", "кріплен", "кабель", "блок живл", "адаптер", "роз'єм", "перехідник",
              "для камер", "кріплення для"],
    "монітор": ["кронштейн", "кріплен", "підставк", "кабель", "hdmi кабель"],
}


def _supplier_price(value):
    text = re.sub(r"\s+|грн\.?$|₴$", "", str(value or "").strip(), flags=re.I)
    try:
        price = float(text.replace(",", "."))
    except ValueError:
        return 0.0
    return price if math.isfinite(price) and price > 0 else 0.0


def _supplier_stock(value):
    raw = str(value if value is not None else "").strip().lower()
    if raw in ("yes", "true", "+", "так", "да", "есть", "в наличии"):
        return "В наявності"
    if raw in ("no", "false", "-", "ні", "нет", "нема", "немає"):
        return "Немає в наявності"
    if raw == "few":
        return "Закінчується"
    count = re.fullmatch(r"([+-]?[0-9]+(?:[.,][0-9]+)?)\s*(?:шт\.?|\+)?", raw)
    if count:
        return "В наявності" if float(count[1].replace(",", ".")) > 0 else "Немає в наявності"
    state = catalog_search.stock_state(raw)
    return {"low": "Закінчується", "available": "В наявності",
            "out": "Немає в наявності"}.get(state, "Під замовлення")


def _stock_rank(value):
    if not catalog_search._in_stock(value):
        return 0
    status = value.lower()
    return 2 if "менше 5" in status or "закінчується" in status else 6


class SyncStopped(Exception):
    """The server requested shutdown before the live catalog was updated."""


def _check_stop(stop):
    if stop is not None and stop.is_set():
        raise SyncStopped()


class PartnerSyncEngine:
    def _connect(self):
        conn = sqlite3.connect(getattr(self, "_stage", DB_PATH), timeout=30)
        conn.create_function("PYLOWER", 1, lambda s: (s or "").lower())
        return conn

    def __init__(self):
        self._init_db()
        self.ai_key = os.getenv("AI_API_KEY")
        if not self.ai_key:
            logger.warning("AI_API_KEY не задано — ШІ-пошук недоступний")
        self.megatech_key = (os.getenv("MEGATECH_API_KEY") or "").strip()
        if not self.megatech_key:
            logger.info("MEGATECH_API_KEY не задано — синк Мегатек пропущено")

    def _init_db(self):
        conn = self._connect()
        cursor = conn.cursor()
        # Existing searches keep their snapshot while the importer publishes the next catalog.
        if not hasattr(self, "_stage"):
            cursor.execute("PRAGMA journal_mode=WAL").fetchone()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sku TEXT,
                name TEXT,
                site_name TEXT,
                price REAL,
                in_stock TEXT,
                url TEXT,
                characteristics TEXT,
                category TEXT
            )
        """)
        cols = [r[1] for r in cursor.execute("PRAGMA table_info(products)").fetchall()]
        if "category" not in cols:
            cursor.execute("ALTER TABLE products ADD COLUMN category TEXT DEFAULT ''")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_sku ON products(sku)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_name ON products(name)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_site_counts ON products(site_name)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_category ON products(category)")
        conn.commit()
        # повнотекстовий індекс для швидкого пошуку (будується один раз, далі — після кожної синхронізації)
        self.fts = catalog_search.ensure_index(conn)
        self.model_indexed = self.fts and not hasattr(self, "_stage")
        if self.model_indexed:
            model_index.prepare(conn)
        if self.fts and catalog_search.index_is_stale(conn):
            n = catalog_search.rebuild_index(conn)
            if n:
                print(f"Пошуковий індекс побудовано: {n} товарів")
        conn.close()

    pg_catalog = False

    def _reindex(self, live):
        if self.fts:
            catalog_search.rebuild_index(live, atomic=True)
            if self.model_indexed:
                model_index.rebuild(live)

    async def sync_all_sites(self):
        import asyncio
        await asyncio.to_thread(self._load_all_prices)

    def _load_all_prices(self, stop=None):
        _check_stop(stop)
        xlsx_files, cms_files = [], {}
        for path in sorted(glob.glob(os.path.join(PRICES_DIR, "*.[xX][lL][sS][xmXM]"))):
            name = os.path.basename(path)
            if name.startswith("~$"):
                continue
            try:
                site = cms_price.identify(path)
            except Exception:
                # Keep unreadable workbooks in their supplier's failure path.
                if re.match(r"^cms[ _-]+price", name, re.I):
                    site = cms_price.CMS
                elif re.search(r"копос|kopos", name, re.I):
                    site = cms_price.KOPOS
                else:
                    site = None
            if name.lower().endswith(".xlsm") and site != cms_price.HAGER:
                logger.warning("Пропущено невідомий формат XLSM: %s", name)
                continue
            if site == cms_price.QUOTE:
                logger.warning("Пропущено комерційну пропозицію CVIT: %s", name)
            elif site:
                cms_files.setdefault(site, []).append(path)
            elif not re.match(r"^cms[ _-]+price", name, re.I):
                xlsx_files.append(path)
        xml_files = sorted(glob.glob(os.path.join(PRICES_DIR, "*.xml")))
        xls_files = sorted(glob.glob(os.path.join(PRICES_DIR, "*.xls")))
        json_files = sorted(glob.glob(os.path.join(PRICES_DIR, "*.json")))
        has_megatech = bool(self.megatech_key)
        if not cms_files and not xlsx_files and not xml_files and not xls_files and not json_files and not has_megatech and not brain_api.configured():
            raise RuntimeError(
                f"Немає джерел: покладіть .xlsx/.xml у '{PRICES_DIR}' "
                f"або додайте MEGATECH_API_KEY у .env"
            )
        from contextlib import closing
        import copy
        import tempfile
        jobs = [("Brain", "_load_brain_xlsx", f) for f in xlsx_files]
        jobs += [(site, "_load_cms", (site, paths)) for site, paths in cms_files.items()]
        jobs += [(self._xml_site(f), "_load_xml", f) for f in xml_files]
        if xls_files:
            jobs.append(("Neoservice", "_load_neo", xls_files))
        if json_files:
            jobs.append(("Infotech", "_load_infotech", json_files))
        if has_megatech:
            jobs.append(("Megatech", "_load_megatech_api", None))
        failures = []
        fields = "sku,name,site_name,price,in_stock,url,characteristics,category"
        batches = {}
        with tempfile.TemporaryDirectory() as td:
            self.brain_status = ""
            if brain_api.configured():
                self.brain_status = "оновлюється"
                stage = copy.copy(self)
                stage._stage = os.path.join(td, "brain.db")
                with closing(self._connect()) as live:
                    previous = live.execute("SELECT count(*) FROM products WHERE site_name='Brain'").fetchone()[0]
                try:
                    stage._init_db()
                    count = stage._load_brain_api(stop)
                    if not count or count < previous * 0.7:
                        raise brain_api.BrainError("Підозріло малий каталог")
                except SyncStopped:
                    raise
                except Exception as exc:
                    _check_stop(stop)
                    reason = str(exc) if isinstance(exc, brain_api.BrainError) else "Помилка імпорту"
                    logger.warning("Brain API: %s", reason)
                    if previous:
                        # Excel uses a different price column. Do not overwrite live prices on outage.
                        jobs = [job for job in jobs if job[0] != "Brain"]
                        failures.append("Brain")
                        self.brain_status = "попередні дані · " + reason
                    else:
                        self.brain_status = "API недоступний · " + reason
                        if not xlsx_files:
                            failures.append("Brain")
                else:
                    jobs = [job for job in jobs if job[0] != "Brain"]
                    batches["Brain"] = [stage._stage]
            for i,(group,method,arg) in enumerate(jobs):
                _check_stop(stop)
                stage = copy.copy(self)
                stage._stage = os.path.join(td, str(i)+".db")
                try:
                    stage._init_db()
                    load = getattr(stage, method)
                    count = load() if arg is None else load(arg)
                    if not count:
                        raise ValueError("порожній прайс")
                    with closing(stage._connect()) as check:
                        valid = check.execute(
                            "SELECT max(price), min(price) FROM products"
                        ).fetchone()
                        if not valid[0] or not math.isfinite(valid[0]) or valid[1] < 0:
                            raise ValueError("Прайс без коректних цін")
                    batches.setdefault(group, []).append(stage._stage)
                except Exception:
                    logger.exception("Не вдалося оновити %s",group)
                    failures.append(group)
            _check_stop(stop)
            # Avoid incomplete replacement when a supplier spans multiple files.
            with closing(self._connect()) as live, live:
                live.execute("BEGIN IMMEDIATE")
                replaced = set()
                for group, paths in batches.items():
                    if group in failures:
                        continue
                    for path in paths:
                        with closing(sqlite3.connect(path)) as source:
                            sites = {r[0] for r in source.execute("SELECT DISTINCT site_name FROM products")}
                            for site in sites - replaced:
                                live.execute("DELETE FROM products WHERE site_name=?", (site,))
                            replaced.update(sites)
                            live.executemany(f"INSERT INTO products({fields}) VALUES(?,?,?,?,?,?,?,?)",
                                             source.execute(f"SELECT {fields} FROM products"))
                if replaced:
                    # Retire the former CVIT quote feed, including its shared catalog copy.
                    live.execute("DELETE FROM products WHERE site_name='CMS КП'")
                    self._reindex(live)
                    if self.pg_catalog:
                        from crm import catalog_store
                        catalog_store.update(live, replaced | {"CMS КП"})
        if not replaced:
            raise RuntimeError("Не оновлено жодного прайсу. Збережено попередні ціни.")
        if "Brain" in replaced:
            self.brain_status = ("API" if self.brain_status == "оновлюється"
                                 else "Excel" + (" · " + self.brain_status if self.brain_status else ""))
        self.refreshed_sites = replaced
        return sorted(set(failures))

    def _load_cms(self, source):
        from contextlib import closing
        site, paths = source
        rows = cms_price.parse(max(paths, key=cms_price.version), site)
        with closing(self._connect()) as conn, conn:
            conn.executemany(
                "INSERT INTO products(sku,name,site_name,price,in_stock,url,characteristics,category) "
                "VALUES(?,?,?,?,?,?,?,?)", rows)
        return len(rows)

    def _load_neo(self, xls_files):
        """Прайс Neoservice (.xls). Якщо файлів кілька — лише найсвіжіший."""
        import neo_price
        try:
            neo = [f for f in xls_files if neo_price.is_neo(f)]
        except Exception as e:
            print(f"Neoservice: не вдалося прочитати .xls ({e}). Встановіть: pip install xlrd")
            return 0
        for f in xls_files:
            if f not in neo:
                print(f"Пропускаю {os.path.basename(f)}: невідомий формат .xls")
        path = neo_price.newest(neo)
        if not path:
            return 0
        print(f"Завантажую {path.name} (Neoservice, Excel)...")
        try:
            data = neo_price.parse(path)
        except Exception as e:
            logger.error("Neoservice: %s", e)
            print(f"Neoservice: помилка — {e}")
            return 0
        conn = self._connect()
        try:
            conn.executemany(
                "INSERT INTO products (sku,name,site_name,price,in_stock,url,characteristics,category) VALUES (?,?,?,?,?,?,?,?)",
                data["rows"],
            )
            conn.commit()
        finally:
            conn.close()
        print(f"  Neoservice: {len(data['rows'])} товарів (прайс від {data['date']}, курс {data['rate']})")
        return len(data["rows"])

    def _load_infotech(self, json_files):
        """Прайс Infotech (.json). Якщо файлів кілька — лише найсвіжіший."""
        import infotech_price
        found = [f for f in json_files if infotech_price.is_infotech(f)]
        for f in json_files:
            if f not in found:
                print(f"Пропускаю {os.path.basename(f)}: невідомий формат .json")
        path = infotech_price.newest(found)
        if not path:
            return 0
        print(f"Завантажую {path.name} (Infotech, JSON)...")
        try:
            data = infotech_price.parse(path)
        except Exception as e:
            logger.error("Infotech: %s", e)
            print(f"Infotech: помилка — {e}")
            return 0
        conn = self._connect()
        try:
            conn.executemany(
                "INSERT INTO products (sku,name,site_name,price,in_stock,url,characteristics,category) VALUES (?,?,?,?,?,?,?,?)",
                data["rows"],
            )
            conn.commit()
        finally:
            conn.close()
        extra = f", ціни поділено на {data['divisor']:g}" if data["divisor"] != 1 else ""
        print(f"  Infotech: {len(data['rows'])} товарів (прайс від {data['date']}{extra})")
        return len(data["rows"])

    def _load_megatech_api(self):
        """Завантаження каталогу Мегатек (Odoo API)."""
        print("Завантажую Мегатек (API)...")
        try:
            resp = httpx.post(
                MEGATECH_URL,
                headers={"Content-Type": "application/json"},
                json={"api_key": self.megatech_key},
                timeout=180,
            )
        except Exception as e:
            logger.error("Мегатек мережева помилка: %s", e)
            print(f"Мегатек: помилка мережі — {e}")
            return 0

        if resp.status_code != 200:
            print(f"Мегатек: HTTP {resp.status_code} — {resp.text[:300]}")
            return 0

        try:
            data = resp.json()
        except Exception:
            print("Мегатек: відповідь не JSON")
            return 0

        result = data.get("result") if isinstance(data, dict) else None
        if isinstance(result, str):
            print(f"Мегатек: {result}")
            return 0
        if not isinstance(result, list):
            print(f"Мегатек: неочікувана відповідь: {type(result)}")
            return 0

        avail_map = {
            "available": "В наявності",
            "In the way": "В дорозі",
            "not available": "Немає в наявності",
            "10+": "10+",
            "50+": "50+",
        }

        batch = []
        for row in result:
            if not isinstance(row, dict):
                continue
            prod = row.get("product") or {}
            if not isinstance(prod, dict):
                prod = {}
            article = str(prod.get("article") or "").strip()
            name = (prod.get("name") or row.get("name") or "").strip()
            if name.startswith("Товар:"):
                name = name[6:].strip()
            if not name:
                continue
            price = _supplier_price(row.get("price"))
            available = prod.get("total_available")
            stock_raw = str(available if available is not None else "").strip()
            stock = avail_map.get(stock_raw) or (_supplier_stock(stock_raw) if stock_raw else "—")
            # кількість на складі Київ, якщо є
            wh = prod.get("warehouse") or {}
            if isinstance(wh, dict) and wh.get("kyiv_available_qty") is not None:
                try:
                    qty = float(wh["kyiv_available_qty"])
                    if qty > 0 and stock == "В наявності":
                        stock = f"В наявності ({int(qty)} шт)"
                except (TypeError, ValueError):
                    pass
            category = (prod.get("category") or "").strip()
            brand = (prod.get("brand") or "").strip()
            specs = (prod.get("technical_specs") or "").strip()
            desc = (prod.get("description") or "").strip()
            chars_parts = []
            if brand:
                chars_parts.append(f"Бренд: {brand}")
            if desc:
                chars_parts.append(desc[:300])
            if specs:
                chars_parts.append(specs[:500])
            chars = model_index.with_models(" | ".join(chars_parts), article,
                                           (prod.get(k) for k in ("model", "mpn", "vendorCode", "partNumber")))
            # URL: перше зображення або порожньо (прямого лінка на товар у API немає)
            url = ""
            images = prod.get("image") or []
            if isinstance(images, list) and images:
                url = str(images[0])
            elif isinstance(images, str):
                url = images
            batch.append((
                article, name, "Мегатек", price, stock, url, chars, category
            ))

        if not batch:
            print("Мегатек: 0 товарів")
            return 0

        conn = self._connect()
        conn.executemany(
            "INSERT INTO products (sku,name,site_name,price,in_stock,url,characteristics,category) VALUES (?,?,?,?,?,?,?,?)",
            batch,
        )
        conn.commit()
        conn.close()
        print(f"Мегатек: завантажено {len(batch)} товарів")
        return len(batch)

    def _load_brain_api(self, stop=None):
        from contextlib import closing
        count = 0
        with closing(self._connect()) as conn, conn, brain_api.Catalog() as api:
            for rows in api.pages():
                _check_stop(stop)
                conn.executemany(
                    "INSERT INTO products(sku,name,site_name,price,in_stock,url,characteristics,category) "
                    "VALUES(?,?,?,?,?,?,?,?)", rows)
                count += len(rows)
                _check_stop(stop)
        return count

    def _load_brain_xlsx(self, filepath):
        filename = os.path.basename(filepath)
        print(f"Завантажую {filename} (Brain, Excel)...")
        conn = self._connect()
        wb = openpyxl.load_workbook(filepath, read_only=True, data_only=True)
        ws = wb.active
        ws.reset_dimensions()

        # Реальні колонки Brain прайсу
        COL = {
            "article": 3, "vendor": 4, "name": 6, "price_usd": 8,
            "category": 10, "url": 19, "class_name": 23,
            "available": 24, "retail": 26,
        }
        total = skipped = 0
        batch = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i == 0:
                continue
            row = list(row)
            if len(row) < 27:
                row += [None] * (27 - len(row))
            try:
                name = str(row[COL["name"]] or "").strip()
                if not name:
                    continue
                article = str(row[COL["article"]] or "").strip()
                retail = row[COL["retail"]]
                price_usd = row[COL["price_usd"]]
                price = _supplier_price(retail)
                url = str(row[COL["url"]] or "").strip()
                stock = _supplier_stock(row[COL["available"]])
                cat = str(row[COL["category"]] or "").strip()
                class_name = str(row[COL["class_name"]] or "").strip()
                category = class_name or cat
                chars = f"USD: {price_usd}" if price_usd else ""
                batch.append((article, name, "Brain", price, stock, url, chars, category))
            except Exception as e:
                skipped += 1
                if skipped <= 5:
                    logger.warning(f"Пропущено рядок {i+1}: {e}")
            if len(batch) >= 5000:
                conn.executemany(
                    "INSERT INTO products (sku,name,site_name,price,in_stock,url,characteristics,category) VALUES (?,?,?,?,?,?,?,?)",
                    batch,
                )
                conn.commit()
                total += len(batch)
                print(f"  ...завантажено {total}")
                batch = []
        if batch:
            conn.executemany(
                "INSERT INTO products (sku,name,site_name,price,in_stock,url,characteristics,category) VALUES (?,?,?,?,?,?,?,?)",
                batch,
            )
            conn.commit()
            total += len(batch)
        wb.close()
        conn.close()
        if skipped:
            print(f"  (пропущено: {skipped})")
        print(f"{filename}: {total} товарів.")
        return total

    XML_PRODUCT_TAGS = ("product", "item", "offer", "goods")
    XML_FIELD_ALIASES = {
        "code": ["code", "sku", "articul", "article", "vendorcode", "id"],
        "name": ["name", "title", "productname"],
        "price": ["price_uah", "priceuah", "price", "cost", "rrc"],
        "url": ["url", "link"],
        "stock": ["stock", "available", "availability", "instock"],
        "brand": ["brand", "vendor", "manufacturer"],
        "warranty": ["warranty", "guarantee"],
        "category_id": ["category_id", "categoryid", "cat_id"],
        "title": ["title"],
    }

    def _find_field(self, elem, field):
        aliases = self.XML_FIELD_ALIASES.get(field, [field])
        # Збираємо всі збіги і беремо за пріоритетом aliases
        found = {}
        for child in elem:
            tag = child.tag.lower().split("}")[-1]
            if tag in aliases and tag not in found:
                found[tag] = (child.text or "").strip()
        # In Viatec exports <price> is USD when a UAH column is present.
        if field == "price" and ("price_uah" in found or "priceuah" in found):
            return found.get("price_uah") or found.get("priceuah") or ""
        for a in aliases:
            if a in found and found[a]:
                return found[a]
        return ""

    @staticmethod
    def _xml_site(filepath):
        low = os.path.basename(filepath).lower()
        if "video" in low or "nagliad" in low:
            return "Viatec Video"
        return "Viatec Energy" if "energo" in low else "Viatec"

    # Read only designated identifiers, never descriptions or compatibility lists.
    MODEL_LABELS = frozenset({
        "model", "mpn", "vendorcode", "partnumber", "manufacturercode",
        "manufacturerpartnumber", "модель", "артикулвиробника", "кодвиробника",
        "модельвиробника", "артикулпроизводителя", "кодпроизводителя",
    })

    @classmethod
    def _xml_models(cls, product):
        def key(label):
            return re.sub(r"[\s_.-]+", "", label.split("}")[-1].casefold())

        for label, value in product.attrib.items():
            if key(label) in cls.MODEL_LABELS:
                yield value
        for child in product:
            tag = key(child.tag)
            if tag in cls.MODEL_LABELS or tag in {"article", "sku", "articul"}:
                yield child.text or child.get("value")
            elif tag in {"param", "parameter", "property"}:
                if key(child.get("name", "")) in cls.MODEL_LABELS:
                    yield (child.text or "").strip() or child.get("value")

    def _load_xml(self, filepath):
        filename = os.path.basename(filepath)
        print(f"Завантажую {filename} (XML)...")
        tree = ET.parse(filepath)
        root = tree.getroot()
        usd_rate = root.findtext("usd", default="")

        cat_map = {}
        for cat_elem in root.iter():
            tag = cat_elem.tag.lower().split("}")[-1]
            if tag == "category":
                cid = (cat_elem.findtext("id") or "").strip()
                title = (cat_elem.findtext("title") or "").strip()
                if cid and title:
                    cat_map[cid] = title

        product_elems = [
            e for e in root.iter()
            if e.tag.lower().split("}")[-1] in self.XML_PRODUCT_TAGS
        ]
        if not product_elems:
            print(f"  !!! Немає товарів у {filename}")
            return 0

        site = self._xml_site(filepath)
        conn = self._connect()
        total = 0
        batch = []
        for p in product_elems:
            try:
                code = self._find_field(p, "code")
                name = self._find_field(p, "name") or self._find_field(p, "title")
                if not name:
                    continue
                price_raw = self._find_field(p, "price")
                price = _supplier_price(price_raw)
                url = self._find_field(p, "url")
                stock = _supplier_stock(self._find_field(p, "stock") or p.get("available"))
                brand = self._find_field(p, "brand")
                warranty = self._find_field(p, "warranty")
                cat_id = self._find_field(p, "category_id")
                category = cat_map.get(cat_id, "")
                chars_parts = []
                if brand:
                    chars_parts.append(f"Бренд: {brand}")
                if warranty:
                    chars_parts.append(f"Гарантія: {warranty} міс")
                if usd_rate:
                    chars_parts.append(f"Курс USD: {usd_rate}")
                chars = model_index.with_models("; ".join(chars_parts), code, self._xml_models(p))
                batch.append((code, name, site, price, stock, url, chars, category))
            except Exception as e:
                logger.warning(f"Пропущено: {e}")
            if len(batch) >= 1000:
                conn.executemany(
                    "INSERT INTO products (sku,name,site_name,price,in_stock,url,characteristics,category) VALUES (?,?,?,?,?,?,?,?)",
                    batch,
                )
                conn.commit()
                total += len(batch)
                batch = []
        if batch:
            conn.executemany(
                "INSERT INTO products (sku,name,site_name,price,in_stock,url,characteristics,category) VALUES (?,?,?,?,?,?,?,?)",
                batch,
            )
            conn.commit()
            total += len(batch)
        conn.close()
        print(f"{filename}: {total} товарів, категорій: {len(cat_map)}")
        return total

    def _stem(self, word):
        w = word.lower().strip()
        for suf in ("ями", "ами", "ів", "ей", "ою", "ею", "ию", "ію",
                    "ки", "ку", "ці", "ка", "ий", "ій", "и", "і", "а", "у",
                    "е", "ю", "я", "о", "ь"):
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                return w[:-len(suf)]
        return w

    # Bare model numbers and resolutions (4K, 8K) are search terms.
    _budget_re = re.compile(
        r"(?<!\w)(?P<label>до|за|бюджет|ціна|не\s+дорожче)?\s*"
        r"(?P<amount>\d+(?:[.,]\d+)?)"
        r"(?:\s*(?P<unit>тисяч[іи]?|тис\.?|k|к))?"
        r"(?:\s*(?P<currency>грн|гривень|гривні|uah))?(?!\w)", re.I
    )

    def _budget_match(self, query):
        for match in self._budget_re.finditer(query):
            if (match["label"] or match["currency"] or
                    (match["unit"] or "").lower().startswith("тис")):
                return match
        return None

    def _parse_budget(self, query):
        match = self._budget_match(query)
        if not match:
            return 0
        return float(match["amount"].replace(",", ".")) * (1000 if match["unit"] else 1)

    def _strip_budget_words(self, query):
        match = self._budget_match(query)
        if not match:
            return query.strip()
        return " ".join((query[:match.start()] + " " + query[match.end():]).split())

    def _detect_category_filters(self, query):
        q = query.lower()
        for keywords, cat_frags in CATEGORY_RULES:
            for kw in keywords:
                if kw in q:
                    return cat_frags
        return []

    def search_product(self, query, limit=10, price_min=0, price_max=0, soft=False, site=None, in_stock_only=False, stock_filter=""):
        with self.search_session() as lookup:
            return lookup(query, limit, price_min, price_max, soft, site, in_stock_only, stock_filter)

    @contextmanager
    def search_session(self):
        """Reuse statements inside a batch, releasing the read snapshot after each lookup."""
        with closing(self._connect()) as conn:
            def lookup(*args, **kwargs):
                with conn:
                    return self._search_product(conn, *args, **kwargs)
            yield lookup

    def _search_product(self, conn, query, limit=10, price_min=0, price_max=0, soft=False, site=None, in_stock_only=False, stock_filter=""):
        query = (query or "").strip()
        if not query:
            return []
        budget = self._parse_budget(query)
        clean = self._strip_budget_words(query) or query
        words = [w for w in clean.split() if len(w) >= 2] or [clean]

        cursor = conn.cursor()

        if budget and price_max <= 0:
            price_max = (budget if re.search(r"\b(?:до|не\s+дорожче)\s*\d", query, re.I) else budget * 1.15)

        filters, values = [], []
        if site and site.strip():
            filters.append("PYLOWER(site_name) = ?")
            values.append(site.strip().lower())
        if stock_filter:
            conn.create_function("STOCK_STATE", 1, catalog_search.stock_state)
            filters.append("STOCK_STATE(in_stock) = ?")
            values.append(stock_filter)
        if in_stock_only:
            conn.create_function("STOCK_RANK", 1, _stock_rank)
            filters.append("STOCK_RANK(in_stock) > 0")
        for op, price in ((">=", price_min), ("<=", price_max)):
            if price > 0:
                filters.append(f"price {op} ?")
                values.append(price)
        suffix = "".join(f" AND {condition}" for condition in filters)

        # Supplier SKUs can differ even when the manufacturer's model is identical.
        model = model_index.model_code(query)
        if model:
            rows = model_index.find(conn, model, suffix, values, query, limit,
                                    getattr(self, "model_indexed", False))
            if rows:
                return [r[:7] for r in rows]

        sku_match = "sku = ? COLLATE NOCASE" if query.isascii() else "PYLOWER(sku)=?"
        if getattr(self, "fts", False) and not query.lower().isascii() and "\x00" not in query:
            sku_match = "sku GLOB '*[^ -~]*' AND PYLOWER(sku)=?"
        cursor.execute(
            "SELECT sku,name,site_name,price,in_stock,url,characteristics,category "
            "FROM products WHERE " + sku_match + suffix + " LIMIT ?",
            (query.lower(), *values, limit),
        )
        rows = cursor.fetchall()
        if rows:
            return [r[:7] for r in rows]

        # Match model codes across supplier-specific spaces and dashes.
        code = re.sub(r"[\s‐‑–—-]+", "", clean).lower()
        if len(code) >= 4 and (len(code) < 5 or not code.isascii() or code.isdigit() or budget) and any(c.isdigit() for c in code) and code.isalnum():
            def compact(value):
                return re.sub(r"[\s‐‑–—-]+", "", (value or "").lower())

            conn.create_function("MODEL_KEY", 1, compact)
            # Use the trigram index only as a prefilter. Keep the original
            # separator and exact SKU rules, including after a manual import.
            prefix, params = "", []
            if code.isascii() and getattr(self, "model_indexed", False):
                if not conn.in_transaction:
                    conn.execute("BEGIN")
                if not conn.execute("SELECT 1 FROM model_dirty").fetchone():
                    prefix = "id IN (SELECT rowid FROM model_codes WHERE model_codes MATCH ?) AND "
                    params.append('"' + code + '"')
            match = "MODEL_KEY(sku)=?"
            params.append(code)
            if code.isdigit() and len(code) in (8, 13):
                match = "(" + match + " OR (site_name IN (?,?) AND characteristics LIKE ?))"
                params.extend([cms_price.HAGER, cms_price.KOPOS, "%; EAN: " + code])
            rows = cursor.execute(
                "SELECT sku,name,site_name,price,in_stock,url,characteristics,category "
                "FROM products WHERE " + prefix + match + suffix + " LIMIT ?",
                (*params, *values, limit),
            ).fetchall()
            if rows:
                return [r[:7] for r in rows]

        if getattr(self, "fts", False):
            q_low = query.lower()
            neg = [n for key, words in NEGATIVE_NAME_HINTS.items() if key in q_low for n in words]
            try:
                # Rank and hydrate from the same catalog even during a sync.
                if not conn.in_transaction:
                    conn.execute("BEGIN")
                return catalog_search.search(
                    conn, clean, limit=limit, price_min=price_min, price_max=price_max, site=site,
                    in_stock_only=in_stock_only, soft=soft, stock_filter=stock_filter,
                    cat_frags=self._detect_category_filters(query), negative=neg)
            except Exception as e:  # індекс зіпсований/недоступний — старий пошук
                logger.warning("Швидкий пошук недоступний, використовую старий: %s", e)
                conn.rollback()

        stems = [s for s in (self._stem(w) for w in words) if len(s) >= 2]
        if not stems:
            return []

        cat_frags = self._detect_category_filters(query)

        if soft:
            where = "(" + " OR ".join(["PYLOWER(name) LIKE PYLOWER(?)"] * len(stems)) + ")"
            params = [f"%{s}%" for s in stems]
        else:
            where = " AND ".join(["PYLOWER(name) LIKE PYLOWER(?)"] * len(stems))
            params = [f"%{s}%" for s in stems]

        if cat_frags:
            cat_where = " OR ".join(["PYLOWER(IFNULL(category,'')) LIKE PYLOWER(?)"] * len(cat_frags))
            where += f" AND ({cat_where})"
            params.extend([f"%{c}%" for c in cat_frags])

        where += suffix
        params.extend(values)

        cursor.execute(
            f"SELECT sku,name,site_name,price,in_stock,url,characteristics,category "
            f"FROM products WHERE {where} LIMIT ?",
            (*params, max(limit * 15, 150)),
        )
        raw = cursor.fetchall()

        # Fallback без категорії — але з вимогою, що назва ПОЧИНАЄТЬСЯ з типу
        if not raw and cat_frags:
            where2 = " AND ".join(["PYLOWER(name) LIKE PYLOWER(?)"] * len(stems))
            params2 = [f"%{s}%" for s in stems]
            # Назва має починатися з першого stem (Відеокарта..., Ноутбук...)
            where2 += " AND PYLOWER(name) LIKE PYLOWER(?)"
            params2.append(stems[0] + "%")
            where2 += suffix
            params2.extend(values)
            cursor.execute(
                f"SELECT sku,name,site_name,price,in_stock,url,characteristics,category "
                f"FROM products WHERE {where2} LIMIT ?",
                (*params2, max(limit * 15, 150)),
            )
            raw = cursor.fetchall()

        # Негативні слова для цього типу запиту
        neg_words = []
        q_low = query.lower()
        for key, words_neg in NEGATIVE_NAME_HINTS.items():
            if key in q_low or any(key in s for s in stems):
                neg_words.extend(words_neg)

        scored = []
        for r in raw:
            sku, name, site_name, price, stock, url, chars, category = r
            name_low = (name or "").lower()
            cat_low = (category or "").lower()
            stock_s = stock or ""

            # Жорстко відсікаємо аксесуари по назві
            if neg_words and any(n in name_low for n in neg_words):
                continue

            score = sum(12 for s in stems if s in name_low)
            if cat_frags and any(c in cat_low for c in cat_frags):
                score += 25
            if cat_frags and not any(h in " ".join(cat_frags) for h in ACCESSORY_CATEGORY_HINTS):
                if any(h in cat_low for h in ACCESSORY_CATEGORY_HINTS):
                    score -= 20
            if stems and name_low.startswith(stems[0][:4]):
                score += 15
            score += _stock_rank(stock_s)
            if not price or price <= 0:
                score -= 50
            if any(k in q_low for k in ("відеокарт", "видеокарт")) and price and price < 1500:
                continue
            if "ноутбук" in q_low and price and price < 5000:
                continue
            scored.append((score, r))

        scored.sort(key=lambda x: (-x[0], x[1][3] or 0))
        return [r[:7] for _, r in scored[:limit]]


    def list_sites(self):
        conn = self._connect()
        rows = conn.execute(
            "SELECT site_name, COUNT(*) FROM products "
            "WHERE site_name IS NOT NULL AND site_name!='' "
            "GROUP BY site_name ORDER BY 2 DESC"
        ).fetchall()
        conn.close()
        return [(r[0], r[1]) for r in rows]

    def get_product(self, sku: str = "", name: str = "", site: str = ""):
        """Повна картка товару за артикулом або назвою."""
        if self.pg_catalog:
            from crm import catalog_store
            row = catalog_store.product(sku, name, site)
        else:
            conn = self._connect()
            row = None
            if sku:
                row = conn.execute(
                    "SELECT id,sku,name,site_name,price,in_stock,url,characteristics,category "
                    "FROM products WHERE PYLOWER(sku)=PYLOWER(?) "
                    "AND (? = '' OR PYLOWER(site_name)=PYLOWER(?)) LIMIT 1",
                    (sku, site or "", site or ""),
                ).fetchone()
            if not row and name:
                params = [name]
                sql = "SELECT id,sku,name,site_name,price,in_stock,url,characteristics,category FROM products WHERE name=?"
                if site:
                    sql += " AND site_name=?"
                    params.append(site)
                sql += " LIMIT 1"
                row = conn.execute(sql, params).fetchone()
            conn.close()
        if not row:
            return None
        return {
            "id": row[0],
            "sku": row[1] or "",
            "name": row[2] or "",
            "site": row[3] or "",
            "price": float(row[4] or 0),
            "stock": row[5] or "",
            "url": row[6] or "",
            "chars": row[7] or "",
            "category": row[8] or "",
        }


    def list_nomenclature(self, q: str = "", site: str = None, limit: int = 50, offset: int = 0):
        """Пагінований перегляд номенклатури (каталог з БД)."""
        if self.pg_catalog:
            from crm import catalog_store
            total, rows = catalog_store.browse(q, site, limit, offset)
        else:
            conn = self._connect()
            where, params = [], []
            if site:
                where.append("PYLOWER(site_name) LIKE ?")
                params.append(f"%{site.lower()}%")
            if q:
                where.append("(PYLOWER(name) LIKE ? OR PYLOWER(sku) LIKE ?)")
                params.extend([f"%{q.lower()}%"] * 2)
            clause = " WHERE " + " AND ".join(where) if where else ""
            try:
                conn.execute("BEGIN")
                total = conn.execute("SELECT COUNT(*) FROM products" + clause, params).fetchone()[0]
                rows = conn.execute(
                    "SELECT sku,name,site_name,price,in_stock,url,characteristics,category "
                    "FROM products" + clause + " ORDER BY name LIMIT ? OFFSET ?",
                    (*params, limit, offset),
                ).fetchall() if offset < total else []
            finally:
                conn.close()
        items = []
        for r in rows:
            items.append({
                "sku": r[0] or "",
                "name": r[1] or "",
                "site": r[2] or "",
                "price": float(r[3] or 0),
                "stock": r[4] or "",
                "url": r[5] or "",
                "chars": r[6] or "",
                "category": r[7] or "",
            })
        pages = max(1, (total + limit - 1) // limit) if total else 0
        return {
            "ok": True,
            "count": total,
            "page": (offset // limit) + 1 if limit else 1,
            "page_size": limit,
            "total_pages": pages,
            "results": items,
        }

    def count_products(self):
        conn = self._connect()
        n = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        conn.close()
        return n

    def list_categories(self, limit=40):
        conn = self._connect()
        rows = conn.execute(
            "SELECT category, COUNT(*) FROM products WHERE category!='' "
            "GROUP BY category ORDER BY 2 DESC LIMIT ?",
            (limit,),
        ).fetchall()
        conn.close()
        return rows

    def find_by_style(self, query, limit=8):
        budget = self._parse_budget(query)
        price_max = int(budget * 1.15) if budget else 0
        price_min = int(budget * 0.4) if budget else 0
        clean = self._strip_budget_words(query) or query
        if not (1 <= len(clean.split()) <= 6):
            return []
        return self.search_product(clean, limit=limit, price_min=price_min, price_max=price_max)

    def _ask_ai(self, prompt, max_tokens=1024):
        if not self.ai_key:
            return None
        try:
            resp = httpx.post(
                AI_URL,
                headers={"Authorization": f"Bearer {self.ai_key}"},
                json={
                    "model": AI_MODEL,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "Ти помічник менеджера з продажів електроніки, "
                                "відеонагляду та енергетики в Україні. "
                                "Відповідай українською коротко. Не вигадуй товари."
                            ),
                        },
                        {"role": "user", "content": prompt},
                    ],
                    "max_tokens": max_tokens,
                    "temperature": 0.2,
                },
                timeout=45,
            )
            data = resp.json()
            if "choices" in data:
                return data["choices"][0]["message"]["content"]
            logger.error(f"AI error: {data}")
        except Exception as e:
            import traceback
            logger.error(f"AI error: {type(e).__name__}: {e}")
            traceback.print_exc()
        return None

    def test_ai(self):
        if not self.ai_key:
            return "❌ AI_API_KEY не налаштовано в .env"
        result = self._ask_ai("Напиши одне слово: OK")
        if result:
            return f"✅ ШІ працює! Модель: {AI_MODEL}\nВідповідь: {result}"
        return "❌ Помилка — дивись traceback у консолі"


    def _ask_vision(self, prompt: str, image_b64: str, mime: str = "image/jpeg", max_tokens: int = 400):
        """Розпізнати товар на фото через vision-модель Groq."""
        if not self.ai_key:
            return None
        data_url = f"data:{mime};base64,{image_b64}"
        models = [AI_VISION_MODEL, "meta-llama/llama-4-scout-17b-16e-instruct", "qwen/qwen3.8-27b"]
        last_err = None
        for model in models:
            try:
                resp = httpx.post(
                    AI_URL,
                    headers={"Authorization": f"Bearer {self.ai_key}"},
                    json={
                        "model": model,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": prompt},
                                    {
                                        "type": "image_url",
                                        "image_url": {"url": data_url},
                                    },
                                ],
                            }
                        ],
                        "max_tokens": max_tokens,
                        "temperature": 0.1,
                    },
                    timeout=90,
                )
                data = resp.json()
                if "choices" in data:
                    return data["choices"][0]["message"]["content"]
                last_err = data
                logger.error(f"Vision model {model}: {data}")
            except Exception as e:
                last_err = e
                logger.error(f"Vision {model}: {type(e).__name__}: {e}")
        if last_err:
            logger.error(f"Vision failed: {last_err}")
        return None


    def identify_from_photo(self, image_b64: str, mime: str = "image/jpeg"):
        """
        Повертає dict: description, search_query, raw.
        search_query — короткі ключові слова для SQL-пошуку.
        """
        prompt = (
            "Look at the product photo. Reply in UKRAINIAN only. "
            "NO thinking, NO analysis, NO markdown, NO <think> tags. "
            "ONLY these 5 lines exactly:\n"
            "ТИП: ...\n"
            "БРЕНД: ...\n"
            "МОДЕЛЬ: ...\n"
            "КЛЮЧОВІ: word1 word2 word3\n"
            "ОПИС: one short sentence\n"
            "Rules: TИП = product type (камера, реєстратор, відеокарта, ноутбук, інвертор, блок живлення...). "
            "БРЕНД = brand if visible (Hikvision, Dahua, ASUS...). "
            "МОДЕЛЬ = model/SKU only if clearly readable, else -\n"
            "КЛЮЧОВІ = 3-6 search words including brand and type. "
            "Do not invent model numbers."
        )
        raw = self._ask_vision(prompt, image_b64, mime=mime)
        if not raw:
            return None

        # Прибрати thinking / службові блоки
        cleaned = raw
        cleaned = re.sub(r"<think>[\s\S]*?</think>", " ", cleaned, flags=re.I)
        cleaned = re.sub(r"<think>[\s\S]*", " ", cleaned, flags=re.I)
        cleaned = re.sub(r"</?think>", " ", cleaned, flags=re.I)
        # інколи модель пише аналіз перед полями — беремо від першого ТИП:
        m_tip = re.search(r"ТИП\s*:", cleaned, re.I)
        if m_tip:
            cleaned = cleaned[m_tip.start():]

        def grab(label):
            m = re.search(rf"{label}\s*:\s*(.+)", cleaned, re.I)
            if not m:
                return ""
            val = m.group(1).strip()
            # обрізати якщо в тому ж рядку почалось наступне поле
            val = re.split(r"\b(?:ТИП|БРЕНД|МОДЕЛЬ|КЛЮЧОВІ|ОПИС)\s*:", val, maxsplit=1)[0]
            return val.strip(" \t-–—|")

        typ = grab("ТИП")
        brand = grab("БРЕНД")
        model = grab("МОДЕЛЬ")
        keys = grab("КЛЮЧОВІ")
        desc = grab("ОПИС")

        def useful(p):
            if not p:
                return False
            pl = p.lower().strip()
            return pl not in ("-", "—", "–", "немає", "не видно", "n/a", "none", "unknown", "?")

        parts = []
        for p in (brand, typ, model, keys):
            if useful(p):
                parts.append(p)
        search_query = " ".join(parts) if parts else ""

        # Нормалізація: прибрати сміття, дублі
        stop = {"the", "and", "для", "або", "це", "на", "з", "і"}
        seen = set()
        words = []
        for w in re.findall(r"[A-Za-zА-Яа-яЁёІіЇїЄєҐґ0-9\-/.]+", search_query):
            wl = w.lower()
            if len(w) < 2 or wl in stop or wl in seen:
                continue
            seen.add(wl)
            words.append(w)
        search_query = " ".join(words[:8])

        # Якщо поля порожні — витягнути хоч бренд з сирого тексту
        if not search_query:
            for brand_guess in ("Hikvision", "Dahua", "HiWatch", "Uniview", "Axis", "Bosch",
                                "ASUS", "MSI", "Gigabyte", "Samsung", "Xiaomi", "Ezviz"):
                if brand_guess.lower() in raw.lower():
                    search_query = brand_guess
                    brand = brand or brand_guess
                    break

        return {
            "raw": cleaned.strip() or raw.strip(),
            "type": typ,
            "brand": brand,
            "model": model,
            "description": desc or "",
            "search_query": search_query,
        }

    def search_by_photo(self, image_b64: str, mime: str = "image/jpeg", limit: int = 15):
        """Розпізнати фото → пошук у каталозі (кілька спроб запиту)."""
        info = self.identify_from_photo(image_b64, mime=mime)
        if not info:
            return {"info": None, "results": [], "error": "ШІ не зміг розпізнати фото"}

        candidates = []
        for key in ("search_query", "model", "brand", "type"):
            v = (info.get(key) or "").strip()
            if v and v not in candidates and v not in ("-", "—"):
                candidates.append(v)
        # комбінації brand+type
        if info.get("brand") and info.get("type"):
            combo = f"{info['brand']} {info['type']}"
            if combo not in candidates:
                candidates.insert(0, combo)

        rows = []
        used_q = ""
        for q in candidates:
            rows = self.search_product(q, limit=limit)
            if rows:
                used_q = q
                break
            rows = self.search_product(q, limit=limit, soft=True)
            if rows:
                used_q = q
                break

        # Останній шанс: одне сильне слово (бренд)
        if not rows and info.get("brand"):
            b = info["brand"].split()[0]
            rows = self.search_product(b, limit=limit, soft=True)
            used_q = b

        if used_q:
            info["search_query"] = used_q

        if not rows:
            return {
                "info": info,
                "results": [],
                "error": None,  # розпізнавання ок, просто немає в прайсі
            }
        return {"info": info, "results": rows, "error": None}

    def find_ai_analogs(self, query):
        if not self.ai_key:
            return "ШІ тимчасово недоступний."
        budget = self._parse_budget(query)
        price_min = int(budget * 0.5) if budget else 0
        price_max = int(budget * 1.2) if budget else 0
        clean = self._strip_budget_words(query) or query
        words = [w for w in clean.split() if len(w) >= 3][:3]
        candidates = []
        for w in words:
            candidates.extend(
                self.search_product(w, limit=20, price_min=price_min, price_max=price_max, soft=True)
            )
        seen, unique = set(), []
        for p in candidates:
            key = (p[2], p[0])
            if key not in seen:
                seen.add(key)
                unique.append(p)
        if not unique:
            return "У каталозі нічого схожого не знайшлося."
        catalog = "\n".join(
            f"SKU: {p[0]} | {p[1]} | {p[3]:.0f} грн | {p[4]} | {p[2]}"
            for p in unique[:35]
        )
        hint = f"Бюджет ≈ {budget:.0f} грн. " if budget else ""
        prompt = (
            f"Користувач шукає: «{query}». {hint}"
            f"Запропонуй до 3 альтернатив: назва, ціна, продавець, чому.\n\nКаталог:\n{catalog}"
        )
        return self._ask_ai(prompt) or "ШІ не зміг підібрати аналоги."

    def find_by_specs(self, query):
        if not self.ai_key:
            return None
        budget = self._parse_budget(query)
        price_min = int(budget * 0.5) if budget else 0
        price_max = int(budget * 1.2) if budget else 0
        clean = self._strip_budget_words(query) or query

        direct = self.search_product(clean, limit=15, price_min=price_min, price_max=price_max)
        if direct and len(direct) >= 3:
            catalog = "\n".join(
                f"SKU: {p[0]} | {p[1]} | {p[3]:.0f} грн | {p[4]} | {p[2]}"
                for p in direct[:40]
            )
            bl = f"Бюджет ≈ {budget:.0f} грн.\n" if budget else ""
            return self._ask_ai(
                f"Користувач хоче: «{query}».\n{bl}"
                f"Обери до 5 найкращих: назва, ціна, наявність, продавець, чому.\n"
                f"Тільки з каталогу.\n\nКаталог:\n{catalog}"
            )

        keywords = self._ask_ai(
            f"Користувач хоче: «{clean}».\n"
            "2–5 ключових слів для пошуку (тип українською, бренд латиницею). Тільки слова.",
            max_tokens=64,
        )
        if not keywords:
            return None
        keywords = keywords.strip().replace("\n", " ").strip("«»\"'.,;:")
        print(f"ШІ ключові слова: {keywords} | бюджет: {budget or '—'}")
        rows = self.search_product(keywords, limit=40, price_min=price_min, price_max=price_max)
        if not rows:
            rows = self.search_product(
                keywords, limit=40, price_min=price_min, price_max=price_max, soft=True
            )
        if not rows:
            return None
        catalog = "\n".join(
            f"SKU: {p[0]} | {p[1]} | {p[3]:.0f} грн | {p[4]} | {p[2]}"
            for p in rows[:40]
        )
        bl = f"Бюджет ≈ {budget:.0f} грн.\n" if budget else ""
        return self._ask_ai(
            f"Користувач хоче: «{query}».\n{bl}"
            f"Обери до 5 найкращих: назва, ціна, наявність, продавець, чому.\n"
            f"Тільки з каталогу.\n\nКаталог:\n{catalog}"
        )
