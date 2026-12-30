"""
Робочий процес пошуку в кабінетах постачальників (Playwright, окремий процес).

Запускається з supplier_portals.py: на stdin — JSON із завданням, на stdout — по одному
JSON-рядку на кожного постачальника, щойно він готовий. Окремий процес потрібен, щоб
браузер не залежав від циклу подій веб-сервера (особливо на Windows) і не міг його «покласти».

Паролі приходять лише через stdin від сервера (з .env) і ніде не записуються.
"""
import asyncio
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote_plus, urlparse

EXTRACT_JS = (Path(__file__).resolve().parent / "portal_extract.js").read_text(encoding="utf-8")

CAPTCHA_SEL = ('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], '
               'iframe[src*="captcha"], .g-recaptcha, .h-captcha, .cf-turnstile, [class*="captcha" i] img')

FIND_USER_JS = """(pw) => {
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const root = pw.closest('form') || document;
  const ins = Array.from(root.querySelectorAll('input')).filter(vis);
  const idx = ins.indexOf(pw);
  const ok = i => ['text','email','tel','number',''].includes((i.getAttribute('type') || '').toLowerCase())
    && !/search|пошук|поиск/i.test((i.name || '') + (i.placeholder || '') + (i.id || ''));
  for (let j = idx - 1; j >= 0; j--) if (ok(ins[j])) { ins[j].setAttribute('data-cvit-user', '1'); return true; }
  const any = ins.find(ok);
  if (any) { any.setAttribute('data-cvit-user', '1'); return true; }
  return false;
}"""

FIND_SEARCH_JS = """() => {
  const vis = el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const re = /search|пошук|поиск|query|find|знайти|найти|артикул|товар/i;
  const ins = Array.from(document.querySelectorAll('input:not([type=hidden]):not([type=password]):not([type=checkbox]):not([type=radio]), [role=searchbox], [role=combobox] input'))
    .filter(vis);
  const score = i => {
    const t = (i.getAttribute('type') || '').toLowerCase();
    const s = [i.name, i.id, i.placeholder, i.getAttribute('aria-label'), i.className].join(' ');
    let v = 0;
    if (t === 'search' || i.getAttribute('role') === 'searchbox') v += 5;
    if (re.test(s)) v += 4;
    if (i.name === 'q' || i.name === 's') v += 3;
    if (i.closest('form[role=search], [class*=search i], [id*=search i]')) v += 2;
    if (/login|email|user|pass|phone|телефон|логін/i.test(s)) v -= 10;
    return v;
  };
  const best = ins.map(i => [score(i), i]).filter(x => x[0] > 0).sort((a, b) => b[0] - a[0])[0];
  if (!best) return false;
  document.querySelectorAll('[data-cvit-search]').forEach(e => e.removeAttribute('data-cvit-search'));
  best[1].setAttribute('data-cvit-search', '1');
  return true;
}"""


LOGIN_WORDS = re.compile(r"^\s*(вхід|увійти|вхід для партнерів|логін|login|log in|sign in|особистий кабінет|кабінет|авторизація)(?=[\s:.,!]|$)", re.I)  # без \b: Playwright передає regex у JS, а там \b не знає кирилиці


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


async def settle(page, ms=12000):
    try:
        await page.wait_for_load_state("networkidle", timeout=ms)
    except Exception:
        pass
    await page.wait_for_timeout(800)


async def visible_password(page, sel=None):
    loc = page.locator(sel or "input[type=password]")
    try:
        n = await loc.count()
        for i in range(min(n, 5)):
            if await loc.nth(i).is_visible():
                return loc.nth(i)
    except Exception:
        pass
    return None


async def has_captcha(page):
    try:
        loc = page.locator(CAPTCHA_SEL)
        n = await loc.count()
        for i in range(min(n, 5)):
            if await loc.nth(i).is_visible():
                return True
    except Exception:
        pass
    return False


async def is_logged_in(page, p):
    """Ознака входу: заданий селектор, або на сторінці немає видимого поля пароля."""
    if p.get("logged_in_selector"):
        try:
            return await page.locator(p["logged_in_selector"]).first.is_visible()
        except Exception:
            return False
    return await visible_password(page, p.get("password_selector")) is None


async def error_text(page):
    try:
        t = await page.evaluate("""() => Array.from(document.querySelectorAll(
          '[class*=error i],[class*=alert i],[class*=invalid i],[role=alert],.message,.notification'))
          .map(e => (e.innerText||'').trim()).filter(t => t && t.length < 200).slice(0,3).join(' · ')""")
        return t or ""
    except Exception:
        return ""


async def save_session(ctx, page, path: Path):
    state = await ctx.storage_state()
    try:
        ss = await page.evaluate("() => JSON.stringify(Object.assign({}, sessionStorage))")
        state["cvit_session_storage"] = {urlparse(page.url).scheme + "://" + urlparse(page.url).netloc: json.loads(ss)}
    except Exception:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


