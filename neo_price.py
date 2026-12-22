"""
Прайс Neoservice (Neo-Service, .xls з 1С: аркуш TDSheet).

Стовпці: Група | Виробник | P/N | Номенклатура | Од. | Гурт ($) | Розд гр. | Гар. | Скл | (зміна ціни) | Код ...
У шапці: дата прайсу й курс долара прайсу (рядок 4, стовпець E).
Позначки наявності: "+" — менше 5 шт., "-" — відсутній, "з" — під замовлення,
"r" — весь у резерві, "w" — скоро буде. Зміна ціни: "/\\" дорожче, "\\/" дешевше, "н" новинка.
"""
from __future__ import annotations

import re
from pathlib import Path

SITE = "Neoservice"
URL = "https://lportal.neoservice.ua/"

STOCK = {
    "+": "В наявності (менше 5 шт.)",
    "-": "Немає в наявності",
    "з": "Під замовлення",
    "r": "Весь у резерві",
    "w": "Скоро буде",
    "rw": "Весь у резерві, скоро буде",
    "-w": "Скоро буде",
}
CHANGE = {"/\\": "ціна зросла", "\\/": "ціна знизилась", "н": "новинка"}


def _book(path):
    import xlrd
    return xlrd.open_workbook(str(path), on_demand=True)


def _sheet(book):
    names = book.sheet_names()
    return book.sheet_by_name("TDSheet") if "TDSheet" in names else book.sheet_by_index(min(1, len(names) - 1))


def _header(sh):
    for r in range(min(15, sh.nrows)):
        row = [str(v).strip().lower() for v in sh.row_values(r)]
        if "номенклатура" in row and any(x.startswith("гурт") for x in row):
            return r, row
    return None, None


def is_neo(path) -> bool:
    """Чи це прайс Neoservice (за вмістом, а не за назвою файлу)."""
    try:
        b = _book(path)
        try:
            sh = _sheet(b)
            top = " ".join(str(v) for r in range(min(4, sh.nrows)) for v in sh.row_values(r)).lower()
            return ("neo-service" in top or "neoservice" in top) and _header(sh)[0] is not None
        finally:
            b.release_resources()
    except Exception:
        return False


def _f(v):
    try:
        return float(str(v).replace(",", ".").replace(" ", "")) if str(v).strip() else 0.0
    except ValueError:
        return 0.0


def parse(path) -> dict:
    """Повертає {"date", "rate", "rows": [(sku, name, site, price, stock, url, chars, category)]}."""
    b = _book(path)
    try:
        sh = _sheet(b)
        hr, head = _header(sh)
        if hr is None:
            raise ValueError("Не знайдено шапку прайсу Neoservice (Номенклатура / Гурт)")

        def col(*names, default=None):
            for n in names:
                for i, h in enumerate(head):
                    if h.startswith(n):
                        return i
            return default

        c_grp, c_ven, c_pn, c_name = col("група", default=0), col("виробник", default=1), col("p/n", "р/n", default=2), col("номенклатура")
        c_opt, c_ret, c_war, c_stk, c_code = col("гурт"), col("розд"), col("гар"), col("скл"), col("код")
        c_chg = c_stk + 1 if c_stk is not None else None

        # дата й курс із шапки
        date, rate = "", 0.0
        for r in range(hr):
            for v in sh.row_values(r):
                s = str(v).strip()
                if not date and re.match(r"\d{2}\.\d{2}\.\d{4}", s):
                    date = s[:10]
                if not rate and isinstance(v, float) and 20 < v < 200:
                    rate = v
        rows = []
        for r in range(hr + 1, sh.nrows):
            v = sh.row_values(r)
            name = str(v[c_name]).strip() if c_name < len(v) else ""
            if not name:
                continue  # рядок групи або порожній
            sku = str(v[c_pn]).strip()
            opt = _f(v[c_opt]) if c_opt is not None else 0.0
            retail = _f(v[c_ret]) if c_ret is not None else 0.0
            stk = str(v[c_stk]).strip().lower().replace(" ", "") if c_stk is not None else ""
            stock = STOCK.get(stk, stk or "Під замовлення")
            chars = []
            ven = str(v[c_ven]).strip()
            if ven:
                chars.append(f"Виробник: {ven}")
            if opt:
                chars.append(f"Гурт: {opt:g} USD" + (f" (≈ {opt * rate:,.0f} грн за курсом прайсу {rate:g})".replace(",", " ") if rate else ""))
            war = _f(v[c_war]) if c_war is not None else 0
            if war:
                chars.append(f"Гарантія: {war:g} міс.")
            code = v[c_code] if c_code is not None else ""
            if code not in ("", None):
                chars.append(f"Код Neoservice: {int(code) if isinstance(code, float) else code}")
            chg = CHANGE.get(str(v[c_chg]).strip()) if c_chg is not None and c_chg < len(v) else None
            if chg:
                chars.append(chg)
            if date:
                chars.append(f"Прайс від {date}")
            price = round(retail, 2) if retail else (round(opt * rate, 2) if rate else 0.0)
            rows.append((sku, name, SITE, price, stock, URL, " · ".join(chars), str(v[c_grp]).strip()))
        return {"date": date, "rate": rate, "rows": rows}
    finally:
        b.release_resources()


def newest(paths: list) -> Path | None:
    """З кількох прайсів Neoservice беремо найсвіжіший (за часом файлу)."""
    paths = [Path(p) for p in paths]
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None
