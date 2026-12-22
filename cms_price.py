"""CMS, KOPOS and Hager-Berker quote UAH per unit with VAT."""
from collections import Counter
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
import re
from zipfile import ZipFile
from xml.etree import ElementTree as ET

import openpyxl
import model_index

SHEET = "Загальний прайс"
CMS = "CMS"
KOPOS = "CMS KOPOS"
HAGER = "CMS Hager-Berker"
QUOTE = "КП CVIT"


def identify(source):
    # Inspect the sheet list without expanding Brain's large shared strings.
    with ZipFile(source) as book:
        root = ET.fromstring(book.read("xl/workbook.xml"))
    sheets = {s.get("name") for s in root.findall(".//{*}sheet")}
    if "CMS КП" in sheets or {"КП", "Деталі (внутрішнє)"} <= sheets:
        return QUOTE
    if {"price", "new-items", "End-of-Life"} <= sheets:
        return HAGER
    if SHEET in sheets:
        if "CMS" in sheets:
            return CMS
        if any("KOPOS" in name.upper() for name in sheets):
            return KOPOS
    return None


def version(path):
    path = Path(path)
    stamp = re.search(r"(?<!\d)(\d{1,2})[._-](\d{1,2})[._-](20\d{2})(?!\d)", path.stem)
    modified = path.stat().st_mtime
    iso = re.search(r"(?<!\d)(20\d{2})[._-](\d{1,2})[._-](\d{1,2})(?!\d)", path.stem)
    if iso:
        return date(*map(int, iso.groups())), modified
    if stamp:
        day, month, year = map(int, stamp.groups())
        return date(year, month, day), modified
    return date.fromtimestamp(modified), modified


def purchase_price(value):
    if value is None:
        return None
    try:
        raw = Decimal("".join(str(value).split()).replace(",", "."))
        if raw.is_finite() and raw > 0:
            return (raw * Decimal("0.65")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        pass
    return None


def parse(source, site):
    if site not in (CMS, KOPOS, HAGER):
        raise ValueError("Невідомий формат CMS")
    kopos = site == KOPOS
    hager = site == HAGER
    with closing(openpyxl.load_workbook(source, read_only=True, data_only=True)) as book:
        sheet = book["price" if hager else SHEET]
        rows = sheet.iter_rows(values_only=True, max_col=17 if hager else 13 if kopos else 7)
        header = [next(rows, ()) for _ in range(5 if kopos else 6)]
        if hager:
            valid = (header[5][:2] == ("Артикул", "Опис товару")
                     and header[5][3] == "ОВ" and header[5][5] == "Ціна без знижки"
                     and header[5][16] == "Код EAN"
                     and "гривнях" in str(header[1][3]) and "ПДВ" in str(header[2][3]))
        elif kopos:
            valid = header[4] and header[4][4] == "Артикул" and "з пдв в грн, 1 шт/м" in str(header[4][12]).lower()
        else:
            valid = header[5] and header[4][3] == "Роздріб" and header[5][3] == "грн з ПДВ"
        if not valid:
            raise ValueError("Не знайдено колонку CMS із ціною за одиницю в гривнях з ПДВ")
        items = {}
        for number, row in enumerate(rows, len(header) + 1):
            if hager:
                code, name, unit, raw, ean = row[0], row[1], row[3], row[5], row[16]
            elif kopos:
                code, name, unit, raw, ean = row[4], row[5], row[6], row[12], row[3]
                unit = "м" if str(unit).strip().lower() in ("км", "м") else "шт."
            else:
                code, name, unit, raw = row[:4]
                ean = None
            code, name = str(code or "").strip(), str(name or "").strip()
            price = purchase_price(raw)
            if not code or not name or not price:
                continue
            barcode = str(ean or "").strip()
            items.setdefault((code, barcode, price), (name, unit, number))
    counts = Counter(key[0] for key in items)
    result = []
    for (code, barcode, price), (name, unit, number) in items.items():
        sku = code
        if counts[code] > 1:
            variant = barcode or f"рядок {number}"
            sku = f"{code} [{variant}]"
            name = f"{name} · {variant}"
        chars = f"Одиниця: {unit}" if unit else ""
        if barcode:
            chars += f"; EAN: {barcode}"
        chars = model_index.with_models(chars, sku, [code, barcode])
        result.append((sku, name, site, float(price), "Залишок невідомий", "", chars, site))
    if not result:
        raise ValueError("Прайс CMS не містить товарів із додатною ціною")
    return result
