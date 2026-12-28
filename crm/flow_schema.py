"""Additive work tables. Existing estimates and their revisions stay intact."""
BASE = ("job_flow", "buyer_orders", "job_reports")
TABLES = (*BASE, "job_settlements")
FLOW = """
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


SETTLEMENT = """
CREATE TABLE job_settlements (
 job BIGINT NOT NULL, version BIGINT NOT NULL, actor BIGINT NOT NULL, stamp TEXT NOT NULL,
 body TEXT NOT NULL, reopened TEXT, editor BIGINT, reason TEXT,
 PRIMARY KEY(job, version));
CREATE UNIQUE INDEX job_settlements_current ON job_settlements(job) WHERE reopened IS NULL;
"""
DDL = FLOW + SETTLEMENT


def migrate(pg, src):
    from .migrate_core import copy_table

    pg.execute("ALTER TABLE installation ADD COLUMN IF NOT EXISTS flow_v1 boolean DEFAULT false")
    if not pg.execute("SELECT flow_v1 FROM installation").fetchone()["flow_v1"]:
        pg.execute(FLOW.replace("BLOB", "BYTEA").replace("TEXT", 'TEXT COLLATE "C"'))
        for table in BASE:
            copy_table(pg, src, table, "crm_work_v1")
        pg.execute("UPDATE installation SET flow_v1=true")
    pg.execute("ALTER TABLE installation ADD COLUMN IF NOT EXISTS settlement_v1 boolean DEFAULT false")
    if not pg.execute("SELECT settlement_v1 FROM installation").fetchone()["settlement_v1"]:
        pg.execute(SETTLEMENT.replace("TEXT", 'TEXT COLLATE "C"'))
        copy_table(pg, src, "job_settlements", "crm_work_v1")
        pg.execute("UPDATE installation SET settlement_v1=true")
    for table in TABLES:
        pg.execute(f"SELECT 1 FROM {table} LIMIT 0")
