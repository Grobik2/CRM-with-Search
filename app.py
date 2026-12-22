"""
ЦВіТ — внутрішній пошук товарів.
Запуск:  python -m uvicorn app:app --host 0.0.0.0 --port 8000
"""
import os
import asyncio
import re
import base64
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Literal
from io import BytesIO

from dotenv import load_dotenv
from fastapi import Response, FastAPI, Request, HTTPException, Depends, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from sync_engine import SyncStopped, PartnerSyncEngine, PRICES_DIR, AI_MODEL, AI_URL
from offer_review import ReviewRequest, review
from web_search_util import search_web, format_web_context
from html_price_compare import (
    extract_products_from_excel,
    extract_products_from_html,
    build_compare_rows,
    rows_to_excel_bytes,
    rows_to_html_report,
)
from bulk_text import parse_product_lines, search_bulk, bulk_rows_to_excel
from order_import import parse_1c_pdf, parse_1c_xlsx
import kp_export
import brain_api
import cms_price

if not os.getenv("CVIT_PRIMARY_ENV"):
    load_dotenv()

APP_DIR = Path(__file__).resolve().parent
os.chdir(APP_DIR)

# --- CRM задач (імпорт після load_dotenv, бо CRM читає налаштування CRM_* з .env) ---
from urllib.parse import quote
from fastapi import Form
from fastapi.responses import RedirectResponse
from crm import licensing
from crm.main import app as crm_app, crm_startup, crm_shutdown
from crm.auth import user_from_request as crm_user_from_request
from crm.access import can as crm_can
from crm.config import settings as crm_settings
import projects

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")
ADMIN_USER = os.getenv("ADMIN_USER", "admin")

PARTNER_SITES = [
    {"name": "Brain (опт)", "url": "https://opt.brain.com.ua", "hint": "IT, комплектуючі"},
    {"name": "Viatec", "url": "https://viatec.ua", "hint": "відеонагляд, енергетика"},
    {"name": "Мегатек", "url": "https://megatech.odoo.com", "hint": "Odoo API"},
    {"name": "DC-Link", "url": "https://dc-link.com.ua", "hint": "партнер"},
]

PAGE_SIZE = 50
MAX_RESULTS = 100

app = FastAPI(title="ЦВіТ Пошук", docs_url=None, redoc_url=None)
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")

# CRM задач доступна за адресою /crm/ (свій логін для кожного співробітника)
app.mount("/crm", crm_app)

# Зв'язок з 1С (BAS): довідники номенклатури й контрагентів, зіставлення товарів
import onec
from onec_routes import router as onec_router
app.include_router(onec_router)


# Пошук у кабінетах постачальників без API (Playwright, автологін з .env)
import supplier_portals
from crm.auth import admin_user as crm_admin_user
app.include_router(supplier_portals.build_router(crm_admin_user))


@app.get("/portals", response_class=HTMLResponse)
async def portals_page(request: Request):
    return templates.TemplateResponse(request, "portals.html", {})


# Шаблони КП під замовників
import kp_templates
from kp_routes import router as kp_router
app.include_router(kp_router)
app.include_router(projects.router)


@app.get("/projects")
def projects_page(request: Request, u=Depends(projects.auth.current_user)):
    return templates.TemplateResponse(request, "projects.html", {})


@app.get("/sw.js")
def worker():
    return Response((APP_DIR / "static" / "sw.js").read_bytes(),media_type="application/javascript")



def _stock_rank(stock: str) -> int:
    t = (stock or "").lower()
    if any(x in t for x in ("немає", "нема", "відсут", "нет", "закінч", "під замовл")):
        return 2
    if any(x in t for x in ("наявн", "є ", "в наявності", "склад", "достатньо", "багато")) or t.strip() in ("є", "+", "так"):
        return 0
    return 1


_SKU_CACHE = {"stamp": None, "index": {}}
_SKU_LOCK = threading.Lock()


def _sku_index(conn) -> dict:
    """Індекс «нормалізований артикул → товари постачальників»; перебудовується лише після оновлення прайсів."""
    stamp = (last_sync_info.get("at"), conn.execute("SELECT COUNT(*), MAX(id) FROM products").fetchone())
    with _SKU_LOCK:
        if _SKU_CACHE["stamp"] != stamp:
            idx = {}
            for r in conn.execute("SELECT sku,name,site_name,price,in_stock,url FROM products WHERE IFNULL(sku,'') <> ''"):
                idx.setdefault(onec.norm_sku(r[0]), []).append(r)
            _SKU_CACHE.update(stamp=stamp, index=idx)
        return _SKU_CACHE["index"]


def _supplier_offers(items: list, per_item: int = 6) -> list:
    """Для кожної позиції — пропозиції з прайсів постачальників: за артикулом, артикулом у назві, схожою назвою."""
    conn = engine._connect()
    try:
        by_sku = _sku_index(conn)
        out = []
        for p in items:
            sku_n = onec.norm_sku(p.get("sku"))
            seen, offers = set(), []

            def add(r, how):
                key = (r[2], r[0], r[1])
                if key in seen:
                    return
                seen.add(key)
                offers.append({"sku": r[0] or "", "name": r[1] or "", "site": r[2] or "", "price": float(r[3] or 0),
                               "stock": r[4] or "", "url": r[5] or "", "how": how})

            for r in by_sku.get(sku_n, []) if sku_n else []:
                add(r, "артикул")
            raw_sku = str(p.get("sku") or "").strip()
            if len(offers) < per_item and len(sku_n) >= 5 and raw_sku.isascii():
                # вбудований LIKE SQLite (без Python-функції) — швидкий і нечутливий до регістру для латиниці
                for r in conn.execute("SELECT sku,name,site_name,price,in_stock,url FROM products "
                                      "WHERE name LIKE ? LIMIT 20", (f"%{raw_sku}%",)):
                    add(r, "артикул у назві")
            if not offers and p.get("name"):  # схожі назви — лише якщо за артикулом нічого немає
                for r in engine.search_product(str(p.get("name")), limit=per_item):
                    add(r, "схожа назва")
            order = {"артикул": 0, "артикул у назві": 1, "схожа назва": 2}
            offers.sort(key=lambda o: (order[o["how"]], _stock_rank(o["stock"]), o["price"] <= 0, o["price"]))
            out.append(offers[:per_item])
        return out
    finally:
        conn.close()


@app.post("/api/supplier-check")
async def api_supplier_check(request: Request):
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    items = [p for p in (body.get("items") or [])[:300] if isinstance(p, dict)]
    import asyncio as _aio
    return {"ok": True, "results": await _aio.to_thread(_supplier_offers, items)}


@app.get("/templates", response_class=HTMLResponse)
async def templates_page(request: Request):
    return templates.TemplateResponse(request, "kp_templates.html", {})


@app.get("/crm", include_in_schema=False)
async def crm_redirect():
    return RedirectResponse("/crm/")


# Сайт починається з CRM; пошук, Excel і пропозиції — лише після входу
_OPEN_PATHS = ("/crm/", "/static/")


@app.middleware("http")
async def require_crm_login(request: Request, call_next):
    path = request.url.path
    if path == "/sw.js":
        return await call_next(request)
    who = await asyncio.to_thread(crm_user_from_request, request) if not path.startswith(_OPEN_PATHS) else None
    if who:
        # Share this request's validated identity with FastAPI dependencies only.
        request.state.crm_user = who
        rights = who["rights"]
        if (not rights["chat"] and path.startswith(("/api/projects/chat", "/api/projects/groups"))) or (
            not rights["customers"] and (path == "/clients" or path.startswith("/api/projects/client"))
        ):
            return JSONResponse(status_code=403, content={"detail":"Доступ обмежено адміністратором"})
    if who and not crm_can(who, "manage_projects") and path not in ("/","/crm","/projects","/projects/") and not (path == "/api/projects" or path.startswith("/api/projects/")):
        return JSONResponse(status_code=403, content={"detail":"Для монтажника доступні задачі й проєкти"})
    if who and (path.startswith("/admin") or path in ("/templates","/portals")) and not crm_can(who, "administer"):
        return JSONResponse(status_code=403,content={"detail":"Лише для адміністратора"})
    if (crm_settings.PROTECT_SITE and path not in ("/", "/crm", "/favicon.ico")
            and not path.startswith(_OPEN_PATHS)
            and not who):
        if path.startswith("/api/") or request.method != "GET":
            return JSONResponse(status_code=401, content={"ok": False, "message": "Увійдіть у CVIT CRM"})
        return RedirectResponse("/crm/?next=" + quote(path))
    return await call_next(request)


