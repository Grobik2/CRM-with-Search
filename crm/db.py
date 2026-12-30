import os
import sqlite3
import secrets
from contextlib import contextmanager
from datetime import datetime

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    login         TEXT UNIQUE NOT NULL,
    name          TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'member',      -- admin | member
    tg_user_id    INTEGER UNIQUE,
    tg_username   TEXT,
    avatar        TEXT,                                -- файл фото в data/avatars
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_photos (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    name TEXT UNIQUE NOT NULL, data BLOB NOT NULL
);
-- Усі Telegram-акаунти, яких бот бачив у групі (для прив'язки до користувачів CRM)
CREATE TABLE IF NOT EXISTS tg_users (
    id          INTEGER PRIMARY KEY,                 -- telegram user id
    username    TEXT,
    first_name  TEXT,
    last_name   TEXT,
    dm_chat_id  INTEGER,                             -- є, якщо людина написала боту /start
    last_seen   TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
    id             INTEGER PRIMARY KEY,
    title          TEXT NOT NULL,
    description    TEXT,
    status         TEXT NOT NULL DEFAULT 'new',     -- new | in_progress | done
    priority       TEXT NOT NULL DEFAULT 'normal',  -- low | normal | high
    assignee_id    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    pending_tg_key TEXT,                            -- 'id:123' або 'u:username', якщо людину ще не прив'язано
    pending_label  TEXT,
    author_id      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    author_name    TEXT,
    source         TEXT NOT NULL DEFAULT 'web',     -- web | telegram
    tg_chat_id     INTEGER,
    tg_chat_title  TEXT,
    tg_message_id  INTEGER,
    tg_link        TEXT,
    due_date       TEXT,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    done_at        TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_assignee ON tasks(assignee_id, status);
CREATE INDEX IF NOT EXISTS idx_tasks_pending ON tasks(pending_tg_key);

CREATE TABLE IF NOT EXISTS comments (
    id          INTEGER PRIMARY KEY,
    task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    user_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    author_name TEXT,
    text        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts(
 id INTEGER PRIMARY KEY, recipient INTEGER, stamp TEXT, msg TEXT, token TEXT, seen INTEGER DEFAULT 0,
 UNIQUE(recipient,token));
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""


def now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


@contextmanager
def connect():
    c = sqlite3.connect(settings.DB_PATH, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init():
    d = os.path.dirname(settings.DB_PATH)
    if d:
        os.makedirs(d, exist_ok=True)
    with connect() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        cols = [r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()]
        if "avatar" not in cols:
            c.execute("ALTER TABLE users ADD COLUMN avatar TEXT")
        from .profile_schema import import_files
        import_files(c, avatars_dir())
    avatars_dir().mkdir(parents=True, exist_ok=True)


def avatars_dir():
    from pathlib import Path
    return Path(settings.DB_PATH).resolve().parent / "avatars"


def avatar_url(u: dict) -> str | None:
    return f"api/avatars/{u['avatar']}" if u.get("avatar") else None


def q(sql: str, params=()) -> list[dict]:
    with connect() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def q1(sql: str, params=()) -> dict | None:
    with connect() as c:
        r = c.execute(sql, params).fetchone()
        return dict(r) if r else None


def ex(sql: str, params=()) -> int:
    with connect() as c:
        cur = c.execute(sql, params)
        return cur.lastrowid


def kv_get(key: str, default=None):
    r = q1("SELECT value FROM kv WHERE key=?", (key,))
    return r["value"] if r else default


def kv_set(key: str, value):
    ex("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
       (key, str(value)))


# ---------- задачі ----------

TASK_SELECT = """
SELECT t.*, a.name AS assignee_name, a.tg_username AS assignee_tg
FROM tasks t LEFT JOIN users a ON a.id = t.assignee_id
"""


def get_task(task_id: int) -> dict | None:
    from . import project_store
    return project_store.q1(TASK_SELECT + " WHERE t.id=?", (task_id,))


def notify_assignment(c, uid, tid):
    c.execute(
        "INSERT INTO alerts(recipient,stamp,msg,token) VALUES(?,?,?,?)",
        (uid, now(), f"Призначено задачу №{tid}", f"assigned:{tid}:{secrets.token_hex(8)}"),
    )


def create_task(**f) -> int:
    ts = now()
    f.setdefault("created_at", ts)
    f.setdefault("updated_at", ts)
    cols = ", ".join(f.keys())
    marks = ", ".join("?" for _ in f)
    from . import project_store
    with project_store.connect() as c:
        tid = c.execute(f"INSERT INTO tasks ({cols}) VALUES ({marks})", tuple(f.values())).lastrowid
        if f.get("assignee_id") and f.get("status") != "done":
            notify_assignment(c, f["assignee_id"], tid)
        return tid


def assign_pending_tasks(user: dict) -> int:
    """Коли користувачу CRM прив'язали Telegram — забрати задачі, що на нього чекали."""
    keys = []
    if user.get("tg_user_id"):
        keys.append(f"id:{user['tg_user_id']}")
    if user.get("tg_username"):
        keys.append(f"u:{user['tg_username'].lower()}")
    if not keys:
        return 0
    marks = ",".join("?" for _ in keys)
    from . import project_store
    with project_store.connect() as c:
        cur = c.execute(
            f"UPDATE tasks SET assignee_id=?, pending_tg_key=NULL, pending_label=NULL, updated_at=? "
            f"WHERE assignee_id IS NULL AND pending_tg_key IN ({marks}) RETURNING id,status",
            (user["id"], now(), *keys))
        rows = cur.fetchall()
        for row in rows:
            if row["status"] != "done":
                notify_assignment(c, user["id"], row["id"])
        return len(rows)
