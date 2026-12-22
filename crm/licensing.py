"""Offline company subscriptions. One installation per company."""
import asyncio
import json
import os
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import auth, project_store as work
from .company import COMPANY

KEY = "admin.license.v1"
MODULES = {"chat": "Чати", "supply": "Закупівлі та склад",
           "finance": "Фінанси", "dashboard": "Аналітика"}
PUBLIC = os.getenv("CRM_LICENSE_PUBLIC_KEY", "").strip()
COMMERCIAL = bool(os.getenv("CVIT_INSTANCE") or PUBLIC)
router = APIRouter()


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    company: str = Field(pattern=r"^[a-z0-9_-]{1,64}$")
    plan: str = Field(min_length=1, max_length=60, pattern=r"\S")
    until: date
    seats: int = Field(ge=1, le=100000)
    modules: list[str] = Field(max_length=len(MODULES))


class Activation(BaseModel):
    code: str = Field(min_length=1, max_length=4096)


def today():
    return datetime.now(timezone.utc).date()


@lru_cache(maxsize=64)
def verify(code, public, company):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        body, signature = code.split(".")
        raw = bytes.fromhex(body)
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(
            bytes.fromhex(signature), raw)
        plan = Plan.model_validate_json(raw)
        if plan.company != company or not set(plan.modules).issubset(MODULES):
            raise ValueError
        return plan
    except (ValueError, InvalidSignature, ValidationError) as exc:
        raise ValueError("Невірна ліцензія або інша компанія") from exc


def initialize():
    if COMMERCIAL:
        if PUBLIC:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC))
        work.ex("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO NOTHING",
                (KEY, json.dumps({"company": COMPANY, "start": today().isoformat()})))


def status(c=None):
    info = dict(kind="internal", plan="Внутрішня", seats=None, modules=list(MODULES),
                until=None, days=None, readonly=False, notice="")
    if not COMMERCIAL:
        return info
    if c is None:
        raw = work.kv_get(KEY)
    else:
        row = c.execute("SELECT value FROM kv WHERE key=?", (KEY,)).fetchone()
        raw = row["value"] if row else None
    now = today()
    try:
        record = json.loads(raw)
        if record["company"] != COMPANY:
            raise ValueError
        if "code" in record:
            plan = verify(record["code"], PUBLIC, COMPANY)
            info.update(kind="paid", plan=plan.plan, seats=plan.seats, modules=plan.modules)
            end = plan.until
        else:
            start = date.fromisoformat(record["start"])
            if now < start:
                raise ValueError
            end = start + timedelta(days=13)
            info.update(kind="trial", plan="Пробна")
    except (KeyError, TypeError, ValueError, OverflowError, ImportError):
        return dict(info, kind="invalid", plan="Потрібна перевірка", readonly=True,
                    modules=[], notice="Перевірте ліцензію. Доступний лише перегляд і експорт.")
    days = (end - now).days + 1
    info.update(until=end.isoformat(), days=max(0, days), readonly=days <= 0)
    if days <= 0:
        info["notice"] = "Термін ліцензії минув. Доступний перегляд і експорт."
    elif days <= 7 or info["kind"] == "trial":
        info["notice"] = f'{info["plan"]} · до {end:%d.%m.%Y} включно'
    return info


def writable(module=None):
    info = status()
    return not info["readonly"] and (not module or module in info["modules"])


def count(c):
    return c.execute("SELECT count(*) AS n FROM users WHERE active=1").fetchone()["n"]


def require_seat(c, uid=None):
    if not COMMERCIAL:
        return
    info = status(c)
    if info["readonly"]:
        raise HTTPException(403, info["notice"])
    if uid and c.execute("SELECT 1 FROM users WHERE id=? AND active=1", (uid,)).fetchone():
        return
    if info["seats"] and count(c) >= info["seats"]:
        raise HTTPException(409, "Ліміт активних працівників вичерпано")


@router.get("/api/manage/license")
def panel(u=Depends(auth.admin_user)):
    with work.connect() as c:
        return dict(status(c), company=COMPANY, active=count(c), options=MODULES, configured=bool(PUBLIC))


@router.put("/api/manage/license")
def activate(data: Activation, u=Depends(auth.admin_user)):
    from .administration import audit
    if not PUBLIC:
        raise HTTPException(409, "На сервері не налаштовано відкритий ключ")
    code = data.code.strip()
    try:
        plan = verify(code, PUBLIC, COMPANY)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if plan.until < today():
        raise HTTPException(422, "Термін ліцензії вже минув")
    with work.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if count(c) > plan.seats:
            raise HTTPException(409, "Активних працівників більше, ніж місць у ліцензії")
        c.execute("UPDATE kv SET value=? WHERE key=?",
                  (json.dumps({"company": COMPANY, "code": code}), KEY))
        audit(c, u["id"], f"Активовано тариф {plan.plan} до {plan.until}")
    return panel(u)


EXPORTS = {"/api/export-selected", "/api/export-1c", "/api/export-kp", "/api/bulk-search-excel",
           "/api/compare-excel", "/api/compare-excel-preview", "/api/project-excel", "/api/1c/match"}
SECTIONS = {"chat": "chat", "groups": "chat", "finance": "finance", "dashboard": "dashboard",
            "orders": "supply", "warehouse": "supply", "receive": "supply", "barcodes": "supply"}


async def guard(request, call_next):
    path = request.url.path.rstrip("/")
    if hasattr(request.state, "license") or not COMMERCIAL or path.startswith(("/static/", "/crm/static/")):
        return await call_next(request)
    info = request.state.license = await asyncio.to_thread(status)
    module = None
    if path.startswith("/api/projects/"):
        module = SECTIONS.get(path.split("/")[3])
    elif path == "/projects":
        module = "chat" if "chat" in request.query_params else SECTIONS.get(request.query_params.get("section"))
    reason = ""
    if module and module not in info["modules"]:
        reason = "Модуль не входить до тарифу компанії"
    elif info["readonly"] and request.method not in ("GET", "HEAD", "OPTIONS"):
        inner = path.removeprefix("/crm")
        if path not in EXPORTS and inner not in {
            "/api/login", "/api/logout", "/api/manage/license", "/api/me/password"
        } and not inner.startswith("/api/manage/sessions/"):
            reason = info["notice"]
    if reason:
        return JSONResponse({"detail": reason, "message": reason}, status_code=403)
    return await call_next(request)