app.middleware("http")(licensing.guard)

@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/crm/")


@app.on_event("startup")
async def _crm_start():
    await crm_startup()
    from crm import catalog_store
    await asyncio.to_thread(catalog_store.init, engine)
    onec.start_auto_sync()
    app.state.catalog = engine
    app.state.maintenance = asyncio.create_task(projects.maintain())
    from crm.monitoring import Monitor
    crm_app.state.monitor = Monitor(lambda: (last_sync_info, _sync_lock.locked()))
    app.state.monitor_task = asyncio.create_task(crm_app.state.monitor.run())


@app.on_event("shutdown")
async def _crm_stop():
    app.state.monitor_task.cancel()
    await asyncio.gather(app.state.monitor_task, return_exceptions=True)
    _sync_stop.set()
    worker = getattr(app.state, "price_worker", None)
    if worker is not None:
        await asyncio.to_thread(worker.join)
        app.state.price_worker = None
    app.state.maintenance.cancel()
    await asyncio.gather(app.state.maintenance,return_exceptions=True)
    await crm_shutdown()
security = HTTPBasic()
engine = PartnerSyncEngine()
last_sync_info = {"ok": None, "message": "Ще не синхронізовано", "at": None, "products": 0}
_sync_lock = threading.Lock()
_sync_stop = threading.Event()


def run_sync(source: str = "manual") -> dict:
    global last_sync_info
    if not licensing.writable():
        return {"ok": False, "message": "Лише перегляд"}
    if not _sync_lock.acquire(blocking=False):
        return {
            "ok": False,
            "message": "Синхронізація вже виконується",
            "products": last_sync_info.get("products") or 0,
        }
    try:
        failures = engine._load_all_prices(stop=_sync_stop)
        projects.observe(engine)
        message = "Збережено попередні прайси: " + ", ".join(failures) if failures else f"OK ({source})"
        if failures:
            projects.sync_alert(message)
        count = engine.count_products()
        last_sync_info = {
            "ok": not failures,
            "failed": list(failures),
            "message": message,
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "products": count,
        }
        return {
            "ok": not failures,
            "message": message if failures else f"Готово. У базі {count} товарів.",
            "products": count,
            "at": last_sync_info["at"],
        }
    except SyncStopped:
        return {"ok": False, "message": "Оновлення зупинено разом із сервером"}
    except Exception as e:
        projects.sync_alert("Не вдалося оновити прайси")
        last_sync_info = {
            "ok": False,
            "message": str(e),
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "products": last_sync_info.get("products") or 0,
        }
        return {"ok": False, "message": str(e), "products": last_sync_info["products"]}
    finally:
        _sync_lock.release()


def _auto_sync_loop(interval_sec: int):
    delay = 45
    while not _sync_stop.wait(delay):
        try:
            print("[auto-sync] старт…")
            run_sync(source="auto")
            print(f"[auto-sync] {last_sync_info}")
        except Exception as e:
            print(f"[auto-sync] помилка: {e}")
        delay = interval_sec


@app.on_event("startup")
def _start_auto_sync():
    _sync_stop.clear()
    try:
        hours = float(os.getenv("SYNC_INTERVAL_HOURS", "6") or "6")
    except ValueError:
        hours = 6.0
    if hours <= 0:
        print("[auto-sync] вимкнено (SYNC_INTERVAL_HOURS<=0)")
        return
    sec = max(300, int(hours * 3600))
    app.state.price_worker = threading.Thread(target=_auto_sync_loop, args=(sec,), name="price-sync", daemon=False)
    app.state.price_worker.start()
    print(f"[auto-sync] увімкнено, інтервал {hours} год")


def require_admin(credentials: HTTPBasicCredentials = Depends(security)):
    ok_user = secrets.compare_digest(credentials.username, ADMIN_USER)
    ok_pass = secrets.compare_digest(credentials.password, ADMIN_PASSWORD)
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=401,
            detail="Невірний логін або пароль",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


def _rows_to_results(rows):
    results = []
    for r in rows:
        sku, name, site, price, stock, url, chars = (list(r) + [None] * 7)[:7]
        results.append({
            "sku": sku or "",
            "name": name or "",
            "site": site or "",
            "price": float(price or 0),
            "stock": str(stock if stock is not None else ""),
            "url": url or "",
            "chars": chars or "",
        })
    return results


@app.get("/search", response_class=HTMLResponse)
def index(request: Request):
    count = 0
    try:
        count = engine.count_products()
    except Exception:
        pass
    sites = []
    try:
        sites = [{"name": n, "count": c} for n, c in engine.list_sites()]
    except Exception:
        pass
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "product_count": count,
            "ai_enabled": bool(engine.ai_key),
            "partner_sites": PARTNER_SITES,
            "brain_enabled": brain_api.configured(),
            "page_size": PAGE_SIZE,
            "max_results": MAX_RESULTS,
            "sites": sites,
            "sync_at": last_sync_info.get("at"),
            "sync_interval": float(os.getenv("SYNC_INTERVAL_HOURS", "6") or "6"),
        },
    )


@app.get("/api/brain/product")
def brain_product(request: Request, sku: str = ""):
    from crm.auth import current_user
    from crm.access import manager
    manager(current_user(request))
    try:
        product = brain_api.lookup(sku)
    except brain_api.BrainError as exc:
        raise HTTPException(502, str(exc)) from None
    return JSONResponse(product, headers={"Cache-Control": "no-store"})


