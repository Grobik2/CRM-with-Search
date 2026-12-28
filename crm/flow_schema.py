"""Additive work tables. Existing estimates and their revisions stay intact."""
TABLES = ("job_flow", "buyer_orders", "job_reports")
DDL = """
CREATE TABLE job_flow (
 job BIGINT PRIMARY KEY, version BIGINT NOT NULL, phase INTEGER NOT NULL,
 body TEXT NOT NULL, updated TEXT NOT NULL, actor BIGINT NOT NULL);
CREATE TABLE buyer_orders (
 code TEXT PRIMARY KEY, ref TEXT UNIQUE, job BIGINT, version BIGINT NOT NULL,
 body TEXT NOT NULL, updated TEXT NOT NULL, actor BIGINT NOT NULL);
CREATE INDEX buyer_orders_job ON buyer_orders(job);
CREATE TABLE job_reports (
 token TEXT PRIMARY KEY, job BIGINT NOT NULL, author BIGINT NOT NULL,
 stamp TEXT NOT NULL, note TEXT NOT NULL, photo BLOB NOT NULL);
CREATE INDEX job_reports_job ON job_reports(job, stamp);
"""


def migrate(pg, src):
    from .migrate_core import copy_table

    pg.execute("ALTER TABLE installation ADD COLUMN IF NOT EXISTS flow_v1 boolean DEFAULT false")
    if not pg.execute("SELECT flow_v1 FROM installation").fetchone()["flow_v1"]:
        pg.execute(DDL.replace("BLOB", "BYTEA").replace("TEXT", 'TEXT COLLATE "C"'))
        for table in TABLES:
            copy_table(pg, src, table, "crm_work_v1")
        pg.execute("UPDATE installation SET flow_v1=true")
    for table in TABLES:
        pg.execute(f"SELECT 1 FROM {table} LIMIT 0")
