"""Project register, customer orders and field work. Company data stays in the work DB."""
from datetime import date
import io
import json
from typing import Literal
from uuid import uuid4

from openpyxl import Workbook

from fastapi import APIRouter, Depends, HTTPException, UploadFile, Form, Response
from pydantic import BaseModel, ConfigDict, Field
from PIL import Image, ImageOps

import project_views
from . import auth, project_store as db, buyer_import as bas, settlement, finance
from .access import manager, require_action

router = APIRouter(prefix="/flow")
user = Depends(auth.current_user)
admin = Depends(auth.admin_user)
NAMES = ["Залучення", "Підготовка КП", "Виконання", "Закриття", "Закрито"]
TASKS = [
    ["Зареєструвати звернення та джерело", "Уточнити потребу і масштаб",
     "Підтвердити менеджера та команду", "Зібрати плани й вихідні дані"],
    ["Погодити технічне рішення", "Звірити ціни, наявність і аналоги",
     "Підготувати КП і варіанти", "Отримати перевірку колеги",
     "Перевірити комплектність, дублікати й ризики", "Зафіксувати погодження замовника"],
    ["Оформити договір і замовлення BAS", "Підтвердити графік та готовність об’єкта",
     "Звірити закупівлі, резерв і доставку", "Підтвердити виконавців і допуски",
     "Виконати монтаж та додати фотозвіт", "Протестувати системи й передати об’єкт"],
    ["Зібрати акти та звітні документи", "Звірити витрати й собівартість у BAS",
     "Звірити оплати й закрити борг", "Порівняти план і факт",
     "Записати висновки для наступних проєктів", "Узгодити подальший сервіс із клієнтом"],
    [],
]
MILESTONES = {"ready": "Готовність об’єкта", "construction": "Початок будівництва",
              "supply": "Постачання матеріалів",
              "start": "Вихід бригади", "finish": "Завершення монтажу",
              "furniture": "Завершення меблювання", "opening": "Відкриття об’єкта"}
FIELD_TASKS = {4, 5}
ID = 2**63-1


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Schedule(Model):
    ready: date | None = None
    construction: date | None = None
    supply: date | None = None
    start: date | None = None
    finish: date | None = None
    furniture: date | None = None
    opening: date | None = None


class Settings(Model):
    source: str = Field(default="", max_length=100)
    kind: Literal["standard", "custom"] = "standard"
    backup: int | None = Field(default=None, ge=1, le=ID)
    crew: list[int] = Field(default_factory=list, max_length=100)
    contractor: str = Field(default="", max_length=160)
    note: str = Field(default="", max_length=1600)
    technical: str = Field(default="", max_length=1200)
    due: date | None = None
    schedule: Schedule = Field(default_factory=Schedule)


class Change(Model):
    version: int = Field(ge=0)
    rev: int = Field(ge=1)
    checks: list[int] = Field(max_length=6)
    settings: Settings | None = None
    advance: bool = False
    next_due: date | None = None
    review: settlement.Review | None = None


class Line(Model):
    order: bas.Order
    version: int = Field(ge=0)
    job: int | None = Field(default=None, ge=1, le=ID)


class Batch(Model):
    lines: list[Line] = Field(min_length=1, max_length=bas.LIMIT)


def fail(message, code=422):
    raise HTTPException(code, message)


def can_see_orders(u):
    return (u["role"] in ("member", "admin") and u.get("rights", {}).get("customers", True)
            and u.get("rights", {}).get("costs", True))


def current(row, stage):
    if row:
        return json.loads(row["body"]) | dict(phase=row["phase"], version=row["version"])
    # Do not rewrite historical cards just because somebody opened the register.
    return dict(phase=(0, 1, 1, 2, 2, 4)[stage], version=0, checks=[], history=[],
                settings=Settings().model_dump(mode="json"))


def order_info(row, u):
    fields = json.loads(row["body"])
    if u["role"] != "admin":
        for key in ("paid", "ref", "comment"):
            fields.pop(key, None)
    return dict(order=fields, job=row["job"], version=row["version"], updated=row["updated"])


def by_job(c, sql, ids):
    for start in range(0, len(ids), 350):
        part = ids[start:start+350]
        yield from c.execute(sql + " IN (" + ",".join("?" for _ in part) + ")", part)


def fields_for_team(f):
    settings = f["settings"]
    return dict(version=f["version"], phase=f["phase"],
                checks=[n for n in f["checks"] if n in FIELD_TASKS] if f["phase"] == 2 else [],
                settings={k: settings[k] for k in ("crew", "technical", "schedule", "due")})


