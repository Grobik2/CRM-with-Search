import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

import re
import secrets

from fastapi import Depends, FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import auth, db, access, identity, sales_store, service_reports
from .bot import TelegramBot
from . import administration, recovery, help_center, monitoring, licensing, project_store as work
from datetime import datetime, timedelta, date
from .config import settings
from .profile_schema import AVATAR_NAME_RE, AVATAR_MAX

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("crm")
# httpx пише в лог повні адреси запитів до Telegram разом із токеном бота — вимикаємо ці рядки
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

STATIC = Path(__file__).parent / "static"
STATUSES = ("new", "in_progress", "done")
PRIORITIES = ("low", "normal", "high")

bot: TelegramBot | None = None


_bot_task = None


async def crm_startup():
    """Ініціалізація бази й запуск Telegram-бота. Викликається з головного застосунку."""
    global bot, _bot_task
    if _bot_task is not None or bot is not None:
        return
    db.init()
    import projects
    projects.init()
    pw = auth.ensure_admin()
    licensing.initialize()
    if pw and not settings.ADMIN_PASSWORD:
        log.warning("CRM: створено адміністратора: логін '%s', пароль '%s'. Змініть пароль після входу",
                    settings.ADMIN_LOGIN, pw)
    if settings.BOT_TOKEN:
        bot = TelegramBot(settings.BOT_TOKEN)
        bot.transfer_fn = do_transfer
        _bot_task = asyncio.create_task(bot.run())
    else:
        log.warning("CRM: CRM_BOT_TOKEN не задано, Telegram-бот вимкнений (веб-CRM працює)")


async def crm_shutdown():
    global bot, _bot_task
    if _bot_task:
        _bot_task.cancel()
        _bot_task = None
    if bot:
        await bot.close()
        bot = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    # працює лише коли CRM запущено окремо: uvicorn crm.main:app
    await crm_startup()
    yield
    await crm_shutdown()


