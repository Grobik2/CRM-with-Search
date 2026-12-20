"""Customer history shared by the project editor and CRM workspace."""

from contextlib import closing
from datetime import date

from . import db as local, partner_index

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
import onec

from . import auth, project_store as db, sales_store
from .access import manager

router = APIRouter()
user = Depends(auth.current_user)
STAGES = ["Чернетка", "Розрахунок", "КП надіслано", "Погоджено", "Монтаж", "Завершено"]


def customer_jobs(ref, u):
    rows = db.q(
        """
        SELECT j.id, j.modified, s.name, s.stage, s.total
        FROM jobs j JOIN job_summary s ON s.job=j.id AND s.rev=j.rev
        WHERE j.archived=0 AND json_extract(j.payload,'$.meta.customer_ref')=?
        AND (? OR j.owner=? OR s.lead=? OR EXISTS(
            SELECT 1 FROM json_each(s.team) WHERE value=?))
        ORDER BY j.modified DESC,j.id DESC
    """,
        (ref, u["role"] == "admin", u["id"], u["id"], u["id"]),
    )
    return [
        dict(
            id=r["id"],
            name=r["name"],
            stage=STAGES[r["stage"]],
            total=r["total"],
            day=r["modified"][:10],
        )
        for r in rows
    ]


def check_access(u):
    manager(u)
    rights = u.get("rights", {})
    if not rights.get("customers", True) or not rights.get("costs", True):
        raise HTTPException(403, "Доступ обмежено адміністратором")


def duplicates(partner):
    clauses, args = [], [partner["ref_key"]]
    for column in ("edrpou", "ipn"):
        value = onec.norm_code(partner.get(column))
        if len(value) >= 8 and value.strip("0"):
            clauses.append(column + "=?")
            args.append(value)
    name = onec.norm_name(partner.get("name"))
    if len(name) >= 4:
        clauses.append("name_norm=?")
        args.append(name)
    if not clauses:
        return []
    with closing(onec.connect()) as src:
        return partner_index.query(src, """
            SELECT ref_key,name,code,edrpou,ipn FROM onec_partners
            WHERE deleted=0 AND is_folder=0 AND ref_key<>? AND (
            """ + " OR ".join(clauses) + ") ORDER BY name,ref_key LIMIT 10", tuple(args))


def record_quote(ref, model, kind, u):
    if not isinstance(ref, str) or not ref or not u:
        return
    try:
        check_access(u)
    except HTTPException:
        return
    if not onec.get_partner(ref):
        return
    local.ex("""INSERT INTO client_quotes(ref,author,by_name,stamp,number,title,kind,cents)
                VALUES(?,?,?,?,?,?,?,?)""",
             (ref, u["id"], u.get("name"), local.now(), model["number"][:120], model["title"][:200],
              kind, round(model["total"] * 100)))


class Note(BaseModel):
    ref: str = Field(min_length=1, max_length=250)
    body: str = Field(min_length=1, max_length=2000)
    due: date | None = None


@router.post("/client/notes")
def add_note(data: Note, u=user):
    check_access(u)
    partner = onec.get_partner(data.ref)
    if not data.body.strip() or not partner:
        raise HTTPException(422, "Перевірте клієнта і текст нотатки")
    return {"id": local.ex(
        "INSERT INTO client_notes(ref,author,by_name,stamp,customer,body,due) VALUES(?,?,?,?,?,?,?)",
        (data.ref, u["id"], u.get("name"), local.now(), partner.get("name") or data.ref, data.body.strip(),
         data.due.isoformat() if data.due else None))}


@router.post("/client/notes/{note_id}/done")
def complete(note_id: int, u=user):
    check_access(u)
    with local.connect() as conn:
        result = conn.execute("""UPDATE client_notes SET done=1
            WHERE id=? AND due IS NOT NULL AND (author=? OR ?)""",
            (note_id, u["id"], u["role"] == "admin"))
        if not result.rowcount:
            raise HTTPException(404, "Нагадування не знайдено")
    return {"ok": True}