@app.get("/api/search")
async def api_search(
    q: str = "",
    page: int = 1,
    limit: int = PAGE_SIZE,
    site: str = "",
    in_stock: int = 0,
    price_min: float = 0,
    price_max: float = 0,
    compare: bool = False,
    stock_filter: Literal["", "low", "out", "unknown"] = "",
):
    q = (q or "").strip()
    page = max(1, int(page or 1))
    limit = max(1, min(int(limit or PAGE_SIZE), PAGE_SIZE))
    if not q:
        return {"query": q, "count": 0, "page": page, "page_size": limit, "total_pages": 0, "results": []}
    try:
        pmin = float(price_min or 0)
    except (TypeError, ValueError):
        pmin = 0
    try:
        pmax = float(price_max or 0)
    except (TypeError, ValueError):
        pmax = 0
    rows = await asyncio.to_thread(engine.search_product,
        q,
        limit=MAX_RESULTS,
        price_min=pmin,
        price_max=pmax,
        site=(site or "").strip() or None,
        in_stock_only=bool(int(in_stock or 0)),
        stock_filter=stock_filter,
    )
    if compare:
        all_results = _rows_to_results(rows)
        from model_index import comparison_groups
        groups = comparison_groups(q, all_results)
        pages = (len(groups) + limit - 1) // limit
        page = min(page, pages or 1)
        selected = groups[(page-1)*limit:page*limit]
        return dict(query=q, count=len(all_results), page=page, page_size=limit,
                    total_pages=pages, results=[item for group in selected for item in group])
    total = len(rows)
    total_pages = max(1, (total + limit - 1) // limit) if total else 0
    if page > total_pages and total_pages:
        page = total_pages
    start = (page - 1) * limit
    chunk = _rows_to_results(rows[start:start + limit])
    return {
        "query": q,
        "count": total,
        "page": page,
        "page_size": limit,
        "total_pages": total_pages,
        "results": chunk,
    }


@app.post("/api/search-file")
async def search_file(file: UploadFile = File(...), site: str = "", price_min: float = 0,
                      price_max: float = 0, in_stock: int = 0,
                      stock_filter: Literal["", "low", "out", "unknown"] = ""):
    import file_search
    data = await file.read(file_search.MAX_BYTES + 1)
    try:
        return await asyncio.to_thread(
            file_search.search, data, Path(file.filename or "").suffix.lower(), engine,
            site=site.strip() or None, price_min=price_min, price_max=price_max,
            in_stock_only=bool(in_stock), stock_filter=stock_filter)
    except file_search.DocumentError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/sites")
def api_sites():
    try:
        sites = engine.list_sites()
    except Exception:
        sites = []
    return {"sites": [{"name": n, "count": c} for n, c in sites]}


@app.get("/api/product")
def api_product(sku: str = "", name: str = "", site: str = ""):
    prod = engine.get_product(sku=sku or "", name=name or "", site=site or "")
    if not prod:
        return JSONResponse(status_code=404, content={"ok": False, "error": "Не знайдено"})
    return {"ok": True, "product": prod}


@app.get("/api/ai-search")
def api_ai_search(q: str = ""):
    q = (q or "").strip()
    if not q:
        return {"ok": False, "text": "Введіть запит", "results": [], "count": 0}
    if not engine.ai_key:
        return {"ok": False, "text": "ШІ вимкнено: додайте AI_API_KEY у .env", "results": [], "count": 0}
    rows = engine.search_product(q, limit=MAX_RESULTS)
    results = _rows_to_results(rows)
    try:
        text = engine.find_by_specs(q)
        if not text:
            text = engine.find_ai_analogs(q)
        if not text:
            text = "ШІ не зміг сформувати відповідь." if not results else "Нижче результати пошуку."
        sites_line = "\n\nПартнери:\n" + "\n".join(
            f"• {s['name']}: {s['url']}" for s in PARTNER_SITES
        )
        web_results = search_web(q + " характеристики огляд", max_results=5)
        web_line = ""
        if web_results:
            web_line = "\n\nВідкриті джерела:\n" + "\n".join(
                f"• {r.get('title','')[:80]} — {r.get('href','')}" for r in web_results[:5]
            )
        # Додаткова коротка порада з вебом, якщо каталог порожній
        if not results and engine.ai_key:
            extra = engine._ask_ai(
                f"Користувач шукає: «{q}».\n"
                f"{format_web_context(web_results)}\n\n"
                "Дай українською короткі поради з вибору (5–8 речень) на основі відкритих джерел. "
                "Згадай типові бренди/типи. Не вигадуй наші складські ціни."
            )
            if extra:
                text = (text or "") + "\n\n" + extra
        text = (text or "") + sites_line + web_line
        return {
            "ok": True,
            "text": text,
            "results": results[:PAGE_SIZE],
            "count": len(results),
            "web": web_results,
        }
    except Exception as e:
        return {"ok": False, "text": f"Помилка ШІ: {e}", "results": results[:PAGE_SIZE], "count": len(results)}


@app.get("/api/web-search")
async def api_web_search(q: str = "", parse: int = 1):
    """Пошук в інтернеті: Google + Google Shopping + магазини UA (Serper), DuckDuckGo, ціни зі сторінок; порівняння з каталогом."""
    import asyncio
    import web_sources
    q = (q or "").strip()
    if len(q) < 2:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Введіть, що шукати"})
    res, catalog = await asyncio.gather(
        asyncio.to_thread(web_sources.web_search, q, bool(parse)),
        asyncio.to_thread(engine.search_product, q, 5),
    )
    ours = _rows_to_results(catalog)
    st = res.get("stats")
    uah = lambda v: f"{v:,.0f}".replace(",", " ")
    lines = []
    if st:
        cheapest = res["priced"][0]
        lines.append(f"В інтернеті знайдено {st['count']} пропозицій з ціною: від {uah(st['min'])} до {uah(st['max'])} грн, "
                     f"медіана {uah(st['median'])} грн. Найдешевше — {cheapest.get('shop') or cheapest.get('domain')}.")
    else:
        lines.append("Цін у видачі не знайдено — дивіться посилання нижче.")
    priced_ours = [r for r in ours if r["price"] > 0]
    if priced_ours:
        best = min(priced_ours, key=lambda r: r["price"])
        line = f"У нашому каталозі: від {uah(best['price'])} грн ({best['site']})."
        if st and st["median"]:
            diff = (st["median"] - best["price"]) / st["median"] * 100
            line += f" Це на {abs(diff):.0f}% {'нижче' if diff >= 0 else 'вище'} медіани в інтернеті."
        lines.append(line)
    if not res.get("serper"):
        lines.append("Додайте SERPER_API_KEY у .env, щоб шукати через Google і Google Shopping (зараз лише DuckDuckGo).")
    return {"ok": True, "summary": " ".join(lines), **res, "catalog": ours}


@app.post("/api/offer-review")
def api_offer_review(data: ReviewRequest):
    return review(data, engine.ai_key, AI_URL, AI_MODEL)


@app.post("/api/chat")
async def api_chat(request: Request):
    if not engine.ai_key:
        return {"ok": False, "reply": "ШІ вимкнено. Додайте AI_API_KEY у .env."}
    try:
        body = await request.json()
    except Exception:
        return {"ok": False, "reply": "Невірний запит"}
    message = (body.get("message") or "").strip()
    history = body.get("history") or []
    clarify = bool(body.get("clarify", False))
    if not message:
        return {"ok": False, "reply": "Напишіть повідомлення"}
    rows = engine.search_product(message, limit=12) or engine.search_product(message, limit=12, soft=True)
    catalog = ""
    if rows:
        catalog = "\n".join(
            f"- {r[1][:80]} | {r[3]:.0f} грн | {r[4]} | {r[2]}" for r in rows[:12]
        )
    sites = ", ".join(f"{s['name']} ({s['url']})" for s in PARTNER_SITES)
    web_q = message
    low_msg = message.lower()
    if len(message) < 100 and any(k in low_msg for k in ("камер", "відеоспост", "видеонаблюд", "nvr", "реєстратор")):
        web_q = message + " CCTV IP camera types megapixel mount"
    web_results = search_web(web_q, max_results=5)
    web_ctx = format_web_context(web_results)

    hist_txt = ""
    if history:
        hist_txt = "\n".join(
            f"{'Користувач' if h.get('role')=='user' else 'Асистент'}: {h.get('text','')[:300]}"
            for h in history[-8:]
        )

    if clarify:
        mode_block = """РЕЖИМ: можна одне уточнення.
- Спершу одразу дай 2–3 конкретні варіанти (з каталогу, якщо є збіги), зробивши розумні припущення.
- Лише в кінці, ОДНИМ коротким рядком, можеш поставити ОДНЕ питання, якщо без нього вибір справді неточний
  (напр. «Камера потрібна на вулицю чи в приміщення?»). Ніколи не став кілька питань."""
    else:
        mode_block = """РЕЖИМ: без питань.
- Не став жодних питань. Зроби розумні типові припущення й одразу дай 2–3 конкретні варіанти."""

    prompt = f"""Ти консультант з продажів компанії ЦВіТ (відеонагляд, енергетика, мережі, IT). Відповідай українською.

{mode_block}

ФОРМАТ ВІДПОВІДІ — коротко, до 8 рядків, без вступів і без довгих пояснень:
1) Одне речення: що підійде (і на яке припущення спираєшся, якщо запит неточний).
2) 2–3 варіанти списком: назва — ціна — наявність — постачальник (з каталогу ЦВіТ, якщо є).
3) За потреби один рядок «Ще знадобиться: …» (кабель, БЖ, реєстратор, кріплення).

Правила:
- Ціни й наявність бери ТІЛЬКИ з каталогу ЦВіТ нижче. Ціни з інтернету не видавай за наші.
- Якщо в каталозі нічого схожого немає — так і скажи одним рядком і назви, що шукати (тип, бренд, характеристики).
- Без технічних лекцій і переліків характеристик, лише те, що допомагає вибрати.

=== КОНТЕКСТ ===
Історія діалогу:
{hist_txt or "(початок розмови)"}

Повідомлення зараз: «{message}»

Каталог ЦВіТ (знайдено за запитом):
{catalog or "немає прямих збігів"}

{web_ctx}
"""
    reply = engine._ask_ai(prompt, max_tokens=600)
    if not reply:
        return {"ok": False, "reply": "Не вдалося отримати відповідь від ШІ."}
    return {"ok": True, "reply": reply}


@app.post("/api/photo-search")
async def api_photo_search(file: UploadFile = File(...)):
    if not engine.ai_key:
        return JSONResponse(status_code=400, content={
            "ok": False, "error": "ШІ вимкнено", "info": None, "results": [],
        })
    mime = (file.content_type or "image/jpeg").split(";")[0].strip()
    if mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
        name = (file.filename or "").lower()
        mime = "image/png" if name.endswith(".png") else ("image/webp" if name.endswith(".webp") else "image/jpeg")
    data = await file.read()
    if not data:
        return {"ok": False, "error": "Порожній файл", "info": None, "results": []}
    if len(data) > 8 * 1024 * 1024:
        return {"ok": False, "error": "Файл завеликий (макс. 8 МБ)", "info": None, "results": []}
    b64 = base64.b64encode(data).decode("ascii")
    try:
        out = engine.search_by_photo(b64, mime=mime, limit=MAX_RESULTS)
    except Exception as e:
        return {"ok": False, "error": str(e), "info": None, "results": []}
    if out.get("error") and not out.get("results"):
        return {"ok": False, "error": out["error"], "info": out.get("info"), "results": []}
    results = _rows_to_results(out.get("results") or [])
    info = out.get("info") or {}
    return {
        "ok": True, "error": None, "info": info,
        "query": info.get("search_query", ""),
        "count": len(results), "results": results[:PAGE_SIZE],
    }


@app.get("/api/ai-status")
def api_ai_status():
    if not engine.ai_key:
        return {"enabled": False, "message": "AI_API_KEY не задано"}
    try:
        msg = engine.test_ai()
        return {"enabled": msg.startswith("✅"), "message": msg}
    except Exception as e:
        return {"enabled": False, "message": str(e)}


@app.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request, _: str = Depends(require_admin)):
    count = engine.count_products()
    prices_path = APP_DIR / PRICES_DIR
    prices_path.mkdir(exist_ok=True)
    files = sorted([f.name for f in prices_path.iterdir() if f.suffix.lower() in (".xlsx", ".xlsm", ".xml")])
    return templates.TemplateResponse(request, "admin.html", {
        "product_count": count, "files": files, "prices_dir": str(prices_path),
        "ai_enabled": bool(engine.ai_key),
    })