app = FastAPI(title="CVIT CRM", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


app.middleware("http")(licensing.guard)
app.include_router(licensing.router)
app.include_router(administration.router)
app.include_router(recovery.router)
app.include_router(monitoring.router)
app.include_router(help_center.router)
app.include_router(service_reports.router)


def fire(coro):
    """Запустити сповіщення у фоні, не блокуючи відповідь."""
    if coro is not None:
        asyncio.create_task(coro)


# ---------- auth ----------

class LoginIn(BaseModel):
    login: str
    password: str


def _session_cookie(response, user):
    token = auth.create_session(user)
    response.set_cookie(auth.COOKIE, token, httponly=True, samesite="lax",
                        secure=settings.COOKIE_SECURE, max_age=settings.SESSION_DAYS * 86400)


@app.post("/api/login")
def login(data: LoginIn, response: Response):
    u = identity.login_user(data.login)
    if not u or u["role"] not in access.PERMISSIONS or not auth.check_password(data.password, u["password_hash"]):
        raise HTTPException(401, "Невірний логін або пароль")
    _session_cookie(response, u)
    with work.connect() as c:
        administration.audit(c,u["id"],"Вхід у CRM")
    return auth.public_user(u)


@app.post("/api/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(auth.COOKIE)
    if token:
        identity.logout(token)
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


@app.get("/api/company")
def company():
    return administration.public()


MenuItem = Literal[
    "/crm/", "/crm/?view=board", "calendar", "activity", "help", "service", "/crm/service-reports", "/projects?chat", "/clients",
    "/projects", "/search", "/proposal", "/projects?section=orders",
    "/projects?section=warehouse", "/projects?section=finance",
    "/projects?section=dashboard", "/projects?section=manage",
    "/nomenclature", "/portals", "/templates", "/admin", "/crm/manage",
]


Widget = Literal["greeting", "metrics", "tasks", "actions"]
WIDGETS = ("greeting", "metrics", "tasks", "actions")


class Workspace(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    accent: Literal["indigo", "blue", "teal", "berry"] = "indigo"
    compact: bool = False
    admin_menu: Literal["admin", "accounting"] = "admin"
    order: list[MenuItem] = Field(default_factory=list, max_length=32)
    favorites: list[MenuItem] = Field(default_factory=list, max_length=32)
    widgets: list[Widget] = Field(default_factory=lambda: list(WIDGETS), min_length=4, max_length=4)
    widths: dict[Widget, Literal[2, 3, 4, 6]] = Field(default_factory=dict)
    task_rows: Literal[3, 6, 10, 15] = 6
    metrics: bool = True
    greeting: bool = True
    tasks: bool = True
    actions: bool = True

    @field_validator("order", "favorites", mode="before")
    @classmethod
    def remove_retired_items(cls, items):
        # Keep the rest of a saved workspace when its menu includes an old shortcut.
        if isinstance(items, list):
            return [item for item in items if item not in ("/bulk", "/excel")]
        return items

    @model_validator(mode="after")
    def valid_layout(self):
        if set(self.widgets) != set(WIDGETS):
            raise ValueError("Перевірте порядок віджетів")
        if not self.tasks and not self.actions:
            raise ValueError("Залиште задачі або швидкі дії")
        if any(len(keys) != len(set(keys)) for keys in (self.order, self.favorites)):
            raise ValueError("Пункт меню повторюється")
        return self


def workspace_key(u):
    return f"workspace.v1.{u['id']}"


@app.put("/api/me/workspace")
def save_workspace(data: Workspace, account: int, u=Depends(auth.current_user)):
    # A different person might have signed in from another tab.
    if account != u["id"]:
        raise HTTPException(409, "Обліковий запис змінився. Оновіть сторінку.")
    work.kv_set(workspace_key(u), data.model_dump_json())
    return data


@app.get("/api/me")
def me(u=Depends(auth.current_user)):
    try:
        workspace = Workspace.model_validate_json(work.kv_get(workspace_key(u), "{}"))
    except ValueError:
        workspace = Workspace()
    return {**auth.public_user(u), "license": u["license"], "workspace": workspace, "rights":u["rights"], "profile_name":u.get("profile_name"), "menu":u.get("menu","auto"), "permissions": sorted(access.PERMISSIONS[u["role"]]), "bot_enabled": bool(settings.BOT_TOKEN),
            "bot_username": (bot.me.get("username") if bot else None)}


class PasswordIn(BaseModel):
    old_password: str
    new_password: str = Field(min_length=6)


@app.post("/api/me/password")
def change_my_password(data: PasswordIn, response: Response, u=Depends(auth.current_user)):
    if not auth.check_password(data.old_password, u["password_hash"]):
        raise HTTPException(400, "Старий пароль невірний")
    new_hash = auth.hash_password(data.new_password)
    with work.connect() as c:
        changed = c.execute("""UPDATE users SET password_hash=? WHERE id=? AND active=1
            AND EXISTS(SELECT 1 FROM identity_versions WHERE user_id=users.id AND version=?)""",
            (new_hash, u["id"], u["auth_version"])).rowcount
        if not changed:
            raise HTTPException(409, "Обліковий запис змінився")
        updated = dict(c.execute(identity.USER + "WHERE u.id=?", (u["id"],)).fetchone())
        administration.audit(c,u["id"],"Змінено власний пароль")
    _session_cookie(response, updated)
    return {"ok": True}


# ---------- користувачі ----------

@app.get("/api/users")
async def list_users(u=Depends(auth.current_user)):
    rows = work.q("""SELECT u.*, policy.value AS policy,
                   (SELECT dm_chat_id IS NOT NULL FROM tg_users g WHERE g.id=u.tg_user_id) AS bot_started
                   FROM users u LEFT JOIN kv policy ON policy.key='admin.user.'||u.id
                   ORDER BY u.active DESC, u.name""")
    if u["role"] != "admin":
        # співробітнику потрібен лише список людей, щоб передати задачу
        return [{"id": r["id"], "name": r["name"], "active": r["active"], "avatar_url": db.avatar_url(r)}
                for r in rows if r["active"]]
    counts = {r["assignee_id"]:r["n"] for r in work.q("SELECT assignee_id,count(*) n FROM tasks WHERE status!='done' GROUP BY assignee_id")}
    profiles = administration.get("roles", {})
    return [{**auth.public_user(r), "profile_name": administration.profile_name(r, profiles),
             "open_tasks": counts.get(r["id"],0), "bot_started": bool(r["bot_started"])}
            for r in rows]


class UserIn(BaseModel):
    assignment: administration.Assignment | None = None
    login: str = Field(min_length=2)
    name: str = Field(min_length=1)
    password: str = Field(min_length=6)
    role: str = "member"
    tg_username: Optional[str] = None
    tg_user_id: Optional[int] = None


def _norm_username(v: Optional[str]) -> Optional[str]:
    if v is None:
        return None
    v = v.strip().lstrip("@").strip()
    return v or None


def _check_tg_unique(tg_user_id, uid=None):
    if tg_user_id:
        other = work.q1("SELECT id, name FROM users WHERE tg_user_id=? AND id!=?", (tg_user_id, uid or 0))
        if other:
            raise HTTPException(400, f"Цей Telegram уже прив'язаний до: {other['name']}")


def _require_unique_login(c, login, uid=0):
    if any(r["login"].strip().lower() == login.strip().lower()
           for r in c.execute("SELECT login FROM users WHERE id!=?", (uid,))):
        raise HTTPException(400, "Такий логін уже є")


@app.post("/api/users")
def create_user(data: UserIn, admin=Depends(auth.admin_user)):
    if data.role not in access.PERMISSIONS:
        raise HTTPException(400, "Невідома роль")
    if len(data.login.strip()) < 2 or not data.name.strip():
        raise HTTPException(400, "Перевірте логін та ім’я")
    tg_username = _norm_username(data.tg_username)
    tg_user_id = data.tg_user_id
    if not tg_user_id and tg_username:
        seen = work.q1("SELECT id FROM tg_users WHERE lower(username)=?", (tg_username.lower(),))
        tg_user_id = seen["id"] if seen else None
    _check_tg_unique(tg_user_id)
    hashed = auth.hash_password(data.password)
    with work.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        _require_unique_login(c, data.login)
        base_role = data.role
        if data.assignment is not None:
            if base_role == "admin" or not data.assignment.role:
                raise HTTPException(400, "Оберіть посаду працівника")
            profile = administration.require_profile(c, data.assignment.role)
            if profile.get("menu") == "installer":
                base_role = "installer"
        licensing.require_seat(c)
        uid = c.execute("INSERT INTO users(login,name,password_hash,role,tg_username,tg_user_id,created_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (data.login.strip(), data.name.strip(), hashed, base_role,
                         tg_username, tg_user_id, db.now())).lastrowid
        administration.audit(c,admin["id"],"Створено працівника №"+str(uid))
        if data.assignment is not None:
            administration.save_assignment(c, uid, data.assignment, admin, data.name.strip())
    user = work.q1("SELECT * FROM users WHERE id=?", (uid,))
    moved = db.assign_pending_tasks(user)
    return {**auth.public_user(user), "assigned_pending": moved}


class UserPatch(BaseModel):
    login: Optional[str] = None
    name: Optional[str] = None
    role: Optional[str] = None
    password: Optional[str] = Field(default=None, min_length=6)
    tg_username: Optional[str] = None
    tg_user_id: Optional[int] = None
    active: Optional[bool] = None


@app.patch("/api/users/{uid}")
def update_user(uid: int, data: UserPatch, admin=Depends(auth.admin_user)):
    user = work.q1("SELECT * FROM users WHERE id=?", (uid,))
    if not user:
        raise HTTPException(404, "Користувача не знайдено")
    f = data.model_dump(exclude_unset=True)
    sets, params = [], []
    if "login" in f:
        if not f["login"] or len(f["login"].strip()) < 2:
            raise HTTPException(400, "Логін має містити щонайменше 2 символи")
        sets.append("login=?"); params.append(f["login"].strip())
    if "name" in f:
        if not f["name"] or not f["name"].strip():
            raise HTTPException(400, "Вкажіть ім’я працівника")
        sets.append("name=?"); params.append(f["name"].strip())
    if "role" in f:
        if f["role"] not in access.PERMISSIONS:
            raise HTTPException(400, "Невідома роль")
        if uid == admin["id"] and f["role"] != "admin":
            raise HTTPException(400, "Не можна зняти права адміністратора з себе")
        sets.append("role=?"); params.append(f["role"])
    if f.get("password"):
        sets.append("password_hash=?"); params.append(auth.hash_password(f["password"]))
    if "tg_username" in f:
        sets.append("tg_username=?"); params.append(_norm_username(f["tg_username"]))
    if "tg_user_id" in f:
        _check_tg_unique(f["tg_user_id"], uid)
        sets.append("tg_user_id=?"); params.append(f["tg_user_id"] or None)
    if "active" in f:
        if uid == admin["id"] and not f["active"]:
            raise HTTPException(400, "Не можна вимкнути власний акаунт")
        sets.append("active=?"); params.append(1 if f["active"] else 0)
    if sets:
        with work.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            if "login" in f:
                _require_unique_login(c, f["login"], uid)
            if f.get("active"):
                licensing.require_seat(c, uid)
            c.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*params, uid))
            action = "Оновлено дані працівника"
            if "active" in f:
                action = "Активовано працівника" if f["active"] else "Деактивовано працівника"
            elif f.get("password"):
                action = "Змінено пароль працівника"
            administration.audit(c, admin["id"], f"{action} №{uid}")
    user = work.q1("SELECT * FROM users WHERE id=?", (uid,))
    moved = db.assign_pending_tasks(user) if user["active"] else 0
    return {**auth.public_user(user), "assigned_pending": moved}


# ---------- фото користувачів ----------

def _image_ext(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _remove_avatar_file(name: str | None):
    if name and AVATAR_NAME_RE.match(name):
        try:
            (db.avatars_dir() / name).unlink(missing_ok=True)
        except OSError:
            pass


def _check_avatar_rights(u: dict, uid: int) -> dict:
    if uid != u["id"] and not is_admin(u):
        raise HTTPException(403, "Можна змінювати лише своє фото")
    target = work.q1("SELECT * FROM users WHERE id=?", (uid,))
    if not target:
        raise HTTPException(404, "Користувача не знайдено")
    return target


@app.post("/api/users/{uid}/avatar")
async def upload_avatar(uid: int, file: UploadFile = File(...), u=Depends(auth.current_user)):
    target = _check_avatar_rights(u, uid)
    data = await file.read(AVATAR_MAX + 1)
    if len(data) > AVATAR_MAX:
        raise HTTPException(400, "Фото завелике (максимум 2 МБ)")
    ext = _image_ext(data)
    if not ext:
        raise HTTPException(400, "Підтримуються лише фото JPG, PNG або WEBP")
    name = f"u{uid}_{secrets.token_urlsafe(9)}.{ext}"
    with work.connect() as c:
        c.execute("UPDATE users SET avatar=? WHERE id=?", (name, uid))
        c.execute("""INSERT INTO profile_photos(user_id,name,data) VALUES(?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET name=excluded.name,data=excluded.data""",(uid,name,data))
    if not sales_store.DSN:
        _remove_avatar_file(target.get("avatar"))
    return {"avatar_url": db.avatar_url({"avatar": name})}


@app.delete("/api/users/{uid}/avatar")
async def delete_avatar(uid: int, u=Depends(auth.current_user)):
    target = _check_avatar_rights(u, uid)
    with work.connect() as c:
        c.execute("UPDATE users SET avatar=NULL WHERE id=?", (uid,))
        c.execute("DELETE FROM profile_photos WHERE user_id=?", (uid,))
    if not sales_store.DSN:
        _remove_avatar_file(target.get("avatar"))
    return {"ok": True}


@app.get("/api/avatars/{name}")
async def get_avatar(name: str, u=Depends(auth.current_user)):
    if not AVATAR_NAME_RE.match(name):
        raise HTTPException(404, "Не знайдено")
    photo = work.q1("SELECT data FROM profile_photos WHERE name=?", (name,))
    if not photo:
        raise HTTPException(404, "Не знайдено")
    mime={"jpg":"image/jpeg","png":"image/png","webp":"image/webp"}[name.rsplit(".",1)[1]]
    return Response(content=photo["data"],media_type=mime,
                    headers={"Cache-Control":"private, max-age=31536000, immutable"})


@app.get("/api/tg-users")
async def list_tg_users(admin=Depends(auth.admin_user)):
    return work.q("""SELECT g.*, u.id AS crm_user_id, u.name AS crm_user_name
                   FROM tg_users g LEFT JOIN users u ON u.tg_user_id=g.id
                   ORDER BY g.last_seen DESC""")


# ---------- задачі ----------

def is_admin(u: dict) -> bool:
    return access.can(u, "administer")


def can_access(u: dict, t: dict) -> bool:
    """Співробітник бачить і змінює лише задачі, де він виконавець або автор."""
    return is_admin(u) or t["assignee_id"] == u["id"] or t["author_id"] == u["id"]


def load_task_for(u: dict, tid: int) -> dict:
    t = db.get_task(tid)
    if not t or not can_access(u, t):
        raise HTTPException(404, "Задачу не знайдено")
    return t


@app.get("/api/tasks")
async def list_tasks(assignee: str = "me", status: str = "", q: str = "", done_days: int = 14,
                     u=Depends(auth.current_user)):
    where, params = [], []
    if not is_admin(u):
        # співробітник: лише свої задачі (призначені йому або створені ним)
        if assignee == "created":
            where.append("t.author_id=?"); params.append(u["id"])
        elif assignee == "mine_all":
            where.append("(t.assignee_id=? OR t.author_id=?)"); params += [u["id"], u["id"]]
        else:
            where.append("t.assignee_id=?"); params.append(u["id"])
    elif assignee == "me":
        where.append("t.assignee_id=?"); params.append(u["id"])
    elif assignee == "none":
        where.append("t.assignee_id IS NULL")
    elif assignee == "created":
        where.append("t.author_id=?"); params.append(u["id"])
    elif assignee.isdigit():
        where.append("t.assignee_id=?"); params.append(int(assignee))
    if status in STATUSES:
        where.append("t.status=?"); params.append(status)
    if q.strip():
        like = f"%{q.strip()}%"
        where.append("(t.title LIKE ? OR t.description LIKE ? OR CAST(t.id AS TEXT)=?)")
        params += [like, like, q.strip().lstrip("#")]
    # виконані показуємо лише за останні N днів, щоб дошка не розросталась
    where.append("(t.status!='done' OR t.done_at >= ?)")
    params.append((datetime.now()-timedelta(days=min(max(done_days,1),365000))).isoformat(sep=" ",timespec="seconds"))
    sql = db.TASK_SELECT + (" WHERE " + " AND ".join(where) if where else "")
    sql += """ ORDER BY CASE t.priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,
               COALESCE(t.due_date,'9999-12-31'), t.id DESC"""
    rows = work.q(sql, params)
    for row in rows:
        row["can_delete"] = access.can_delete_task(u, row)
    return rows


@app.get("/api/tasks/counts")
async def task_counts(u=Depends(auth.current_user)):
    r = work.q1("""SELECT
        SUM(CASE WHEN assignee_id=? AND status!='done' THEN 1 ELSE 0 END) AS mine,
        SUM(CASE WHEN assignee_id IS NULL AND status!='done' THEN 1 ELSE 0 END) AS unassigned,
        SUM(CASE WHEN assignee_id=? AND status!='done' AND due_date < ? THEN 1 ELSE 0 END) AS overdue
        FROM tasks""", (u["id"], u["id"],date.today().isoformat()))
    out = {k: (v or 0) for k, v in r.items()}
    if not is_admin(u):
        out["unassigned"] = 0
    return out


class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: Optional[str] = None
    assignee_id: Optional[int] = None
    priority: str = "normal"
    due_date: Optional[str] = None
    status: str = "new"


def active_user(uid: int) -> dict:
    t = work.q1("SELECT * FROM users WHERE id=? AND active=1", (uid,))
    if not t:
        raise HTTPException(400, "Такого активного співробітника немає")
    return t


@app.post("/api/tasks")
async def create_task(data: TaskIn, u=Depends(auth.current_user)):
    access.require_action(u, "task_create")
    if data.assignee_id and data.assignee_id != u["id"]:
        access.require_action(u, "task_assign")
    if data.priority not in PRIORITIES or data.status not in STATUSES:
        raise HTTPException(400, "Невірний статус або пріоритет")
    assignee_id = data.assignee_id
    if assignee_id:
        active_user(assignee_id)
    elif not is_admin(u):
        assignee_id = u["id"]  # співробітник без вибору — задача собі
    tid = db.create_task(title=data.title.strip(), description=(data.description or "").strip() or None,
                         assignee_id=assignee_id, priority=data.priority, status=data.status,
                         due_date=data.due_date or None, author_id=u["id"], author_name=u["name"],
                         source="web", done_at=db.now() if data.status == "done" else None)
    task = db.get_task(tid)
    task["can_delete"] = access.can_delete_task(u, task)
    if bot and task["assignee_id"] and task["assignee_id"] != u["id"]:
        fire(bot.notify_assigned(task, u["name"]))
    return task


@app.get("/api/tasks/{tid}")
async def get_task(tid: int, u=Depends(auth.current_user)):
    task = load_task_for(u, tid)
    task["comments"] = work.q("SELECT * FROM comments WHERE task_id=? ORDER BY id", (tid,))
    task["can_delete"] = access.can_delete_task(u, task)
    return task


def add_system_comment(tid: int, actor: dict, text: str):
    work.ex("INSERT INTO comments(task_id,user_id,author_name,text,created_at) VALUES(?,?,?,?,?)",
          (tid, None, actor["name"], text, db.now()))


def do_transfer(task: dict, to_user: dict, actor: dict, reason: str = "") -> dict:
    """Передати задачу іншій людині: запис в історії + сповіщення в Telegram."""
    old_name = task["assignee_name"] or task.get("pending_label") or "—"
    text = f"🔁 Передано: {old_name} → {to_user['name']}"
    if reason:
        text += f"\nПричина: {reason}"
    with work.connect() as c:
        changed=c.execute("""UPDATE tasks SET assignee_id=?, pending_tg_key=NULL, pending_label=NULL, updated_at=?
            WHERE id=? AND coalesce(assignee_id,-1)=?""",
            (to_user["id"], db.now(), task["id"], task["assignee_id"] or -1)).rowcount
        if not changed:
            raise HTTPException(409,"Виконавець змінився. Оновіть задачу.")
        c.execute("INSERT INTO comments(task_id,user_id,author_name,text,created_at) VALUES(?,?,?,?,?)",
                  (task["id"],None,actor["name"],text,db.now()))
        if task["status"] != "done":
            db.notify_assignment(c, to_user["id"], task["id"])
    new = db.get_task(task["id"])
    if bot:
        fire(bot.notify_transfer(new, old_assignee_id=task["assignee_id"], old_name=old_name,
                                 actor=actor, reason=reason))
    return new


class TaskPatch(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    assignee_id: Optional[int] = None
    priority: Optional[str] = None
    due_date: Optional[str] = None
    status: Optional[str] = None


@app.patch("/api/tasks/{tid}")
async def update_task(tid: int, data: TaskPatch, u=Depends(auth.current_user)):
    old = load_task_for(u, tid)
    f = data.model_dump(exclude_unset=True)
    if "status" in f and f["status"] not in STATUSES:
        raise HTTPException(400, "Невірний статус")
    if "priority" in f and f["priority"] not in PRIORITIES:
        raise HTTPException(400, "Невірний пріоритет")
    if "title" in f and not (f["title"] or "").strip():
        raise HTTPException(400, "Назва не може бути порожньою")

    new_assignee = f.pop("assignee_id", old["assignee_id"])
    if new_assignee != old["assignee_id"]:
        access.require_action(u, "task_assign")
        if new_assignee is None:
            if not is_admin(u):
                raise HTTPException(400, "Оберіть, кому передати задачу")
        else:
            active_user(new_assignee)

    sets, params = [], []
    for k in ("title", "description", "priority", "due_date", "status"):
        if k in f:
            v = f[k]
            if isinstance(v, str):
                v = v.strip() or None
            sets.append(f"{k}=?"); params.append(v)
    if "status" in f and f["status"] != old["status"]:
        sets.append("done_at=?"); params.append(db.now() if f["status"] == "done" else None)
    if sets:
        sets.append("updated_at=?"); params.append(db.now())
        work.ex(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", (*params, tid))
    task = db.get_task(tid)

    if task["status"] != old["status"]:
        names = {"new": "Нова", "in_progress": "В роботі", "done": "Виконано"}
        add_system_comment(tid, u, f"⚙️ статус: {names[old['status']]} → {names[task['status']]}")
        if bot and task["status"] == "done":
            fire(bot.notify_done(task, u["name"]))

    if new_assignee != old["assignee_id"]:
        if new_assignee is None:
            work.ex("UPDATE tasks SET assignee_id=NULL, updated_at=? WHERE id=?", (db.now(), tid))
            add_system_comment(tid, u, f"⚙️ виконавця знято ({old['assignee_name'] or '—'})")
            task = db.get_task(tid)
        else:
            task = do_transfer(task, active_user(new_assignee), u)

    task["can_delete"] = access.can_delete_task(u, task)
    task["accessible"] = can_access(u, task)
    return task


class TransferIn(BaseModel):
    task_ids: list[int] = Field(min_length=1, max_length=500)
    to_user_id: int
    reason: Optional[str] = Field(default=None, max_length=1000)


@app.post("/api/tasks/transfer")
async def transfer_tasks(data: TransferIn, u=Depends(auth.current_user)):
    """Передати одну або кілька задач іншому співробітнику (наприклад, коли не виходиш на роботу)."""
    access.require_action(u, "task_assign")
    to_user = active_user(data.to_user_id)
    reason = (data.reason or "").strip()
    done, skipped = [], []
    for tid in dict.fromkeys(data.task_ids):
        t = db.get_task(tid)
        if not t or not can_access(u, t):
            skipped.append({"id": tid, "why": "немає доступу"})
        elif t["assignee_id"] == to_user["id"]:
            skipped.append({"id": tid, "why": "вже в цієї людини"})
        else:
            do_transfer(t, to_user, u, reason)
            done.append(tid)
    return {"transferred": done, "skipped": skipped, "to": to_user["name"]}


@app.delete("/api/tasks/{tid}")
def delete_task(tid: int, u=Depends(auth.current_user)):
    with work.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT author_id,assignee_id FROM tasks WHERE id=?", (tid,)).fetchone()
        if not row or not can_access(u, row):
            raise HTTPException(404, "Задачу не знайдено")
        if not access.can_delete_task(u, row):
            raise HTTPException(403, "Можна видалити лише створену й призначену собі задачу")
        # Repeat the ownership check at deletion in case of a concurrent transfer.
        condition = "" if is_admin(u) else " AND author_id=? AND assignee_id=?"
        args = (tid,) if is_admin(u) else (tid, u["id"], u["id"])
        if c.execute("DELETE FROM tasks WHERE id=?" + condition, args).rowcount != 1:
            raise HTTPException(409, "Задача змінилася. Оновіть список")
        c.execute("DELETE FROM alerts WHERE token LIKE ? OR token LIKE ?",
                  (f"assigned:{tid}:%", f"task:{tid}:%"))
    return {"ok": True}


class CommentIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@app.post("/api/tasks/{tid}/comments")
async def add_comment(tid: int, data: CommentIn, u=Depends(auth.current_user)):
    task = load_task_for(u, tid)
    with work.connect() as c:
        cid = c.execute("INSERT INTO comments(task_id,user_id,author_name,text,created_at) VALUES(?,?,?,?,?)",
                (tid, u["id"], u["name"], data.text.strip(), db.now())).lastrowid
        c.execute("UPDATE tasks SET updated_at=? WHERE id=?", (db.now(), tid))
    if bot:
        fire(bot.notify_comment(task, u["name"], data.text.strip(), u["id"]))
    return work.q1("SELECT * FROM comments WHERE id=?", (cid,))


# ---------- фронтенд ----------

@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
