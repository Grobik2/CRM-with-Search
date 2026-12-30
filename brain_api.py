"""Read-only Brain dealer catalog. The storage subsystem uses separate credentials."""
import hashlib
from http.client import HTTPSConnection, HTTPException
import json
import math
import os
import re
import socket
import ssl
import threading
import time
from urllib.parse import quote, urlencode, urlsplit


class BrainError(Exception):
    pass


class ProductMissing(BrainError):
    """Only a failed product lookup can trigger the secondary catalog search."""


def configured():
    return bool(os.getenv("SUP_BRAIN_LOGIN", "").strip() and os.getenv("SUP_BRAIN_PASSWORD")
                and os.getenv("SUP_BRAIN_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"})


def report():
    print("Brain catalog API:", "configured" if configured() else "disabled or missing login/password")
    print("Brain storage token:", "present (not sent or verified)"
          if os.getenv("SUP_BRAIN_STORAGE_TOKEN", "").strip() else "not set")


_lock = threading.Lock()
_next = 0.0
_auth_pause = 0.0


class TransportError(BrainError):
    """Transient read failure, without the request URL or session identifier."""


def _request(method, path, form=None):
    for attempt in range(2):
        try:
            return _send(method, path, form)
        except TransportError:
            if method != "GET" or attempt:
                raise
            time.sleep(0.5)


def _send(method, path, form):
    # SID appears in the URL. Avoid URL logging, redirects and proxy inheritance.
    global _next
    # Only fixed route names are safe to report. Never print SID, URL or response.
    route = "product/articul" if path.startswith("product/articul/") else path.split("/")[0]
    label = f"Brain {method} {route}"
    with _lock:
        time.sleep(max(0, _next - time.monotonic()))
        _next = time.monotonic() + 0.36
        conn = HTTPSConnection("api.brain.com.ua", timeout=15)
        try:
            headers = {"Accept": "application/json", "User-Agent": "CVIT-CRM/1.0",
                       "Connection": "close"}
            if form:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            step = "підключення"
            conn.request(method, "/" + path, urlencode(form) if form else None, headers)
            step = "очікування заголовків"
            response = conn.getresponse()
            step = "читання відповіді"
            if response.status == 429:
                _next = time.monotonic() + 2
                raise BrainError(f"{label} HTTP 429 · Повторіть пізніше.")
            status = response.status
            if status != 200 and not 400 <= status < 500:
                raise BrainError(f"{label} HTTP {status}")
            cap = 16 * 1024 * 1024
            raw = response.read(cap + 1)
            if len(raw) > cap:
                raise BrainError(f"{label} · Завелика відповідь")
        except ssl.SSLError as exc:
            raise BrainError(f"{label} · TLS · {type(exc).__name__}") from None
        except (OSError, HTTPException, ValueError) as exc:
            reason = ("тайм-аут" if isinstance(exc, TimeoutError) else
                      "DNS" if isinstance(exc, socket.gaierror) else type(exc).__name__)
            raise TransportError(f"{label} · {step} · {reason}") from None
        finally:
            conn.close()
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if status != 200:
        code = _code(data) if isinstance(data, dict) else "?"
        if code != "?" and str(data.get("status")) == "0":
            return {"status": 0, "error_code": code, "_http": status}
        error = ProductMissing if route == "product/articul" and status == 404 else BrainError
        raise error(f"{label} HTTP {status} · без коду API")
    if not isinstance(data, dict):
        raise BrainError(f"{label} · Невідомий формат відповіді")
    return data


def _code(data):
    code = str(data.get("error_code", ""))
    return code if re.fullmatch("[0-9]{1,5}", code) else "?"


def _reason(data):
    status = data.get("_http")
    return (f"HTTP {status} · " if status else "") + f"код API {_code(data)}"