@router.get("")
def register(u=user):
    tech = u["role"] == "installer"
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        jobs = {j["id"]: j for j in project_views.board_jobs(c, u) if not j["archived"]}
        eligible = [] if tech else manager_ids(c)
        ids = list(jobs)
        stored = {x["job"]: x for x in by_job(c, "SELECT * FROM job_flow WHERE job", ids)}
        for jid, j in jobs.items():
            state = current(stored.get(jid), j["stage"])
            j["flow"] = fields_for_team(state) if tech else state
            # Totals and profit are only needed by the estimate board.
            j.pop("profit", None)
            j.pop("total", None)
            j["photos"] = []
        for r in by_job(c, "SELECT job,team FROM job_summary WHERE job", ids):
            jobs[r["job"]]["team"] = json.loads(r["team"])
        for r in by_job(c, "SELECT token,job,stamp,note,author FROM job_reports WHERE job", ids):
            jobs[r["job"]]["photos"].append(dict(r))
        orders = []
        if can_see_orders(u):
            for r in by_job(c, "SELECT j.id,json_extract(j.payload,'$.meta.customer') AS customer FROM jobs j WHERE j.id", ids):
                jobs[r["id"]]["customer"] = r["customer"] or ""
            orders = [order_info(r, u) for r in by_job(c, "SELECT * FROM buyer_orders WHERE job", ids)]
            if u["role"] == "admin":
                orders.extend(order_info(r, u) for r in c.execute("SELECT * FROM buyer_orders WHERE job IS NULL"))
        for j in jobs.values():
            j["photos"].sort(key=lambda x: x["stamp"], reverse=True)
    return dict(jobs=list(jobs.values()), orders=orders, phases=NAMES, dates=MILESTONES,
                tasks=[[], [], [""]*4+TASKS[2][4:], [], []] if tech else TASKS,
                managers=eligible, orders_allowed=can_see_orders(u), odata=u["role"] == "admin" and bas.odata_ready())



class Intake(Model):
    name: str = Field(min_length=1, max_length=160)
    customer: str = Field(default="", max_length=240)
    source: str = Field(default="", max_length=100)
    lead: int = Field(ge=1, le=ID)
    backup: int | None = Field(default=None, ge=1, le=ID)
    travel: float = Field(0, ge=0, le=1e9)
    expenses: float = Field(0, ge=0, le=1e9)


def manager_ids(c):
    from .administration import assigned_profile
    policy = {r["key"]:json.loads(r["value"]) for r in c.execute(
        "SELECT key,value FROM kv WHERE key='admin.roles' OR substr(key,1,11)='admin.user.'")}
    result = []
    for row in c.execute("SELECT id, role FROM users WHERE active=1"):
        assignment = policy.get("admin.user."+str(row["id"]), {})
        profile = assigned_profile(policy.get("admin.roles", {}), assignment.get("role"))
        eligible = (row["role"] == "member" and profile.get("menu") != "installer" and
                    all(profile.get(k, True) and assignment.get("restrict", {}).get(k, True)
                        for k in ("costs", "project_edit")))
        if eligible or row["role"] == "admin":
            result.append(row["id"])
    return result


@router.post("/new")
def intake(data: Intake, u=user):
    """Register a lead as an estimate and start the first gate atomically."""
    import projects
    manager(u)
    require_action(u, "project_create")
    if data.customer:
        require_action(u, "customers")
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if data.lead not in manager_ids(c):
            fail("Оберіть активного менеджера з правом редагування проєкту")
        settings = Settings(source=data.source, backup=data.backup)
        estimate = projects.Estimate(name=data.name, lead=data.lead,
            team=[data.backup] if data.backup and data.backup != u["id"] else [],
            meta={"customer": data.customer} if data.customer else {},
            travel=data.travel, expenses=data.expenses)
        validate_team(c, {**estimate.model_dump(), "owner":u["id"]}, settings)
        result = projects.write(c, u, estimate)
        body = dict(checks=[], history=[], settings=settings.model_dump(mode="json"))
        c.execute("INSERT INTO job_flow(job,version,phase,body,updated,actor) VALUES(?,1,0,?,?,?)",
                  (result["id"], json.dumps(body,ensure_ascii=False), db.now(), u["id"]))
        projects.audit(c, u, "Зареєстровано звернення", result["id"])
    return result