@app.post("/admin/sync")
async def admin_sync(_: str = Depends(require_admin)):
    result = await asyncio.to_thread(run_sync, source="admin")
    if not result.get("ok"):
        return JSONResponse(status_code=500, content=result)
    return result


@app.get("/api/sync-status")
async def api_sync_status():
    try:
        hours = float(os.getenv("SYNC_INTERVAL_HOURS", "6") or "6")
    except ValueError:
        hours = 6.0
    return {
        "ok": last_sync_info.get("ok"),
        "message": last_sync_info.get("message"),
        "at": last_sync_info.get("at"),
        "products": last_sync_info.get("products") or 0,
        "interval_hours": hours,
        "brain": getattr(engine, "brain_status", ""),
    }


@app.get("/api/export")
def api_export(
    q: str = "",
    site: str = "",
    in_stock: int = 0,
    price_min: float = 0,
    price_max: float = 0,
    limit: int = 500,
    stock_filter: Literal["", "low", "out", "unknown"] = "",
):
    """Експорт результатів пошуку в Excel (.xlsx)."""
    q = (q or "").strip()
    if not q:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Вкажіть запит q"})
    try:
        pmin = float(price_min or 0)
        pmax = float(price_max or 0)
    except (TypeError, ValueError):
        pmin, pmax = 0.0, 0.0
    lim = max(1, min(int(limit or 500), 2000))
    rows = engine.search_product(
        q,
        limit=lim,
        price_min=pmin,
        price_max=pmax,
        site=(site or "").strip() or None,
        in_stock_only=bool(int(in_stock or 0)),
        stock_filter=stock_filter,
    )
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Пошук"
    headers = ["№", "Назва", "Артикул", "Ціна, грн", "Наявність", "Постачальник", "Посилання", "Характеристики"]
    ws.append(headers)
    header_font = Font(bold=True, color="FFFFFF")
    fill = PatternFill("solid", fgColor="1A6FD4")
    thin = Border(
        left=Side(style="thin", color="CCCCCC"),
        right=Side(style="thin", color="CCCCCC"),
        top=Side(style="thin", color="CCCCCC"),
        bottom=Side(style="thin", color="CCCCCC"),
    )
    for col in range(1, len(headers) + 1):
        cell = ws.cell(1, col)
        cell.font = header_font
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center")
    for i, r in enumerate(rows, 1):
        sku, name, site_name, price, stock, url, chars = (list(r) + [None] * 7)[:7]
        ws.append([
            i,
            name or "",
            sku or "",
            float(price or 0),
            stock or "",
            site_name or "",
            url or "",
            (chars or "")[:500],
        ])
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=8):
        for cell in row:
            cell.border = thin
            cell.alignment = Alignment(vertical="center", wrap_text=True)
    widths = {"A": 5, "B": 55, "C": 18, "D": 12, "E": 18, "F": 14, "G": 35, "H": 40}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    if ws.max_row >= 1:
        ws.auto_filter.ref = f"A1:H{ws.max_row}"
    ws.freeze_panes = "A2"

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    # HTTP-заголовки лише latin-1 — кирилицю в filename не можна
    from urllib.parse import quote
    from datetime import datetime as _dt
    stamp = _dt.now().strftime("%Y%m%d_%H%M")
    ascii_name = f"cvit_search_{stamp}.xlsx"
    # UTF-8 ім'я для сучасних браузерів (RFC 5987)
    utf8_name = f"cvit_{q[:30]}.xlsx".replace('"', "")
    disp = (
        f'attachment; filename="{ascii_name}"; '
        f"filename*=UTF-8''{quote(utf8_name)}"
    )
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": disp},
    )