class Catalog:
    sid = None

    def login(self):
        global _auth_pause
        if not configured():
            raise BrainError("Перевірте налаштування SUP_BRAIN у .env")
        if _auth_pause > time.monotonic():
            raise BrainError("Вхід у Brain призупинено після відмови. Перевірте доступ.")
        data = _request("POST", "auth", {
            "login": os.environ["SUP_BRAIN_LOGIN"].strip(),
            # Required by the dealer protocol. Never persist the digest.
            "password": hashlib.md5(os.environ["SUP_BRAIN_PASSWORD"].encode(),
                                    usedforsecurity=False).hexdigest(),
        })
        sid = data.get("result")
        if str(data.get("status")) != "1" or not isinstance(sid, str) or not re.fullmatch(r"[\w-]{1,256}", sid):
            _auth_pause = time.monotonic() + 300
            raise BrainError(f"Brain POST auth · {_reason(data)}. Перевірте доступ адміністратора.")
        self.sid = sid

    def __enter__(self):
        self.login()
        return self

    def __exit__(self, *args):
        try:
            _request("POST", "logout/" + self.sid)
        except BrainError:
            pass
        finally:
            self.sid = None

    def get(self, path, **params):
        for attempt in range(2):
            data = _request("GET", path + "/" + self.sid + "?" + urlencode(dict(lang="ua", **params)))
            if str(data.get("status")) == "1" and "result" in data:
                return data["result"]
            code = _code(data)
            if code in ("4", "5") and not attempt:
                self.login()
                continue
            if path.startswith("product/articul/") and code in ("23", "33", "53"):
                raise ProductMissing(f"Brain GET product/articul · {_reason(data)}")
            raise BrainError(f"Brain GET {path.split('/')[0]} · {_reason(data)}")

    def categories(self):
        cats = self.get("categories")
        names = {int(c["categoryID"]): str(c["name"]) for c in cats}
        roots = {int(c["categoryID"]) for c in cats
                 if int(c["parentID"]) == 1 and not int(c.get("realcat") or 0)}
        if not roots:
            raise BrainError("Порожній довідник категорій Brain")
        return names, sorted(roots)

    def find_exact(self, sku, report):
        # Bound the interactive fallback even if the directory is very large.
        names, roots = self.categories()
        # Narrow queries first for common Seagate/WD hard drive part numbers.
        priority = []
        if re.match(r"^(ST|WD)\d", sku, re.I):
            priority = [key for key, name in names.items()
                        if re.search(r"жорстк.*диск|жестк.*диск|\bhdd\b", name, re.I)][:3]
        order = list(dict.fromkeys(priority + roots))
        deadline = time.monotonic() + 45
        last_failure = None
        failures = 0
        for root in order:
            if time.monotonic() > deadline:
                if last_failure:
                    raise last_failure
                raise BrainError("Brain GET products · Перевірено лише частину категорій")
            try:
                page = self.get(f"products/{root}", search=sku, limit=20)
            except TransportError as exc:
                failures += 1
                last_failure = TransportError(f"{exc} · категорія {root}")
                if failures >= 2:
                    raise last_failure from None
                report(str(last_failure))
                continue
            if not isinstance(page, dict) or not isinstance(page.get("list"), list):
                raise BrainError("Brain GET products · Невідомий формат каталогу")
            for row in page["list"]:
                if not isinstance(row, dict) or str(row.get("is_archive")).lower() in ("1", "true"):
                    continue
                if any(str(row.get(k) or "").strip().casefold() == sku.casefold()
                       for k in ("articul", "product_code")):
                    report("Brain GET products OK · точний збіг")
                    return row
        if last_failure:
            raise last_failure
        raise BrainError("Brain GET products · Точний збіг серед перевірених позицій не знайдено")

    def pages(self):
        names, roots = self.categories()
        seen = set()
        for root in roots:
            offset, total = 0, None
            local = set()
            while total is None or offset < total:
                page = self.get(f"products/{root}", limit=100, offset=offset,
                                sortby="productID", order="asc")
                count, items = int(page["count"]), page["list"]
                if (count < 0 or (total is not None and count != total)
                        or not isinstance(items, list) or offset + len(items) > count
                        or (not items and offset < count)):
                    raise BrainError("Неповна сторінка каталогу Brain")
                total = count
                rows = []
                for item in items:
                    pid = int(item["productID"])
                    if pid in local:
                        raise BrainError("Повтор сторінки Brain")
                    local.add(pid)
                    if pid in seen or str(item.get("is_archive")).lower() in ("true", "1"):
                        continue
                    seen.add(pid)
                    row = normalize(item)
                    if row["price"] > 0:
                        rows.append((row["sku"], row["name"], "Brain", row["price"],
                                     row["stock"], "", row["chars"],
                                     names.get(int(item.get("categoryID") or root), names[root])))
                offset += len(items)
                yield rows


def normalize(item):
    name = str(item.get("name") or "").strip()
    sku = str(item.get("articul") or item.get("product_code") or "").strip()
    if not name or not sku:
        raise BrainError("Неповні дані товару Brain")
    try:
        price = float(item.get("price_uah") or 0)
    except (TypeError, ValueError):
        raise BrainError("Невідома ціна Brain") from None
    if not math.isfinite(price) or price < 0:
        raise BrainError("Невідома ціна Brain")
    stock = "Залишок невідомий"
    quantities = item.get("available")
    if isinstance(quantities, dict) and quantities:
        stock = "В наявності" if any(float(n or 0) > 0 for n in quantities.values()) else "Немає"
    elif isinstance(item.get("stocks"), list):
        stock = "В наявності" if item["stocks"] else "Немає"
    opts = [f"{o['name']}: {o['value']}" for o in item.get("options") or []
            if isinstance(o, dict) and o.get("name") and o.get("value") is not None]
    chars = "\n".join([str(item.get("brief_description") or ""), *opts]).strip()
    image = str(item.get("medium_image") or item.get("small_image") or "")
    if urlsplit(image).scheme != "https" or urlsplit(image).netloc != "opt.brain.com.ua":
        image = ""
    return dict(sku=sku, name=name, price=price, stock=stock, site="Brain",
                chars=chars[:8000], image=image, url="")


def lookup(sku, report=lambda message: None):
    sku = sku.strip()
    if not 2 <= len(sku) <= 120 or not any(c.isalnum() for c in sku):
        raise BrainError("Вкажіть артикул Brain")
    with Catalog() as api:
        report("Brain POST auth OK")
        try:
            item = api.get("product/articul/" + quote(sku, safe=""))
        except ProductMissing as exc:
            report(f"{exc} · перевіряю категорії")
            item = api.find_exact(sku, report)
        if not isinstance(item, dict) or str(item.get("is_archive")).lower() in ("1", "true"):
            raise BrainError("Немає активного товару за цим артикулом")
        try:
            return normalize(item)
        except (ValueError, TypeError):
            raise BrainError("Невідомий формат даних товару Brain") from None
