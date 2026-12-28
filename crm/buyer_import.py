"""Read-only adapters for BAS customer orders. No supplier or ledger writes."""
import csv
import io
import json
import os
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import openpyxl
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
import onec

LIMIT = 1000
HEAD = {
    "day": ("Дата", "Date", "Дата документа"),
    "number": ("Номер", "Номер замовлення", "Номер документа", "Number", "№"),
    "status": ("Стан", "Статус", "Состояние", "СтатусЗаказа", "Status"),
    "customer": ("Покупець", "Клієнт", "Контрагент", "Покупатель", "Customer"),
    "amount": ("Сума", "Сума документа", "Сумма", "СуммаДокумента", "Amount"),
    "ship_date": ("Дата відвантаження", "Дата отгрузки", "ShipDate"),
    "project": ("Проект", "Проєкт", "Project"),
    "comment": ("Коментар", "Комментарий", "Comment"),
    "paid": ("Оплачено", "Сума оплати", "Сплачено", "Paid"),
    "shipping": ("Відвантаження", "Стан відвантаження", "Відвантажено", "Shipment"),
    "ref": ("Ref_Key", "GUID", "Ідентифікатор BAS"),
    "currency": ("Валюта", "Currency", "Код валюти"),
}
REQUIRED = {"day", "number", "customer", "amount"}


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    number: str = Field(min_length=1, max_length=80)
    day: date
    customer: str = Field(min_length=1, max_length=240)
    status: str = Field(default="", max_length=100)
    amount: Decimal = Field(ge=0, max_digits=13, decimal_places=2)
    paid: Decimal | None = Field(default=None, ge=0, max_digits=13, decimal_places=2)
    ship_date: date | None = None
    shipping: str = Field(default="", max_length=100)
    project: str = Field(default="", max_length=240)
    comment: str = Field(default="", max_length=800)
    ref: str = Field(default="", max_length=160)

    @property
    def code(self):
        return str(self.day.year) + "/" + self.number.casefold()

    @model_validator(mode="after")
    def valid(self):
        if self.paid is not None and self.paid > self.amount:
            raise ValueError("Оплата перевищує суму")
        if any(isinstance(x, str) and "\x00" in x for x in self.__dict__.values()):
            raise ValueError("Некоректні символи")
        return self


def normalize(v):
    return re.sub(r"[\W_]+", "", str(v).casefold())


def parse_day(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(v).strip().split("T")[0].split(" ")[0], fmt).date()
        except ValueError:
            pass
    raise ValueError("Дата повинна містити день, місяць і рік")


def money(v):
    val = re.sub(r"[\s₴]|грн\.?|uah", "", str(v), flags=re.I)
    val = val.replace(",", ".")
    if not re.fullmatch(r"\d{1,11}(?:\.\d{1,2})?", val):
        raise ValueError("Перевірте суму в гривнях")
    return Decimal(val).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def spreadsheet(raw, name):
    if not raw or len(raw) > 8 * 1024**2:
        raise ValueError("Оберіть непорожній файл до 8 МБ")
    if name.lower().endswith(".csv"):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1251")
        header = next((s for s in text.splitlines()[:25] if "номер" in s.lower() or "number" in s.lower()), text.splitlines()[0])
        sep = max((";", "\t", ","), key=header.count)
        yield from csv.reader(io.StringIO(text), delimiter=sep)
        return
    if not name.lower().endswith(".xlsx"):
        raise ValueError("Оберіть XLSX або CSV")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if len(archive.infolist()) > 1000 or sum(x.file_size for x in archive.infolist()) > 48 * 1024**2:
            raise ValueError("Завеликий файл Excel")
    book = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True, keep_links=False)
    try:
        sheet = book.worksheets[0]
        for row in sheet.iter_rows(max_col=64):
            yield [str(cell.value).zfill(len(cell.number_format))
                   if isinstance(cell.value, int) and re.fullmatch("0{2,32}", cell.number_format or "")
                   else cell.value for cell in row]
    finally:
        book.close()