@app.post("/api/export-selected")
async def api_export_selected(request: Request):
    """Експорт у вигляді комерційної пропозиції ЦВіТ."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    items = body.get("items") or []
    if not items:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Немає вибраних товарів"})
    if len(items) > 500:
        items = items[:500]

    customer = (body.get("customer") or "").strip() or "________________"
    note = (body.get("note") or "").strip()
    proposal_no = (body.get("number") or "").strip()
    tpl = None
    if body.get("template_id"):
        try:
            tpl = kp_templates.get_template(int(body.get("template_id")))
        except (TypeError, ValueError):
            tpl = None
    tpl = tpl or {}
    # кількість за замовчуванням 1, можна передати qty в items
    vat_rate = 0.20  # ПДВ 20%

    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill, NamedStyle
    from openpyxl.utils import get_column_letter
    from datetime import datetime as _dt
    from copy import copy

    wb = Workbook()
    ws = wb.active
    ws.title = "КП"

    thin = Border(
        left=Side(style="thin", color="000000"),
        right=Side(style="thin", color="000000"),
        top=Side(style="thin", color="000000"),
        bottom=Side(style="thin", color="000000"),
    )
    thick_bottom = Border(bottom=Side(style="medium", color="000000"))
    header_fill = PatternFill("solid", fgColor="D9E2F3")
    total_fill = PatternFill("solid", fgColor="C6EFCE")
    section_fill = PatternFill("solid", fgColor="FFF2CC")
    accent = tpl.get("accent") or "1F4E79"
    blue_font = Font(name="Arial", size=11, bold=True, color=accent)
    title_font = Font(name="Arial", size=16, bold=True)
    normal = Font(name="Arial", size=10)
    bold = Font(name="Arial", size=10, bold=True)
    small = Font(name="Arial", size=9)

    # друк: на одну сторінку завширшки, А4 книжкова
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "portrait"

    # Ширини колонок: A №  B Назва  C К-сть  D Од.  E Ціна  F Сума
    widths = {"A": 5, "B": 55, "C": 8, "D": 10, "E": 12, "F": 14}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w

    # --- Шапка компанії ---
    ws.merge_cells("A1:C4")
    ws.merge_cells("D1:F4")
    left = (
        'PRIVATE ENTERPRISE "CENTER OF HIGH\n'
        'INFORMATION TECHNOLOGY"\n'
        "Ukraine, 79016, Lviv, Yar.Mudroho str, 2/3\n"
        "Tel. / Fax (032) 233-86-32\n"
        "www.cvt.com.ua, sales@cvt.com.ua"
    )
    right = (
        "Приватне підприємство\n"
        "«ЦЕНТР ВИСОКИХ ІНФОРМАЦІЙНИХ\n"
        "ТЕХНОЛОГІЙ»\n"
        "Україна, 79016 м. Львів, вул. Яр. Мудрого, 2/3\n"
        "Тел./факс (032) 233-86-32\n"
        "www.cvt.com.ua, sales@cvt.com.ua"
    )
    if tpl.get("header_left"):
        left = tpl["header_left"]
    if tpl.get("header_right"):
        right = tpl["header_right"]
    logo = kp_templates.logo_path(tpl)
    if logo:
        try:
            from openpyxl.drawing.image import Image as _XLImage
            img = _XLImage(logo)
            ratio = 60 / max(1, img.height)
            img.height, img.width = 60, int(img.width * ratio)
            ws.add_image(img, "A1")
            left = ""  # логотип замість лівого блоку
        except Exception as e:
            print(f"[КП] логотип не вставлено: {e}")
    ws["A1"] = left
    ws["D1"] = right
    ws["A1"].font = small
    ws["D1"].font = small
    ws["A1"].alignment = Alignment(wrap_text=True, vertical="top")
    ws["D1"].alignment = Alignment(wrap_text=True, vertical="top", horizontal="right")

    # Лінія
    for col in range(1, 7):
        ws.cell(5, col).border = Border(bottom=Side(style="medium", color=accent))

    ws.merge_cells("A7:F7")
    ws["A7"] = tpl.get("title") or "Комерційна пропозиція"
    ws["A7"].font = title_font
    ws["A7"].alignment = Alignment(horizontal="center")

    ws.merge_cells("A8:F8")
    today = _dt.now()
    months_ua = [
        "", "січня", "лютого", "березня", "квітня", "травня", "червня",
        "липня", "серпня", "вересня", "жовтня", "листопада", "грудня",
    ]
    date_str = f"{today.day} {months_ua[today.month]} {today.year} р."
    no_str = proposal_no or today.strftime("%d%m")
    ws["A8"] = f"№{no_str} від {date_str}"
    ws["A8"].font = Font(name="Arial", size=11)
    ws["A8"].alignment = Alignment(horizontal="center")

    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont
    ws.merge_cells("A10:F10")
    ws["A10"] = CellRichText(TextBlock(InlineFont(rFont="Arial", sz=10, b=True), "Замовник: "),
                             TextBlock(InlineFont(rFont="Arial", sz=10), customer))

    r_ = 11
    if note:
        ws.merge_cells(start_row=r_, start_column=1, end_row=r_, end_column=6)
        ws.cell(r_, 1, CellRichText(TextBlock(InlineFont(rFont="Arial", sz=10, b=True), "Примітка: "),
                                    TextBlock(InlineFont(rFont="Arial", sz=10), note)))
        r_ += 1
    if tpl.get("intro"):
        ws.merge_cells(start_row=r_, start_column=1, end_row=r_, end_column=6)
        c = ws.cell(r_, 1, tpl["intro"])
        c.font = normal
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[r_].height = max(15, 15 * (tpl["intro"].count("\n") + 1 + len(tpl["intro"]) // 110))
        r_ += 1
    header_row = r_ + 1

    # Заголовки таблиці
    headers = ["№", "Назва", "К-сть", "Од. вим.", "Ціна, грн.", "Сума, грн."]
    for col, h in enumerate(headers, 1):
        cell = ws.cell(header_row, col, h)
        cell.font = bold
        cell.fill = header_fill
        cell.border = thin
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # Товари
    row = header_row + 1
    grand_total = 0.0
    for i, p in enumerate(items, 1):
        if not isinstance(p, dict):
            continue
        name = p.get("name") or ""
        try:
            qty = float(p.get("qty") or 1)
        except (TypeError, ValueError):
            qty = 1.0
        if qty <= 0:
            qty = 1.0
        try:
            base = float(p.get("price") or 0)
        except (TypeError, ValueError):
            base = 0.0
        try:
            markup = float(p.get("markup") or 0)
        except (TypeError, ValueError):
            markup = 0.0
        # ціна для клієнта: фіксована → роздріб − знижка → закупка + націнка
        price = kp_templates.client_price(p, tpl)
        line_sum = round(qty * price, 2)
        grand_total += line_sum

        values = [i, name, qty, p.get("unit") or "шт", price, line_sum]
        for col, val in enumerate(values, 1):
            cell = ws.cell(row, col, val)
            cell.font = normal
            cell.border = thin
            cell.alignment = Alignment(
                vertical="center",
                wrap_text=(col == 2),
                horizontal="center" if col != 2 else "left",
            )
        ws.cell(row, 3).number_format = "0"
        ws.cell(row, 5).number_format = "#,##0.00"
        ws.cell(row, 6).number_format = "#,##0.00"
        row += 1

    # Разом
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=5)
    cell = ws.cell(row, 1, "Разом:")
    cell.font = bold
    cell.fill = total_fill
    cell.alignment = Alignment(horizontal="right")
    cell.border = thin
    for col in range(2, 6):
        c = ws.cell(row, col)
        c.fill = total_fill
        c.border = thin
    cell_sum = ws.cell(row, 6, round(grand_total, 2))
    cell_sum.font = bold
    cell_sum.fill = total_fill
    cell_sum.border = thin
    cell_sum.number_format = "#,##0.00"
    row += 1

    # ПДВ
    vat = round(grand_total * vat_rate / (1 + vat_rate), 2)  # ПДВ у складі суми
    # Якщо ціни без ПДВ — можна рахувати grand_total * 0.2; для КП часто «в т.ч. ПДВ»
    vat_in = round(grand_total * vat_rate / (1 + vat_rate), 2)
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=5)
    cell = ws.cell(row, 1, "В тому числі ПДВ:")
    cell.font = normal
    cell.fill = total_fill
    cell.alignment = Alignment(horizontal="right")
    cell.border = thin
    for col in range(2, 6):
        c = ws.cell(row, col)
        c.fill = total_fill
        c.border = thin
    cell_vat = ws.cell(row, 6, vat_in)
    cell_vat.font = normal
    cell_vat.fill = total_fill
    cell_vat.border = thin
    cell_vat.number_format = "#,##0.00"
    row += 2

    if tpl.get("terms"):
        ws.cell(row, 1, "Умови:").font = bold
        row += 1
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=6)
        c = ws.cell(row, 1, tpl["terms"])
        c.font = normal
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.row_dimensions[row].height = max(15, 15 * (tpl["terms"].count("\n") + 1 + len(tpl["terms"]) // 110))
        row += 2

    ws.cell(row, 1, "Виписав:")
    ws.cell(row, 1).font = normal
    row += 2
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=3)
    ws.cell(row, 1, tpl.get("signature") or 'ПП "Центр високих інформаційних технологій"')
    ws.cell(row, 1).font = small
    ws.merge_cells(start_row=row, start_column=4, end_row=row, end_column=6)
    ws.cell(row, 4, "________________________")
    ws.cell(row, 4).font = normal
    ws.cell(row, 4).alignment = Alignment(horizontal="right")

    # Другий аркуш — деталі з постачальниками (внутрішній)
    ws2 = wb.create_sheet("Деталі (внутрішнє)")
    ws2.append(["№", "Назва", "Артикул", "Код 1С", "К-сть", "Закупка", "Роздріб", "Знижка %", "Ціна клієнту",
                "Сума", "Маржа", "Наявність", "Постачальник", "Посилання"])
    for col in range(1, 15):
        ws2.cell(1, col).font = bold
        ws2.cell(1, col).fill = header_fill
    for i, p in enumerate(items, 1):
        if not isinstance(p, dict):
            continue
        try:
            qty = float(p.get("qty") or 1) or 1
        except (TypeError, ValueError):
            qty = 1
        try:
            price = float(p.get("price") or 0)
        except (TypeError, ValueError):
            price = 0
        cp = kp_templates.client_price(p, tpl)
        ws2.append([
            i,
            p.get("name") or "",
            p.get("sku") or "",
            p.get("code") or "",
            qty,
            price,
            float(p.get("retail") or 0) or "",
            p.get("discount_pct") if p.get("discount_pct") not in (None, "") and float(p.get("retail") or 0) > 0 else "",
            cp,
            round(qty * cp, 2),
            round(qty * (cp - price), 2) if price else "",
            p.get("stock") or "",
            p.get("site") or "",
            p.get("url") or "",
        ])
    for col, w in enumerate([5, 50, 16, 12, 8, 12, 12, 9, 12, 12, 12, 16, 14, 30], 1):
        ws2.column_dimensions[get_column_letter(col)].width = w

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    stamp = _dt.now().strftime("%Y%m%d_%H%M")
    ascii_name = f"KP_CVIT_{stamp}.xlsx"
    if body.get("customer_ref"):
        from crm import customers
        summary = dict(number=no_str, title=ws["A7"].value, total=grand_total)
        await asyncio.to_thread(customers.record_quote, body["customer_ref"], summary,
                                "Excel", crm_user_from_request(request))
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{ascii_name}"'},
    )



@app.post("/api/export-1c")
async def api_export_1c(request: Request):
    """Простий Excel для імпорту в 1С: Артикул, Назва, Кількість, Ціна, Од."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    items = body.get("items") or []
    if not items:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Немає вибраних товарів"})
    if len(items) > 500:
        items = items[:500]

    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    from datetime import datetime as _dt

    wb = Workbook()
    ws = wb.active
    ws.title = "1C"
    headers = ["Артикул", "Назва", "Кількість", "Ціна", "Сума", "Од.", "Постачальник",
               "Код 1С", "Артикул 1С", "Назва в 1С", "Статус 1С"]
    items = [p for p in items if isinstance(p, dict)]
    matches = onec.match_items(items) if onec.enabled() else [None] * len(items)
    status_txt = {"linked": "є в 1С", "sku": "є в 1С (артикул)", "name": "є в 1С (назва)",
                  "ambiguous": "кілька збігів — перевірити", "new": "НОВИЙ — немає в 1С"}
    new_fill = PatternFill("solid", fgColor="FFF2CC")
    ws.append(headers)
    header_font = Font(bold=True, color="FFFFFF")
    fill = PatternFill("solid", fgColor="1A6FD4")
    thin = Border(
        left=Side(style="thin", color="CCCCCC"),
        right=Side(style="thin", color="CCCCCC"),
        top=Side(style="thin", color="CCCCCC"),
        bottom=Side(style="thin", color="CCCCCC"),
    )
    for col in range(1, len(headers) + 1):
        cell = ws.cell(1, col)
        cell.font = header_font
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center")
    for p, m in zip(items, matches):
        try:
            qty = float(p.get("qty") or 1) or 1
        except (TypeError, ValueError):
            qty = 1.0
        try:
            base = float(p.get("price") or 0)
        except (TypeError, ValueError):
            base = 0.0
        try:
            markup = float(p.get("markup") or 0)
        except (TypeError, ValueError):
            markup = 0.0
        price = kp_templates.client_price(p)
        ws.append([
            p.get("sku") or "",
            p.get("name") or "",
            qty,
            price,
            round(qty * price, 2),
            "шт",
            p.get("site") or "",
            *(((m or {}).get("onec") or {}).get(k, "") for k in ("code", "sku", "name")),
            status_txt.get((m or {}).get("status"), "") if m else "1С не підключено",
        ])
        if m and m.get("status") in ("new", "ambiguous"):
            for c in ws[ws.max_row]:
                c.fill = new_fill
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=len(headers)):
        for cell in row:
            cell.border = thin
    from openpyxl.utils import get_column_letter
    for i, w in enumerate([18, 55, 10, 12, 12, 8, 16, 12, 16, 45, 24], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{ws.max_row}"
    ws.freeze_panes = "A2"

    # Реквізити пропозиції та покупець з 1С — окремим аркушем, щоб таблиця товарів лишалась «чистою» для імпорту
    buyer = onec.get_partner(body.get("customer_ref") or "") if onec.enabled() else None
    req = wb.create_sheet("Реквізити")
    for row in [
        ("Покупець", (buyer or {}).get("name") or body.get("customer") or ""),
        ("Код покупця в 1С", (buyer or {}).get("code") or ""),
        ("ЄДРПОУ / ІПН", (buyer or {}).get("edrpou") or (buyer or {}).get("ipn") or ""),
        ("Статус покупця", ("є в 1С" if buyer else ("НОВИЙ — немає в 1С" if body.get("customer") else ""))),
        ("№ пропозиції", body.get("number") or ""),
        ("Дата", _dt.now().strftime("%d.%m.%Y")),
        ("Позицій нових (немає в 1С)", sum(1 for m in matches if m and m.get("status") == "new")),
    ]:
        req.append(row)
    for c in req["A"]:
        c.font = Font(bold=True)
    req.column_dimensions["A"].width = 30
    req.column_dimensions["B"].width = 50

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    stamp = _dt.now().strftime("%Y%m%d_%H%M")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="1C_import_{stamp}.xlsx"'},
    )


