"""Shared monthly customer reports. Only client-facing prices belong here."""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import json
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import access, auth, project_store as work

router = APIRouter()
TEMPLATES = {
    "it": "ЛПП_IT_%m_%y",
    "mns": "МНС ІНВЕСТМЕНТ %m %Y",
    "ccc": "CCC_%m_%Y",
    "ses": "ЛПП СЕС %m %Y",
}
PREFIX = "service.v1."
GROUPS = {"work": "Виконані роботи", "goods": "Продане обладнання та товари"}


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    day: date
    store: str = Field(max_length=150, default="")
    kind: Literal["work", "goods"]
    name: str = Field(min_length=1, max_length=350)
    unit: str = Field(min_length=1, max_length=20)
    qty: Decimal = Field(gt=0, max_digits=9, decimal_places=3)
    price: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    note: str = Field(max_length=400, default="")

    @field_validator("name", "store", "unit", "note")
    @classmethod
    def printable(cls, text):
        if not text.isprintable():
            raise ValueError("Недопустимі символи")
        return text

    def total(self):
        return (self.qty * self.price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class Report(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0)
    lines: list[Line] = Field(max_length=2000)


def reader(u=Depends(auth.current_user)):
    access.manager(u)
    if u["role"] != "admin" and u.get("menu") != "service":
        raise HTTPException(403, "Звіти доступні сервіс-менеджерам і адміністраторам")
    access.require_action(u, "customers")
    access.require_action(u, "costs")
    return u


def month(period: str):
    try:
        d = date.fromisoformat(period + "-01")
        if not 2000 <= d.year <= 2099 or d.isoformat()[:7] != period:
            raise ValueError
        return d
    except ValueError:
        raise HTTPException(422, "Оберіть місяць і рік від 2000 до 2099")


def key_for(code, period):
    if code not in TEMPLATES:
        raise HTTPException(404, "Невідомий шаблон")
    month(period)
    return PREFIX + code + "." + period


def title(code, period):
    return month(period).strftime(TEMPLATES[code])


@router.get("/service-reports")
def page(u=Depends(reader)):
    return FileResponse(Path(__file__).parent / "static" / "service_reports.html")


@router.get("/api/service-reports/{period}")
def options(period: str, u=Depends(reader)):
    d = month(period)
    saved = work.q("SELECT key FROM kv WHERE key LIKE ? ORDER BY key", (PREFIX + "%",))
    history = []
    for row in saved:
        code, stamp = row["key"][len(PREFIX):].split(".")
        history.append(dict(code=code, period=stamp, title=title(code, stamp)))
    return dict(templates={k: d.strftime(v) for k, v in TEMPLATES.items()},
                history=sorted(history, key=lambda x: x["period"], reverse=True),
                readonly=u["license"]["readonly"])


def load(code, period):
    value = work.kv_get(key_for(code, period))
    return Report.model_validate_json(value) if value else Report(version=0, lines=[])


@router.get("/api/service-reports/{period}/{code}")
def read(period: str, code: str, u=Depends(reader)):
    return load(code, period)


@router.put("/api/service-reports/{period}/{code}")
def save(period: str, code: str, report: Report, u=Depends(reader)):
    key = key_for(code, period)
    if any(line.day.isoformat()[:7] != period for line in report.lines):
        raise HTTPException(422, "Дата кожної позиції має належати місяцю звіту")
    with work.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        old = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        version = json.loads(old["value"])["version"] if old else 0
        if report.version != version:
            raise HTTPException(409, "Інший працівник змінив звіт. Скопіюйте свої зміни та відкрийте звіт знову.")
        report.version += 1
        c.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, report.model_dump_json()))
    return report


def workbook(label, report):
    book = Workbook()
    ws = book.active
    ws.title = label
    ws.sheet_view.showGridLines = False
    ws.freeze_panes = "C4"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.print_title_rows = "1:3"
    for i, width in enumerate([15, 27, 46, 11, 13, 17, 19, 32], 1):
        ws.column_dimensions[get_column_letter(i)].width = width

    def row(values, bg, color="172640", bold=False, height=25):
        n = ws.max_row + 1 if ws["A1"].value is not None else 1
        ws.row_dimensions[n].height = height
        for i, value in enumerate(values, 1):
            cell = ws.cell(n, i, value)
            if isinstance(value, str):
                cell.data_type = "s"
            cell.font = Font(name="Calibri", size=14 if n == 1 else 11, bold=bold, color=color)
            cell.fill = PatternFill("solid", fgColor=bg)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            if isinstance(value, Decimal):
                cell.number_format = '#,##0.00' if i != 5 else ('0' if value == value.to_integral_value() else '0.0##')
            if isinstance(value, date):
                cell.number_format = "dd.mm.yyyy"
        return n

    row([label], "243656", "FFFFFF", True, 34)
    ws.merge_cells("A1:H1")
    row(["Звіт за місяць · ціни для замовника у гривнях"], "EEF2FB", bold=True)
    ws.merge_cells("A2:H2")
    row(["Дата", "Магазин / об’єкт", "Найменування", "Од.", "Кількість", "Ціна, грн", "Сума, грн", "Примітка"],
        "5147A7", "FFFFFF", True, 30)
    grand = Decimal("0")
    for kind, heading in GROUPS.items():
        subtotal = Decimal("0")
        entries = sorted((x for x in report.lines if x.kind == kind), key=lambda x: x.day)
        n = row([heading], "DBE6FA", bold=True)
        ws.merge_cells(start_row=n, end_row=n, start_column=1, end_column=8)
        for i, x in enumerate(entries):
            amount = x.total()
            subtotal += amount
            height = 18 * max(2, len(x.name)//37+1, len(x.store)//22+1, len(x.note)//26+1)
            row([x.day, x.store, x.name, x.unit, x.qty, x.price, amount, x.note],
                "F4F7FB" if i % 2 else "FFFFFF", height=height)
        row(["Разом", "", "", "", "", "", subtotal, ""], "E9EEF7", bold=True)
        grand += subtotal
    row(["Усього", "", "", "", "", "", grand, ""], "243656", "FFFFFF", True, 32)
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


@router.get("/api/service-reports/{period}/{code}/excel")
def export(period: str, code: str, version: int, u=Depends(reader)):
    report = load(code, period)
    if not report.version or not report.lines:
        raise HTTPException(404, "Спочатку збережіть позиції звіту")
    if version != report.version:
        raise HTTPException(409, "Звіт оновлено. Відкрийте його знову перед експортом.")
    name = title(code, period)
    return Response(workbook(name, report),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name + ".xlsx"),
                             "Cache-Control": "no-store"})
