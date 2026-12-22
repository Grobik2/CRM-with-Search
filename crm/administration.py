"""Company preferences, restrictive role profiles, audit and session controls."""

import base64
import hashlib
import json
import secrets
from io import BytesIO
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from PIL import Image, ImageOps

from . import auth, project_store as db, identity, sales_store
from .company import NAME

router = APIRouter()
admin = Depends(auth.admin_user)


class Profile(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    legal: str = Field(default="", max_length=160)
    code: str = Field(default="", max_length=20)
    address: str = Field(default="", max_length=240)
    phone: str = Field(default="", max_length=40)
    email: str = Field(default="", max_length=120)


class Rights(BaseModel):
    chat: bool = True
    customers: bool = True
    costs: bool = True
    task_create: bool = True
    task_assign: bool = True
    task_delete: bool = True
    project_create: bool = True
    project_edit: bool = True
    project_archive: bool = True
    project_files: bool = True
    order_create: bool = True
    order_edit: bool = True
    receive: bool = True
    stock_edit: bool = True


class Role(Rights):
    menu: Literal["auto", "projects", "service", "purchasing", "installer", "estimator", "accounting"] = "auto"
    name: str = Field(min_length=1, max_length=48)


# Stable IDs cannot collide with the hexadecimal keys of company profiles.
POSITIONS = {
    "job:" + menu: Role(name=name, menu=menu, costs=menu != "installer",
                        customers=menu != "installer").model_dump()
    for menu, name in (
        ("projects", "Проджект-менеджер"), ("service", "Сервіс-менеджер"),
        ("purchasing", "Закупівельник"), ("installer", "Монтажник"),
        ("estimator", "Кошторисник"), ("accounting", "Бухгалтер"),
    )
}


def assigned_profile(profiles, key):
    return POSITIONS.get(key) or profiles.get(key, {})


def profile_name(user, profiles):
    if user["role"] == "admin":
        return None
    policy = json.loads(user.get("policy") or "{}")
    return assigned_profile(profiles, policy.get("role")).get("name")


class Assignment(BaseModel):
    role: str = ""
    restrict: Rights = Field(default_factory=Rights)


def get(key, default):
    return json.loads(db.kv_get("admin." + key, "null")) or default


def audit(c, actor, action):
    c.execute(
        "INSERT INTO admin_history(actor,action,stamp) VALUES(?,?,?)",
        (actor, action, db.now()),
    )


def save_in_transaction(c, key, value, u, action):
    c.execute(
        "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        ("admin." + key, json.dumps(value, ensure_ascii=False)),
    )
    audit(c, u["id"], action)


def save(key, value, u, action):
    with db.connect() as c:
        save_in_transaction(c, key, value, u, action)


def require_profile(c, key):
    row = c.execute("SELECT value FROM kv WHERE key=?", ("admin.roles",)).fetchone()
    profile = assigned_profile(json.loads(row["value"]) if row else {}, key)
    if not profile:
        raise HTTPException(404, "Роль не знайдено")
    return profile


def save_assignment(c, uid, data, u, name):
    save_in_transaction(c, "user." + str(uid), data.model_dump(), u, "Змінено доступ — " + name)


def profile():
    return get("profile", Profile(name=NAME).model_dump())


def public():
    return dict(name=profile()["name"], logo=get("logo", ""))


@router.get("/manage")
def page(u=admin):
    return FileResponse(Path(__file__).parent / "static" / "manage.html")


@router.get("/api/manage")
def panel(u=admin):
    users = db.q("""SELECT u.id,u.name,u.login,u.tg_username,u.tg_user_id,
        u.role,u.active,k.value AS policy FROM users u
        LEFT JOIN kv k ON k.key='admin.user.'||u.id ORDER BY u.name""")
    for user in users:
        raw=user.pop("policy")
        user["assignment"] = json.loads(raw) if raw else Assignment().model_dump()
    return dict(
        profile=profile(), logo=get("logo", ""), users=users, roles=get("roles", {}), positions=POSITIONS
    )


@router.put("/api/manage/profile")
def update(data: Profile, u=admin):
    data.name = data.name.strip()
    if not data.name:
        raise HTTPException(422, "Введіть назву")
    save("profile", data.model_dump(), u, "Оновлено реквізити компанії")
    return {"ok": True}


@router.post("/api/manage/logo")
async def logo(file: UploadFile, u=admin):
    raw = await file.read(2_000_001)
    if len(raw) > 2_000_000:
        raise HTTPException(413, "Максимум 2 МБ")
    try:
        with Image.open(BytesIO(raw)) as img:
            if (
                img.format not in ("PNG", "JPEG", "WEBP")
                or img.width * img.height > 12000000
            ):
                raise ValueError()
            img = ImageOps.exif_transpose(img).convert("RGBA")
            img.thumbnail((192, 192))
            out = BytesIO()
            img.save(out, "PNG")
    except (ValueError, OSError, Image.DecompressionBombError):
        raise HTTPException(422, "Виберіть PNG, JPEG або WebP до 12 Мп")
    save(
        "logo",
        "data:image/png;base64," + base64.b64encode(out.getvalue()).decode(),
        u,
        "Оновлено логотип",
    )
    return {"ok": True}


@router.delete("/api/manage/logo")
def clear_logo(u=admin):
    save("logo", "", u, "Видалено логотип")
    return {"ok": True}


@router.put("/api/manage/roles")
def role(data: Role, key: str = "", u=admin):
    data.name = data.name.strip()
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        roles = get("roles", {})
        if key and key not in roles:
            raise HTTPException(404, "Роль не знайдено")
        if not data.name or any(
            k != key and r["name"].casefold() == data.name.casefold()
            for k, r in roles.items()
        ):
            raise HTTPException(409, "Введіть унікальну назву ролі")
        key = key or secrets.token_hex(8)
        roles[key] = data.model_dump()
        c.execute(
            "INSERT INTO kv(key,value) VALUES('admin.roles',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(roles, ensure_ascii=False),),
        )
        audit(c, u["id"], "Збережено роль «" + data.name + "»")
    return {"key": key}


@router.put("/api/manage/users/{uid}")
def assign(uid: int, data: Assignment, u=admin):
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        target = c.execute("SELECT name,role FROM users WHERE id=?", (uid,)).fetchone()
        if not target or target["role"] == "admin":
            raise HTTPException(400, "Оберіть працівника без прав адміністратора")
        if data.role:
            require_profile(c, data.role)
        save_assignment(c, uid, data, u, target["name"])
    return {"ok": True}


@router.get("/api/manage/history")
def history(u=admin):
    rows = db.q("""SELECT h.stamp,h.action,u.name FROM admin_history h
        LEFT JOIN users u ON u.id=h.actor ORDER BY h.id DESC LIMIT 150""")
    if sales_store.DSN:
        from . import project_store
        events=project_store.q("""SELECT e.stamp,e.action,e.job,u.name FROM events e
            LEFT JOIN users u ON u.id=e.actor ORDER BY e.id DESC LIMIT 150""")
        for event in events:
            job=event.pop("job")
            if job:
                event["action"]=f"Проєкт №{job} · "+event["action"]
            if event not in rows:
                rows.append(event)
        rows.sort(key=lambda r:r["stamp"],reverse=True)
    return rows[:150]


def session_key(raw):
    return hashlib.sha256(b"session-list:" + raw).hexdigest()


def active_sessions():
    if sales_store.DSN:
        with identity.connection() as pg:
            rows = pg.execute(
                "SELECT digest,user_id,expires_at,version FROM public.crm_sessions WHERE expires_at>%s",
                (db.now(),),
            ).fetchall()
    else:
        rows = db.q(
            "SELECT token,user_id,expires_at FROM sessions WHERE expires_at>?",
            (db.now(),),
        )
    for row in rows:
        raw = row.get("digest") or identity.digest(row["token"])
        yield session_key(raw), row


@router.get("/api/manage/sessions")
def sessions(request: Request, u=admin):
    current = session_key(identity.digest(request.cookies[auth.COOKIE]))
    users = {r["id"]: r for r in db.q(identity.USER + " WHERE u.active=1")}
    result = []
    for key, row in active_sessions():
        who = users.get(row["user_id"])
        if who and row.get("version", who["auth_version"]) == who["auth_version"]:
            result.append(
                dict(
                    key=key,
                    name=who["name"],
                    login=who["login"],
                    expires=row["expires_at"],
                    current=key == current,
                )
            )
    return sorted(result, key=lambda r: r["expires"], reverse=True)


@router.delete("/api/manage/sessions/{key}")
def revoke(key: str, request: Request, u=admin):
    if key == session_key(identity.digest(request.cookies[auth.COOKIE])):
        raise HTTPException(400, "Для цього сеансу скористайтеся виходом")
    for identifier, row in active_sessions():
        if identifier == key:
            if sales_store.DSN:
                with identity.connection() as pg:
                    pg.execute(
                        "DELETE FROM public.crm_sessions WHERE digest=%s",
                        (row["digest"],),
                    )
            else:
                identity.logout(row["token"])
            with db.connect() as c:
                audit(c, u["id"], "Завершено сеанс користувача №" + str(row["user_id"]))
            return {"ok": True}
    raise HTTPException(404, "Сеанс уже завершено")
