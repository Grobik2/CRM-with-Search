"""
Пошук у кабінетах постачальників, у яких немає API.

Як працює:
  * кожен постачальник описаний у PORTALS нижче (адреса, сторінка входу, за потреби — селектори);
  * логіни/паролі беруться ТІЛЬКИ з .env:  SUP_<KEY>_LOGIN, SUP_<KEY>_PASSWORD
    (для Kvazar ще SUP_KVAZAR_CERT=шлях до .pfx і SUP_KVAZAR_CERT_PASSWORD);
  * браузер (Playwright/Chromium) працює в окремому процесі portal_worker.py,
    входить у кабінет, зберігає сесію в data/portals/sessions/ і далі шукає без повторного входу;
  * сайти з капчею чи SMS — кнопка «Увійти вручну» на сторінці /portals: на сервері
    відкривається звичайне вікно браузера, людина входить сама, сесія зберігається;
  * після невдалого входу портал «відпочиває» 30 хв, щоб не заблокувати акаунт;
  * останні скріншот і HTML кожного пошуку лежать у data/portals/debug/<key>/ —
    їх можна завантажити на сторінці /portals, щоб донастроїти розпізнавання.

Встановлення на сервері (один раз):
    pip install playwright
    python -m playwright install chromium
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

import cms_price
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = APP_DIR / "data" / "portals"
SESSIONS_DIR = DATA_DIR / "sessions"
DEBUG_DIR = DATA_DIR / "debug"
STATE_FILE = DATA_DIR / "state.json"
WORKER = APP_DIR / "portal_worker.py"

LOGIN_LOCK_SEC = 30 * 60
CACHE_SEC = 30 * 60

# needs_login: True — без входу цін немає; "optional" — ціни є і без входу, з входом — ваші (дилерські)
PORTALS: list[dict] = [
    {"key": "cms", "name": "CMS (сайт)", "base": "https://cms.ua/", "needs_login": False,
     "search_url": "https://cms.ua/uk-ua-search/?search={q}",
     "note": "Закупівельна ціна враховує знижку 35% від відкритої ціни на сайті."},
    {"key": "elko", "name": "ELKO", "base": "https://ecom.elko.ua/", "needs_login": True,
     "note": "JS-застосунок"},
    {"key": "neoservice", "name": "Neoservice", "base": "https://lportal.neoservice.ua/", "needs_login": True,
     "note": "Прайс Neoservice уже в каталозі; кабінет потрібен лише для живих залишків. Вхід: «Код» + пароль, LOGIN = код дилера"},
    {"key": "mti", "name": "MTI", "base": "https://distri.mti.ua/", "needs_login": True},
    {"key": "deps", "name": "DEPS", "base": "https://deps.ua/ua/", "login_url": "https://deps.ua/ua/login.html",
     "needs_login": True},
    {"key": "logicpower", "name": "LogicPower", "base": "https://b2b.logicpower.ua/",
     "login_url": "https://b2b.logicpower.ua/logIn", "needs_login": True,
     "note": "Має API — варто попросити доступ"},
    {"key": "yugcontract", "name": "Юг-Контракт", "base": "https://b2b.yugcontract.ua/", "needs_login": True,
     "note": "JS-застосунок"},
    {"key": "edg", "name": "EDG", "base": "https://b2b.edg.ua/", "needs_login": True},
    {"key": "lucom", "name": "Lucom", "base": "https://lucom.com.ua/", "needs_login": "optional"},
    {"key": "infotech", "name": "Infotech", "base": "https://infotech.ua/", "login_url": "https://infotech.ua/login",
     "needs_login": True, "note": "Прайс Infotech уже в каталозі; кабінет потрібен лише для живих залишків"},
    {"key": "viatec", "name": "Viatec (кабінет)", "base": "https://viatec.ua/", "needs_login": "optional",
     "note": "Ціни видно і без входу; з входом — ваші партнерські"},
    {"key": "asbis", "name": "ASBIS", "base": "https://b2b.asbis.ua/", "login_url": "https://b2b.asbis.ua/login",
     "needs_login": True},
    {"key": "kvazar", "name": "Kvazar-Micro", "base": "https://b2b.kvazar-micro.com/", "needs_login": True,
     "note": "Потрібен сертифікат клієнта (.pfx): SUP_KVAZAR_CERT"},
    {"key": "erc", "name": "ERC", "base": "https://connect.erc.ua/", "needs_login": True,
     "note": "Працює лише з IP офісу"},
    {"key": "secua", "name": "SEC.ua", "base": "https://new-b2b.sec.ua/",
     "login_url": "https://new-b2b.sec.ua/customer/account/login/", "needs_login": True,
     "search_url": "https://new-b2b.sec.ua/catalogsearch/result/?q={q}"},
    {"key": "sevensystems", "name": "Seven Systems", "base": "https://seven-systems.com.ua/", "needs_login": False},
    {"key": "triniti", "name": "Triniti", "base": "https://triniti-sb.com.ua/", "needs_login": False},
    {"key": "dclink", "name": "DC-Link (кабінет)", "base": "https://online.dclink.ua/", "needs_login": True},
]
BY_KEY = {p["key"]: p for p in PORTALS}

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_cache: dict[tuple, tuple] = {}
_manual: dict[str, threading.Thread] = {}


# ---------------- налаштування з .env ----------------
def _env(key: str, name: str) -> str:
    return (os.getenv(f"SUP_{key.upper()}_{name}") or "").strip()


def has_creds(key: str) -> bool:
    return bool(_env(key, "LOGIN") and _env(key, "PASSWORD"))


def has_session(key: str) -> bool:
    return (SESSIONS_DIR / f"{key}.json").exists()


def enabled(key: str) -> bool:
    return _env(key, "ENABLED").lower() not in ("0", "false", "no", "ні")


def effective_needs_login(p: dict) -> bool:
    nl = p.get("needs_login", True)
    if nl == "optional":
        return has_creds(p["key"]) or has_session(p["key"])
    return bool(nl)


def available(p: dict) -> bool:
    if not enabled(p["key"]):
        return False
    if p.get("needs_login", True) is True:
        return has_creds(p["key"]) or has_session(p["key"])
    return True


def worker_config(p: dict) -> dict:
    """Те, що передається в робочий процес (з паролем — лише через stdin)."""
    c = dict(p)
    c["needs_login"] = effective_needs_login(p)
    c["login"] = _env(p["key"], "LOGIN")
    c["password"] = _env(p["key"], "PASSWORD")
    if _env(p["key"], "CERT"):
        c["cert_path"] = _env(p["key"], "CERT")
        c["cert_password"] = _env(p["key"], "CERT_PASSWORD")
    return c


# ---------------- стан (останній результат, блокування входу) ----------------
def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(st: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def _remember(key: str, status: str, message: str, count: int | None = None):
    with _lock:
        st = _load_state()
        s = st.setdefault(key, {})
        s.update(status=status, message=message, at=time.strftime("%Y-%m-%d %H:%M"))
        if count is not None:
            s["count"] = count
        if status == "login_failed":
            s["lock_until"] = time.time() + LOGIN_LOCK_SEC
        elif status == "ok":
            s.pop("lock_until", None)
        _save_state(st)


def _locked(key: str) -> float:
    s = _load_state().get(key, {})
    left = s.get("lock_until", 0) - time.time()
    return left if left > 0 else 0


def unlock(key: str):
    with _lock:
        st = _load_state()
        st.get(key, {}).pop("lock_until", None)
        _save_state(st)


# ---------------- курс валют ----------------
_rates = {"at": 0.0, "USD": 0.0, "EUR": 0.0}


def rates() -> dict:
    env_usd, env_eur = os.getenv("SUP_USD_RATE"), os.getenv("SUP_EUR_RATE")
    if not (env_usd and env_eur) and time.time() - _rates["at"] > 6 * 3600:
        try:
            r = httpx.get("https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange?json", timeout=8)
            for x in r.json():
                if x.get("cc") in ("USD", "EUR"):
                    _rates[x["cc"]] = float(x["rate"])
            _rates["at"] = time.time()
        except Exception:
            _rates["at"] = time.time() - 6 * 3600 + 600  # повторити через 10 хв, а не на кожен товар
    return {"USD": float(env_usd) if env_usd else _rates["USD"],
            "EUR": float(env_eur) if env_eur else _rates["EUR"]}


# ---------------- обробка результатів ----------------
_TOK = re.compile(r"[a-zа-яіїєґ0-9]+", re.I)


def _tokens(s: str) -> list[str]:
    return [t for t in _TOK.findall((s or "").lower()) if len(t) >= 2 or t.isdigit()]


def relevance(q: str, name: str, sku: str = "") -> float:
    qt = _tokens(q)
    if not qt:
        return 0.0
    hay = (name + " " + sku).lower()
    hay_c = re.sub(r"[\s\-_/]", "", hay)
    hit = 0.0
    for t in qt:
        if re.search(r"(?<![a-zа-яіїєґ0-9])" + re.escape(t), hay):
            hit += 1
        elif len(t) >= 4 and t in hay_c:
            hit += 0.8
        elif len(t) >= 5 and t[:-2] in hay:  # відмінки: «джерела» ~ «джерело»
            hit += 0.6
    return hit / len(qt)


def normalize(p: dict, q: str, items: list[dict]) -> list[dict]:
    cms = p["key"] == "cms"
    rt = {} if cms else rates()
    rows = []
    for it in items or []:
        name = (it.get("name") or "").strip()
        if not name:
            continue
        cur = (it.get("currency") or "UAH").upper()
        if cms:
            raw = it.get("price_orig") if it.get("portal") == "cms" else it.get("price")
            purchase = cms_price.purchase_price(raw)
            if cur != "UAH" or not purchase:
                continue
            orig = float("".join(str(raw).split()).replace(",", "."))
            price = float(purchase)
        else:
            orig = float(it.get("price") or 0)
            rate = 1.0 if cur in ("UAH", "") else rt.get(cur, 0)
            price = round(orig * rate, 2) if rate else 0.0
        chars = []
        if cur not in ("UAH", "") and orig:
            chars.append(f"Ціна постачальника: {orig:g} {cur}" + (f" (курс НБУ {rate:.2f})" if rate else " — курс невідомий"))
        for x in it.get("prices") or []:
            if x.get("value"):
                chars.append(f"{x.get('label') or 'Інша ціна'}: {x['value']:g} {x.get('currency') or ''}".strip())
        rows.append({
            "sku": (it.get("sku") or "")[:60], "name": name[:300], "site": p["name"],
            "price": price, "stock": (it.get("stock") or "")[:60], "url": it.get("url") or "",
            "chars": " · ".join(chars), "portal": p["key"], "currency": cur, "price_orig": orig,
            "score": round(relevance(q, name, it.get("sku") or ""), 2), "how": it.get("how", ""),
        })
    good = [r for r in rows if r["score"] >= 0.5]
    if not good:  # сайт знайшов, але назви не схожі — покажемо кілька перших, як є
        good = rows[:5]
    good.sort(key=lambda r: (-round(r["score"], 1), r["price"] <= 0, r["price"]))
    return good[:30]


# ---------------- запуск робочого процесу ----------------
def _run_worker(job: dict, on_line, timeout: int = 300):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    job = {"sessions_dir": str(SESSIONS_DIR), "debug_dir": str(DEBUG_DIR), **job}
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([sys.executable, str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, cwd=str(APP_DIR), env=env, text=True, encoding="utf-8")
    killer = threading.Timer(timeout, proc.kill)
    killer.start()
    try:
        proc.stdin.write(json.dumps(job, ensure_ascii=False))
        proc.stdin.close()
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("{"):
                try:
                    on_line(json.loads(line))
                except Exception:
                    pass
        proc.wait()
        err = proc.stderr.read()
        if proc.returncode not in (0, None):
            if "No module named 'playwright'" in err:
                return "Playwright не встановлено: pip install playwright && python -m playwright install chromium"
            if "Executable doesn't exist" in err or "playwright install" in err:
                return "Браузер не встановлено: python -m playwright install chromium"
            return (err.strip().splitlines() or ["Робочий процес завершився з помилкою"])[-1][:300]
        return ""
    finally:
        killer.cancel()


def start_search(q: str, keys: list[str] | None) -> str:
    q = q.strip()
    sel = [p for p in PORTALS if (not keys or p["key"] in keys) and available(p)]
    job_id = uuid.uuid4().hex[:12]
    job = {"q": q, "started": time.time(), "done": False, "results": {}, "pending": [], "error": ""}
    run = []
    for p in sel:
        left = _locked(p["key"])
        if left:
            job["results"][p["key"]] = {"key": p["key"], "name": p["name"], "status": "locked", "items": [],
                                        "message": f"Після невдалого входу пауза ще {int(left // 60) + 1} хв "
                                                   f"(щоб не заблокувати акаунт). Перевірте пароль у .env."}
            continue
        hit = _cache.get((p["key"], q.lower()))
        if hit and time.time() - hit[0] < CACHE_SEC:
            job["results"][p["key"]] = {**hit[1], "cached": True}
            continue
        run.append(p)
    job["pending"] = [p["key"] for p in run]
    with _lock:
        _jobs[job_id] = job
        for k in [k for k, j in _jobs.items() if time.time() - j["started"] > 3600]:
            _jobs.pop(k, None)
    if not run:
        job["done"] = True
        return job_id

    def on_line(r):
        p = BY_KEY.get(r.get("portal"))
        if not p:
            return
        rows = normalize(p, q, r.get("items")) if r.get("status") == "ok" else []
        out = {"key": p["key"], "name": p["name"], "status": r.get("status"), "message": r.get("message", ""),
               "ms": r.get("ms"), "items": rows, "raw_count": len(r.get("items") or []), "url": r.get("url", "")}
        if r.get("status") == "ok" and rows:
            out["message"] = f"Знайдено {len(rows)}"
        with _lock:
            job["results"][p["key"]] = out
            if p["key"] in job["pending"]:
                job["pending"].remove(p["key"])
        if r.get("status") == "ok":
            _cache[(p["key"], q.lower())] = (time.time(), out)
        _remember(p["key"], r.get("status", "error"), out["message"], len(rows) if r.get("status") == "ok" else None)

    def go():
        try:
            err = _run_worker({"action": "search", "query": q,
                               "portals": [worker_config(p) for p in run],
                               "timeout": int(os.getenv("SUP_TIMEOUT", "90")),
                               "parallel": int(os.getenv("SUP_PARALLEL", "4"))},
                              on_line, timeout=int(os.getenv("SUP_TIMEOUT", "90")) * 3 + 60)
            if err:
                job["error"] = err
            for k in list(job["pending"]):
                job["results"][k] = {"key": k, "name": BY_KEY[k]["name"], "status": "error", "items": [],
                                     "message": err or "Немає відповіді"}
            job["pending"] = []
        finally:
            job["done"] = True

    threading.Thread(target=go, daemon=True).start()
    return job_id


def job_view(job_id: str) -> dict | None:
    job = _jobs.get(job_id)
    if not job:
        return None
    order = [p["key"] for p in PORTALS]
    with _lock:
        res = sorted(job["results"].values(), key=lambda r: order.index(r["key"]))
        pending = [BY_KEY[k]["name"] for k in job["pending"]]
    return {"ok": True, "done": job["done"], "q": job["q"], "results": res, "pending": pending,
            "error": job["error"], "elapsed": int(time.time() - job["started"])}


def check_portal(key: str) -> dict:
    p = BY_KEY[key]
    unlock(key)
    out = {}

    def on_line(r):
        out.update(r)

    err = _run_worker({"action": "check", "portals": [worker_config(p)], "timeout": 120}, on_line, timeout=200)
    if not out:
        out = {"status": "error", "message": err or "Немає відповіді"}
    _remember(key, out.get("status", "error"), out.get("message", ""))
    return out


def start_manual_login(key: str) -> bool:
    if key in _manual and _manual[key].is_alive():
        return False
    p = BY_KEY[key]
    _remember(key, "manual", "Відкрито вікно браузера на сервері — увійдіть у кабінет (до 5 хв)")

    def go():
        out = {}
        err = _run_worker({"action": "manual_login", "portals": [worker_config(p)], "manual_timeout": 300},
                          out.update, timeout=360)
        if not out:
            out = {"status": "error", "message": err or "Не вдалося відкрити браузер (на сервері потрібен робочий стіл)"}
        if out.get("status") == "ok":
            unlock(key)
        _remember(key, out.get("status", "error"), out.get("message", ""))

    t = threading.Thread(target=go, daemon=True)
    _manual[key] = t
    t.start()
    return True


def portals_view() -> list[dict]:
    st = _load_state()
    out = []
    for p in PORTALS:
        k = p["key"]
        s = st.get(k, {})
        out.append({
            "key": k, "name": p["name"], "base": p["base"], "note": p.get("note", ""),
            "needs_login": p.get("needs_login", True), "has_creds": has_creds(k), "has_session": has_session(k),
            "cert": bool(_env(k, "CERT")), "enabled": enabled(k), "available": available(p),
            "env_login": f"SUP_{k.upper()}_LOGIN", "env_password": f"SUP_{k.upper()}_PASSWORD",
            "last": {x: s.get(x) for x in ("status", "message", "at", "count")} if s else None,
            "locked_min": int(_locked(k) // 60) + 1 if _locked(k) else 0,
            "manual_running": k in _manual and _manual[k].is_alive(),
            "debug": sorted(f.stem for f in (DEBUG_DIR / k).glob("*.png")) if (DEBUG_DIR / k).exists() else [],
        })
    return out


def playwright_ready() -> tuple[bool, str]:
    try:
        import playwright  # noqa: F401
        return True, ""
    except ImportError:
        return False, "pip install playwright && python -m playwright install chromium"


# ---------------- маршрути ----------------
def build_router(admin_dep) -> APIRouter:
    r = APIRouter()

    @r.get("/api/portals")
    async def api_portals():
        ok, hint = playwright_ready()
        return {"ok": True, "portals": portals_view(), "playwright": ok, "hint": hint}

    @r.post("/api/portal-search")
    async def api_portal_search(request: Request):
        body = await request.json()
        q = (body.get("q") or "").strip()
        if len(q) < 2:
            return JSONResponse(status_code=400, content={"ok": False, "message": "Введіть, що шукати"})
        ok, hint = playwright_ready()
        if not ok:
            return JSONResponse(status_code=500, content={"ok": False, "message": "На сервері не встановлено Playwright: " + hint})
        keys = body.get("portals") or None
        if not [p for p in PORTALS if (not keys or p["key"] in keys) and available(p)]:
            return JSONResponse(status_code=400, content={"ok": False, "message":
                                "Немає жодного налаштованого кабінету. Додайте логіни в .env — див. сторінку «Кабінети постачальників»."})
        return {"ok": True, "job": start_search(q, keys)}

    @r.get("/api/portal-search/{job_id}")
    async def api_portal_job(job_id: str):
        v = job_view(job_id)
        if not v:
            raise HTTPException(404, "Пошук не знайдено")
        return v

    @r.post("/api/portals/{key}/check")
    async def api_portal_check(key: str, _=Depends(admin_dep)):
        import asyncio
        if key not in BY_KEY:
            raise HTTPException(404)
        return {"ok": True, **(await asyncio.to_thread(check_portal, key))}

    @r.post("/api/portals/{key}/manual-login")
    async def api_portal_manual(key: str, _=Depends(admin_dep)):
        if key not in BY_KEY:
            raise HTTPException(404)
        if not start_manual_login(key):
            return {"ok": False, "message": "Вікно входу вже відкрите"}
        return {"ok": True, "message": "На сервері відкрилось вікно браузера — увійдіть у кабінет (до 5 хв)"}

    @r.post("/api/portals/{key}/forget")
    async def api_portal_forget(key: str, _=Depends(admin_dep)):
        if key not in BY_KEY:
            raise HTTPException(404)
        (SESSIONS_DIR / f"{key}.json").unlink(missing_ok=True)
        unlock(key)
        _remember(key, "forgot", "Сесію видалено")
        return {"ok": True}

    @r.get("/api/portals/{key}/debug")
    async def api_portal_debug(key: str, _=Depends(admin_dep)):
        d = DEBUG_DIR / key
        if key not in BY_KEY or not d.exists():
            raise HTTPException(404, "Діагностики ще немає — зробіть пошук або перевірку")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in d.iterdir():
                z.write(f, f.name)
        buf.seek(0)
        return StreamingResponse(buf, media_type="application/zip",
                                 headers={"Content-Disposition": f'attachment; filename="portal-{key}-debug.zip"'})

    @r.get("/api/portals/{key}/shot/{name}")
    async def api_portal_shot(key: str, name: str, _=Depends(admin_dep)):
        f = DEBUG_DIR / key / f"{re.sub(r'[^a-z]', '', name)}.png"
        if key not in BY_KEY or not f.exists():
            raise HTTPException(404)
        return StreamingResponse(open(f, "rb"), media_type="image/png")

    return r
