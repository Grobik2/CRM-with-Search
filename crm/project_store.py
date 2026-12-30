"""Project, purchasing, warehouse and chat transactions for one deployment."""

import re
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace

from . import db, sales_store, profile_schema, warehouse, finance, flow_schema
from .core_schema import DDL
from .migrate_core import copy_table

SCHEMA = "crm_work_v1"
KEY = "commercial.work.v1"
TASK_KEY = "commercial.tasks.v1"
CHAT_DDL = "CREATE TABLE chat_links(mid BIGINT PRIMARY KEY, reply BIGINT, mentions TEXT NOT NULL)"
TASK_TABLES = ("tasks", "comments")
TASK_DDL = (
    DDL[
        DDL.index("CREATE TABLE tasks") : DDL.index("CREATE TABLE receiving_drafts")
    ].replace("REFERENCES users(id)", "REFERENCES public.crm_identities(id)")
    + """
CREATE INDEX tasks_assignee ON tasks(assignee_id,status);
CREATE INDEX tasks_pending ON tasks(pending_tg_key);
CREATE INDEX comments_task ON comments(task_id,id);
"""
)
LOCK = 27340104
now = db.now
WORK_DDL = DDL[
    DDL.index("CREATE TABLE receiving_drafts") : DDL.index("CREATE TABLE onec_partners")
]
TABLES = re.findall(r"CREATE TABLE (\w+)", WORK_DDL)
INDEXES = (
    DDL[
        DDL.index("CREATE INDEX jobs_customer") : DDL.index(
            "CREATE INDEX tasks_assignee"
        )
    ]
    + """
CREATE INDEX assets_oid ON assets(oid);
CREATE INDEX orders_job ON supplier_orders(job);
CREATE INDEX jobs_modified ON jobs(modified,id);
CREATE INDEX alerts_user ON alerts(recipient,id);
CREATE INDEX docs_job ON docs(job,id);
CREATE INDEX movements_asset ON movements(asset,id);
CREATE INDEX messages_count ON messages(room,id,author);
"""
)


def init():
    if not sales_store.DSN:
        return
    with db.connect() as src, sales_store.connect() as pg:
        src.execute("BEGIN IMMEDIATE")
        binding = src.execute(
            "SELECT value FROM kv WHERE key=?", (sales_store.KEY,)
        ).fetchone()[0]
        pg.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        if (
            pg.execute("SELECT to_regnamespace('crm_work_v1') AS schema").fetchone()[
                "schema"
            ]
            is None
        ):
            if src.execute("SELECT 1 FROM kv WHERE key=?", (KEY,)).fetchone():
                raise RuntimeError("Restore missing project schema from backup")
            pg.execute("CREATE SCHEMA crm_work_v1")
            pg.execute("SET LOCAL search_path TO crm_work_v1")
            pg.execute(WORK_DDL + INDEXES)
            for table in TABLES:
                copy_table(pg, src, table, SCHEMA)
            pg.execute("CREATE TABLE installation(deployment text PRIMARY KEY)")
            pg.execute("INSERT INTO installation VALUES(%s)", (binding,))
        check(pg, binding)
        for table in TABLES:
            pg.execute(f"SELECT 1 FROM crm_work_v1.{table} LIMIT 0")
        pg.execute("SET LOCAL search_path TO crm_work_v1")
        profile_schema.migrate(pg, src, binding)
        warehouse.migrate(pg, src)
        flow_schema.migrate(pg, src)
        pg.execute("ALTER TABLE installation ADD COLUMN IF NOT EXISTS ledger_v1 boolean DEFAULT false")
        if not pg.execute("SELECT ledger_v1 FROM installation").fetchone()["ledger_v1"]:
            pg.execute(finance.DDL.replace("TEXT", 'TEXT COLLATE "C"'))
            copy_table(pg, src, "project_ledger", SCHEMA)
            pg.execute("UPDATE installation SET ledger_v1=true")
        pg.execute("SELECT 1 FROM project_ledger LIMIT 0")
        pg.execute("ALTER TABLE installation ADD COLUMN IF NOT EXISTS chat_v2 boolean DEFAULT false")
        if not pg.execute("SELECT chat_v2 FROM installation").fetchone()["chat_v2"]:
            pg.execute(CHAT_DDL)
            copy_table(pg, src, "chat_links", SCHEMA)
            pg.execute("UPDATE installation SET chat_v2=true")
        pg.execute("SELECT 1 FROM chat_links LIMIT 0")
        marker = src.execute("SELECT value FROM kv WHERE key=?", (TASK_KEY,)).fetchone()
        if marker and marker[0] != binding:
            raise RuntimeError("Unexpected task deployment")
        if not pg.execute(
            "SELECT to_regclass('crm_work_v1.tasks') AS tasks"
        ).fetchone()["tasks"]:
            if marker:
                raise RuntimeError("Restore missing task tables from backup")
            pg.execute(TASK_DDL)
            for table in TASK_TABLES:
                copy_table(pg, src, table, SCHEMA)
        for table in TASK_TABLES:
            pg.execute(f"SELECT 1 FROM crm_work_v1.{table} LIMIT 0")
        src.execute("INSERT OR IGNORE INTO kv VALUES(?,?)", (TASK_KEY, binding))
        old = src.execute("SELECT value FROM kv WHERE key=?", (KEY,)).fetchone()
        if old and old[0] != binding:
            raise RuntimeError("Unexpected project binding")
        pg.commit()
        src.execute("INSERT OR IGNORE INTO kv VALUES(?,?)", (KEY, binding))


