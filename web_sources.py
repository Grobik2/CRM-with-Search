"""
Пошук товару в інтернеті по кількох джерелах паралельно, з посиланнями й цінами.

Джерела (кожне необов'язкове — працює те, для чого є ключ / доступ):
  • Google через Serper (SERPER_API_KEY): звичайна видача + Google Shopping (ціни й магазини)
  • українські магазини окремим запитом (site:rozetka.com.ua OR site:hotline.ua …) через Serper
  • DuckDuckGo (безкоштовно, без ключа)
  • «парсинг»: для перших товарних посилань відкриваємо сторінку й дістаємо ціну з розмітки schema.org / meta
"""
from __future__ import annotations

import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

UA_SHOPS = [
    "rozetka.com.ua", "hotline.ua", "prom.ua", "epicentrk.ua", "allo.ua", "telemart.ua", "brain.com.ua",
    "moyo.ua", "comfy.ua", "foxtrot.com.ua", "viatec.ua", "secur.ua", "itbox.ua", "artline.ua", "citrus.ua",
]
SHOP_NAMES = {
    "rozetka.com.ua": "Rozetka", "hotline.ua": "Hotline", "prom.ua": "Prom", "epicentrk.ua": "Епіцентр",
    "allo.ua": "Allo", "telemart.ua": "Telemart", "brain.com.ua": "Brain", "moyo.ua": "Moyo", "comfy.ua": "Comfy",
    "foxtrot.com.ua": "Foxtrot", "viatec.ua": "Viatec", "secur.ua": "Secur", "itbox.ua": "ITbox",
    "artline.ua": "Artline", "citrus.ua": "Цитрус",
}
JUNK = ("youtube.com", "facebook.com", "instagram.com", "tiktok.com", "pinterest.", "login.", "yahoo.com", "vk.com")
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36")

_PRICE_RE = re.compile(r"(\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d{2,7})(?:[.,](\d{1,2}))?\s*(?:₴|грн|uah|гривень)", re.I)


def domain_of(url: str) -> str:
    try:
        d = urlparse(url).netloc.lower()
        return d[4:] if d.startswith("www.") else d
    except Exception:
        return ""


def shop_name(dom: str) -> str:
    for k, v in SHOP_NAMES.items():
        if dom == k or dom.endswith("." + k):
            return v
    return dom


def price_from_text(text: str) -> Optional[float]:
    """«12 499 ₴», «від 3 299 грн» → число. Беремо першу ціну з позначкою гривні."""
    if not text:
        return None
    m = _PRICE_RE.search(text.replace("\u00a0", " "))
    if not m:
        return None
    try:
        v = float(re.sub(r"\s", "", m.group(1)) + ("." + m.group(2) if m.group(2) else ""))
    except ValueError:
        return None
    return v if 20 <= v <= 5_000_000 else None


# ---------------- джерела ----------------

def _serper(endpoint: str, payload: dict, key: str) -> dict:
    r = httpx.post(f"https://google.serper.dev/{endpoint}", json=payload,
                   headers={"X-API-KEY": key, "Content-Type": "application/json"}, timeout=15)
    r.raise_for_status()
    return r.json()


def src_google(q: str, key: str, n: int = 10) -> List[Dict[str, Any]]:
    data = _serper("search", {"q": q, "gl": "ua", "hl": "uk", "num": n}, key)
    out = []
    for it in data.get("organic") or []:
        snippet = it.get("snippet") or ""
        price = None
        for k in ("price", "priceRange"):
            if it.get(k):
                price = price_from_text(str(it[k]) + " грн")
        rich = it.get("attributes") or {}
        price = price or price_from_text(" ".join(map(str, rich.values()))) or price_from_text(snippet)
        out.append({"title": it.get("title") or "", "url": it.get("link") or "", "snippet": snippet,
                    "price": price, "source": "Google"})
    return out


def src_shopping(q: str, key: str) -> List[Dict[str, Any]]:
    data = _serper("shopping", {"q": q, "gl": "ua", "hl": "uk"}, key)
    out = []
    for it in data.get("shopping") or []:
        out.append({"title": it.get("title") or "", "url": it.get("link") or "", "snippet": it.get("delivery") or "",
                    "price": price_from_text(str(it.get("price") or "") + (" грн" if "₴" not in str(it.get("price") or "") else "")),
                    "shop": it.get("source") or "", "rating": it.get("rating"), "source": "Google Shopping"})
    return out


def src_ua_shops(q: str, key: str) -> List[Dict[str, Any]]:
    sites = " OR ".join(f"site:{d}" for d in UA_SHOPS[:10])
    res = src_google(f"{q} ({sites})", key, n=10)
    for r in res:
        r["source"] = "Магазини UA"
    return res


def src_ddg(q: str, n: int = 8) -> List[Dict[str, Any]]:
    out = []
    try:
        try:
            from ddgs import DDGS
        except ImportError:
            from duckduckgo_search import DDGS
        for r in DDGS().text(f"{q} купити ціна", region="ua-uk", max_results=n):
            body = r.get("body") or ""
            out.append({"title": r.get("title") or "", "url": r.get("href") or "", "snippet": body,
                        "price": price_from_text(body), "source": "DuckDuckGo"})
    except Exception as e:
        logger.warning("ddg: %s", e)
    return out


