"""Read a customer's list in memory, then look up items only in the local catalogue."""
import math
import re
from contextlib import closing
from io import BytesIO
from itertools import chain, islice
from zipfile import ZipFile

from openpyxl import load_workbook
from order_import import parse_1c_text

LIMIT = 200
MAX_BYTES = 8 * 1024 * 1024
HEADERS = {
    "sku": ("артикул", "sku", "модель", "part number", "код товару", "код", "model"),
    "name": ("назва", "найменування", "номенклатура", "опис", "товар", "наименование",
             "название", "name", "product", "description", "item"),
    "qty": ("кількість", "к-сть", "кіл-ть", "qty", "quantity", "количество", "кол-во"),
}
SKIP = re.compile(r"^(?:разом|усього|всього|підсумок|итого|total|пдв|замовник|рахунок|постачальник|сторінка)\b", re.I)
MODEL = re.compile(r"(?<!\w)(?=[A-Za-z0-9_./()-]*[A-Za-z])(?=[A-Za-z0-9_./()-]*\d)[A-Za-z0-9][A-Za-z0-9_./()-]{3,}", re.I)


class DocumentError(ValueError):
    pass


def clean(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value).split())[:300]


def position(name, sku="", qty=None):
    try:
        count = float(clean(qty).replace(",", "."))
    except ValueError:
        count = 1
    return dict(name=name or sku, sku=sku, qty=count if 0 < count and math.isfinite(count) else 1)


def columns(row):
    result = {}
    for i, cell in enumerate(row):
        label = clean(cell).lower().strip(" .:")
        for key, words in HEADERS.items():
            if any(label == w or label.startswith(w+" ") for w in words):
                result.setdefault(key, i)
    return result


def sheet_items(rows):
    sample = list(islice(rows, 40))
    indexes = {}
    catalog = False
    for i, row in enumerate(sample):
        if tuple(row[:2]) == ("№ по", "Опис"):
            catalog = True
            indexes = {"sku": 0, "name": 1}
            sample = sample[i+2:]
            break
        fields = columns(row)
        if "sku" in fields or "name" in fields:
            indexes = fields
            sample = sample[i+1:]
            break
    for row in chain(sample, rows):
        values = [clean(c) for c in row]
        cells = [v for v in values if v]
        if not cells or SKIP.match(cells[0]):
            continue
        if indexes:
            def get(key):
                j = indexes.get(key, len(values))
                return values[j] if j < len(values) else ""
            name, sku, qty = get("name"), get("sku"), get("qty")
            if catalog and not (name and sku):
                continue
            if not (name or sku) or name.lower() in HEADERS["name"] or sku.lower() in HEADERS["sku"]:
                continue
            if "qty" in indexes and not qty and not sku and len(cells) == 1 and len(indexes) > 2:
                continue
        else:
            if len(cells) > 1 and re.fullmatch(r"\d{1,3}[.)]?", cells[0]):
                cells.pop(0)
            name, sku, qty = cells[0], "", None
            if len(cells) > 1 and MODEL.fullmatch(name) and not cells[1].isdigit():
                sku, name = name, cells[1]
            if len(cells) > 1 and re.fullmatch(r"\d+(?:[.,]\d+)?", cells[-1]):
                qty = cells[-1]
        if len(name or sku) >= 2:
            yield position(name, sku, qty)


def excel(data, ext):
    if ext == ".xls":
        import xlrd
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
        try:
            for sheet in book.sheets():
                if not sheet.visibility:
                    yield from sheet_items(sheet.row_values(i, 0, 80) for i in range(min(sheet.nrows, 10000)))
        finally:
            book.release_resources()
    else:
        with ZipFile(BytesIO(data)) as archive:
            if sum(x.file_size for x in archive.infolist()) > 64*1024*1024:
                raise DocumentError("Завелика таблиця. Збережіть потрібні рядки в окремому файлі.")
        with closing(load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)) as book:
            # Supplier workbooks often duplicate the full catalogue in category tabs.
            full = "Загальний прайс"
            sheets = ([book[full]] if full in book.sheetnames and book[full].sheet_state == "visible"
                      else book.worksheets)
            for sheet in sheets:
                if sheet.sheet_state == "visible":
                    yield from sheet_items(islice(sheet.iter_rows(values_only=True, max_col=80), 10000))


def pdf(data):
    from pypdf import PdfReader
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise DocumentError("PDF захищено паролем. Виберіть незахищену копію.")
    if len(reader.pages) > 100:
        raise DocumentError("Виберіть PDF до 100 сторінок.")
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    if not text.strip():
        raise DocumentError("У PDF немає тексту. Для скану спочатку розпізнайте текст або виберіть Excel.")
    products, _ = parse_1c_text(text)
    if products:
        for item in products:
            yield position(item["name"], item.get("sku") or item.get("code", ""), item["qty"])
        return
    for raw in text.splitlines():
        line = re.sub(r"^\d{1,4}[.)]\s+", "", clean(raw))
        if len(line) < 3 or SKIP.match(line) or re.match(r"^(№|артикул\b|назва\b|найменування\b|sku\b|quantity\b|page\b)", line, re.I):
            continue
        count = re.search(r"\s+(?:[x×*]\s*(\d+(?:[.,]\d+)?)|(\d+(?:[.,]\d+)?)\s*(?:шт\.?|pcs))(?=\s|$)", line, re.I)
        qty = None
        if count:
            qty = count.group(1) or count.group(2)
            line = line[:count.start()]
        match = MODEL.search(line)
        yield position(line, match.group() if match else "", qty)


def search(data, ext, engine, **filters):
    if ext not in (".pdf", ".xls", ".xlsx", ".xlsm"):
        raise DocumentError("Виберіть PDF або Excel (.xlsx, .xlsm, .xls).")
    if len(data) > MAX_BYTES:
        raise DocumentError("Файл перевищує 8 МБ. Розділіть його на менші файли.")
    try:
        with closing(pdf(data) if ext == ".pdf" else excel(data, ext)) as source:
            items = list(islice(source, LIMIT + 1))
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError("Не вдалося прочитати документ. Перевірте формат і вміст файлу.") from exc
    if not items:
        raise DocumentError("Позицій не знайдено. Перевірте назви й артикули у файлі.")
    cache = {}
    for item in items[:LIMIT]:
        for query in dict.fromkeys([item["sku"], item["name"]]):
            if not query:
                continue
            if query not in cache:
                cache[query] = engine.search_product(query, limit=5, **filters)
            hits = cache[query]
            item["query"] = query
            if hits:
                sku, name, site, price = hits[0][:4]
                item["offer"] = dict(sku=sku, name=name, site=site, price=price,
                                     exact=bool(item["sku"]) and clean(sku).casefold() == item["sku"].casefold())
                break
    return dict(rows=items[:LIMIT], truncated=len(items)>LIMIT)