def validate_team(c, p, settings):
    team = set(p.get("team", []))
    if settings.backup:
        if settings.backup not in team | {p.get("owner")} or settings.backup == p.get("lead"):
            fail("Спочатку додайте іншого менеджера до команди проєкту")
        if settings.backup not in manager_ids(c):
            fail("Резервний менеджер має бути активним")
    if not set(settings.crew) <= team or len(settings.crew) != len(set(settings.crew)):
        fail("Оберіть виконавців зі складу команди")
    for uid in settings.crew:
        if not c.execute("SELECT 1 FROM users WHERE id=? AND active=1", (uid,)).fetchone():
            fail("У бригаді є неактивний працівник")
    d = settings.schedule
    if d.start and d.finish and d.start > d.finish:
        fail("Завершення монтажу не може передувати виходу бригади")
    if d.ready and d.start and d.ready > d.start:
        fail("Вихід бригади раніше готовності об’єкта")


def gate(c, jid, phase, settings, u):
    if phase == 0 and not settings.source:
        fail("Вкажіть джерело звернення")
    if phase == 2:
        if not c.execute("SELECT 1 FROM buyer_orders WHERE job=?", (jid,)).fetchone():
            fail("Прив’яжіть замовлення BAS до проєкту")
        if not (settings.schedule.start and settings.schedule.finish):
            fail("Вкажіть початок і завершення монтажу")
        if not (settings.crew or settings.contractor):
            fail("Потрібна бригада або підрядник")
        if not c.execute("SELECT 1 FROM job_reports WHERE job=?", (jid,)).fetchone():
            fail("Додайте фотозвіт з об’єкта")
    if phase == 3:
        if u["role"] != "admin":
            fail("Фінальне закриття підтверджує адміністратор", 403)
        rows = list(c.execute("SELECT body FROM buyer_orders WHERE job=?", (jid,)))
        if not rows:
            fail("Для закриття потрібне замовлення BAS")
        for row in rows:
            doc = bas.Order.model_validate_json(row["body"])
            if doc.paid is None or doc.paid != doc.amount:
                fail("Звірте оплати за всіма замовленнями BAS")


@router.put("/{jid:int}")
def update(jid: int, data: Change, u=user):
    import projects
    tech = u["role"] == "installer"
    if not tech:
        manager(u)
        require_action(u, "project_edit")
    else:
        require_action(u, "project_files")
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row, p = projects.read(c, jid, u)
        prev = c.execute("SELECT * FROM job_flow WHERE job=?", (jid,)).fetchone()
        state = current(prev, p["stage"])
        phase = state["phase"]
        if row["rev"] != data.rev or state["version"] != data.version:
            fail("Колега змінив проєкт. Оновіть реєстр перед збереженням.", 409)
        if phase == 4:
            fail("Проєкт уже закрито", 409)
        checks = set(data.checks)
        if not checks <= set(range(len(TASKS[phase]))):
            fail("Невідомий пункт віхи")
        if tech:
            if (phase != 2 or data.advance or data.settings is not None or not checks <= FIELD_TASKS or
                    state["settings"]["crew"] and u["id"] not in state["settings"]["crew"]):
                fail("Доступні лише завдання вашої бригади", 403)
            checks.update(set(state["checks"])-FIELD_TASKS)
        if data.settings:
            validate_team(c, {**p, "owner":row["owner"]}, data.settings)
            state["settings"] = data.settings.model_dump(mode="json")
        state["checks"] = sorted(checks)
        action = "Оновлено контрольні пункти й графік"
        final = None
        if data.review and (phase != 3 or not data.advance or tech):
            fail("Фінансовий висновок доступний лише під час закриття", 403)
        if data.advance:
            if len(checks) != len(TASKS[phase]):
                fail("Спочатку виконайте всі контрольні пункти")
            settings = Settings(**state["settings"])
            validate_team(c, {**p, "owner":row["owner"]}, settings)
            gate(c, jid, phase, settings, u)
            if phase == 3 and settlement.permitted(u, "finance"):
                final = settlement.validate(c, jid, p, row["rev"], data.review, u)
            state["phase"] += 1
            state["checks"] = []
            state["settings"]["due"] = data.next_due.isoformat() if data.next_due and phase != 3 else None
            target = (1, 3, 4, 5)[phase]
            action = "Завершено віху «" + NAMES[phase] + "»"
        now = db.now()
        state["history"].append(dict(stamp=now, actor=u["id"], phase=phase,
                                     checks=sorted(checks), advanced=data.advance))
        state["history"] = state["history"][-60:]
        payload = json.dumps({k: state[k] for k in ("checks", "settings", "history")}, ensure_ascii=False)
        c.execute("""INSERT INTO job_flow(job,version,phase,body,updated,actor) VALUES(?,?,?,?,?,?)
              ON CONFLICT(job) DO UPDATE SET version=excluded.version,phase=excluded.phase,
              body=excluded.body,updated=excluded.updated,actor=excluded.actor""",
                  (jid, data.version+1, state["phase"], payload, now, u["id"]))
        if data.advance and target > p["stage"]:
            projects.write(c, u, projects.Estimate(**{**p, "stage":target, "rev":row["rev"]}), jid)
        if final is not None:
            settlement.record(c, jid, data.version+1, u["id"], now, final)
        projects.audit(c, u, action, jid)
    return {"ok": True}


