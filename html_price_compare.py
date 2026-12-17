"""
Парсинг HTML-списку товарів → роздрібні ціни з інтернету → ціни постачальників → HTML-звіт.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from html import escape
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

from web_search_util import search_web

logger = logging.getLogger(__name__)

# Патерни цін у сніпетах
_PRICE_RE = re.compile(
    r"(?:₴|грн\.?|UAH|uah)?\s*"
    r"(\d{1,3}(?:[ \u00a0]\d{3})+|\d{3,7})"
    r"(?:[.,]\d{2})?"
    r"\s*(?:₴|грн\.?|UAH|uah)?",
    re.I,
)
_ARTICLE_RE = re.compile(r"\b(99-\d{5,}|[A-Z]{1,5}-?[A-Z0-9]{4,}(?:-[A-Z0-9]+)*|\d{8,12})\b")
_SKIP_NAMES = re.compile(
    r"^(№|назва|ціна|артикул|к-?сть|сума|разом|всього|пдв|заказчик|замовник|"
    r"комерційна|пропозиція|document|table|html)\b",
    re.I,
)


class _TableTextParser(HTMLParser):
    """Витягує текст з таблиць і заголовків."""

    def __init__(self):
        super().__init__()
        self.rows: List[List[str]] = []
        self._row: List[str] = []
        self._cell: List[str] = []
        self._in_cell = False
        self._in_row = False
        self.headings: List[str] = []
        self._in_h = False
        self.paragraphs: List[str] = []
        self._in_p = False
        self._pbuf: List[str] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == "tr":
            self._in_row = True
            self._row = []
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cell = []
        elif t in ("h1", "h2", "h3", "h4"):
            self._in_h = True
            self._cell = []
        elif t == "p":
            self._in_p = True
            self._pbuf = []
        elif t == "br" and self._in_cell:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            text = " ".join("".join(self._cell).split())
            self._row.append(text)
            self._in_cell = False
        elif t == "tr" and self._in_row:
            if any(c.strip() for c in self._row):
                self.rows.append(self._row)
            self._in_row = False
        elif t in ("h1", "h2", "h3", "h4") and self._in_h:
            text = " ".join("".join(self._cell).split())
            if text:
                self.headings.append(text)
            self._in_h = False
        elif t == "p" and self._in_p:
            text = " ".join("".join(self._pbuf).split())
            if text and len(text) > 8:
                self.paragraphs.append(text)
            self._in_p = False

    def handle_data(self, data):
        if self._in_cell or self._in_h:
            self._cell.append(data)
        elif self._in_p:
            self._pbuf.append(data)


def _parse_price_number(text: str) -> Optional[float]:
    if not text:
        return None
    t = text.replace("\u00a0", " ").strip()
    # відкинути очевидно не-ціни (роки, артикули без грн)
    best = None
    for m in _PRICE_RE.finditer(t):
        raw = m.group(1).replace(" ", "").replace("\u00a0", "")
        try:
            val = float(raw.replace(",", "."))
        except ValueError:
            continue
        if val < 50 or val > 5_000_000:
            continue
        # надавати перевагу числам біля «грн»
        span = t[max(0, m.start() - 5) : m.end() + 8].lower()
        score = val
        if "грн" in span or "uah" in span or "₴" in span:
            score = val + 1_000_000  # пріоритет
        if best is None or score > best[0]:
            best = (score, val)
    return best[1] if best else None


def extract_products_from_html(html: str, max_items: int = 25) -> List[Dict[str, Any]]:
    """Витягнути список товарів з HTML (таблиці КП, списки тощо)."""
    if not html or not html.strip():
        return []

    parser = _TableTextParser()
    try:
        parser.feed(html)
    except Exception as e:
        logger.warning("html parse: %s", e)

    products: List[Dict[str, Any]] = []
    seen = set()

    def add(name: str, sku: str = "", qty: float = 1, price_in_file: Optional[float] = None):
        name = " ".join((name or "").split())
        if len(name) < 4 or _SKIP_NAMES.search(name):
            return
        key = (name.lower()[:80], (sku or "").lower())
        if key in seen:
            return
        seen.add(key)
        products.append({
            "name": name[:300],
            "sku": (sku or "")[:64],
            "qty": qty if qty and qty > 0 else 1,
            "price_in_file": price_in_file,
        })

    # 1) Рядки таблиць
    for row in parser.rows:
        cells = [c.strip() for c in row if c and c.strip()]
        if len(cells) < 1:
            continue
        # пропуск заголовків
        joined = " ".join(cells).lower()
        if any(h in joined for h in ("назва", "артикул", "ціна, грн", "к-сть", "од. вим")) and len(cells) <= 8:
            if all(len(c) < 40 for c in cells):
                continue

        name = ""
        sku = ""
        qty = 1.0
        price_file = None

        for c in cells:
            am = _ARTICLE_RE.search(c)
            if am and not sku and len(c) < 40:
                sku = am.group(1)
            p = _parse_price_number(c)
            if p and (price_file is None or ("грн" in c.lower() or "uah" in c.lower())):
                # невеликі цілі часто кількість
                if p <= 100 and p == int(p) and price_file is None and "грн" not in c.lower():
                    try:
                        if float(c.replace(",", ".")) == p and p < 50:
                            qty = p
                            continue
                    except ValueError:
                        pass
                if p >= 50:
                    price_file = p
            # назва — найдовша «текстова» комірка
            if len(c) > len(name) and not re.fullmatch(r"[\d\s.,]+", c):
                if "грн" not in c.lower() or len(c) > 30:
                    name = c

        if name:
            # прибрати провідний номер рядка
            name = re.sub(r"^\d{1,3}[.)]\s*", "", name)
            add(name, sku, qty, price_file)

        if len(products) >= max_items:
            break

    # 2) Якщо таблиць мало — параграфи / рядки тексту
    if len(products) < 3:
        blob = html
        # strip tags roughly
        text = re.sub(r"<script[\s\S]*?</script>", " ", blob, flags=re.I)
        text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
        text = re.sub(r"<[^>]+>", "\n", text)
        for line in text.splitlines():
            line = " ".join(line.split())
            if len(line) < 10 or len(line) > 250:
                continue
            if _SKIP_NAMES.search(line):
                continue
            am = _ARTICLE_RE.search(line)
            sku = am.group(1) if am else ""
            # схоже на товар: є бренд/модель або артикул
            if sku or re.search(
                r"камер|кабель|реєстратор|роутер|switch|hikvision|dahua|mikrotik|інвертор|монітор",
                line,
                re.I,
            ):
                add(line, sku)
            if len(products) >= max_items:
                break

    return products[:max_items]


def find_retail_price(query: str) -> Dict[str, Any]:
    """Пошук орієнтовної роздрібної ціни в інтернеті."""
    q = (query or "").strip()
    if not q:
        return {"price": None, "sources": [], "query": q}

    search_q = f"{q} купити ціна грн Україна"
    # коротший запит якщо довга назва
    if len(q) > 80:
        search_q = f"{q[:80]} ціна грн"

    sources = []
    prices: List[float] = []

    try:
        results = search_web(search_q, max_results=6)
    except Exception as e:
        logger.warning("retail search: %s", e)
        results = []

    for r in results:
        title = r.get("title") or ""
        body = r.get("body") or ""
        href = r.get("href") or ""
        blob = f"{title} {body}"
        p = _parse_price_number(blob)
        entry = {
            "title": title[:150],
            "href": href,
            "snippet": body[:220],
            "price": p,
        }
        sources.append(entry)
        if p:
            prices.append(p)

    retail = None
    if prices:
        prices_sorted = sorted(prices)
        # медіана стійкіша до викидів
        mid = len(prices_sorted) // 2
        if len(prices_sorted) % 2:
            retail = prices_sorted[mid]
        else:
            retail = (prices_sorted[mid - 1] + prices_sorted[mid]) / 2
        retail = round(retail, 2)

    return {"price": retail, "sources": sources[:5], "query": search_q}


def build_compare_rows(products: List[Dict], engine) -> List[Dict[str, Any]]:
    """Для кожного товару: інтернет → каталог постачальників."""
    rows = []
    for p in products:
        name = p.get("name") or ""
        sku = p.get("sku") or ""
        query = sku if sku else name

        retail_info = find_retail_price(query if len(query) > 3 else name)

        supplier_hits = []
        try:
            # спочатку артикул, потім назва
            if sku:
                found = engine.search_product(sku, limit=5)
                supplier_hits.extend(found or [])
            if len(supplier_hits) < 3:
                found2 = engine.search_product(name[:60], limit=5)
                for r in found2 or []:
                    if r not in supplier_hits:
                        supplier_hits.append(r)
        except Exception as e:
            logger.warning("supplier search: %s", e)

        suppliers = []
        for r in supplier_hits[:5]:
            # r: sku, name, site, price, stock, url, chars
            rr = list(r) + [None] * 7
            suppliers.append({
                "sku": rr[0] or "",
                "name": rr[1] or "",
                "site": rr[2] or "",
                "price": float(rr[3] or 0),
                "stock": rr[4] or "",
                "url": rr[5] or "",
            })

        best_sup = None
        if suppliers:
            priced = [s for s in suppliers if s["price"] > 0]
            if priced:
                best_sup = min(priced, key=lambda x: x["price"])

        rows.append({
            "name": name,
            "sku": sku,
            "qty": p.get("qty") or 1,
            "price_in_file": p.get("price_in_file"),
            "retail_price": retail_info.get("price"),
            "retail_sources": retail_info.get("sources") or [],
            "suppliers": suppliers,
            "best_supplier": best_sup,
        })
    return rows


def rows_to_html_report(rows: List[Dict[str, Any]], title: str = "Порівняння цін") -> str:
    """HTML-звіт для збереження / відображення."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    def money(v):
        if v is None or v == "" or float(v or 0) <= 0:
            return "—"
        return f"{float(v):,.2f}".replace(",", " ").replace(".", ",") + " грн"

    body_rows = []
    for i, r in enumerate(rows, 1):
        bs = r.get("best_supplier") or {}
        src_links = []
        for s in (r.get("retail_sources") or [])[:3]:
            if s.get("href"):
                t = escape((s.get("title") or s["href"])[:60])
                src_links.append(f'<a href="{escape(s["href"])}" target="_blank" rel="noopener">{t}</a>')
        src_html = "<br>".join(src_links) if src_links else "—"

        sup_bits = []
        for s in (r.get("suppliers") or [])[:3]:
            line = f"{escape(s.get('site') or '')}: {money(s.get('price'))}"
            if s.get("stock"):
                line += f" ({escape(str(s['stock'])[:30])})"
            sup_bits.append(line)
        sup_html = "<br>".join(sup_bits) if sup_bits else "— у каталозі не знайдено"

        margin = ""
        if r.get("retail_price") and bs.get("price"):
            try:
                diff = float(r["retail_price"]) - float(bs["price"])
                pct = (diff / float(r["retail_price"])) * 100 if r["retail_price"] else 0
                margin = f"{diff:,.0f} грн ({pct:.0f}%)".replace(",", " ")
            except Exception:
                margin = "—"

        body_rows.append(f"""
        <tr>
          <td>{i}</td>
          <td>
            <strong>{escape(r.get('name') or '')}</strong>
            {f"<br><span class='sku'>арт. {escape(r.get('sku'))}</span>" if r.get('sku') else ''}
          </td>
          <td class="num">{r.get('qty') or 1}</td>
          <td class="num">{money(r.get('price_in_file'))}</td>
          <td class="num retail">{money(r.get('retail_price'))}<div class="src">{src_html}</div></td>
          <td class="num partner">{money(bs.get('price')) if bs else '—'}
            <div class="src">{escape(bs.get('site') or '')} {escape(bs.get('name') or '')[:80]}</div>
            <div class="src">{sup_html}</div>
          </td>
          <td class="num">{margin or '—'}</td>
        </tr>""")

    html = f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="UTF-8" />
  <title>{escape(title)}</title>
  <style>
    body {{ font-family: Segoe UI, system-ui, sans-serif; margin: 24px; color: #1a1a1a; background: #f6f8fb; }}
    h1 {{ font-size: 1.35rem; margin: 0 0 0.25rem; }}
    .meta {{ color: #64748b; font-size: 0.9rem; margin-bottom: 1.25rem; }}
    table {{ border-collapse: collapse; width: 100%; background: #fff; box-shadow: 0 1px 3px rgba(0,0,0,.08); }}
    th, td {{ border: 1px solid #e2e8f0; padding: 0.55rem 0.65rem; vertical-align: top; font-size: 0.88rem; }}
    th {{ background: #1e3a5f; color: #fff; text-align: left; }}
    tr:nth-child(even) {{ background: #f8fafc; }}
    .num {{ white-space: nowrap; }}
    .retail {{ color: #b45309; font-weight: 600; }}
    .partner {{ color: #047857; font-weight: 600; }}
    .sku {{ color: #64748b; font-size: 0.8rem; }}
    .src {{ font-weight: 400; color: #64748b; font-size: 0.75rem; margin-top: 0.25rem; }}
    .src a {{ color: #2563eb; }}
    .note {{ margin-top: 1rem; font-size: 0.85rem; color: #64748b; }}
  </style>
</head>
<body>
  <h1>{escape(title)}</h1>
  <div class="meta">ЦВіТ · сформовано {escape(now)} · спочатку інтернет (роздріб), потім постачальники</div>
  <table>
    <thead>
      <tr>
        <th>№</th>
        <th>Товар</th>
        <th>К-сть</th>
        <th>Ціна в файлі</th>
        <th>Роздріб (інтернет)</th>
        <th>Постачальники (наш каталог)</th>
        <th>Різниця*</th>
      </tr>
    </thead>
    <tbody>
      {''.join(body_rows) if body_rows else '<tr><td colspan="7">Товарів не знайдено в HTML</td></tr>'}
    </tbody>
  </table>
  <p class="note">* Різниця = роздріб − найкраща ціна постачальника (орієнтовно). Роздрібні ціни з відкритих сніпетів пошуку, можуть бути неточними. Уточнюйте на сайті продавця.</p>
</body>
</html>"""
    return html



def extract_products_from_excel(data: bytes, max_items: int = 25) -> List[Dict[str, Any]]:
    """Витягнути товари з Excel (.xlsx). Шукає колонки назва/артикул/ціна/к-сть."""
    from io import BytesIO
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise RuntimeError("openpyxl не встановлено")

    wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
    ws = wb.active
    rows_raw = []
    for row in ws.iter_rows(values_only=True):
        rows_raw.append([("" if c is None else str(c)).strip() for c in row])
    wb.close()
    if not rows_raw:
        return []

    # знайти рядок заголовків
    header_idx = 0
    col_name = col_sku = col_price = col_qty = None
    name_keys = ("назва", "найменування", "товар", "name", "product", "опис")
    sku_keys = ("артикул", "арт", "sku", "код", "article", "model")
    price_keys = ("ціна", "цена", "price", "вартість", "сум")
    qty_keys = ("к-сть", "кількість", "кол-во", "qty", "кільк", "шт")

    for i, row in enumerate(rows_raw[:30]):
        low = [c.lower() for c in row]
        for j, cell in enumerate(low):
            if col_name is None and any(k in cell for k in name_keys):
                col_name = j
            if col_sku is None and any(k in cell for k in sku_keys):
                col_sku = j
            if col_price is None and any(k in cell for k in price_keys) and "сум" not in cell:
                # уникати "сума" як основну ціну якщо є "ціна"
                if "ціна" in cell or "цена" in cell or cell == "price":
                    col_price = j
                elif col_price is None:
                    col_price = j
            if col_qty is None and any(k in cell for k in qty_keys):
                col_qty = j
        if col_name is not None or col_sku is not None:
            header_idx = i
            break

    products: List[Dict[str, Any]] = []
    seen = set()
    start = header_idx + 1 if (col_name is not None or col_sku is not None) else 0

    for row in rows_raw[start:]:
        if not any(row):
            continue
        name = row[col_name] if col_name is not None and col_name < len(row) else ""
        sku = row[col_sku] if col_sku is not None and col_sku < len(row) else ""
        if not name and not sku:
            # fallback: найдовша текстова комірка
            texts = sorted([c for c in row if c and not re.fullmatch(r"[\d\s.,]+", c)], key=len, reverse=True)
            name = texts[0] if texts else ""
        if not sku:
            for c in row:
                m = _ARTICLE_RE.search(c or "")
                if m:
                    sku = m.group(1)
                    break
        qty = 1.0
        if col_qty is not None and col_qty < len(row):
            try:
                qty = float(str(row[col_qty]).replace(",", ".").replace(" ", "") or 1)
            except ValueError:
                qty = 1.0
        price_file = None
        if col_price is not None and col_price < len(row):
            price_file = _parse_price_number(row[col_price])
            if price_file is None:
                try:
                    price_file = float(str(row[col_price]).replace(" ", "").replace(",", "."))
                except ValueError:
                    pass
        name = " ".join((name or "").split())
        if len(name) < 3 and not sku:
            continue
        if _SKIP_NAMES.search(name or ""):
            continue
        key = ((name or "").lower()[:80], (sku or "").lower())
        if key in seen:
            continue
        seen.add(key)
        products.append({
            "name": (name or sku)[:300],
            "sku": (sku or "")[:64],
            "qty": qty if qty > 0 else 1,
            "price_in_file": price_file,
        })
        if len(products) >= max_items:
            break
    return products


def rows_to_excel_bytes(rows: List[Dict[str, Any]], title: str = "Порівняння цін") -> bytes:
    """Звіт порівняння цін у .xlsx."""
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
    from openpyxl.utils import get_column_letter
    from datetime import datetime as _dt

    wb = Workbook()
    ws = wb.active
    ws.title = "Порівняння"
    headers = [
        "№", "Назва", "Артикул", "К-сть", "Ціна в файлі",
        "Роздріб інтернет", "Джерела роздріб",
        "Найкращий постачальник", "Ціна постачальника", "Наявність",
        "Усі постачальники", "Різниця (роздріб − пост.)",
    ]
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
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    for i, r in enumerate(rows, 1):
        bs = r.get("best_supplier") or {}
        src = []
        for s in (r.get("retail_sources") or [])[:4]:
            bit = s.get("title") or ""
            if s.get("price"):
                bit += f" ({s['price']})"
            if s.get("href"):
                bit += f" {s['href']}"
            src.append(bit)
        all_sup = []
        for s in (r.get("suppliers") or [])[:5]:
            all_sup.append(
                f"{s.get('site')}: {s.get('price')} ({s.get('stock') or '—'})"
            )
        retail = r.get("retail_price")
        sp = bs.get("price") if bs else None
        diff = None
        if retail and sp:
            try:
                diff = round(float(retail) - float(sp), 2)
            except (TypeError, ValueError):
                diff = None
        ws.append([
            i,
            r.get("name") or "",
            r.get("sku") or "",
            r.get("qty") or 1,
            r.get("price_in_file"),
            retail,
            "\n".join(src),
            f"{bs.get('site') or ''} {bs.get('name') or ''}".strip(),
            sp,
            bs.get("stock") or "",
            "\n".join(all_sup),
            diff,
        ])

    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=len(headers)):
        for cell in row:
            cell.border = thin
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    widths = [5, 40, 14, 8, 12, 14, 40, 35, 14, 14, 35, 14]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:L{ws.max_row}"

    ws2 = wb.create_sheet("Інфо")
    ws2.append(["Звіт", title])
    ws2.append(["Створено", _dt.now().strftime("%Y-%m-%d %H:%M")])
    ws2.append(["Логіка", "1) роздріб з інтернету  2) ціни постачальників з каталогу ЦВіТ"])
    ws2.append(["Позицій", len(rows)])
    ws2.column_dimensions["A"].width = 14
    ws2.column_dimensions["B"].width = 70

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.read()
