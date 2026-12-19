"""PostgreSQL login directory and sessions. Local user changes invalidate old sessions."""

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
            sync(pg)
        # Old SQLite cookies are never imported into PostgreSQL.
        db.ex("DELETE FROM sessions")


def sync(pg):
    pg.execute("SELECT pg_advisory_xact_lock(27340103)")
    rows = db.q(USER)
    ids = [r["id"] for r in rows]
    pg.execute(
        "DELETE FROM public.crm_identities WHERE NOT (id=ANY(%s::bigint[]))", (ids,)
    )
    with pg.cursor() as cur:
        cur.executemany(
            """INSERT INTO public.crm_identities AS a
             (id,login,password_hash,role,active,version) VALUES(%s,%s,%s,%s,%s,%s)
             ON CONFLICT(id) DO UPDATE SET login=excluded.login,password_hash=excluded.password_hash,
             role=excluded.role,active=excluded.active,version=excluded.version
             WHERE a.version<>excluded.version""",
            [
                (
                    r["id"],
                    r["login"].strip().lower(),
                    r["password_hash"],
                    r["role"],
                    bool(r["active"]),
                    r["auth_version"],
                )
                for r in rows
            ],
        )
    pg.execute(
        """DELETE FROM public.crm_sessions s USING public.crm_identities a
        WHERE s.user_id=a.id AND (s.version<>a.version OR NOT a.active OR s.expires_at<=%s)""",
        (db.now(),),
    )


def refresh():
    if sales_store.DSN:
        with connection() as pg:
            sync(pg)


def login_user(login):
    key = login.strip().lower()
    with db.connect() as c:
        c.create_function("login_key", 1, lambda value: value.strip().lower())
        row = c.execute(
            USER + "WHERE login_key(u.login)=? AND u.active=1", (key,)
        ).fetchone()
    if not row:
        return None
    if not sales_store.DSN:
        return dict(row)
    with connection() as pg:
        sql = """SELECT password_hash FROM public.crm_identities
             WHERE login=%s AND active AND id=%s AND version=%s"""
        args = (key, row["id"], row["auth_version"])
        record = pg.execute(sql, args).fetchone()
        if not record:
            sync(pg)
            record = pg.execute(sql, args).fetchone()
    if record:
        user = dict(row)
        user["password_hash"] = record["password_hash"]
        return user


def local_user(uid, version):
    return db.q1(USER + "WHERE u.id=? AND v.version=? AND u.active=1", (uid, version))


def issue(token, u, expires):
    uid, version = u["id"], u["auth_version"]
    if sales_store.DSN:
        with connection() as pg:
            pg.execute(
                "DELETE FROM public.crm_sessions WHERE expires_at<=%s", (db.now(),)
            )
            if not local_user(uid, version):
                return False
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
            USER + """ JOIN sessions s ON s.user_id=u.id
             WHERE s.token=? AND s.expires_at>? AND u.active=1""",
            (token, db.now()),
        )
    with connection() as pg:
        row = pg.execute(
            """SELECT a.id,a.version FROM public.crm_sessions s
            JOIN public.crm_identities a ON a.id=s.user_id AND a.version=s.version
            WHERE s.digest=%s AND s.expires_at>%s AND a.active""",
            (digest(token), db.now()),
        ).fetchone()
    if row:
        return local_user(row["id"], row["version"])


def logout(token):
    if not sales_store.DSN:
        db.ex("DELETE FROM sessions WHERE token=?", (token,))
    else:
        with connection() as pg:
            pg.execute(
                "DELETE FROM public.crm_sessions WHERE digest=%s", (digest(token),)
            )