@router.get("/client/directory")
def directory(q: str = "", page: int = 1, limit: int = 25, sort: str = "name", u=user):
    check_access(u)
    fields = {"name": "name_norm", "code": "code", "edrpou": "edrpou", "ipn": "ipn"}
    key = sort.removeprefix("-")
    if key not in fields or limit not in (25, 50, 100) or not 1 <= page <= 10**7 or len(q) > 200:
        raise HTTPException(422, "Перевірте параметри довідника")
    order = fields[key] + (" DESC" if sort.startswith("-") else " ASC") + ", ref_key"
    args, where = [], ""
    q = q.strip()
    if q:
        def pattern(value):
            return "%" + value.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        where = """AND (name_norm LIKE ? ESCAPE '!' OR lower(code) LIKE ? ESCAPE '!'
                        OR edrpou LIKE ? ESCAPE '!' OR ipn LIKE ? ESCAPE '!')"""
        args = [pattern(onec.norm_name(q) or q), pattern(q.lower()), pattern(q), pattern(q)]
    with closing(onec.connect()) as src:
        result = partner_index.query(src, f"""
            WITH filtered AS (
              SELECT ref_key,name,name_norm,code,edrpou,ipn FROM onec_partners
              WHERE deleted=0 AND is_folder=0 {where}
            ), portion AS (
              SELECT * FROM filtered ORDER BY {order} LIMIT ? OFFSET ?
            )
            SELECT portion.*, totals.n FROM (SELECT COUNT(*) n FROM filtered) totals
            LEFT JOIN portion ON 1=1 ORDER BY {order}
            """, (*args, limit, (page - 1) * limit))
    return dict(total=result[0]["n"], rows=[
        {k: r[k] for k in ("ref_key", "name", "code", "edrpou", "ipn")}
        for r in result if r["ref_key"] is not None
    ])


@router.get("/client/reminders")
def reminders(u=user):
    check_access(u)
    return local.q("""SELECT id,ref,customer,body,due FROM client_notes
        WHERE author=? AND due IS NOT NULL AND done=0 ORDER BY due,id""", (u["id"],))


@router.get("/client")
def client(ref: str, u=user):
    check_access(u)
    partner = onec.get_partner(ref)
    if not partner:
        raise HTTPException(404, "Клієнта не знайдено")
    jobs = customer_jobs(ref, u)
    sales = sales_store.list_sales(ref, u["role"] == "admin", u["id"])
    params = (ref, u["role"] == "admin", u["id"])
    notes = local.q("""SELECT * FROM client_notes WHERE ref=? AND (? OR author=?)
                       ORDER BY id DESC""", params)
    quotes = local.q("""SELECT * FROM client_quotes WHERE ref=? AND (? OR author=?)
                        ORDER BY id DESC""", params)
    known = [s for s in sales if s["cost_cents"] is not None]
    stats = dict(turnover=sum(s["cents"] for s in sales), covered=len(known),
                 profit=sum(s["cents"] - s["cost_cents"] for s in known) if known else None)
    return dict(partner=partner, jobs=jobs, sales=sales, stats=stats,
                notes=notes, quotes=quotes, duplicates=duplicates(partner))


class Sale(BaseModel):
    ref: str
    day: date
    document: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=500)
    cents: int = Field(gt=0, le=10**12)
    cost_cents: int | None = Field(default=None, ge=0, le=10**12)


@router.post("/client")
def sale(data: Sale, u=user):
    check_access(u)
    if (
        not data.document.strip()
        or not data.description.strip()
        or not onec.get_partner(data.ref)
    ):
        raise HTTPException(422, "Перевірте дані документа")
    try:
        sales_store.add(
            (
                data.ref,
                data.day.isoformat(),
                data.document.strip(),
                data.description.strip(),
                data.cents,
                u["id"],
            ),
            cost_cents=data.cost_cents,
        )
    except sales_store.Duplicate:
        raise HTTPException(409, "Такий документ за цю дату вже є")
    return {"ok": True}