async def new_context(browser, p, sessions_dir: Path):
    kw = dict(locale="uk-UA", viewport={"width": 1440, "height": 1000},
              user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"))
    sess = sessions_dir / f"{p['key']}.json"
    ss = {}
    if sess.exists() and p["key"] != "cms":
        try:
            data = json.loads(sess.read_text(encoding="utf-8"))
            ss = data.pop("cvit_session_storage", {}) or {}
            kw["storage_state"] = data
        except Exception:
            pass
    if p.get("cert_path"):
        kw["client_certificates"] = [{
            "origin": "{0.scheme}://{0.netloc}".format(urlparse(p["base"])),
            "pfxPath": p["cert_path"], "passphrase": p.get("cert_password") or "",
        }]
    ctx = await browser.new_context(**kw)
    if ss:
        # відновлюємо sessionStorage (деякі B2B-застосунки тримають там токен входу)
        await ctx.add_init_script("(() => { const data = " + json.dumps(ss) + ";"
                                  " const d = data[location.origin]; if (!d) return;"
                                  " try { for (const k in d) if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, d[k]); } catch (e) {} })();")
    ctx.set_default_timeout(20000)
    return ctx, sess


async def do_login(page, p):
    """Вхід у кабінет. Повертає (status, message)."""
    if not p.get("login") or not p.get("password"):
        return "no_creds", "Немає логіна/пароля в .env"
    pw_sel = p.get("password_selector") or "input[type=password]"
    # якщо сайт уже перекинув нас на форму входу — входимо тут, інакше йдемо на сторінку входу
    if await visible_password(page, p.get("password_selector")) is None:
        await page.goto(p.get("login_url") or p["base"], wait_until="domcontentloaded")
        await settle(page)
    if await visible_password(page, p.get("password_selector")) is None:
        # форма може відкриватися кнопкою «Вхід» / «Увійти» / «Кабінет»
        try:
            if p.get("login_open_selector"):
                await page.locator(p["login_open_selector"]).first.click()
            else:
                link = page.get_by_role("link", name=LOGIN_WORDS).or_(page.get_by_role("button", name=LOGIN_WORDS))
                if await link.count():
                    await link.first.click()
            await page.wait_for_timeout(1000)
            await settle(page, 6000)
        except Exception:
            pass
    try:
        await page.wait_for_selector(pw_sel, state="visible", timeout=15000)
    except Exception:
        return "error", "Не знайшов форму входу (потрібне налаштування сторінки входу)"
    if await has_captcha(page):
        return "captcha", "На сторінці входу капча — увійдіть вручну (кнопка «Увійти вручну»)"
    pw = await visible_password(page, p.get("password_selector"))
    if p.get("user_selector"):
        user = page.locator(p["user_selector"]).first
    else:
        ok = await pw.evaluate(FIND_USER_JS)
        if not ok:
            return "error", "Не знайшов поле логіна"
        user = page.locator("[data-cvit-user]").first
    await user.fill(p["login"])
    await pw.fill(p["password"])
    if p.get("submit_selector"):
        await page.locator(p["submit_selector"]).first.click()
    else:
        await pw.press("Enter")
    await page.wait_for_timeout(1500)
    await settle(page)
    if await has_captcha(page):
        return "captcha", "Після введення пароля з'явилась капча — увійдіть вручну"
    if not await is_logged_in(page, p):
        err = await error_text(page)
        return "login_failed", "Вхід не вдався" + (f": {err}" if err else " — перевірте логін і пароль у .env")
    return "ok", "Увійшов"


async def do_search(page, p, q):
    if p.get("search_url"):
        await page.goto(p["search_url"].replace("{q}", quote_plus(q)), wait_until="domcontentloaded")
    else:
        await page.goto(p.get("search_page") or p["base"], wait_until="domcontentloaded")
        await settle(page)
        if p.get("search_selector"):
            box = page.locator(p["search_selector"]).first
        else:
            if not await page.evaluate(FIND_SEARCH_JS):
                return False
            box = page.locator("[data-cvit-search]").first
        await box.click()
        await box.fill(q)
        await page.wait_for_timeout(300)
        await box.press("Enter")
    await page.wait_for_timeout(1200)
    await settle(page)
    if p.get("results_wait_selector"):
        try:
            await page.wait_for_selector(p["results_wait_selector"], timeout=10000)
        except Exception:
            pass
    return True


async def debug_dump(page, ddir: Path, name: str):
    try:
        ddir.mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(ddir / f"{name}.png"), full_page=False)
        (ddir / f"{name}.html").write_text(await page.content(), encoding="utf-8")
        (ddir / f"{name}.url.txt").write_text(page.url, encoding="utf-8")
    except Exception as e:
        log("debug dump failed", e)