@app.get("/api/nomenclature")
def api_nomenclature(
    q: str = "",
    page: int = 1,
    limit: int = 50,
    site: str = "",
):
    """Номенклатура — перегляд каталогу з бази."""
    page = max(1, int(page or 1))
    limit = max(1, min(int(limit or 50), 100))
    q = (q or "").strip()
    site = (site or "").strip()
    offset = (page - 1) * limit
    try:
        data = engine.list_nomenclature(q=q, site=site or None, limit=limit, offset=offset)
    except Exception as e:
        return JSONResponse(status_code=500, content={"ok": False, "error": str(e)})
    return data


@app.get("/clients", response_class=HTMLResponse)
async def clients_page(request: Request):
    return templates.TemplateResponse(request, "clients.html", {})


@app.get("/nomenclature", response_class=HTMLResponse)
def nomenclature_page(request: Request):
    count = 0
    sites = []
    try:
        count = engine.count_products()
        sites = [{"name": n, "count": c} for n, c in engine.list_sites()]
    except Exception:
        pass
    return templates.TemplateResponse(
        request,
        "nomenclature.html",
        {"product_count": count, "sites": sites},
    )


@app.post("/admin/upload")
async def admin_upload(_: str = Depends(require_admin), file: UploadFile = File(...)):
    name = file.filename or "upload.bin"
    ext = Path(name).suffix.lower()
    if ext not in (".xlsx", ".xlsm", ".xml", ".xls", ".json"):
        raise HTTPException(400, "Лише .xlsx, .xlsm, .xls, .json або .xml")
    prices_path = APP_DIR / PRICES_DIR
    prices_path.mkdir(exist_ok=True)
    dest = prices_path / Path(name).name
    payload = await file.read()
    info = ""
    if ext in (".xlsx", ".xlsm"):
        try:
            site = await asyncio.to_thread(cms_price.identify, BytesIO(payload))
            if ext == ".xlsm" and site != cms_price.HAGER:
                raise HTTPException(400, "Для .xlsm підтримується лише прайс Hager-Berker від CMS.")
            if site == cms_price.QUOTE:
                raise HTTPException(400, "Це КП CVIT із цінами клієнта. Оберіть прайс постачальника.")
            if site:
                rows = await asyncio.to_thread(cms_price.parse, BytesIO(payload), site)
                info = f" · {site} · {len(rows)} позицій · закупівля зі знижкою 35%"
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(400, "Не вдалося перевірити Excel. Перевірте формат прайсу й ціни.") from exc
    dest.write_bytes(payload)
    msg = f"Збережено: {dest.name}{info}"
    if ext == ".xls":
        import neo_price
        if not neo_price.is_neo(dest):
            dest.unlink(missing_ok=True)
            raise HTTPException(400, "Цей .xls не схожий на прайс Neoservice. Інші прайси завантажуйте як .xlsx або .xml")
        # старі прайси Neoservice більше не потрібні — лишаємо тільки новий
        old = [f for f in prices_path.glob("*.xls") if f != dest and neo_price.is_neo(f)]
        for f in old:
            f.unlink(missing_ok=True)
        msg += " (прайс Neoservice" + (f", замінено старий: {', '.join(f.name for f in old)}" if old else "") + "). Натисніть «Синхронізувати»."
    if ext == ".json":
        import infotech_price
        if not infotech_price.is_infotech(dest):
            dest.unlink(missing_ok=True)
            raise HTTPException(400, "Цей .json не схожий на прайс Infotech")
        old = [f for f in prices_path.glob("*.json") if f != dest and infotech_price.is_infotech(f)]
        for f in old:
            f.unlink(missing_ok=True)
        msg += " (прайс Infotech" + (f", замінено старий: {', '.join(f.name for f in old)}" if old else "") + "). Натисніть «Синхронізувати»."
    return {"ok": True, "message": msg}