@router.post("/{jid:int}/report")
def report(jid: int, file: UploadFile, note: str = Form("", max_length=500), u=user):
    import projects
    require_action(u, "project_files")
    with db.connect() as c:
        projects.read(c, jid, u)
    raw = file.file.read(12 * 1024**2 + 1)
    if len(raw) > 12 * 1024**2:
        fail("Максимальний розмір фото — 12 МБ", 413)
    output = io.BytesIO()
    try:
        with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as img:
            if img.width * img.height > 25000000:
                fail("Зменште роздільну здатність зображення")
            img.thumbnail((1920, 1920))
            clean = ImageOps.exif_transpose(img).convert("RGB")
            clean.save(output, "JPEG", quality=84)
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        fail("Оберіть справжнє фото JPEG, PNG або WebP")
    token = uuid4().hex
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row, p = projects.read(c, jid, u)
        state = current(c.execute("SELECT * FROM job_flow WHERE job=?", (jid,)).fetchone(), p["stage"])
        if state["phase"] == 4:
            fail("Проєкт уже закрито", 409)
        crew = state["settings"]["crew"]
        if u["role"] == "installer" and crew and u["id"] not in crew:
            fail("Ви не у складі бригади", 403)
        c.execute("INSERT INTO job_reports(token,job,author,stamp,note,photo) VALUES(?,?,?,?,?,?)",
                  (token, jid, u["id"], db.now(), note.strip(), output.getvalue()))
        projects.audit(c, u, "Додано фотозвіт", jid)
    return {"token": token}


