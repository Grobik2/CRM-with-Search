"""Read a customer's list in memory, then look up items only in the local catalogue."""
import math
import re
from contextlib import closing
from io import BytesIO
from catalog_search import batch_lookup
from itertools import chain, islice
from zipfile import ZipFile

from openpyxl import load_workbook
from order_import import parse_1c_text

LIMIT = 200
MAX_BYTES = 8 * 1024 * 1024
HEADERS = {
    "sku": ("артикул", "sku", "модель", "part number", "код товару", "код", "model"),
    "name": ("назва", "найменування", "номенклатура", "опис", "товар", "товари", "товары", "наименование",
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
        if re.match(r"^товар[иы]\s*\(", label):
            result["name"] = i
            continue
        for key, words in HEADERS.items():
            if any(label == w or label.startswith(w+" ") for w in words):
                result.setdefault(key, i)
    return result


# A printed 1C document has merged cells, a contact block and separate discount rows.
DOC_TITLE = re.compile(r"^(?:комерційна пропозиція|рахунок на оплату|замовлення покупця)\b", re.I)
SERVICE = re.compile(r"^(?:(?:монтажні|сервісні|додаткові) )?(?:роботи|послуги|работы|услуги)\b", re.I)
TOTAL = re.compile(r"^(?:разом|всього|усього|итого|в тому числі пдв)\b", re.I)


def document_items(rows, fields, number):
    services = False
    for row in rows:
        values = [clean(v) for v in row]

        def cell(i):
            return values[i] if i is not None and i < len(values) else ""

        name = cell(fields["name"])
        qty = cell(fields["qty"]).replace(" ", "").replace(",", ".")
        label = next((v for v in values if v), "")
        if TOTAL.match(label):
            break
        if not re.fullmatch(r"\d+(?:\.\d+)?", qty):
            # Ignore separators, repeated page headers and amounts in the discount column.
            if label and not label[0].isdigit() and not label.startswith("№"):
                if SERVICE.match(label):
                    services = True
                elif not name and cell(number) and not SKIP.match(label):
                    services = False
            continue
        if services or not name or not float(qty) or SERVICE.match(name):
            continue
        if number is not None and not re.fullmatch(r"\d+[.)]?", cell(number)):
            continue
        yield position(name, cell(fields.get("sku")) or embedded_model(name), qty)


def embedded_model(name):
    # Prefer the model embedded in the name, not dimensions such as 600x500.
    for match in MODEL.finditer(name):
        token = match.group().strip("./")
        if token.endswith(")") and token.count(")") > token.count("("):
            token = token[:-1]
        if re.match(r"^[A-Za-z]", token) and len(token) >= 5 and sum(c.isdigit() for c in token) >= 2:
            return token
    return ""


def sheet_items(rows):
    sample = list(islice(rows, 100))
    document = False
    for i, row in enumerate(sample):
        labels = [clean(v).lower().strip(" .:") for v in row]
        document |= any(DOC_TITLE.match(v) for v in labels)
        number = next((j for j, v in enumerate(labels) if v in ("№", "№ з/п", "№ п/п")), None)
        fields = columns(row)
        if "name" not in fields or "qty" not in fields:
            continue
        heading = labels[fields["name"]]
        if document or heading.startswith(("товари (", "товари(", "товары (")):
            yield from document_items(chain(sample[i+1:], rows), fields, number)
            return
    if document:
        # Never submit a document preamble to catalogue search if its table is missing.
        return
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


# BAS prints a dated table without a separate item code in some quotation forms.
DATED_HEADER = re.compile(r"№\s*Дата\s+Товари\s*\(роботи,\s*послуги\)\s*(?:Кіл-ть|Кількість|К-сть)", re.I)
DATED_ROW = re.compile(r"^(\d{1,4})\s+(\d{2}\.\d{2}\.\d{2,4})\s+(.+)$")
# Require the price columns after the unit so "100 шт" in a package name stays intact.
QUANTITY = re.compile(
    r"\s+(\d+(?: \d{3})*(?:[.,]\d+)?)\s+"
    r"(шт|м|м2|м²|м3|кг|компл|комплект|уп|упак|пара|пар|од|набір|бухта|пач|рул|л)\.?\s+"
    r"\d[\d ]*[.,]\d{2}\s+\d[\d .,]*$", re.I)
SECTION_SUM = re.compile(r"^[^\d].*\s\d[\d ]*[.,]\d{2}$")


def dated_goods(pages):
    in_table = services = False
    pending = last = None
    for page in pages:
        first = True
        for raw in page.splitlines():
            line = " ".join(raw.split())
            if not line:
                continue
            if DATED_HEADER.search(line):
                in_table = True
                continue
            if not in_table:
                continue
            if TOTAL.match(line):
                return
            start = DATED_ROW.match(line)
            if start:
                number, stamp, pending = start.groups()
            elif SERVICE.match(line) or (not pending and SECTION_SUM.match(line)):
                services = bool(SERVICE.match(line))
                pending = None
                last = None
                continue
            elif pending:
                pending += " " + line
            else:
                continue
            if len(pending) > 900:
                pending = None
                continue
            tail = QUANTITY.search(pending)
            if not tail:
                continue
            name = clean(pending[:tail.start()])
            pending = None
            qty = tail[1].replace(" ", "").replace(",", ".")
            key = (number, stamp, name, qty, tail[2])
            # A discount may continue on the next page with the previous line repeated.
            repeated = first and key == last
            first, last = False, key
            if name and not repeated and not services and not SERVICE.match(name) and float(qty):
                yield position(name, embedded_model(name), qty)


def pdf(data):
    from pypdf import PdfReader
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise DocumentError("PDF захищено паролем. Виберіть незахищену копію.")
    if len(reader.pages) > 100:
        raise DocumentError("Виберіть PDF до 100 сторінок.")
    pages = [page.extract_text() or "" for page in reader.pages]
    missing = [i for i, page in enumerate(pages) if not page.strip()]
    if not missing:
        yield from text_items(pages)
        return

    from scan_ocr import read_pages, ScanError
    try:
        scans = read_pages(data, missing)
    except ScanError as exc:
        raise DocumentError(str(exc)) from exc
    if len(missing) == len(pages) and not any(rows or text.strip() for rows, text in scans.values()):
        raise DocumentError("У PDF немає тексту або чітких зображень товарів.")
    services = False
    # Preserve page order and parse consecutive text pages together.
    block = []
    used_ocr = False
    for i in range(len(pages)+1):
        rows, recognized = scans.get(i, ([], ""))
        if i < len(pages) and not rows:
            block.append(recognized or pages[i])
            used_ocr |= bool(recognized)
            continue
        if block:
            for item in text_items(block):
                yield dict(item, ocr=True) if used_ocr else item
            block = []
            used_ocr = False
        for name, quantity, heading in rows:
            qty = quantity.replace(" ", "").replace(",", ".")
            if not re.fullmatch(r"\d+(?:\.\d+)?", qty):
                if heading:
                    services = bool(SERVICE.match(heading))
                continue
            if services or not name or SERVICE.match(name) or not float(qty):
                continue
            yield dict(position(name, embedded_model(name), qty), ocr=True)


def text_items(pages):
    text = "\n".join(pages)
    if DATED_HEADER.search(text):
        yield from dated_goods(pages)
        return
    products, _ = parse_1c_text(text)
    if products:
        for item in products:
            if SERVICE.match(item.get("section", "")) or SERVICE.match(item["name"]):
                continue
            yield position(item["name"], item.get("sku") or item.get("code", ""), item["qty"])
        return
    if any(DOC_TITLE.match(clean(line)) for line in text.splitlines()):
        raise DocumentError("Не знайдено товарної таблиці в PDF. Завантажте Excel або PDF із текстовою таблицею.")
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
    with batch_lookup(engine, **filters) as lookup:
        for item in items[:LIMIT]:
            for query in dict.fromkeys([item["sku"], item["name"]]):
                if not query:
                    continue
                hits = lookup(query)
                item["query"] = query
                if hits:
                    sku, name, site, price = hits[0][:4]
                    item["offer"] = dict(sku=sku, name=name, site=site, price=price,
                                         exact=bool(item["sku"]) and clean(sku).casefold() == item["sku"].casefold())
                    break
    return dict(rows=items[:LIMIT], truncated=len(items)>LIMIT)