# ---------------- «парсинг» сторінки: ціна з розмітки ----------------

def _jsonld_prices(html: str) -> List[float]:
    prices = []
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I)[:8]:
        try:
            data = json.loads(block.strip())
        except Exception:
            continue
        stack = [data]
        while stack:
            x = stack.pop()
            if isinstance(x, list):
                stack.extend(x)
            elif isinstance(x, dict):
                if str(x.get("@type", "")).lower() in ("offer", "aggregateoffer"):
                    cur = str(x.get("priceCurrency") or "UAH").upper()
                    for k in ("price", "lowPrice"):
                        try:
                            v = float(str(x.get(k)).replace(" ", "").replace(",", "."))
                        except (TypeError, ValueError):
                            continue
                        if cur in ("UAH", "") and 20 <= v <= 5_000_000:
                            prices.append(v)
                stack.extend(v for v in x.values() if isinstance(v, (dict, list)))
    return prices


def page_price(url: str) -> Optional[Dict[str, Any]]:
    try:
        r = httpx.get(url, headers={"User-Agent": BROWSER_UA, "Accept-Language": "uk,ru;q=0.8,en;q=0.6"},
                      timeout=7, follow_redirects=True)
        if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
            return None
        html = r.text[:1_500_000]
    except Exception:
        return None
    prices = _jsonld_prices(html)
    if not prices:
        for pat in (r'itemprop=["\']price["\'][^>]*content=["\']([\d.,\s]+)', r'property=["\'](?:product:price:amount|og:price:amount)["\'][^>]*content=["\']([\d.,\s]+)'):
            m = re.search(pat, html, re.I)
            if m:
                try:
                    prices.append(float(m.group(1).replace(" ", "").replace(",", ".")))
                except ValueError:
                    pass
    if not prices:
        return None
    avail = None
    low = html.lower()
    if "instock" in low or "в наявності" in low or "є в наявності" in low:
        avail = "в наявності"
    elif "outofstock" in low or "немає в наявності" in low:
        avail = "немає в наявності"
    return {"price": min(prices), "availability": avail}


# ---------------- головна функція ----------------

def web_search(q: str, parse_pages: bool = True, max_parse: int = 8) -> Dict[str, Any]:
    q = (q or "").strip()
    key = os.getenv("SERPER_API_KEY", "").strip()
    jobs = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        if key:
            jobs[ex.submit(src_shopping, q, key)] = "shopping"
            jobs[ex.submit(src_ua_shops, q, key)] = "ua"
            jobs[ex.submit(src_google, f"{q} купити ціна", key)] = "google"
        jobs[ex.submit(src_ddg, q)] = "ddg"
        raw, used, errors = [], [], []
        for f in as_completed(jobs):
            name = jobs[f]
            try:
                res = f.result()
                raw += res
                if res:
                    used.append(name)
            except Exception as e:
                errors.append(f"{name}: {e}")
                logger.warning("web source %s: %s", name, e)

    # об'єднати, прибрати сміття й дублікати
    seen, items = set(), []
    for it in raw:
        url = (it.get("url") or "").strip()
        if not url.startswith("http"):
            continue
        dom = domain_of(url)
        if not dom or any(j in dom for j in JUNK):
            continue
        k = url.split("#")[0].rstrip("/")
        if k in seen:
            # той самий URL з іншого джерела — дозаповнити ціну
            for x in items:
                if x["key"] == k and not x.get("price") and it.get("price"):
                    x["price"] = it["price"]
            continue
        seen.add(k)
        items.append({**it, "key": k, "domain": dom, "shop": it.get("shop") or shop_name(dom),
                      "ua_shop": any(dom == d or dom.endswith("." + d) for d in UA_SHOPS)})

    # «парсинг»: дістати ціну зі сторінок магазинів, де її немає у видачі
    if parse_pages:
        targets = [x for x in items if not x.get("price") and (x["ua_shop"] or x.get("source") == "Google Shopping")][:max_parse]
        if targets:
            with ThreadPoolExecutor(max_workers=6) as ex:
                futs = {ex.submit(page_price, x["url"]): x for x in targets}
                for f in as_completed(futs):
                    res = f.result()
                    if res:
                        futs[f]["price"] = res["price"]
                        futs[f]["price_from_page"] = True
                        if res.get("availability"):
                            futs[f]["availability"] = res["availability"]

    priced = sorted([x for x in items if x.get("price")], key=lambda x: x["price"])
    others = [x for x in items if not x.get("price")]
    stats = None
    if priced:
        ps = sorted(x["price"] for x in priced)
        mid = len(ps) // 2
        stats = {"min": ps[0], "max": ps[-1], "median": ps[mid] if len(ps) % 2 else round((ps[mid - 1] + ps[mid]) / 2, 2),
                 "count": len(ps)}
    for x in items:
        x.pop("key", None)
    return {"query": q, "priced": priced, "others": others[:25], "stats": stats,
            "sources": used, "errors": errors, "serper": bool(key)}
