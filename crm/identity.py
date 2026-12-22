"""Login and session validation against the active account store."""

import hashlib
from contextlib import contextmanager

from . import db, sales_store

LOCAL = """
CREATE TABLE IF NOT EXISTS admin_history(id INTEGER PRIMARY KEY, actor INTEGER, action TEXT, stamp TEXT);
CREATE TABLE IF NOT EXISTS identity_versions(
 user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 version TEXT NOT NULL);
INSERT OR IGNORE INTO identity_versions SELECT id,hex(randomblob(16)) FROM users;
CREATE TRIGGER IF NOT EXISTS identity_insert AFTER INSERT ON users BEGIN
 INSERT INTO identity_versions VALUES(new.id,hex(randomblob(16)));
END;
CREATE TRIGGER IF NOT EXISTS identity_update AFTER UPDATE OF password_hash,active,role,login ON users
WHEN new.password_hash IS NOT old.password_hash OR new.active IS NOT old.active
 OR new.role IS NOT old.role OR new.login IS NOT old.login BEGIN
 UPDATE identity_versions SET version=hex(randomblob(16)) WHERE user_id=new.id;
 DELETE FROM sessions WHERE user_id=new.id;
END;
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS public.crm_identities(
 id bigint PRIMARY KEY, login text UNIQUE NOT NULL, password_hash text NOT NULL,
 role text NOT NULL, active boolean NOT NULL, version text NOT NULL);
CREATE TABLE IF NOT EXISTS public.crm_sessions(
 digest bytea PRIMARY KEY, user_id bigint NOT NULL REFERENCES public.crm_identities ON DELETE CASCADE,
 version text NOT NULL, expires_at text NOT NULL);
CREATE INDEX IF NOT EXISTS crm_session_expiry ON public.crm_sessions(expires_at);
CREATE INDEX IF NOT EXISTS crm_session_user ON public.crm_sessions(user_id);
"""
USER = """SELECT u.*,v.version AS auth_version FROM users u
 JOIN identity_versions v ON v.user_id=u.id """


def digest(token):
    return hashlib.sha256(token.encode()).digest()


@contextmanager
def connection():
    with sales_store.connect() as pg:
        target = pg.execute(
            "SELECT deployment FROM public.crm_migrations WHERE version=1"
        ).fetchone()
        binding = db.kv_get(sales_store.KEY)
        if (
            not binding
            or not target
            or target["deployment"] != binding
            or not binding.startswith(sales_store.COMPANY + "/")
        ):
            raise RuntimeError("Identity deployment mismatch")
        yield pg


def init():
    with db.connect() as c:
        c.executescript(LOCAL)
    if sales_store.DSN:
        with connection() as pg:
            pg.execute("SELECT pg_advisory_xact_lock(27340103)")
            pg.execute(SCHEMA)
        # Old SQLite cookies are never imported into PostgreSQL.
        db.ex("DELETE FROM sessions")


def login_user(login):
    key = login.strip().lower()
    if sales_store.DSN:
        with connection() as pg:
            if not key.isascii():
                # The PostgreSQL cluster may use the C locale without Ukrainian case mapping.
                matches = [
                    r["id"]
                    for r in pg.execute(
                        "SELECT id,login FROM crm_work_v1.users WHERE active=1"
                    )
                    if r["login"].strip().lower() == key
                ]
                if len(matches) != 1:
                    return None
                return pg.execute(
                    """SELECT u.*,a.version AS auth_version FROM crm_work_v1.users u
                    JOIN public.crm_identities a ON u.id=a.id WHERE u.id=%s AND u.active=1 AND a.active""",
                    (matches[0],),
                ).fetchone()
            return pg.execute(
                """SELECT u.*,a.version AS auth_version
                FROM crm_work_v1.users u JOIN public.crm_identities a ON u.id=a.id
                WHERE a.login=%s AND a.active AND u.active=1""",
                (key,),
            ).fetchone()
    with db.connect() as c:
        c.create_function("login_key", 1, lambda value: value.strip().lower())
        row = c.execute(
            USER + "WHERE login_key(u.login)=? AND u.active=1", (key,)
        ).fetchone()
        return dict(row) if row else None


def issue(token, u, expires):
    uid, version = u["id"], u["auth_version"]
    if sales_store.DSN:
        with connection() as pg:
            pg.execute(
                "DELETE FROM public.crm_sessions WHERE expires_at<=%s", (db.now(),)
            )
            return (
                pg.execute(
                    """INSERT INTO public.crm_sessions(digest,user_id,version,expires_at)
              SELECT %s,id,version,%s FROM public.crm_identities WHERE id=%s AND version=%s AND active""",
                    (digest(token), expires, uid, version),
                ).rowcount
                == 1
            )
    with db.connect() as c:
        c.execute("DELETE FROM sessions WHERE expires_at<=?", (db.now(),))
        return (
            c.execute(
                """INSERT INTO sessions(token,user_id,expires_at)
           SELECT ?,u.id,? FROM users u JOIN identity_versions v ON v.user_id=u.id
           WHERE u.id=? AND v.version=? AND u.active=1""",
                (token, expires, uid, version),
            ).rowcount
            == 1
        )


def resolve(token):
    if not sales_store.DSN:
        return db.q1(
            """SELECT u.*,v.version AS auth_version,assignment.value AS assignment_json,
                       profiles.value AS profiles_json
               FROM sessions s JOIN users u ON u.id=s.user_id
               JOIN identity_versions v ON v.user_id=u.id
               LEFT JOIN kv assignment ON assignment.key='admin.user.'||u.id
               LEFT JOIN kv profiles ON profiles.key='admin.roles' AND assignment.value IS NOT NULL
               WHERE s.token=? AND s.expires_at>? AND u.active=1""",
            (token, db.now()),
        )
    with connection() as pg:
        row = pg.execute(
            """SELECT u.*,a.version AS auth_version,assignment.value AS assignment_json,
                   profiles.value AS profiles_json FROM public.crm_sessions s
            JOIN crm_work_v1.users u ON u.id=s.user_id AND u.active=1
            JOIN public.crm_identities a ON a.id=s.user_id AND a.version=s.version
            LEFT JOIN crm_work_v1.kv assignment ON assignment.key='admin.user.'||u.id
            LEFT JOIN crm_work_v1.kv profiles ON profiles.key='admin.roles' AND assignment.value IS NOT NULL
            WHERE s.digest=%s AND s.expires_at>%s AND a.active""",
            (digest(token), db.now()),
        ).fetchone()
    return row


def logout(token):
    if not sales_store.DSN:
        db.ex("DELETE FROM sessions WHERE token=?", (token,))
    else:
        with connection() as pg:
            pg.execute(
                "DELETE FROM public.crm_sessions WHERE digest=%s", (digest(token),)
            )
