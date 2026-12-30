"""Admin financial review and director register. Values are integer UAH kopiykas."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import json

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from . import auth, finance, project_store as db
from .buyer_import import Order

router = APIRouter(prefix="/finance")
admin = Depends(auth.admin_user)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    stamp: str = Field(min_length=64, max_length=64)
    verified: bool
    no_cost: bool = False
    outcome: str = Field(min_length=1, max_length=1500)
    improvement: str = Field(default="", max_length=900)
    service: str = Field(default="", max_length=500)
    contact: date | None = None


class Reopen(BaseModel):
    version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=600)


def permitted(u, key):
    return key in u.get("license", {}).get("modules", ["finance", "dashboard", "supply"])


def guard(u, director=False):
    finance.guard(u)
    if not permitted(u, "finance") or (director and not permitted(u, "dashboard")):
        raise HTTPException(403, "Цей розділ недоступний за ліцензією компанії")


def document(row):
    o = Order.model_validate_json(row["body"])
    return dict(number=o.number, day=o.day.isoformat(), version=row["version"],
                amount=finance.cents(o.amount), paid=None if o.paid is None else finance.cents(o.paid))


def compare(plan, actual, docs):
    total = sum(o["amount"] for o in docs)
    missing = sum(o["paid"] is None for o in docs)
    paid = None if missing or not docs else sum(o["paid"] for o in docs)
    errors = []
    if not docs:
        errors.append("Прив’яжіть замовлення BAS.")
    else:
        if missing:
            errors.append("Оплату вказано не в усіх замовленнях BAS.")
        elif paid != total:
            errors.append("У BAS залишилися неоплачені замовлення.")
        if actual["sales"] != total:
            errors.append("Продажі в журналі не збігаються із сумою замовлень BAS.")
        if paid is not None and actual["paid"] != paid:
            errors.append("Оплати в журналі та BAS не збігаються.")
    balance = actual["sales"] - actual["paid"]
    if balance:
        errors.append("У журналі залишився борг клієнта." if balance > 0 else "У журналі залишився аванс.")
    return dict(count=len(docs), total=total, paid=paid, unknown=missing,
                balance=balance, errors=errors,
                delta=None if plan["result"] is None else actual["result"]-plan["result"])


def baselines(c, jid, financial):
    """Keep the first populated estimate and the first explicit approval distinct."""
    first = approved = None
    after = 0
    while True:
        # Limit the number of historical documents buffered by the PostgreSQL driver.
        batch = list(c.execute("""SELECT rev,payload FROM revisions
            WHERE job=? AND rev>? ORDER BY rev LIMIT 12""",(jid,after)))
        for r in batch:
            after = r["rev"]
            estimate = json.loads(r["payload"])
            if not estimate.get("items"):
                continue
            if first is None or (approved is None and estimate.get("stage") == 3):
                plan, missing = finance.planned(estimate,financial)
                point = dict(rev=after,plan=plan,missing=missing)
                first = first or point
                if estimate.get("stage") == 3:
                    approved = point
                    break
        if approved or len(batch)<12:
            return dict(first=first,approved=approved)


def snapshot(c, jid, p, rev):
    import projects
    plan, missing = finance.planned(p, projects.financial)
    doc_rows = c.execute("SELECT body,version FROM buyer_orders WHERE job=? ORDER BY code", (jid,))
    docs = [document(row) for row in doc_rows]
    totals = Counter()
    tokens = []
    for row in c.execute("""SELECT token,kind,cents FROM project_ledger
            WHERE job=? AND void_at IS NULL ORDER BY token""", (jid,)):
        totals[row["kind"]] += row["cents"]
        tokens.append(row["token"])
    actual = finance.metrics(totals)
    data = dict(rev=rev, plan=plan, actual=actual, missing=missing, docs=docs, entries=len(tokens),
                baselines=baselines(c,jid,projects.financial),
                comparison=compare(plan, actual, docs))
    # The version includes individual BAS and journal rows, even when sums offset.
    data["stamp"] = sha256(json.dumps([data,tokens],sort_keys=True).encode()).hexdigest()
    return data


def validate(c, jid, p, rev, review, u):
    guard(u)
    data = snapshot(c, jid, p, rev)
    if not review or review.stamp != data["stamp"]:
        raise HTTPException(409, "Оновіть фінансову звірку та перевірте актуальні суми.")
    errors = data["comparison"]["errors"]
    if errors:
        raise HTTPException(422, " ".join(errors))
    if not review.verified:
        raise HTTPException(422, "Підтвердьте звірку документів і витрат.")
    if not data["actual"]["cost"] and not review.no_cost:
        raise HTTPException(422, "Додайте витрати або підтвердьте, що проєкт не мав витрат.")
    data["review"] = review.model_dump(mode="json", exclude={"stamp"})
    return data


def record(c, jid, version, actor, now, data):
    c.execute("""INSERT INTO job_settlements(job,version,actor,stamp,body) VALUES(?,?,?,?,?)""",
              (jid, version, actor, now, json.dumps(data, ensure_ascii=False)))


@router.get("/closing/{jid:int}")
def closing(jid: int, u=admin):
    import projects
    guard(u)
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        row, p = projects.read(c, jid, u)
        records = list(c.execute("""SELECT s.*,a.name AS author,e.name AS editor_name FROM job_settlements s
            LEFT JOIN users a ON a.id=s.actor LEFT JOIN users e ON e.id=s.editor
            WHERE s.job=? ORDER BY s.version DESC""", (jid,)))
        locked = bool(records and not records[0]["reopened"])
        data = json.loads(records[0]["body"]) if locked else snapshot(c, jid, p, row["rev"])
        data["locked"] = locked
        data["history"] = [dict(version=r["version"], closed=r["stamp"], author=r["author"],
                                reopened=r["reopened"], editor=r["editor_name"], reason=r["reason"],
                                result=json.loads(r["body"])["actual"]["result"],
                                review=json.loads(r["body"])["review"]) for r in records]
        return data


@router.post("/closing/{jid:int}/reopen")
def reopen(jid: int, data: Reopen, u=admin):
    import projects
    guard(u)
    reason = data.reason.strip()
    if not reason:
        raise HTTPException(422, "Вкажіть причину виправлення")
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row,p = projects.read(c, jid, u)
        flow = c.execute("SELECT * FROM job_flow WHERE job=?", (jid,)).fetchone()
        now = db.now()
        if (not flow or flow["phase"] != 4 or flow["version"] != data.version or
                not c.execute("""UPDATE job_settlements SET reopened=?,editor=?,reason=?
                    WHERE job=? AND version=? AND reopened IS NULL""",
                    (now,u["id"],reason,jid,data.version)).rowcount):
            raise HTTPException(409, "Закриття змінилося або недоступне. Оновіть дані.")
        body = json.loads(flow["body"])
        body["checks"] = []
        body["history"].append(dict(stamp=now, actor=u["id"], phase=3, checks=[], advanced=False, reopened=True))
        c.execute("""UPDATE job_flow SET phase=3, version=version+1, body=?, actor=?, updated=? WHERE job=?""",
                  (json.dumps(body, ensure_ascii=False),u["id"],now,jid))
        projects.write(c,u,projects.Estimate(**{**p, "stage":4, "rev":row["rev"]}),jid)
        projects.audit(c,u,"Відкрито для фінансового виправлення",jid)
    return {"ok":True}


RISKS = {
    "late": "Прострочено строк", "supply": "Затримка постачання",
    "debt": "Є борг", "advance": "Є аванс", "orders": "Потрібна звірка BAS",
    "negative": "Витрати перевищили продажі", "budget": "Перевитрата",
    "missing": "Неповний кошторис", "schedule": "Немає графіка",
    "contact": "Заплановано контакт",
}


@router.get("/director")
def director(start: date | None = None, lead: int | None = None, excel: bool = False, u=admin):
    """Use one database snapshot for the financial journal, BAS and operational data."""
    import projects
    from .project_flow import NAMES, current

    guard(u, director=True)
    today = date.today()
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        d = finance.report(c, projects.financial, start, today, lead, None)
        progress = {r["job"]: r for r in c.execute("SELECT job,phase,body,version FROM job_flow")}
        deadlines = {r["job"]: r["deadline"] for r in c.execute("SELECT job,deadline FROM job_cards")}
        reviews = {r["job"]: (r["stamp"],json.loads(r["body"])["review"])
                   for r in c.execute("SELECT job,stamp,body FROM job_settlements WHERE reopened IS NULL")}
        docs = defaultdict(list)
        for r in c.execute("SELECT job,body,version FROM buyer_orders"):
            docs[r["job"]].append(document(r))
        late_orders = Counter()
        if permitted(u, "supply"):
            late_orders.update(r["job"] for r in c.execute("""SELECT job FROM supplier_orders
                WHERE status IN (1,2) AND eta<>'' AND eta<?""", (today.isoformat(),)))

    rows, counts, teams = [], Counter(), defaultdict(Counter)
    archived = Counter()
    for p in d["projects"]:
        jid = p["id"]
        f = current(progress.get(jid), p["stage"])
        phase, settings = f["phase"], f["settings"]
        due = settings["due"] or deadlines.get(jid)
        comparison = compare(p["plan"], p["cumulative"], docs[jid])
        closed, review = reviews.get(jid, (None, {}))
        risks = []
        contact = review.get("contact")
        if p["archived"]:
            archived["count"] += 1
            archived["debt"] += p["debt"]
        else:
            if phase < 4 and due and due < today.isoformat():
                risks.append("late")
            if late_orders[jid]:
                risks.append("supply")
            if p["debt"]:
                risks.append("debt")
            if p["advance"]:
                risks.append("advance")
            if ((phase == 3 and comparison["errors"]) or
                    (docs[jid] and (comparison["unknown"] or (phase >= 2 and comparison["errors"])))):
                risks.append("orders")
            if p["cumulative"]["result"] < 0:
                risks.append("negative")
            if p["missing"]:
                risks.append("missing")
            elif p["plan"]["cost"] < p["cumulative"]["cost"]:
                risks.append("budget")
            if phase == 2 and not all(settings["schedule"].get(k) for k in ("start","finish")):
                risks.append("schedule")
            if contact and contact <= (today + timedelta(days=7)).isoformat():
                risks.append("contact")
            counts["portfolio"] += 1
            counts["active"] += int(phase < 4)
            counts["attention"] += bool(risks)
            counts["closing"] += phase == 3
            counts["closed"] += bool(closed and (not start or closed[:10] >= start.isoformat()))
            counts["verified"] += bool(closed)
            counts["orders"] += len(docs[jid])
            counts["amount"] += comparison["total"]
            counts["unknown"] += comparison["unknown"]
            counts["delays"] += late_orders[jid]
            counts["late"] += "late" in risks
            teams[p["lead"]]["active"] += int(phase < 4)
            teams[p["lead"]]["attention"] += bool(risks)
        rows.append(dict(id=jid, name=p["name"], lead=p["lead"], manager=p["manager"], phase=phase,
                         due=due, risks=risks, closed=closed, contact=contact, service=review.get("service"),
                         outcome=review.get("outcome"), improvement=review.get("improvement"),
                         archived=p["archived"], debt=p["debt"], advance=p["advance"],
                         sales=p["flow"]["sales"], paid=p["flow"]["paid"], cost=p["flow"]["cost"],
                         result=p["flow"]["result"], margin=p["flow"]["margin"], plan=p["plan"]["result"],
                         actual=p["cumulative"]["result"], actual_sales=p["cumulative"]["sales"],
                         delta=comparison["delta"], bas=comparison["total"], orders=len(docs[jid]),
                         unknown=comparison["unknown"], opening=settings["schedule"].get("opening")))
    for m in d["managers"]:
        stats = teams[m["id"]]
        m.update(active=stats["active"], attention=stats["attention"])
    rows.sort(key=lambda r:(r["archived"], not r["risks"], "late" not in r["risks"],
                            -r["debt"], r["due"] or "9999", -r["id"]))
    summary = dict(start=d["start"], today=today, total=d["total"], months=d["months"],
                   aging=d["aging"], rows=rows, risks=RISKS, phases=NAMES, counts=dict(counts),
                   managers=d["managers"], archived=dict(archived),
                   unlinked=None if lead is not None else len(docs[None]))
    return export(summary) if excel else summary


def export(d):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook()
    book.remove(book.active)

    def sheet(title, names, rows, cash=()):
        page = book.create_sheet(title)
        page.append(names)
        page.freeze_panes = "B2"
        for i, row in enumerate(rows, start=2):
            page.append(row)
            for col in range(1, len(names)+1):
                cell = page.cell(i,col)
                if isinstance(cell.value, str):
                    cell.data_type = "s"
                elif cell.column in cash:
                    if cell.value is not None:
                        cell.value /= 100
                    cell.number_format = '#,##0.00" ₴"'
        page.auto_filter.ref = page.dimensions
        for cell in page[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="314270")
            page.column_dimensions[get_column_letter(cell.column)].width = max(19, len(cell.value)+4)
        page.column_dimensions["A"].width = 36

    period = (str(d["start"]) if d["start"] else "Від початку") + " — " + str(d["today"])
    t = d["total"]
    sheet("Зведення", ["Період","Продажі","Витрати","Результат","Оплати","Борг на сьогодні","Аванси"],
          [[period,t["sales"],t["cost"],t["result"],t["paid"],t["debt"],t["advance"]]], range(2,8))
    sheet("Проєкти", ["Проєкт","№","Менеджер","Віха","Строк","Стан","Продажі за період","Витрати за період",
          "Результат за період","Оплати за період","Борг","Аванс","Замовлень BAS","Сума BAS",
          "План результату","Факт за весь час","Відхилення","Фінансове закриття","Висновок","Покращення","Контакт","Сервіс"],
          ([r["name"],r["id"],r["manager"],d["phases"][r["phase"]],r["due"],
           "Архів" if r["archived"] else ", ".join(RISKS[k] for k in r["risks"]),
           r["sales"],r["cost"],r["result"],r["paid"],r["debt"],r["advance"],r["orders"],r["bas"],
           r["plan"],r["actual"],r["delta"],r["closed"],r["outcome"],r["improvement"],r["contact"],r["service"]]
           for r in d["rows"]), {7,8,9,10,11,12,14,15,16,17})
    sheet("Менеджери", ["Менеджер","Активні","Потребують уваги","Продажі","Витрати","Результат","Оплати","Борг","Аванс"],
          ([m["name"],m["active"],m["attention"],m["sales"],m["cost"],m["result"],m["paid"],m["debt"],m["advance"]]
           for m in d["managers"]), range(4,10))
    output = BytesIO()
    book.save(output)
    return Response(output.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="CVIT-Director.xlsx"', "Cache-Control": "private, no-store"})