@router.get("/{jid:int}/report/{token}")
def photo(jid: int, token: str, u=user):
    import projects
    with db.connect() as c:
        projects.read(c, jid, u)
        row = c.execute("SELECT photo FROM job_reports WHERE job=? AND token=?", (jid, token)).fetchone()
    if not row:
        fail("Фото не знайдено", 404)
    return Response(bytes(row["photo"]), media_type="image/jpeg",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


def find_order(c, order):
    old = c.execute("SELECT * FROM buyer_orders WHERE code=?", (order.code,)).fetchone()
    if order.ref:
        ref = c.execute("SELECT code FROM buyer_orders WHERE ref=?", (order.ref,)).fetchone()
        if (ref and ref["code"] != order.code) or (old and old["ref"] and old["ref"] != order.ref):
            fail(f"Конфлікт номера та ідентифікатора BAS · {order.number}", 409)
    if old:
        before = bas.Order.model_validate_json(old["body"])
        if not (order.ref and order.ref == old["ref"]) and (
                before.day != order.day or bas.normalize(before.customer) != bas.normalize(order.customer)):
            fail(f"Збіг номера з іншим покупцем або датою · {order.number}", 409)
    return old


def preview(orders, u):
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        by_name = {}
        archived = set()
        for j in project_views.board_jobs(c, u):
            if j["archived"]:
                archived.add(j["id"])
                continue
            by_name.setdefault(j["name"].strip().casefold(), []).append(j["id"])
        lines = []
        for order in orders:
            old = find_order(c, order)
            if old and old["job"] in archived:
                fail(f"Замовлення {order.number} прив’язано до проєкту в кошику. Відновіть проєкт або вилучіть рядок із файлу.")
            candidates = by_name.get(order.project.casefold(), []) if order.project else []
            job = old["job"] if old else candidates[0] if len(candidates) == 1 else None
            # A reduced export must not zero out fields it never supplied.
            if old:
                previous = bas.Order.model_validate_json(old["body"])
                order = previous.model_copy(update=order.model_dump(exclude_unset=True))
                if order.paid is not None and order.paid > order.amount:
                    fail("Перевірте оплату за документом " + order.number)
            lines.append(Line(order=order, job=job, version=old["version"] if old else 0))
        return dict(lines=lines)


@router.post("/bas/preview")
def preview_file(file: UploadFile, u=admin):
    rows = bas.spreadsheet(file.file.read(8*1024**2+1), file.filename or "")
    try:
        orders = bas.parse(rows)
    except ValueError as exc:
        fail(str(exc)[:240])
    except Exception:
        fail("Не вдалося прочитати файл замовлень BAS")
    finally:
        rows.close()
    return preview(orders, u)


@router.post("/bas/odata")
def preview_online(u=admin):
    try:
        return preview(bas.from_odata(), u)
    except ValueError as exc:
        fail(str(exc)[:240])


@router.get("/bas/template")
def template(u=admin):
    book = Workbook()
    sheet = book.active
    sheet.title = "Замовлення BAS"
    titles = ["Дата", "Номер", "Стан", "Покупець", "Сума", "Дата відвантаження",
              "Проєкт", "Коментар", "Оплачено", "Стан відвантаження", "Ref_Key", "Валюта"]
    sheet.append(titles)
    sheet.freeze_panes = "A2"
    for col in sheet[1]:
        sheet.column_dimensions[col.column_letter].width = max(18, len(col.value)+6)
    for col in ("B", "K"):
        sheet.column_dimensions[col].number_format = "@"
    output = io.BytesIO()
    book.save(output)
    return Response(output.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="CVIT-BAS.xlsx"'})


@router.post("/bas/apply")
def apply_orders(data: Batch, u=admin):
    import projects
    manager(u)
    require_action(u, "project_edit")
    changed, seen = 0, set()
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        for line in data.lines:
            doc = line.order
            if doc.code in seen:
                fail("Документ повторюється в запиті")
            seen.add(doc.code)
            old = find_order(c, doc)
            if (old["version"] if old else 0) != line.version:
                fail("Замовлення змінилося. Повторіть перегляд даних.", 409)
            if old and old["ref"] and not doc.ref:
                doc.ref = old["ref"]
            if old and old["job"] == line.job and bas.Order.model_validate_json(old["body"]) == doc:
                continue
            previous = old["job"] if old else None
            for jid in {previous, line.job} - {None}:
                _, estimate = projects.read(c, jid, u)
                progress = c.execute("SELECT phase FROM job_flow WHERE job=?", (jid,)).fetchone()
                if estimate["stage"] == 5 or progress and progress["phase"] == 4:
                    fail("Замовлення закритого проєкту не можна змінити", 409)
                if progress and progress["phase"] == 3 and previous == jid and jid != line.job:
                    if not c.execute("SELECT 1 FROM buyer_orders WHERE job=? AND code<>?", (jid, doc.code)).fetchone():
                        fail("Не можна від’єднати останнє замовлення на етапі закриття", 409)
            c.execute("""INSERT INTO buyer_orders(code,ref,job,version,body,updated,actor) VALUES(?,?,?,?,?,?,?)
                  ON CONFLICT(code) DO UPDATE SET job=excluded.job,version=excluded.version,body=excluded.body,
                  updated=excluded.updated,ref=excluded.ref,actor=excluded.actor""",
                      (doc.code, doc.ref or None, line.job, line.version+1,
                       doc.model_dump_json(), db.now(), u["id"]))
            if previous and previous != line.job:
                projects.audit(c, u, "Від’єднано замовлення BAS", previous)
            projects.audit(c, u, "Оновлено замовлення BAS" if old else "Додано замовлення BAS", line.job)
            changed += 1
    return {"changed": changed, "unchanged": len(data.lines)-changed}

def check_estimate(c, jid, old, p):
    """Kanban and KP edits must respect the gates once tracking has started."""
    if old["stage"] == 5 and p != old:
        finance.ensure_open(c, jid)
    if p["stage"] == old["stage"]:
        return
    row = c.execute("SELECT phase FROM job_flow WHERE job=?", (jid,)).fetchone()
    if row and p["stage"] not in ((0,), (1, 2), (3, 4), (4,), (5,))[row["phase"]]:
        fail("Цей проєкт ведеться за віхами. Відкрийте «Реєстр і віхи» та завершіть поточну віху.", 409)

