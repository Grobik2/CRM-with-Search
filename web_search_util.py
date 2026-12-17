"""Пошук у відкритому інтернеті для порад і довідки."""
from __future__ import annotations
import logging
import os
import re
from typing import List, Dict

logger = logging.getLogger(__name__)

# Підказки для кращого пошуку в англ./укр. вебі
QUERY_EXPAND = [
    (r"камер|відеоспостереж|видеонаблюд|cctv|nvr|dvr", "CCTV IP camera surveillance review"),
    (r"відеокарт|видеокарт|geforce|radeon", "graphics card GPU review"),
    (r"ноутбук|laptop", "laptop review specifications"),
    (r"інвертор|инвертор", "solar hybrid inverter review"),
    (r"реєстратор|регистратор", "NVR DVR video recorder"),
]


def expand_query(query: str) -> str:
    q = (query or "").strip()
    low = q.lower()
    extras = []
    for pat, extra in QUERY_EXPAND:
        if re.search(pat, low, re.I):
            extras.append(extra)
            break
    if extras:
        return f"{q} {extras[0]}"
    return q


def search_web(query: str, max_results: int = 6) -> List[Dict[str, str]]:
    q = (query or "").strip()
    if not q:
        return []
    q_search = expand_query(q)
    results: List[Dict[str, str]] = []

    # 1) Serper Google
    key = os.getenv("SERPER_API_KEY", "").strip()
    if key:
        try:
            import httpx
            resp = httpx.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": key, "Content-Type": "application/json"},
                json={"q": q_search, "gl": "ua", "hl": "uk", "num": max_results},
                timeout=20,
            )
            if resp.status_code == 200:
                data = resp.json()
                for item in (data.get("organic") or [])[:max_results]:
                    results.append({
                        "title": (item.get("title") or "")[:200],
                        "href": item.get("link") or "",
                        "body": (item.get("snippet") or "")[:400],
                    })
                if results:
                    return results
        except Exception as e:
            logger.warning("serper: %s", e)

    # 2) DuckDuckGo з розширеним запитом
    for attempt_q in (q_search, q, "surveillance IP camera types PoE Hikvision Dahua"):
        try:
            batch = _ddg(attempt_q, max_results + 2)
            junk = (
                "yahoo.com", "login.", "mail.yahoo", "whatismyip", "ip.cn",
                "ipin.io", "whatismyipaddress", "tool.hiofd",
            )
            for r in batch:
                href = (r.get("href") or "").lower()
                title = (r.get("title") or "").lower()
                if any(j in href for j in junk):
                    continue
                if "ip address" in title and "camera" not in title:
                    continue
                if r.get("href") and r["href"] not in {x.get("href") for x in results}:
                    results.append(r)
                if len(results) >= max_results:
                    return results[:max_results]
        except Exception as e:
            logger.warning("ddg attempt: %s", e)

    # 3) Wikipedia (кілька формулювань)
    for wq in (q, "IP-камера", "Closed-circuit television", "Network video recorder"):
        for lang in ("uk", "en"):
            for r in _wikipedia(wq, lang, 3):
                if r.get("href") and r["href"] not in {x.get("href") for x in results}:
                    results.append(r)
                if len(results) >= max_results:
                    return results[:max_results]

    return results[:max_results]


def _wikipedia(q: str, lang: str, limit: int) -> List[Dict[str, str]]:
    out = []
    try:
        import httpx
        from urllib.parse import quote
        api = (
            f"https://{lang}.wikipedia.org/w/api.php"
            f"?action=opensearch&search={quote(q)}&limit={limit}&namespace=0&format=json"
        )
        resp = httpx.get(
            api, timeout=15,
            headers={"User-Agent": "CvitSearchBot/1.0 (product-advisor; contact: local)"},
        )
        if resp.status_code != 200:
            return out
        data = resp.json()
        if isinstance(data, list) and len(data) >= 4:
            for t, d, u in zip(data[1], data[2], data[3]):
                out.append({"title": str(t), "href": str(u), "body": str(d or "")})
    except Exception as e:
        logger.warning("wikipedia %s: %s", lang, e)
    return out


def _ddg(q: str, max_results: int) -> List[Dict[str, str]]:
    out = []
    try:
        from ddgs import DDGS
        for r in DDGS().text(q, max_results=max_results):
            out.append({
                "title": (r.get("title") or "")[:200],
                "href": r.get("href") or "",
                "body": (r.get("body") or "")[:400],
            })
        return out
    except Exception as e:
        logger.warning("ddgs: %s", e)
    try:
        from duckduckgo_search import DDGS
        for r in DDGS().text(q, max_results=max_results):
            out.append({
                "title": (r.get("title") or "")[:200],
                "href": r.get("href") or "",
                "body": (r.get("body") or "")[:400],
            })
    except Exception as e:
        logger.warning("ddg old: %s", e)
    return out


def format_web_context(results: List[Dict[str, str]]) -> str:
    if not results:
        return (
            "Живий веб-пошук зараз без результатів. "
            "Дай загальні публічні поради (типи камер IP/HDCVI, роздільність, PoE, бренди Hikvision/Dahua/HiWatch), "
            "без вигаданих цін нашого складу."
        )
    lines = ["Відкриті джерела (інтернет):"]
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r.get('title') or '—'}")
        if r.get("body"):
            lines.append(f"   {r['body']}")
        if r.get("href"):
            lines.append(f"   {r['href']}")
    return "\n".join(lines)