@app.post("/api/compare-excel")
async def api_compare_excel(file: UploadFile = File(...)):
    """
    Завантажити Excel/HTML зі списком товарів:
    1) роздрібні ціни з інтернету
    2) ціни постачальників з каталогу
    3) повернути Excel-звіт
    """
    name = (file.filename or "upload").lower()
    raw = await file.read()
    if not raw:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Порожній файл"})
    if len(raw) > 8 * 1024 * 1024:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Файл завеликий (макс 8 МБ)"})

    try:
        if name.endswith((".xlsx", ".xlsm")):
            products = extract_products_from_excel(raw, max_items=20)
        elif name.endswith((".html", ".htm")):
            products = extract_products_from_html(raw.decode("utf-8", errors="ignore"), max_items=20)
        else:
            return JSONResponse(
                status_code=400,
                content={"ok": False, "message": "Підтримуються .xlsx, .xlsm, .html"},
            )
    except Exception as e:
        return JSONResponse(status_code=400, content={"ok": False, "message": f"Не вдалося прочитати: {e}"})

    if not products:
        return JSONResponse(
            status_code=400,
            content={"ok": False, "message": "У файлі не знайдено товарів (перевірте колонки Назва / Артикул)"},
        )

    try:
        rows = build_compare_rows(products, engine)
        xlsx = rows_to_excel_bytes(rows, title=f"Порівняння цін · {file.filename or 'file'}")
    except Exception as e:
        return JSONResponse(status_code=500, content={"ok": False, "message": str(e)})

    from datetime import datetime as _dt
    stamp = _dt.now().strftime("%Y%m%d_%H%M")
    from io import BytesIO
    buf = BytesIO(xlsx)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="cvit_price_compare_{stamp}.xlsx"'},
    )


@app.post("/api/compare-excel-preview")
async def api_compare_excel_preview(file: UploadFile = File(...)):
    """Те саме порівняння, але JSON для прев'ю на сторінці (+ HTML-звіт у полі html)."""
    name = (file.filename or "upload").lower()
    raw = await file.read()
    if not raw:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Порожній файл"})
    if len(raw) > 8 * 1024 * 1024:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Файл завеликий"})

    try:
        if name.endswith((".xlsx", ".xlsm")):
            products = extract_products_from_excel(raw, max_items=15)
        elif name.endswith((".html", ".htm")):
            products = extract_products_from_html(raw.decode("utf-8", errors="ignore"), max_items=15)
        else:
            return JSONResponse(status_code=400, content={"ok": False, "message": "Лише .xlsx / .html"})
    except Exception as e:
        return JSONResponse(status_code=400, content={"ok": False, "message": str(e)})

    if not products:
        return {"ok": False, "message": "Товарів не знайдено", "count": 0, "rows": []}

    rows = build_compare_rows(products, engine)
    html = rows_to_html_report(rows, title="Порівняння цін (роздріб → постачальники)")
    # полегшений JSON без зайвих джерел
    light = []
    for r in rows:
        bs = r.get("best_supplier") or {}
        light.append({
            "name": r.get("name"),
            "sku": r.get("sku"),
            "qty": r.get("qty"),
            "price_in_file": r.get("price_in_file"),
            "retail_price": r.get("retail_price"),
            "supplier_price": bs.get("price"),
            "supplier_site": bs.get("site"),
            "supplier_name": bs.get("name"),
            "stock": bs.get("stock"),
            "suppliers_count": len(r.get("suppliers") or []),
        })
    return {"ok": True, "count": len(light), "rows": light, "html": html}



def _count_safe():
    try:
        return engine.count_products()
    except Exception:
        return 0


@app.get("/excel", response_class=HTMLResponse)
async def excel_page(request: Request):
    return templates.TemplateResponse(request, "excel.html", {"product_count": _count_safe()})


@app.get("/proposal", response_class=HTMLResponse)
def proposal_page(request: Request, project: int | None = None):
    data = projects.snapshot(project, projects.auth.current_user(request)) if project else None
    rights = (getattr(request.state, "crm_user", None) or {}).get("rights", {})
    if project and not rights.get("project_edit", True):
        return RedirectResponse("/projects?job=" + str(project))
    response = templates.TemplateResponse(request, "proposal.html", {
        "product_count": _count_safe(), "project": data, "can_create": rights.get("project_create", True)})
    response.headers["Cache-Control"]="no-store"
    return response


def _search_query(name: str) -> str:
    """Довга назва з 1С → короткий пошуковий запит (без лапок, розмірів і зайвих чисел)."""
    s = re.sub(r'["|()\[\],;:«»]', " ", name or "")
    toks = [t for t in s.split() if re.search(r"[A-Za-zА-Яа-яІіЇїЄєҐґ]", t)]
    return " ".join(toks[:6]) or (name or "")[:70]


