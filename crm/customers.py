"""Customer history shared by the project editor and CRM workspace."""

from datetime import date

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


@router.get("/client")
def client(ref: str, u=user):
    manager(u)
    partner = onec.get_partner(ref)
    if not partner:
        raise HTTPException(404, "Клієнта не знайдено")
    jobs = customer_jobs(ref, u)
    sales = sales_store.list_sales(ref, u["role"] == "admin", u["id"])
    return dict(partner=partner, jobs=jobs, sales=sales)


class Sale(BaseModel):
    ref: str
    day: date
    document: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=500)
    cents: int = Field(gt=0, le=10**12)


@router.post("/client")
def sale(data: Sale, u=user):
    manager(u)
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
        )
    except sales_store.Duplicate:
        raise HTTPException(409, "Такий документ за цю дату вже є")
    return {"ok": True}
