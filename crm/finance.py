"""Project ledger. Store and aggregate UAH as integer kopiykas."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import json
from uuid import UUID

from fastapi import HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

DDL = """CREATE TABLE project_ledger(
 token TEXT PRIMARY KEY, job BIGINT NOT NULL, day TEXT NOT NULL,
 kind TEXT NOT NULL, cents BIGINT NOT NULL, note TEXT NOT NULL,
 actor BIGINT NOT NULL, stamp TEXT NOT NULL, void_by BIGINT, void_at TEXT)"""
KINDS = {
    "goods": "Продаж товарів", "work": "Продаж робіт", "paid": "Оплата клієнта",
    "purchases": "Закупівля товарів", "wages": "Собівартість робіт",
    "travel": "Транспорт", "expenses": "Інші витрати",
}
COSTS = ("purchases", "wages", "travel", "expenses")


class Entry(BaseModel):
    token: UUID
    job: int = Field(gt=0)
    day: date
    kind: str
    amount: Decimal = Field(gt=0, max_digits=13, decimal_places=2)
    note: str = Field(default="", max_length=240)

    @field_validator("kind")
    @classmethod
    def known(cls, value):
        if value not in KINDS:
            raise ValueError("Невідомий тип операції")
        return value

    @field_validator("day")
    @classmethod
    def valid_day(cls, value):
        if value > date.today():
            raise ValueError("Майбутня дата")
        return value


def guard(u):
    if u["role"] != "admin":
        raise HTTPException(403, "Фінанси доступні адміністратору")


def ensure_open(c, job):
    if c.execute("SELECT 1 FROM job_settlements WHERE job=? AND reopened IS NULL", (job,)).fetchone():
        raise HTTPException(409, "Фінанси закрито. Спочатку відкрийте проєкт для виправлення у реєстрі віх.")


def post(c, data, u, stamp):
    token = str(data.token)
    values = (data.job, data.day.isoformat(), data.kind, int(data.amount * 100),
              data.note.strip(), u["id"])
    old = c.execute("SELECT * FROM project_ledger WHERE token=?", (token,)).fetchone()
    if old:
        if tuple(old[k] for k in ("job", "day", "kind", "cents", "note", "actor")) != values or old["void_at"]:
            raise HTTPException(409, "Цю операцію вже оброблено. Оновіть фінанси.")
        return False
    if not c.execute("SELECT 1 FROM jobs WHERE id=? AND archived=0", (data.job,)).fetchone():
        raise HTTPException(404, "Проєкт недоступний")
    ensure_open(c, data.job)
    c.execute("""INSERT INTO project_ledger(token,job,day,kind,cents,note,actor,stamp)
                 VALUES(?,?,?,?,?,?,?,?)""", (token, *values, stamp))
    return True


def metrics(values):
    v = {k: values.get(k, 0) for k in KINDS}
    sales = v["goods"] + v["work"]
    cost = sum(v[k] for k in COSTS)
    result = sales - cost
    return dict(v, sales=sales, cost=cost, result=result,
                margin=round(100 * result / sales, 2) if sales else None)


def cents(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


AGE_LABELS = ("0–7 днів", "8–30 днів", "31–60 днів", "61+ днів")
REMINDER_DAYS = (0, 8, 31, 61)


def aging(sales, balance, end):
    """FIFO payments leave the newest sales outstanding. Sales are newest first."""
    buckets = [0] * len(AGE_LABELS)
    for day, amount in sales:
        if not balance:
            break
        days = (end - date.fromisoformat(day)).days
        part = min(amount, balance)
        buckets[sum(days >= threshold for threshold in REMINDER_DAYS[1:])] += part
        balance -= part
    return buckets


def preference(uid):
    return f"finance.aging.v1.{uid}"


def reminders(c, today, notify):
    """At most one digest per opted-in admin per day, even across worker restarts."""
    token = f"aging:{today}"
    recipients = list(c.execute("""
        SELECT u.id,k.value FROM users u JOIN kv k ON k.key='finance.aging.v1.'||u.id
        WHERE u.active=1 AND u.role='admin' AND k.value IN ('8','31','61')
        AND NOT EXISTS (SELECT 1 FROM alerts a WHERE a.recipient=u.id AND a.token=?)
    """, (token,)))
    for days in {int(r["value"]) for r in recipients}:
        cutoff = (today - timedelta(days=days)).isoformat()
        # FIFO: outstanding sales up to the cutoff minus ALL payments up to today.
        found = c.execute("""
            SELECT l.job FROM project_ledger l JOIN jobs j ON j.id=l.job
            WHERE l.void_at IS NULL AND l.day<=? AND j.archived=0 GROUP BY l.job
            HAVING SUM(CASE WHEN l.kind IN ('goods','work') AND l.day<=? THEN l.cents
                            WHEN l.kind='paid' THEN -l.cents ELSE 0 END)>0 LIMIT 1
        """, (today.isoformat(), cutoff)).fetchone()
        if found:
            for r in recipients:
                if int(r["value"]) == days:
                    notify(c, r["id"], f"Перевірте неоплачені продажі віком від {days} дн.", token)


def planned(p, financial):
    f = financial(p)
    plan = metrics({k: cents(p[k] if k in ("travel", "expenses") else f[k])
                    for k in KINDS if k != "paid"})
    if f["missing"]:
        plan.update(cost=None, result=None, margin=None)
    return plan, f["missing"]


def report(c, financial, start, end, lead, stage):
    end = end or date.today()
    if start and start > end:
        raise HTTPException(422, "Початок періоду пізніше за кінець")
    names = {r["id"]: r["name"] for r in c.execute("SELECT id,name FROM users")}
    rows, periods, managers = {}, defaultdict(Counter), defaultdict(Counter)
    journal, total = [], Counter()
    sales = defaultdict(list)
    buckets = [0] * len(AGE_LABELS)
    locked = {r["job"] for r in c.execute("SELECT job FROM job_settlements WHERE reopened IS NULL")}
    for r in c.execute("SELECT id,payload,archived FROM jobs ORDER BY id DESC"):
        p = json.loads(r["payload"])
        if lead is not None and p["lead"] != lead or stage is not None and p["stage"] != stage:
            continue
        plan, missing = planned(p, financial)
        rows[r["id"]] = dict(id=r["id"], name=p["name"], lead=p["lead"],
                              manager=names.get(p["lead"], "—"), stage=p["stage"],
                              archived=bool(r["archived"]), plan=plan, missing=missing, locked=r["id"] in locked,
                              flow=Counter(), cumulative=Counter())
    for r in c.execute("SELECT * FROM project_ledger WHERE day<=? ORDER BY day DESC,stamp DESC,token",
                       (end.isoformat(),)):
        row = rows.get(r["job"])
        if not row:
            continue
        in_period = not start or r["day"] >= start.isoformat()
        if in_period:
            journal.append(dict(r, author=names.get(r["actor"], "—"),
                                cancelled=names.get(r["void_by"], "")))
        if r["void_at"]:
            continue
        k, amount = r["kind"], r["cents"]
        if k in ("work", "goods"):
            sales[r["job"]].append((r["day"], amount))
        row["cumulative"][k] += amount
        if in_period:
            row["flow"][k] += amount
            periods[r["day"][:7]][k] += amount
            total[k] += amount
    journal_jobs = {e["job"] for e in journal}
    projects = []
    for row in rows.values():
        if row["archived"] and not row["cumulative"] and row["id"] not in journal_jobs:
            continue
        manager = managers[row["lead"]]
        manager.update(row["flow"])
        manager["projects"] += 1
        row["flow"] = metrics(row["flow"])
        cumulative = row["cumulative"] = metrics(row["cumulative"])
        balance = cumulative["sales"] - cumulative["paid"]
        row["debt"], row["advance"] = max(balance, 0), max(-balance, 0)
        for key in ("debt", "advance"):
            total[key] += row[key]
            manager[key] += row[key]
        row["aging"] = aging(sales[row["id"]], row["debt"], end)
        for i, amount in enumerate(row["aging"]):
            buckets[i] += amount
        projects.append(row)
    known = [p for p in projects if not p["archived"] and not p["missing"]]
    comparison = {key: metrics({k: sum(p[key][k] for p in known) for k in KINDS})
                  for key in ("plan", "cumulative")}
    return dict(start=start, end=end, today=date.today(), kinds=KINDS, projects=projects,
                aging=dict(labels=AGE_LABELS, totals=buckets),
                comparison=dict(comparison, count=len(known)),
                total=dict(metrics(total), debt=total["debt"], advance=total["advance"]),
                months=[dict(month=m, **metrics(periods[m])) for m in sorted(periods)],
                managers=[dict(id=i, name=names.get(i, "—"), projects=v["projects"],
                               debt=v["debt"], advance=v["advance"], **metrics(v))
                          for i, v in managers.items()], journal=journal)


def export(data, stages):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    book = Workbook()
    book.remove(book.active)

    def sheet(title, headers, rows):
        ws = book.create_sheet(title)
        ws.freeze_panes = "B2"
        ws.append(headers)
        for cell in ws[1]:
            cell.fill = PatternFill("solid", fgColor="20385C")
            cell.font = Font(bold=True, color="FFFFFF")
            ws.column_dimensions[get_column_letter(cell.column)].width = max(19, len(cell.value)+5)
        for values in rows:
            idx = ws.max_row + 1
            for col, value in enumerate(values, 1):
                cell = ws.cell(idx, col)
                if isinstance(value, str):
                    cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                    cell.data_type = "s"
                elif isinstance(value, Decimal):
                    cell.value = value
                    cell.number_format = '#,##0.00;[Red]-#,##0.00;0.00'
                else:
                    cell.value = value
        ws.auto_filter.ref = ws.dimensions

    def money(value):
        return Decimal(value) / 100 if value is not None else None

    def flow(row):
        return [money(row[k]) for k in ("sales", "paid", "cost", "result")] + [row["margin"]]

    headers = ["Продажі", "Оплати", "Витрати", "Результат", "Маржа, %"]
    sheet("Огляд", ["Початок", "Кінець", "Валюта", *headers, "Борг на кінець", "Аванс на кінець"],
          [[data["start"] or "Весь час", data["end"], "UAH", *flow(data["total"]),
            money(data["total"]["debt"]), money(data["total"]["advance"])]])
    comparison = data["comparison"]
    sheet("План і факт", ["Повні кошториси", "Проєктів", "Продажі", "Витрати", "Результат", "Маржа, %"],
          ([label, comparison["count"], money(row["sales"]), money(row["cost"]),
            money(row["result"]), row["margin"]]
           for label, row in [("Чинний план", comparison["plan"]),
                              ("Факт від початку", comparison["cumulative"])]))
    sheet("Проєкти", ["№", "Проєкт", "Менеджер", "Етап", *headers, "Борг", "Аванс",
                      "План продажів", "План витрат", "План прибутку", "Витрати до кінця періоду"],
          ([p["id"], p["name"], p["manager"], "Архів" if p["archived"] else stages[p["stage"]],
            *flow(p["flow"]), money(p["debt"]), money(p["advance"]),
            *[money(p["plan"][k]) for k in ("sales", "cost", "result")], money(p["cumulative"]["cost"])]
           for p in data["projects"]))
    sheet("За категоріями", ["№", "Проєкт", *KINDS.values(), "Маржа товарів, %", "Маржа робіт, %"],
          ([p["id"], p["name"], *[money(p["flow"][k]) for k in KINDS],
            *[margin(p["flow"], k, c) for k, c in (("goods","purchases"),("work","wages"))]]
           for p in data["projects"]))
    sheet("Менеджери", ["Менеджер", "Проєктів", *headers, "Борг", "Аванс"],
          ([m["name"], m["projects"], *flow(m), money(m["debt"]), money(m["advance"])]
           for m in data["managers"]))
    sheet("Динаміка", ["Місяць", *headers], ([m["month"], *flow(m)] for m in data["months"]))
    sheet("Вік боргу", ["№", "Проєкт", "Менеджер", "Архів", *AGE_LABELS, "Разом"],
          ([p["id"], p["name"], p["manager"], "Так" if p["archived"] else "Ні",
            *map(money, p["aging"]), money(p["debt"])] for p in data["projects"] if p["debt"]))
    sheet("Журнал", ["Дата", "Проєкт №", "Операція", "Сума", "Примітка", "Автор", "Скасовано", "Скасував"],
          ([e["day"], e["job"], KINDS[e["kind"]], money(e["cents"]), e["note"],
            e["author"], e["void_at"], e["cancelled"]] for e in data["journal"]))
    out = BytesIO()
    book.save(out)
    return Response(out.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="CVIT-finance.xlsx"',
                             "Cache-Control": "no-store"})


def margin(data, sale, cost):
    return round(100 * (data[sale] - data[cost]) / data[sale], 2) if data[sale] else None