def _mark_approx(r):
    """Збіг, у якому не сходяться числа з назви (8 роз. ↔ 6 роз.), позначаємо як «схожий»."""
    name = r.get("name") or ""
    nums = set(re.findall(r"\d+", name))
    # латинські слова з запиту — бренд/модель (Qoltec, Legrand, Mosaic); загальні терміни не враховуємо
    common = {"utp", "ftp", "stp", "sftp", "poe", "usb", "led", "rj", "cat", "dual", "type", "black", "white", "wifi",
              "wi-fi", "lan", "ups", "dc", "ac", "pvc", "lszh", "hdmi", "rack", "ip", "hd", "full", "mm", "cm", "pro", "max", "plus"}
    brands = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]{2,}", name) if w.lower() not in common}
    for sup in r.get("suppliers") or []:
        if sup.get("approx"):
            continue
        sname = (sup.get("name") or "")
        slow = f"{sname} {sup.get('sku') or ''}".lower()
        other = set(re.findall(r"\d+", sname))
        if nums and other and not (nums & other):
            sup["approx"] = True
        elif nums and len(nums - other) > max(1, len(nums) // 2):
            sup["approx"] = True
        elif brands and not any(b in slow for b in brands):
            sup["approx"] = True


_MODEL_RE = re.compile(r"[A-Za-z0-9]+(?:[-/.][A-Za-z0-9]+)+|[A-Za-z]+\d[A-Za-z0-9]*|\d+[A-Za-z][A-Za-z0-9]*")


def _project_fallback(rows):
    """Позиції без збігу: шукаємо за основою моделі (DS-2CD1043G2-I → DS-2CD1043G2), позначаємо як «схожий»."""
    for r in rows:
        if r.get("suppliers"):
            continue
        text = f"{r.get('sku') or ''} {r.get('name') or ''}"
        models = sorted({m for m in _MODEL_RE.findall(text) if len(m) >= 6 and re.search(r"\d", m)}, key=len, reverse=True)
        hits = []
        conn = engine._connect()
        try:
            for m in models[:3]:
                variants = [m]
                parts = re.split(r"[-/.]", m)
                while len(parts) > 1 and len("-".join(parts[:-1])) >= 6:
                    parts = parts[:-1]
                    variants.append("-".join(parts))
                for v in variants:
                    hits = conn.execute(
                        "SELECT sku,name,site_name,price,in_stock,url FROM products "
                        "WHERE (PYLOWER(name) LIKE PYLOWER(?) OR PYLOWER(IFNULL(sku,'')) LIKE PYLOWER(?)) AND price>0 "
                        "ORDER BY price LIMIT 5", (f"%{v}%", f"%{v}%")).fetchall()
                    if hits:
                        break
                if hits:
                    break
        finally:
            conn.close()
        if hits:
            r["suppliers"] = [{"sku": h[0] or "", "name": h[1] or "", "site": h[2] or "", "price": float(h[3] or 0),
                               "stock": h[4] or "", "url": h[5] or "", "approx": True} for h in hits]
            r["best_supplier"] = r["suppliers"][0]
            r["found"] = True


@app.post("/api/project-excel")
async def api_project_excel(
    file: UploadFile | None = File(None),
    text: str = Form(""),
    with_retail: int = Form(0),
    search: int = Form(1),
    fmt: str = Form("json"),
):
    """Проєкт (специфікація, замовлення з 1С) з Excel/PDF або тексту → пошук кожної позиції в каталозі постачальників."""
    products = []
    meta = {}
    if file is not None and file.filename:
        raw = await file.read()
        if len(raw) > 8 * 1024 * 1024:
            return JSONResponse(status_code=400, content={"ok": False, "message": "Файл завеликий (макс. 8 МБ)"})
        name = file.filename.lower()
        try:
            if name.endswith(".pdf"):
                products, meta = parse_1c_pdf(raw)
                if not products:
                    return JSONResponse(status_code=400, content={"ok": False, "message":
                        "У PDF не знайшов таблиці товарів. Підтримуються документи з 1С (замовлення, рахунок, КП)."})
            elif name.endswith((".xlsx", ".xlsm")):
                parsed = parse_1c_xlsx(raw)
                if parsed:
                    products, meta = parsed
                else:
                    products = extract_products_from_excel(raw, max_items=200)
            elif name.endswith((".html", ".htm")):
                products = extract_products_from_html(raw.decode("utf-8", errors="ignore"), max_items=200)
            else:
                return JSONResponse(status_code=400, content={"ok": False, "message": "Підтримуються .xlsx, .xlsm, .pdf або .html"})
        except Exception as e:
            return JSONResponse(status_code=400, content={"ok": False, "message": f"Не вдалося прочитати файл: {e}"})
    elif text.strip():
        products = parse_product_lines(text, max_items=200)
    else:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Завантажте файл або вставте список"})
    if not products:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Не знайшов товарів. Перевірте колонки «Назва» / «Артикул»."})

    products = products[:200]
    import asyncio
    if search:
        queries = [{"name": _search_query(p.get("name") or ""), "sku": p.get("sku") or "", "qty": p.get("qty") or 1}
                   for p in products]
        rows = await asyncio.to_thread(search_bulk, queries, engine, bool(with_retail), 15)
        await asyncio.to_thread(_project_fallback, rows)
    else:
        rows = [{"suppliers": [], "best_supplier": None, "found": False, "retail_price": None} for _ in products]
    # повернути дані з документа: назва, розділ, код, од., ціна, знижка
    for r, p in zip(rows, products):
        r["name"] = p.get("name")
        r["sku"] = p.get("sku") or ""
        r["qty"] = p.get("qty") or 1
        r["price_in_file"] = p.get("price_in_file") if p.get("price_in_file") is not None else p.get("price")
        r["section"] = p.get("section") or ""
        r["code"] = p.get("code") or ""
        r["unit"] = p.get("unit") or "шт"
        gross = (r["price_in_file"] or 0) * (r["qty"] or 1)
        r["discount_pct"] = round((p.get("discount") or 0) / gross * 100, 8) if gross else 0
        _mark_approx(r)

    if fmt == "xlsx":
        xlsx = bulk_rows_to_excel(rows, title="Проєкт з Excel · ЦВіТ")
        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        return StreamingResponse(
            BytesIO(xlsx),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="cvit_project_{stamp}.xlsx"'},
        )
    return {
        "ok": True,
        "count": len(rows),
        "found": sum(1 for r in rows if r.get("suppliers")),
        "meta": meta,
        "searched": bool(search),
        "rows": [{
            "name": r.get("name"), "sku": r.get("sku"), "qty": r.get("qty"),
            "price_in_file": r.get("price_in_file"), "retail_price": r.get("retail_price"),
            "section": r.get("section"), "code": r.get("code"), "unit": r.get("unit"),
            "discount_pct": r.get("discount_pct"),
            "suppliers": r.get("suppliers") or [],
            "best": r.get("best_supplier"),
        } for r in rows],
    }


@app.post("/api/export-kp")
async def api_export_kp(request: Request):
    """КП у вигляді документа 1С: розділи, код, знижка, сума прописом. fmt = xlsx | html | pdf."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний запит"})
    if not body.get("items"):
        return JSONResponse(status_code=400, content={"ok": False, "message": "Пропозиція порожня"})
    me = crm_user_from_request(request) or {}
    tpl = None
    if body.get("template_id"):
        try:
            tpl = kp_templates.get_template(int(body.get("template_id")))
        except (TypeError, ValueError):
            tpl = None
    model = kp_export.build_model(body, manager=me.get("name") or "", tpl=tpl or {})
    from crm import administration, customers
    kp_export.personalize(model, administration.profile(), administration.public().get("logo") or "", body.get("design"))
    if body.get("fmt") in ("html", "pdf"):
        html = kp_export.to_html(model)
        headers = {"Cache-Control": "no-store"}
        if body["fmt"] == "html":
            return HTMLResponse(html, headers=headers)
        try:
            pdf = await asyncio.wait_for(kp_export.to_pdf(html), timeout=45)
        except Exception:
            return JSONResponse(status_code=503, content={"message": "PDF недоступний. Скористайтеся друком у браузері."})
        if not me.get("license", {}).get("readonly"):
            await asyncio.to_thread(customers.record_quote, body.get("customer_ref"), model, "PDF", me)
        headers["Content-Disposition"] = 'inline; filename="proposal.pdf"'
        return Response(pdf, media_type="application/pdf", headers=headers)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    workbook = kp_export.to_xlsx(model)
    if not me.get("license", {}).get("readonly"):
        await asyncio.to_thread(customers.record_quote, body.get("customer_ref"), model, "Excel", me)
    return StreamingResponse(
        BytesIO(workbook),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="KP_{stamp}.xlsx"'},
    )


@app.get("/bulk", response_class=HTMLResponse)
async def bulk_page(request: Request):
    count = 0
    try:
        count = engine.count_products()
    except Exception:
        pass
    return templates.TemplateResponse(
        request,
        "bulk.html",
        {"product_count": count, "ai_enabled": bool(os.getenv("AI_API_KEY") or os.getenv("GROQ_API_KEY"))},
    )


@app.post("/api/bulk-search")
async def api_bulk_search(request: Request):
    """Масовий пошук з тексту → JSON прев'ю."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    text = (body.get("text") or "").strip()
    if not text:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Вставте текст зі списком товарів"})
    with_retail = bool(body.get("with_retail"))
    max_items = min(int(body.get("max_items") or 60), 80)
    products = parse_product_lines(text, max_items=max_items)
    if not products:
        return {"ok": False, "message": "Не вдалося виділити товари з тексту", "count": 0, "rows": []}
    rows = search_bulk(products, engine, with_retail=with_retail, retail_limit=12)
    light = []
    for r in rows:
        bs = r.get("best_supplier") or {}
        light.append({
            "name": r.get("name"),
            "sku": r.get("sku") or bs.get("sku"),
            "qty": r.get("qty"),
            "found": r.get("found"),
            "supplier_site": bs.get("site"),
            "supplier_name": bs.get("name"),
            "supplier_price": bs.get("price"),
            "stock": bs.get("stock"),
            "url": bs.get("url"),
            "retail_price": r.get("retail_price"),
        })
    return {
        "ok": True,
        "count": len(light),
        "found": sum(1 for x in light if x.get("found")),
        "rows": light,
    }


@app.post("/api/bulk-search-excel")
async def api_bulk_search_excel(request: Request):
    """Масовий пошук з тексту → Excel."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Невірний JSON"})
    text = (body.get("text") or "").strip()
    if not text:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Порожній текст"})
    with_retail = bool(body.get("with_retail"))
    max_items = min(int(body.get("max_items") or 60), 80)
    products = parse_product_lines(text, max_items=max_items)
    if not products:
        return JSONResponse(status_code=400, content={"ok": False, "message": "Товарів не розпізнано"})
    rows = search_bulk(products, engine, with_retail=with_retail, retail_limit=12)
    xlsx = bulk_rows_to_excel(rows, title="Масовий пошук ЦВіТ")
    from io import BytesIO
    from datetime import datetime as _dt
    stamp = _dt.now().strftime("%Y%m%d_%H%M")
    return StreamingResponse(
        BytesIO(xlsx),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="cvit_bulk_search_{stamp}.xlsx"'},
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=False)