def parse(rows, mapping=None):
    def header(value):
        # BAS can export several empty indicator columns before the date.
        return "номер" if str(value).strip() == "№" else normalize(value)

    aliases = {header(alias): key for key, variants in HEAD.items() for alias in variants}
    columns = None
    result, seen, refs = [], set(), set()
    for ix, row in enumerate(rows, 1):
        if ix > LIMIT+50:
            raise ValueError("За один раз можна завантажити до 1000 замовлень")
        if isinstance(row, dict):
            if row.get("DeletionMark") or row.get("ПометкаУдаления"):
                continue
            values = {aliases[normalize(k)]: v for k, v in row.items() if normalize(k) in aliases}
            for key, src in (mapping or {}).items():
                if key not in HEAD or not isinstance(src, str) or src not in row:
                    raise ValueError("Перевірте налаштування полів замовлень BAS")
                values[key] = row[src]
        elif columns is None:
            keys = [aliases.get(header(v)) for v in row]
            if REQUIRED <= set(keys):
                columns = {k: i for i, k in enumerate(keys) if k}
                if len(columns) != sum(bool(k) for k in keys):
                    raise ValueError("У файлі є повторювані заголовки")
            elif ix >= 25:
                raise ValueError("Не знайдено колонки Дата, Номер, Покупець, Сума")
            continue
        else:
            values = {k: row[j] for k, j in columns.items() if j < len(row)}
        values = {k: str(v).strip() for k, v in values.items() if v is not None and str(v).strip()}
        if not values or not values.get("number") and any(
                v.casefold() in ("разом", "всього", "итого", "усього") for v in values.values()):
            continue
        try:
            if not REQUIRED <= values.keys():
                raise ValueError("Потрібні Дата, Номер, Покупець та Сума")
            if values.pop("currency", "UAH").lower().strip(".") not in ("uah", "грн", "₴", "980"):
                raise ValueError("Підтримуються лише гривні")
            for key in ("amount", "paid"):
                if key in values:
                    values[key] = money(values[key])
            values["day"] = parse_day(values["day"])
            if "ship_date" in values:
                if values["ship_date"].startswith("0001-01-01"):
                    values.pop("ship_date")
                else:
                    values["ship_date"] = parse_day(values["ship_date"])
            order = Order(**values)
            if order.code in seen or order.ref and order.ref in refs:
                raise ValueError("Замовлення дублюється у вивантаженні")
            seen.add(order.code)
            refs.add(order.ref)
            result.append(order)
        except ValidationError:
            raise ValueError(f"Рядок {ix}. Перевірте поля та суму оплати") from None
        except (InvalidOperation, ValueError) as e:
            raise ValueError(f"Рядок {ix}. {e}") from None
    if not result or len(result) > LIMIT:
        raise ValueError("Потрібно від 1 до 1000 замовлень з колонками Дата, Номер, Покупець і Сума")
    return result


def odata_ready():
    return bool(os.getenv("ONEC_ORDERS_ENTITY") and onec.configured())


def from_odata():
    entity = os.getenv("ONEC_ORDERS_ENTITY", "").strip()
    cfg = onec.settings()
    if not odata_ready() or not re.fullmatch(r"[\w]+", entity):
        raise HTTPException(409, "Джерело замовлень OData не налаштоване. Скористайтеся файлом.")
    if not cfg["mock_file"] and (not cfg["url"].lower().startswith("https://") or not cfg["verify_ssl"]):
        raise HTTPException(409, "Для завантаження замовлень потрібен перевірений HTTPS.")
    try:
        mapping = json.loads(os.getenv("ONEC_ORDERS_FIELDS", "{}"))
        if not isinstance(mapping, dict):
            raise ValueError()
        rows = onec.fetch_all(entity)
    except Exception:
        raise HTTPException(502, "Не вдалося прочитати замовлення BAS. Перевірте OData і назви полів.") from None
    return parse(rows, mapping)
