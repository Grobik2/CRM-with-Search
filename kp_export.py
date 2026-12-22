"""
Комерційна пропозиція у вигляді документа 1С: розділи, код, од., ціна, знижка, сума,
підсумки з ПДВ і знижкою, сума прописом. Формати: Excel (.xlsx) і HTML для друку / PDF.
"""
from __future__ import annotations

import os
import re
import base64
import asyncio
from datetime import datetime
from html import escape
from io import BytesIO
from typing import Any, Dict, List

# Реквізити виконавця (можна змінити в .env: KP_COMPANY_NAME, KP_COMPANY_DETAILS)
COMPANY_NAME = os.getenv("KP_COMPANY_NAME", 'Приватне підприємство "Центр високих інформаційних технологій"')
COMPANY_DETAILS = os.getenv(
    "KP_COMPANY_DETAILS",
    "ІПН 358548013066, ЄДРПОУ 35854803, вул. Ярослава Мудрого, буд. 2, кв. 3, м. Львів, 79016, тел.: (032) 288-02-23",
)
VAT_RATE = 0.20
MONTHS = ["", "січня", "лютого", "березня", "квітня", "травня", "червня",
          "липня", "серпня", "вересня", "жовтня", "листопада", "грудня"]


# ---------------- сума прописом ----------------

_ONES_M = ["", "один", "два", "три", "чотири", "п'ять", "шість", "сім", "вісім", "дев'ять"]
_ONES_F = ["", "одна", "дві", "три", "чотири", "п'ять", "шість", "сім", "вісім", "дев'ять"]
_TEENS = ["десять", "одинадцять", "дванадцять", "тринадцять", "чотирнадцять", "п'ятнадцять",
          "шістнадцять", "сімнадцять", "вісімнадцять", "дев'ятнадцять"]
_TENS = ["", "", "двадцять", "тридцять", "сорок", "п'ятдесят", "шістдесят", "сімдесят", "вісімдесят", "дев'яносто"]
_HUNDREDS = ["", "сто", "двісті", "триста", "чотириста", "п'ятсот", "шістсот", "сімсот", "вісімсот", "дев'ятсот"]


def _plural(n: int, forms) -> str:
    n = abs(n) % 100
    if 11 <= n <= 19:
        return forms[2]
    n %= 10
    return forms[0] if n == 1 else forms[1] if 2 <= n <= 4 else forms[2]


def _triad(n: int, fem: bool) -> List[str]:
    out = []
    h, t, o = n // 100, n // 10 % 10, n % 10
    if h:
        out.append(_HUNDREDS[h])
    if t == 1:
        out.append(_TEENS[o])
    else:
        if t:
            out.append(_TENS[t])
        if o:
            out.append((_ONES_F if fem else _ONES_M)[o])
    return out


def amount_in_words(amount: float) -> str:
    """595421.11 → «П'ятсот дев'яносто п'ять тисяч чотириста двадцять одна гривня 11 копійок»"""
    amount = round(float(amount or 0) + 1e-9, 2)
    uah = int(amount)
    kop = int(round((amount - uah) * 100))
    if kop == 100:
        uah, kop = uah + 1, 0
    scales = [
        (1_000_000_000, ("мільярд", "мільярди", "мільярдів"), False),
        (1_000_000, ("мільйон", "мільйони", "мільйонів"), False),
        (1_000, ("тисяча", "тисячі", "тисяч"), True),
    ]
    words: List[str] = []
    rest = uah
    for size, forms, fem in scales:
        part = rest // size
        if part:
            words += _triad(part, fem) + [_plural(part, forms)]
        rest %= size
    words += _triad(rest, True)
    if not uah:
        words = ["нуль"]
    text = " ".join(words) + " " + _plural(uah, ("гривня", "гривні", "гривень"))
    text += f" {kop:02d} " + _plural(kop, ("копійка", "копійки", "копійок"))
    return text[0].upper() + text[1:]


