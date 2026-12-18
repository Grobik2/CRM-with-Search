import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from fastapi import HTTPException, Request

from . import db
from .config import settings

COOKIE = "crm_session"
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


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    exp = (datetime.now() + timedelta(days=settings.SESSION_DAYS)).isoformat(sep=" ", timespec="seconds")
    db.ex("INSERT INTO sessions(token,user_id,expires_at) VALUES(?,?,?)", (token, user_id, exp))
    db.ex("DELETE FROM sessions WHERE expires_at < ?", (db.now(),))
    return token


def current_user(request: Request) -> dict:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Потрібно увійти")
    u = db.q1(
        "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.token=? AND s.expires_at > ? AND u.active=1",
        (token, db.now()))
    if not u:
        raise HTTPException(401, "Сесія завершилась")
    return u


def user_from_request(request: Request) -> dict | None:
    try:
        return current_user(request)
    except HTTPException:
        return None


def admin_user(request: Request) -> dict:
    u = current_user(request)
    if u["role"] != "admin":
        raise HTTPException(403, "Лише для адміністратора")
    return u


def public_user(u: dict) -> dict:
    out = {k: u.get(k) for k in ("id", "login", "name", "role", "tg_user_id", "tg_username", "active")}
    out["avatar_url"] = db.avatar_url(u)
    return out


def ensure_admin():
    """Створити першого адміністратора, якщо в базі ще нікого немає."""
    if db.q1("SELECT id FROM users LIMIT 1"):
        return None
    pw = settings.ADMIN_PASSWORD or secrets.token_urlsafe(9)
    db.ex("INSERT INTO users(login,name,password_hash,role,created_at) VALUES(?,?,?,?,?)",
          (settings.ADMIN_LOGIN, "Адміністратор", hash_password(pw), "admin", db.now()))
    return pw
