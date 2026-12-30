"""Warehouse locations and thresholds, shared by SQLite and PostgreSQL."""
from collections import defaultdict
from decimal import Decimal
import re

from fastapi import HTTPException
from pydantic import BaseModel, Field

MAIN = "Основний"
DDL = """
CREATE TABLE stock_places (name TEXT PRIMARY KEY);
CREATE TABLE stock_bins (asset BIGINT PRIMARY KEY, place TEXT NOT NULL);
CREATE TABLE stock_minimum (
 place TEXT NOT NULL, product TEXT NOT NULL, unit TEXT NOT NULL, minimum TEXT NOT NULL,
 PRIMARY KEY(place,product,unit));
"""
TABLES = re.findall(r"CREATE TABLE (\w+)", DDL)


def migrate(pg, src):
    from .migrate_core import copy_table
    pg.execute("ALTER TABLE installation ADD COLUMN IF NOT EXISTS stock_v1 boolean DEFAULT false")
    if not pg.execute("SELECT stock_v1 FROM installation").fetchone()["stock_v1"]:
        pg.execute(DDL.replace("TEXT", 'TEXT COLLATE "C"'))
        for table in TABLES:
            copy_table(pg, src, table, "crm_work_v1")
        pg.execute("UPDATE installation SET stock_v1=true")
    for table in TABLES:
        pg.execute(f"SELECT 1 FROM {table} LIMIT 0")


class Place(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class Minimum(BaseModel):
    place: str = Field(min_length=1, max_length=64)
    amount: Decimal = Field(ge=0, max_digits=24, decimal_places=10)


class Count(BaseModel):
    asset: int
    version: int
    qty: Decimal = Field(ge=0, max_digits=24, decimal_places=10)


class Stocktake(BaseModel):
    place: str = Field(min_length=1, max_length=64)
    counts: list[Count] = Field(min_length=1, max_length=1000)


def locations(c):
    return [MAIN] + [r["name"] for r in c.execute("SELECT name FROM stock_places ORDER BY name")]


def require_place(c, name):
    if name not in locations(c):
        raise HTTPException(422, "Оберіть склад зі списку")


def place_for(c, aid):
    row = c.execute("SELECT place FROM stock_bins WHERE asset=?", (aid,)).fetchone()
    return row["place"] if row else MAIN


def put(c, aid, place):
    c.execute("""INSERT INTO stock_bins(asset,place) VALUES(?,?)
                 ON CONFLICT(asset) DO UPDATE SET place=excluded.place""", (aid, place))


def key(line):
    sku = str(line.get("sku") or "").strip().upper()
    return ("sku:" + sku if sku else "name:" + line["name"].strip().casefold(), line["unit"])


def levels(c, rows):
    # Only aggregate lots from projects visible to the current manager.
    free = defaultdict(Decimal)
    known = {}
    for row in rows:
        product, unit = key(row)
        known[(product, unit)] = row
        if row["state"] == 0:
            free[row["place"], product, unit] += Decimal(row["qty"])
    result = []
    for r in c.execute("SELECT * FROM stock_minimum ORDER BY place,product,unit"):
        product, unit, place = r["product"], r["unit"], r["place"]
        row = known.get((product, unit))
        if row:
            available = free[place, product, unit]
            threshold = Decimal(r["minimum"])
            result.append(dict(asset=row["id"], place=place, name=row["name"], sku=row["sku"],
                               unit=unit, minimum=str(threshold), free=str(available),
                               shortage=str(max(Decimal(0), threshold - available))))
    return result