async def run_portal(browser, p, job):
    t0 = time.time()
    sessions_dir = Path(job["sessions_dir"])
    ddir = Path(job["debug_dir"]) / p["key"]
    res = {"portal": p["key"], "status": "error", "items": [], "message": "", "logged_in": False}
    ctx = None
    try:
        ctx, sess = await new_context(browser, p, sessions_dir)
        page = await ctx.new_page()
        action = job["action"]
        needs_login = p.get("needs_login", True)

        if action == "check":
            if not needs_login:
                await page.goto(p["base"], wait_until="domcontentloaded")
                res.update(status="ok", message="Відкритий сайт, вхід не потрібен")
            else:
                await page.goto(p.get("check_url") or p["base"], wait_until="domcontentloaded")
                await settle(page)
                if await is_logged_in(page, p) and sess.exists():
                    res.update(status="ok", message="Збережена сесія діє", logged_in=True)
                else:
                    st, msg = await do_login(page, p)
                    res.update(status=st, message=msg, logged_in=st == "ok")
                    if st == "ok":
                        await save_session(ctx, page, sess)
            await debug_dump(page, ddir, "check")
            return res

        # пошук
        q = job["query"]
        found = await do_search(page, p, q)
        if needs_login and not await is_logged_in(page, p):
            st, msg = await do_login(page, p)
            if st != "ok":
                await debug_dump(page, ddir, "login")
                res.update(status=st, message=msg)
                return res
            await save_session(ctx, page, sess)
            res["logged_in"] = True
            found = await do_search(page, p, q)
        elif needs_login:
            res["logged_in"] = True
        if not found:
            await debug_dump(page, ddir, "search")
            res.update(status="error", message="Не знайшов поле пошуку на сайті (потрібне налаштування)")
            return res
        items = await page.evaluate(EXTRACT_JS, {"max": 80, "portal": p["key"]})
        await debug_dump(page, ddir, "search")
        if needs_login and res["logged_in"]:
            await save_session(ctx, page, sess)
        res.update(status="ok", items=items, url=page.url,
                   message=f"Знайдено {len(items)}" if items else "Нічого не знайдено (або сторінку не розпізнано)")
        return res
    except Exception as e:
        res.update(status="error", message=f"{type(e).__name__}: {str(e).splitlines()[0][:200]}")
        return res
    finally:
        res["ms"] = int((time.time() - t0) * 1000)
        if ctx:
            try:
                await ctx.close()
            except Exception:
                pass


async def manual_login(pw, p, job):
    """Відкриває видиме вікно браузера на сервері; людина входить сама (капча, сертифікат, SMS)."""
    sessions_dir = Path(job["sessions_dir"])
    try:
        browser = await pw.chromium.launch(headless=False)
    except Exception as e:
        first = str(e).strip().splitlines()[0][:160] if str(e).strip() else type(e).__name__
        return {"portal": p["key"], "status": "error",
                "message": "Не вдалося відкрити вікно браузера на сервері. Сервер має працювати у звичайній "
                           "сесії Windows з робочим столом (не як служба). " + first}
    res = {"portal": p["key"], "status": "timeout", "message": "Час очікування входу вичерпано (5 хв)"}
    try:
        ctx, sess = await new_context(browser, p, sessions_dir)
        page = await ctx.new_page()
        await page.goto(p.get("login_url") or p["base"])
        start_url = page.url
        deadline = time.time() + job.get("manual_timeout", 300)
        good = 0
        while time.time() < deadline:
            await asyncio.sleep(2)
            if page.is_closed():
                res.update(status="cancelled", message="Вікно закрито до входу")
                break
            try:
                ok = await is_logged_in(page, p) and page.url != start_url
            except Exception:
                ok = False
            good = good + 1 if ok else 0
            if good >= 2:
                await settle(page, 5000)
                await save_session(ctx, page, sess)
                res.update(status="ok", message="Сесію збережено — далі пошук працюватиме без входу")
                break
    finally:
        await browser.close()
    return res


async def main():
    job = json.loads(sys.stdin.read())
    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        if job["action"] == "manual_login":
            emit(await manual_login(pw, job["portals"][0], job))
            return
        browser = await pw.chromium.launch(headless=job.get("headless", True),
                                           args=["--disable-blink-features=AutomationControlled"])
        sem = asyncio.Semaphore(job.get("parallel", 4))
        timeout = job.get("timeout", 90)

        async def one(p):
            async with sem:
                try:
                    r = await asyncio.wait_for(run_portal(browser, p, job), timeout)
                except asyncio.TimeoutError:
                    r = {"portal": p["key"], "status": "timeout", "items": [],
                         "message": f"Не встиг за {timeout} с"}
                emit(r)

        await asyncio.gather(*(one(p) for p in job["portals"]))
        await browser.close()


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(main())