def check(pg, binding):
    row = pg.execute("SELECT deployment FROM crm_work_v1.installation").fetchone()
    if not row or not binding or row["deployment"] != binding:
        raise RuntimeError("Project deployment mismatch")


class Row(dict):
    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def row_factory(cur):
    keys = [col.name for col in cur.description] if cur.description else []
    return lambda values: Row(zip(keys, values))


def statement(sql):
    # Parameters stay bound by the driver, including JSON and binary attachments.
    sql = sql.replace(
        "json_extract(j.payload,'$.meta.customer_ref')",
        "(j.payload::jsonb #>> '{meta,customer_ref}')",
    )
    sql = sql.replace(
        "json_extract(j.payload,'$.meta.customer')",
        "(j.payload::jsonb #>> '{meta,customer}')",
    )
    sql = re.sub(
        r"json_each\(([gsl]\.\w+)\) WHERE value=",
        r"jsonb_array_elements_text(\1::jsonb) AS elements(value) WHERE value::bigint=",
        sql,
    )
    sql = sql.replace("min(id,:uid)", "least(id,:uid)").replace(
        "max(id,:uid)", "greatest(id,:uid)"
    )
    return (
        sql.replace("?", "%s").replace(":uid", "%(uid)s").replace(":admin", "%(admin)s")
    )


class Transaction:
    def __init__(self, pg):
        self.pg = pg

    def execute(self, sql, args=()):
        import psycopg

        if sql == "BEGIN IMMEDIATE":
            return self.pg.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        if sql == "BEGIN":
            return None
        sql = statement(sql)
        insert = sql.lstrip().startswith(
            (
                "INSERT INTO kp_templates(",
                "INSERT INTO users(",
                "INSERT INTO tasks (",
                "INSERT INTO comments(",
                "INSERT INTO jobs(",
                "INSERT INTO messages(",
                "INSERT INTO circles(",
                "INSERT INTO supplier_orders(",
                "INSERT INTO assets(",
            )
        )
        if insert:
            sql += " RETURNING id"
        try:
            cur = self.pg.execute(sql, args)
        except psycopg.errors.UniqueViolation as err:
            raise sqlite3.IntegrityError("Duplicate project record") from err
        return SimpleNamespace(lastrowid=cur.fetchone()["id"]) if insert else cur

    def executemany(self, sql, rows):
        with self.pg.cursor() as cur:
            cur.executemany(statement(sql), rows)


@contextmanager
def connect(snapshot_read=False):
    if not sales_store.DSN:
        with db.connect() as c:
            yield c
        return
    with sales_store.connect() as pg:
        if snapshot_read:
            pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        check(pg, db.kv_get(KEY))
        pg.execute("SET LOCAL search_path TO crm_work_v1")
        pg.row_factory = row_factory
        yield Transaction(pg)


def q(sql, args=()):
    with connect() as c:
        return [dict(r) for r in c.execute(sql, args)]


def q1(sql, args=()):
    with connect() as c:
        r = c.execute(sql, args).fetchone()
        return dict(r) if r else None


def ex(sql, args=()):
    with connect() as c:
        return getattr(c.execute(sql, args), "lastrowid", None)


def snapshot(dst):
    if not sales_store.DSN:
        return
    from psycopg.rows import tuple_row

    with sales_store.connect() as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        check(pg, db.kv_get(KEY))
        with pg.cursor(name="sales_export", row_factory=tuple_row) as cur:
            cur.execute("SELECT id," + sales_store.FIELDS + " FROM public.client_sales")
            dst.execute("DELETE FROM client_sales")
            dst.executemany(
                "INSERT INTO client_sales(id,"
                + sales_store.FIELDS
                + ") VALUES(?,?,?,?,?,?,?,?)",
                cur,
            )
        dst.execute("DELETE FROM sessions")
        dst.execute("DELETE FROM identity_versions")
        dst.execute("DELETE FROM kv WHERE " + profile_schema.SETTINGS)
        dst.executemany(
            "INSERT INTO kv(key,value) VALUES(?,?)",
            [
                (r["key"], r["value"])
                for r in pg.execute("SELECT key,value FROM crm_work_v1.kv")
            ],
        )
        for table in (*profile_schema.TABLES, *TABLES, *TASK_TABLES, *warehouse.TABLES, *flow_schema.TABLES, "chat_links", "project_ledger"):
            cols = [col[1] for col in dst.execute(f"PRAGMA table_info({table})")]
            fields = ",".join(cols)
            params = ",".join("?" for _ in cols)
            with pg.cursor(name="archive_rows", row_factory=tuple_row) as cur:
                cur.execute(f"SELECT {fields} FROM crm_work_v1.{table}")
                dst.execute(f"DELETE FROM {table}")
                dst.executemany(f"INSERT INTO {table}({fields}) VALUES({params})", cur)
        dst.commit()


def kv_get(key, default=None):
    row = q1("SELECT value FROM kv WHERE key=?", (key,))
    return row["value"] if row else default


def kv_set(key, value):
    ex(
        "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )
