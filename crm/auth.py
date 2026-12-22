import hashlib
import json
import hmac
import secrets
from datetime import datetime, timedelta

from fastapi import HTTPException, Request

from . import db, identity, access, project_store as work
from .config import settings
from .instance import cookie_name

COOKIE = cookie_name()
ITER = 200_000


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), ITER).hex()
    return f"pbkdf2${ITER}${salt}${h}"


def check_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, h = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(it)).hex()
        return hmac.compare_digest(calc, h)
    except Exception:
        return False


def create_session(user: dict) -> str:
    token = secrets.token_urlsafe(32)
    exp = (datetime.now() + timedelta(days=settings.SESSION_DAYS)).isoformat(sep=" ", timespec="seconds")
    if not identity.issue(token,user,exp):
        raise HTTPException(401, "Обліковий запис змінився, увійдіть ще раз")
    return token


def current_user(request: Request) -> dict:
    if isinstance(request, Request):
        verified = getattr(request.state, "crm_user", None)
        if verified is not None:
            return verified
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Потрібно увійти")
    u = identity.resolve(token)
    if not u or not access.can(u, "view_projects"):
        raise HTTPException(401, "Сесія завершилась")
    from .administration import Rights, assigned_profile, get
    rights = Rights().model_dump()
    if u["role"] != "admin":
        if "assignment_json" in u:
            assignment = json.loads(u.pop("assignment_json") or "{}")
            profiles = json.loads(u.pop("profiles_json") or "{}")
        else:
            assignment = get("user." + str(u["id"]), {})
            profiles = get("roles", {}) if assignment.get("role") else {}
        role = assigned_profile(profiles, assignment.get("role"))
        for key in rights:
            rights[key] = role.get(key, True) and assignment.get("restrict", {}).get(key, True)
        if role.get("menu") == "installer" or not rights["costs"]:
            u["role"] = "installer"
        if u["role"] == "installer":
            rights.update(costs=False, customers=False, project_create=False, project_edit=False,
                          project_archive=False, order_create=False, order_edit=False,
                          receive=False, stock_edit=False)
        u["profile_name"] = role.get("name")
        u["menu"] = role.get("menu", "auto")
    from . import licensing
    info = getattr(getattr(request, "state", None), "license", None) or licensing.status()
    rights["chat"] = rights["chat"] and "chat" in info["modules"]
    u["license"] = info
    u["rights"] = rights
    return u


def user_from_request(request: Request) -> dict | None:
    try:
        return current_user(request)
    except HTTPException:
        return None


def admin_user(request: Request) -> dict:
    u = current_user(request)
    if not access.can(u, "administer"):
        raise HTTPException(403, "Лише для адміністратора")
    return u


def public_user(u: dict) -> dict:
    out = {k: u.get(k) for k in ("id", "login", "name", "role", "tg_user_id", "tg_username", "active")}
    out["avatar_url"] = db.avatar_url(u)
    return out


def ensure_admin():
    """Створити першого адміністратора, якщо в базі ще нікого немає."""
    if work.q1("SELECT id FROM users LIMIT 1"):
        return None
    pw = settings.ADMIN_PASSWORD or secrets.token_urlsafe(9)
    work.ex("INSERT INTO users(login,name,password_hash,role,created_at) VALUES(?,?,?,?,?)",
          (settings.ADMIN_LOGIN, "Адміністратор", hash_password(pw), "admin", db.now()))
    return pw