# ---------------- модель документа ----------------

def _f(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _line(p: Dict[str, Any], tpl: Dict[str, Any]) -> Dict[str, float]:
    """Ціна, знижка й сума рядка — за тими ж правилами, що й на сторінці пропозиції
    (kp_templates.client_price): фіксована → роздріб − знижка → закупка + націнка.
    Від роздробу знижка рахується на весь рядок, як у 1С (без округлення ціни за одиницю)."""
    import kp_templates as kt
    qty = _f(p.get("qty"), 1) or 1
    cp = kt._num(p.get("client_price"), True)
    retail = kt._num(p.get("retail"))
    if not (cp is not None and cp > 0) and retail > 0:
        d = kt._num(p.get("discount_pct"), True)
        d = kt._num(tpl.get("discount_pct")) if d is None else d
        gross = round(retail * qty, 2)
        line = round(retail * qty * (1 - d / 100.0), 2)
        return {"qty": qty, "price": round(retail, 2), "discount": round(gross - line, 2), "sum": line}
    price = kt.client_price(p, tpl)
    return {"qty": qty, "price": price, "discount": 0.0, "sum": round(price * qty, 2)}


def build_model(body: Dict[str, Any], manager: str = "", tpl: Dict[str, Any] | None = None) -> Dict[str, Any]:
    tpl = tpl or {}
    items = [p for p in (body.get("items") or []) if isinstance(p, dict)][:1000]
    order = [s for s in (body.get("sections") or []) if isinstance(s, str)]
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for p in items:
        groups.setdefault((p.get("section") or "").strip(), []).append(p)
    names = [s for s in order if s in groups] + [s for s in groups if s not in order]
    if "" in names:  # позиції без розділу — на початку
        names.remove("")
        names.insert(0, "")

    sections, total, disc_total, buy_total, count = [], 0.0, 0.0, 0.0, 0
    for sec in names:
        rows = []
        for p in groups[sec]:
            ln = _line(p, tpl)
            buy = _f(p.get("purchase") if p.get("purchase") not in (None, "") else p.get("price"))
            rows.append({
                "name": (p.get("name") or "Позиція без назви").strip(),
                "code": (p.get("code") or "").strip(),
                "qty": ln["qty"], "unit": (p.get("unit") or "шт").strip() or "шт",
                "price": ln["price"], "discount": ln["discount"], "sum": ln["sum"],
                "buy": buy, "site": p.get("site") or "", "url": p.get("url") or "",
                "sku": p.get("sku") or "", "stock": p.get("stock") or "",
            })
            total += ln["sum"]
            disc_total += ln["discount"]
            buy_total += buy * ln["qty"]
            count += 1
        sections.append({"name": sec, "rows": rows, "sum": round(sum(r["sum"] for r in rows), 2)})

    total = round(total, 2)
    now = datetime.now()
    note = (body.get("note") or "").strip()
    terms = (tpl.get("terms") or "").strip()
    return {
        "title": (tpl.get("title") or "").strip() or "Комерційна пропозиція",
        "accent": (tpl.get("accent") or "1F3A68").lstrip("#"),
        "intro": (tpl.get("intro") or "").strip(),
        "terms": terms,
        "logo": _logo(tpl),
        "number": (body.get("number") or "").strip() or now.strftime("%d%m-%H%M"),
        "date": f"{now.day} {MONTHS[now.month]} {now.year} р.",
        "customer": (body.get("customer") or "").strip(),
        "object": (body.get("object") or "").strip(),
        "note": note,
        "manager": (tpl.get("signature") or "").strip() or manager,
        "sections": sections,
        "total": total,
        "vat": round(total * VAT_RATE / (1 + VAT_RATE), 2),
        "discount": round(disc_total, 2),
        "buy_total": round(buy_total, 2),
        "count": count,
        "words": amount_in_words(total),
    }


def _logo(tpl: Dict[str, Any]) -> str | None:
    try:
        import kp_templates as kt
        return kt.logo_path(tpl) if tpl else None
    except Exception:
        return None


def money(v: float) -> str:
    return f"{v:,.2f}".replace(",", " ").replace(".", ",")


def qty_str(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else f"{v:g}".replace(".", ",")


# ---------------- Excel ----------------

def to_xlsx(m: Dict[str, Any]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "КП"
    ws.sheet_view.showGridLines = False
    thin = Side(style="thin", color="7F8C9F")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    f = lambda **k: Font(name="Arial", size=k.pop("size", 9), **k)
    sec_fill = PatternFill("solid", fgColor="E7EDF8")
    head_fill = PatternFill("solid", fgColor="D5DEEF")
    wrap = Alignment(wrap_text=True, vertical="top")

    widths = [5, 52, 14, 9, 6, 13, 11, 14]  # №, Товари, Код, Кіл-ть, Од., Ціна, Знижка, Сума
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    ws.merge_cells("A1:H1")
    ws["A1"] = f"{m['title']} № {m['number']} від {m['date']}"
    ws["A1"].font = f(size=14, bold=True)
    ws.row_dimensions[1].height = 24
    ws.merge_cells("A2:H2")
    ws["A2"].border = Border(bottom=Side(style="medium", color=m["accent"]))
    if m.get("logo") or m.get("company_logo"):
        try:
            from openpyxl.drawing.image import Image as XLImage
            img = XLImage(m["logo"] or BytesIO(base64.b64decode(m["company_logo"].split(",",1)[1])))
            ratio = 48 / max(1, img.height)
            img.height, img.width = 48, int(img.width * ratio)
            ws.add_image(img, "G1")
            ws.row_dimensions[1].height = 40
        except Exception:
            pass

    r = 4
    def label(row, title, text, bold=False):
        ws.cell(row, 1, title).font = f(size=9)
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=8)
        c = ws.cell(row, 2, text)
        c.font = f(size=9, bold=bold)
        c.alignment = wrap
    ws.cell(r, 1, "Виконавець:").font = f()
    label(r, "Виконавець:", ", ".join(filter(None, (m.get("company", COMPANY_NAME), m.get("details", COMPANY_DETAILS)))), bold=True)
    ws.row_dimensions[r].height = 26
    r += 1
    label(r, "Замовник:", m["customer"] or "________________", bold=True)
    r += 1
    if m["object"]:
        label(r, "Об'єкт:", m["object"])
        r += 1
    if m.get("intro"):
        r += 1
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
        c = ws.cell(r, 1, m["intro"])
        c.font = f(size=9)
        c.alignment = wrap
        ws.row_dimensions[r].height = max(15, 13 * (1 + len(m["intro"]) // 110))
        r += 1
    r += 1

    heads = ["№", "Товари (роботи, послуги)", "Код", "Кіл-ть", "Од.", "Ціна", "Знижка", "Сума"]
    for j, h in enumerate(heads, 1):
        c = ws.cell(r, j, h)
        c.font = f(bold=True)
        c.fill = head_fill
        c.border = box
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[r].height = 20
    ws.freeze_panes = ws.cell(r + 1, 1)
    r += 1

    for sec in m["sections"]:
        if sec["name"]:
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=7)
            c = ws.cell(r, 1, sec["name"])
            c.font = f(bold=True, size=10)
            for j in range(1, 9):
                ws.cell(r, j).fill = sec_fill
                ws.cell(r, j).border = box
            s = ws.cell(r, 8, sec["sum"])
            s.font = f(bold=True, size=10)
            s.number_format = "#,##0.00"
            r += 1
        for i, row in enumerate(sec["rows"], 1):
            vals = [i, row["name"], row["code"], row["qty"], row["unit"], row["price"], row["discount"] or None, row["sum"]]
            for j, v in enumerate(vals, 1):
                c = ws.cell(r, j, v)
                c.font = f()
                c.border = box
                c.alignment = Alignment(wrap_text=(j == 2), vertical="top",
                                        horizontal="left" if j in (2, 3) else "center" if j in (1, 5) else "right")
            ws.cell(r, 4).number_format = "0.###"
            for j in (6, 7, 8):
                ws.cell(r, j).number_format = "#,##0.00"
            r += 1

    r += 1
    for title, val, bold in (("Разом:", m["total"], True), ("В тому числі ПДВ:", m["vat"], False)) + \
            ((("Знижка:", m["discount"], False),) if m["discount"] else ()):
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=7)
        c = ws.cell(r, 1, title)
        c.font = f(bold=bold, size=10)
        c.alignment = Alignment(horizontal="right")
        v = ws.cell(r, 8, val)
        v.font = f(bold=bold, size=10)
        v.number_format = "#,##0.00"
        r += 1
    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
    ws.cell(r, 1, f"Всього найменувань {m['count']}, на суму {money(m['total'])} грн.").font = f(size=10)
    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
    ws.cell(r, 1, m["words"]).font = f(size=10, bold=True)
    r += 1
    for txt in ([f"Примітка: {m['note']}"] if m["note"] else []) + ([m["terms"]] if m.get("terms") else []):
        r += 1
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
        c = ws.cell(r, 1, txt)
        c.font = f(size=9, italic=True)
        c.alignment = wrap
        ws.row_dimensions[r].height = max(15, 13 * (1 + len(txt) // 110))
        r += 1
    r += 2
    ws.cell(r, 1, "Виконавець").font = f(bold=True, size=10)
    ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=4)
    ws.cell(r, 2, "_______________________").font = f(size=10)
    ws.merge_cells(start_row=r, start_column=5, end_row=r, end_column=8)
    ws.cell(r, 5, m["manager"]).font = f(size=10)

    ws.page_setup.orientation = "portrait"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True

    # внутрішній аркуш: закупівля, маржа, постачальник
    w2 = wb.create_sheet("Внутрішнє (не для клієнта)")
    h2 = ["Розділ", "Назва", "Кіл-ть", "Закупка", "Ціна клієнту", "Сума КП", "Маржа", "Постачальник", "Артикул", "Наявність", "Посилання"]
    w2.append(h2)
    for j in range(1, len(h2) + 1):
        w2.cell(1, j).font = f(bold=True)
        w2.cell(1, j).fill = head_fill
    for sec in m["sections"]:
        for row in sec["rows"]:
            w2.append([sec["name"], row["name"], row["qty"], row["buy"], row["price"], row["sum"],
                       round(row["sum"] - row["buy"] * row["qty"], 2), row["site"], row["sku"], row["stock"], row["url"]])
    w2.append([])
    w2.append(["", "Разом", "", m["buy_total"], "", m["total"], round(m["total"] - m["buy_total"], 2)])
    for i, wdt in enumerate([18, 50, 8, 12, 12, 12, 12, 14, 18, 16, 40], 1):
        w2.column_dimensions[get_column_letter(i)].width = wdt

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------- HTML для друку / PDF ----------------

def personalize(model, profile, logo, options):
    """Apply only presentation options, never replace the customer's line items."""
    options = options if isinstance(options, dict) else {}
    model["company"] = os.getenv("KP_COMPANY_NAME") or profile.get("legal") or profile["name"]
    fields = ("code", "address", "phone", "email")
    model["details"] = os.getenv("KP_COMPANY_DETAILS") or " · ".join(
        profile[k] for k in fields if profile.get(k)
    )
    model["modern"] = options.get("layout") == "modern"
    color = str(options.get("color") or model["accent"]).lstrip("#")
    model["accent"] = color if re.fullmatch("[0-9A-Fa-f]{6}", color) else "3853A9"
    mode = options.get("logo")
    if mode in ("none", "company"):
        model["logo"] = None
    if mode != "none" and not model["logo"] and logo.startswith("data:image/png;base64,"):
        model["company_logo"] = logo
    for field in ("title", "intro", "terms", "manager"):
        text = options.get(field)
        if isinstance(text, str) and text.strip():
            model[field] = text.strip()[:2000]


_pdf_slots = asyncio.Semaphore(2)


async def to_pdf(html):
    from playwright.async_api import async_playwright
    async with _pdf_slots:
        async with async_playwright() as engine:
            browser = await engine.chromium.launch(
                executable_path=os.getenv("CRM_CHROMIUM_PATH") or None,
                headless=True,
            )
            try:
                page = await browser.new_page(java_script_enabled=False, offline=True)
                await page.set_content(html, wait_until="load")
                return await page.pdf(format="A4", print_background=True, prefer_css_page_size=True)
            finally:
                await browser.close()


def to_html(m: Dict[str, Any]) -> str:
    rows_html = []
    for sec in m["sections"]:
        if sec["name"]:
            rows_html.append(f'<tr class="sec"><td colspan="7">{escape(sec["name"])}</td><td class="n">{money(sec["sum"])}</td></tr>')
        for i, r in enumerate(sec["rows"], 1):
            rows_html.append(
                f'<tr><td class="c">{i}</td><td>{escape(r["name"])}</td><td>{escape(r["code"])}</td>'
                f'<td class="n">{qty_str(r["qty"])}</td><td class="c">{escape(r["unit"])}</td><td class="n">{money(r["price"])}</td>'
                f'<td class="n">{money(r["discount"]) if r["discount"] else ""}</td><td class="n">{money(r["sum"])}</td></tr>')
    obj = f'<tr><td class="k">Об\'єкт:</td><td>{escape(m["object"])}</td></tr>' if m["object"] else ""
    disc = f'<tr><td>Знижка:</td><td class="n">{money(m["discount"])}</td></tr>' if m["discount"] else ""
    note = (f'<p class="note">Примітка: {escape(m["note"])}</p>' if m["note"] else "") + \
           (f'<p class="note" style="white-space:pre-wrap">{escape(m["terms"])}</p>' if m.get("terms") else "")
    intro = f'<p style="white-space:pre-wrap;margin:0 0 10px">{escape(m["intro"])}</p>' if m.get("intro") else ""
    logo = ""
    if m.get("logo"):
        import base64, mimetypes
        try:
            mime = mimetypes.guess_type(m["logo"])[0] or "image/png"
            with open(m["logo"], "rb") as fh:
                logo = f'<img src="data:{mime};base64,{base64.b64encode(fh.read()).decode()}" style="max-height:52px;float:right;margin-left:14px">'
        except OSError:
            logo = ""
    if m.get("company_logo"):
        logo = f'<img src="{escape(m["company_logo"])}" alt="">'
    acc = "#" + (m["accent"] if re.fullmatch("[0-9a-fA-F]{6}", m["accent"]) else "3853A9")
    style = "modern" if m.get("modern") else "classic"
    return f"""<!DOCTYPE html><html lang="uk"><head><meta charset="utf-8">
<title>КП № {escape(m['number'])}{(' · ' + escape(m['customer'])) if m['customer'] else ''}</title>
<style>
@page {{ size: A4; margin: 14mm 12mm; }}
body {{ font: 10.5px/1.35 Arial, sans-serif; color: #111; margin: 0; padding: 18px; }}
h1 {{ font-size: 17px; margin: 0 0 6px; padding-bottom: 6px; border-bottom: 2px solid {acc}; }}
table.req {{ margin: 10px 0 12px; border-collapse: collapse; }}
table.req td {{ padding: 2px 8px 2px 0; vertical-align: top; }}
table.req td.k {{ white-space: nowrap; }}
table.req td:last-child {{ font-weight: bold; }}
table.t {{ width: 100%; border-collapse: collapse; }}
table.t th, table.t td {{ border: 1px solid #7f8c9f; padding: 3px 5px; vertical-align: top; }}
table.t th {{ background: #d5deef; font-weight: bold; text-align: center; }}
table.t tr.sec td {{ background: #e7edf8; font-weight: bold; font-size: 11px; }}
td.n {{ text-align: right; white-space: nowrap; }} td.c {{ text-align: center; }}
table.tot {{ margin: 8px 0 0 auto; border-collapse: collapse; font-size: 11.5px; }}
table.tot td {{ padding: 2px 0 2px 16px; text-align: right; }}
table.tot tr:first-child td {{ font-weight: bold; }}
.sum {{ margin-top: 10px; font-size: 11.5px; }} .words {{ font-weight: bold; }}
.note {{ font-style: italic; margin-top: 8px; }}
.sign {{ margin-top: 30px; display: flex; gap: 30px; font-size: 11.5px; align-items: flex-end; }}
.sign .ln {{ border-bottom: 1px solid #111; width: 180px; }}
@media print {{ body {{ padding: 0; }} thead {{ display: table-header-group; }} tr {{ page-break-inside: avoid; }} }}
* {{ print-color-adjust: exact; -webkit-print-color-adjust: exact; }}
body {{ overflow-wrap:anywhere; }}
img {{ float:right; max-width:130px; max-height:52px; margin-left:12px; }}
table.req {{ clear:both; }}
tr.sec {{ break-after:avoid; }}
.sign, .tot, .sum {{ break-inside:avoid; }}
table.t td.n {{ white-space:normal; overflow-wrap:anywhere; }}
.modern {{ color:#202b42; font:12px/1.5 Arial,sans-serif; }}
.modern h1 {{ color:{acc}; padding:12px 0 18px; font-size:22px; border-top:5px solid {acc}; border-bottom:0; }}
.modern .req {{ width:100%; margin:0 0 20px; background:#f3f5fa; }}
.modern .req td {{ padding:7px 12px; }}
.modern .req .k {{ width:88px; color:#516078; }}
.modern .t td,.modern .t th {{ border:0; border-bottom:1px solid #dde2ed; padding:8px 4px; }}
.modern .t th {{ background:#202b42;color:white;font-size:10px; }}
.modern .t .sec td {{ color:{acc};background:#edf1fb; }}
.modern .tot {{ margin-top:16px; font-size:13px; }}
.modern .tot tr:first-child {{ color:{acc};font-size:16px; }}
.modern .note {{ font-style:normal; white-space:pre-wrap; }}
@media screen {{body {{width:186mm;margin:0 auto;zoom:var(--preview-scale,1)}}}}
</style></head><body class="{style}">

{logo}<h1>{escape(m['title'])} № {escape(m['number'])} від {escape(m['date'])}</h1>
<table class="req">
<tr><td class="k">Виконавець:</td><td>{escape(m.get("company", COMPANY_NAME))} <span style="font-weight:normal">{escape(m.get("details",COMPANY_DETAILS))}</span></td></tr>
<tr><td class="k">Замовник:</td><td>{escape(m['customer'] or '________________')}</td></tr>
{obj}
</table>
{intro}
<table class="t"><thead><tr><th style="width:26px">№</th><th>Товари (роботи, послуги)</th><th style="width:78px">Код</th><th style="width:44px">Кіл-ть</th>
<th style="width:30px">Од.</th><th style="width:70px">Ціна</th><th style="width:60px">Знижка</th><th style="width:76px">Сума</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody></table>
<table class="tot"><tr><td>Разом:</td><td class="n">{money(m['total'])}</td></tr>
<tr><td>В тому числі ПДВ:</td><td class="n">{money(m['vat'])}</td></tr>{disc}</table>
<div class="sum">Всього найменувань {m['count']}, на суму {money(m['total'])} грн.<br><span class="words">{escape(m['words'])}</span></div>
{note}
<div class="sign"><b>Виконавець</b><span class="ln"></span><span>{escape(m['manager'])}</span></div>

</body></html>"""
