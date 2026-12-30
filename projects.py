"""Shared CVIT estimates, attachments, rules, price observations and maintenance."""

import asyncio
from typing import Annotated, Literal
import project_views
from crm import project_flow, flow_schema, settlement
from crm import activity, notifications, licensing, project_assistant, service_assistant
from crm import sales_store, partner_index, identity, template_store, warehouse as wh, finance
from crm.access import allowed, manager, can_delete_task, require_action
from crm.customers import router as customer_router, STAGES, client, sale, Sale
import httpx
import re
from decimal import Decimal
import threading
import json
import math
import os
import shutil
import sqlite3
import time
from contextlib import closing, nullcontext
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import (
    WebSocket,
    WebSocketDisconnect,
    APIRouter,
    Query,
    Depends,
    HTTPException,
    UploadFile,
    Request,
)
from fastapi.responses import Response
from pydantic import BaseModel, Field

from crm import db as local_db, auth, project_store as db
from crm.config import settings
import kp_export
import kp_templates
import onec
import sync_engine

router = APIRouter(prefix="/api/projects")
router.include_router(project_flow.router)
router.include_router(settlement.router)
user = Depends(auth.current_user)
admin = Depends(auth.admin_user)

# SQLite admits a single writer. Queue chat submissions before opening connections
# instead of letting concurrent busy handlers repeatedly race for the write lock.
_chat_writer = threading.Lock()
# Bound simultaneous materialization of large SQLite row sets in worker threads.
_bulk_reads = threading.Lock()
SCHEMA = """
CREATE TABLE IF NOT EXISTS receiving_drafts(oid INTEGER PRIMARY KEY, counts TEXT, author INTEGER, stamp TEXT);
CREATE TABLE IF NOT EXISTS barcode_map(vendor TEXT, code TEXT, product TEXT, actor INTEGER, PRIMARY KEY(vendor,code));
CREATE TABLE IF NOT EXISTS np_watch(oid INTEGER PRIMARY KEY,number TEXT, status TEXT, checked TEXT);
CREATE TABLE IF NOT EXISTS assets(id INTEGER PRIMARY KEY,oid INTEGER,line INTEGER,qty TEXT,state INTEGER,holder INTEGER,serial TEXT UNIQUE,warranty TEXT,version INTEGER);
CREATE TABLE IF NOT EXISTS movements(id INTEGER PRIMARY KEY,asset INTEGER,action TEXT,qty TEXT,actor INTEGER,holder INTEGER,stamp TEXT);
CREATE INDEX IF NOT EXISTS assets_oid ON assets(oid);
CREATE TABLE IF NOT EXISTS supplier_orders(id INTEGER PRIMARY KEY,job INTEGER,source_rev INTEGER,vendor TEXT,lines TEXT,status INTEGER,eta TEXT,tracking TEXT,note TEXT,version INTEGER,updated TEXT,actor INTEGER);
CREATE INDEX IF NOT EXISTS supplier_orders_job ON supplier_orders(job);
CREATE TABLE IF NOT EXISTS client_sales(id INTEGER PRIMARY KEY, ref TEXT, day TEXT, document TEXT, description TEXT, cents INTEGER, author INTEGER, cost_cents INTEGER, UNIQUE(ref,document,day));
CREATE TABLE IF NOT EXISTS client_notes(
 id INTEGER PRIMARY KEY, ref TEXT NOT NULL, author INTEGER NOT NULL, by_name TEXT, stamp TEXT NOT NULL,
 customer TEXT NOT NULL, body TEXT NOT NULL, due TEXT, done INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS client_notes_ref ON client_notes(ref,author);
CREATE INDEX IF NOT EXISTS client_notes_due ON client_notes(author,done,due);
CREATE TABLE IF NOT EXISTS client_quotes(
 id INTEGER PRIMARY KEY, ref TEXT NOT NULL, author INTEGER NOT NULL, by_name TEXT, stamp TEXT NOT NULL,
 number TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL, cents INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS client_quotes_ref ON client_quotes(ref,author);
CREATE TABLE IF NOT EXISTS circles(id INTEGER PRIMARY KEY,name TEXT,icon TEXT,public INTEGER,members TEXT,admins TEXT,pin INTEGER,rev INTEGER);
CREATE TABLE IF NOT EXISTS media(mid INTEGER PRIMARY KEY,mime TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS reactions(mid INTEGER,uid INTEGER,emoji TEXT,PRIMARY KEY(mid,uid));
CREATE TABLE IF NOT EXISTS presence(uid INTEGER PRIMARY KEY,t INTEGER);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, room TEXT NOT NULL, author INTEGER NOT NULL, body TEXT NOT NULL, stamp TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_room ON messages(room,id);
CREATE TABLE IF NOT EXISTS chat_seen(uid INTEGER, room TEXT, upto INTEGER, PRIMARY KEY(uid,room));
CREATE TABLE IF NOT EXISTS jobs(
 id INTEGER PRIMARY KEY, owner INTEGER NOT NULL, rev INTEGER NOT NULL,
 payload TEXT NOT NULL, modified TEXT NOT NULL, archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS revisions(
 job INTEGER, rev INTEGER, author INTEGER, stamp TEXT, payload TEXT, PRIMARY KEY(job,rev));
CREATE TABLE IF NOT EXISTS docs(
 id INTEGER PRIMARY KEY, job INTEGER, author INTEGER, stamp TEXT, name TEXT, data BLOB);
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY, actor INTEGER, action TEXT, job INTEGER, stamp TEXT);
CREATE TABLE IF NOT EXISTS recipes(
 id INTEGER PRIMARY KEY, keyword TEXT, title TEXT, factor REAL, item TEXT);
CREATE TABLE IF NOT EXISTS observations(
 day TEXT, site TEXT, sku TEXT, price REAL, stock TEXT, PRIMARY KEY(site,sku,day));
CREATE TABLE IF NOT EXISTS dispatch(user_id INTEGER PRIMARY KEY, enabled INTEGER, last_id INTEGER);
"""


def init():
    with local_db.connect() as c:
        c.executescript(SCHEMA)
        c.execute(finance.DDL.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS "))
        c.execute(db.CHAT_DDL.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS "))
        c.executescript(wh.DDL.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS "))
        c.executescript(flow_schema.DDL.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ")
                         .replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ")
                         .replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS "))
        project_views.migrate(c, financial)
    sales_store.init()
    partner_index.init()
    identity.init()
    db.init()
    with db.connect() as c:
        project_views.init_cards(c, financial)
    template_store.init()


def audit(c, u, action, job=None):
    if not sales_store.DSN:
        c.execute("INSERT INTO admin_history(actor,action,stamp) VALUES(?,?,?)",
              (u["id"],(f"Проєкт №{job} · " if job else "")+action,db.now()))
    c.execute(
        "INSERT INTO events(actor,action,job,stamp) VALUES(?,?,?,?)",
        (u["id"], action, job, db.now()),
    )


def alert(c, uid, msg, key):
    c.execute(
        "INSERT INTO alerts(recipient,stamp,msg,token) VALUES(?,?,?,?) ON CONFLICT(recipient,token) DO NOTHING",
        (uid, db.now(), msg, key),
    )


def read(c, jid, u, archived=False):
    row = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not row or (row["archived"] and not archived):
        raise HTTPException(404, "Проєкт недоступний")
    p = json.loads(row["payload"])
    if not allowed(u, row, p):
        raise HTTPException(403)
    return dict(row), p


def snapshot(jid, u):
    manager(u)
    with db.connect() as c:
        row, p = read(c, jid, u)
        return dict(p, id=jid, rev=row["rev"], owner=row["owner"])


class Estimate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    rev: int = 0
    stage: int = Field(0, ge=0, le=5)
    lead: int | None = None
    team: list[int] = Field(default_factory=list, max_length=100)
    expires: date | None = None
    deadline: date | None = None
    priority: Literal["normal", "high", "urgent"] = "normal"
    travel: float = Field(0, ge=0, le=1e9)
    expenses: float = Field(0, ge=0, le=1e9)
    meta: dict = Field(default_factory=dict)
    items: dict[str, dict] = Field(default_factory=dict, max_length=1000)


def financial(p):
    goods = work = purchases = wages = missing = 0
    for item in p["items"].values():
        line = kp_export._line(
            item,
            {
                "markup_pct": p["meta"].get("tpl_markup"),
                "discount_pct": p["meta"].get("tpl_discount"),
            },
        )
        cost = float(item.get("price") or 0) * line["qty"]
        missing += cost <= 0
        if item.get("is_work"):
            work += line["sum"]
            wages += cost
        else:
            goods += line["sum"]
            purchases += cost
    total = goods + work
    balance = total - wages - purchases - p["travel"] - p["expenses"]
    return dict(
        total=total,
        goods=goods,
        work=work,
        wages=wages,
        purchases=purchases,
        missing=missing,
        profit=None if missing else round(balance, 2),
    )


def write(c, u, data, jid=None):
    manager(u)
    require_action(u, "project_create" if jid is None else "project_edit")
    p = data.model_dump(mode="json", exclude={"rev"})
    p["name"] = p["name"].strip()
    if not p["name"]:
        raise HTTPException(422, "Вкажіть назву")
    if any(key in ("__proto__", "constructor", "prototype") for key in p["items"]):
        raise HTTPException(422, "Некоректна позиція")
    if jid:
        row, old = read(c, jid, u)
        if row["rev"] != data.rev:
            raise HTTPException(
                409,
                "Колега зберіг нову версію. Збережіть окрему копію або оновіть сторінку.",
            )
        project_flow.check_estimate(c, jid, old, p)
        if u["role"] != "admin" and row["owner"] != u["id"]:
            for k in ("lead", "team"):
                p[k] = old[k]
    if not isinstance(p["meta"].get("sections", []), list):
        raise HTTPException(422, "Некоректні розділи")
    for name in ("tpl_markup", "tpl_discount"):
        if name in p["meta"] and p["meta"][name] not in ("", None):
            try:
                p["meta"][name] = float(p["meta"][name])
            except (TypeError, ValueError):
                raise HTTPException(422, "Перевірте націнку або знижку")
    p["lead"] = p["lead"] or u["id"]
    if not c.execute(
        "SELECT 1 FROM users WHERE id=? AND active=1 AND role IN ('admin','member')",
        (p["lead"],),
    ).fetchone():
        raise HTTPException(422, "Потрібен активний менеджер")
    try:
        for item in p["items"].values():
            for key in (
                "qty",
                "price",
                "retail",
                "discount_pct",
                "markup",
                "client_price",
            ):
                value = item.get(key)
                if value not in (None, ""):
                    item[key] = float(value)
                    if (
                        not math.isfinite(item[key])
                        or (key == "qty" and item[key] <= 0)
                        or (
                            key in ("client_price", "retail", "price") and item[key] < 0
                        )
                    ):
                        raise ValueError()
            for key in ("name", "unit", "sku", "code", "site", "section"):
                if key in item:
                    item[key] = str(item[key] or "")
        totals = financial(p)
        raw = json.dumps(p, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError, AttributeError, OverflowError):
        raise HTTPException(422, "Перевірте ціни та обсяги")
    if len(raw.encode()) > 4000000:
        raise HTTPException(413, "Завеликий проєкт")
    now = db.now()
    if not jid:
        rev = 1
        jid = c.execute(
            "INSERT INTO jobs(owner,rev,payload,modified) VALUES(?,?,?,?)",
            (u["id"], rev, raw, now),
        ).lastrowid
        old = {}
    else:
        if raw == row["payload"]:
            return dict(id=jid, rev=data.rev)
        rev = data.rev + 1
        c.execute(
            "UPDATE jobs SET rev=?,payload=?,modified=? WHERE id=?",
            (rev, raw, now, jid),
        )
    project_views.save(c, jid, rev, p, totals["total"])
    project_views.save_card(c, jid, rev, p, totals["profit"])
    c.execute("INSERT INTO revisions VALUES(?,?,?,?,?)", (jid, rev, u["id"], now, raw))
    audit(c, u, "Версія " + str(rev), jid)
    for uid in set([p["lead"], *p["team"]]) - {u["id"]}:
        if uid not in [old.get("lead"), *old.get("team", [])] or p["stage"] != old.get(
            "stage"
        ):
            alert(c, uid, f'Проєкт №{jid} · {STAGES[p["stage"]]}', f"share:{jid}:{rev}")
    if p["stage"] == 3 and old.get("stage") != 3 and u.get("rights", {}).get("order_create", True):
        draft_groups(c, u, jid, rev, p)
    return dict(id=jid, rev=rev)


@router.post("")
def create(data: Estimate, u=user):
    with db.connect() as c:
        return write(c, u, data)


@router.put("/{jid:int}")
def update(jid: int, data: Estimate, u=user):
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        return write(c, u, data, jid)


class CatalogAddition(BaseModel):
    rev: int = Field(ge=1)
    site: str
    sku: str
    name: str
    price: float = Field(gt=0, allow_inf_nan=False)
    qty: float = Field(gt=0, le=1000000, allow_inf_nan=False)


@router.post("/{jid:int}/catalog-item")
def add_catalog_item(jid: int, data: CatalogAddition, request: Request, u=user):
    manager(u)
    with closing(request.app.state.catalog._connect()) as catalog:
        row = catalog.execute(
            """SELECT in_stock,url,characteristics,category FROM products
               WHERE site_name=? AND coalesce(sku,'')=? AND name=? AND price=? LIMIT 1""",
            (data.site, data.sku, data.name, data.price),
        ).fetchone()
    if not row:
        raise HTTPException(409, "Прайс змінився. Повторіть пошук.")
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        record, p = read(c, jid, u)
        items = p["items"]
        if data.rev != record["rev"]:
            raise HTTPException(409, "Оновіть список проєктів.")
        key = "||".join((data.sku, data.site, data.name))
        if key in items:
            old = items[key]
            if old.get("is_work") or old.get("price") != data.price or any(
                old.get(field, "") != getattr(data, field) for field in ("sku","site","name")
            ):
                raise HTTPException(409, "Позиція вже має інші параметри. Відкрийте кошторис.")
            old["qty"] = float(Decimal(str(old.get("qty") or 1)) + Decimal(str(data.qty)))
        else:
            if len(items) >= 1000:
                raise HTTPException(422, "У кошторисі вже 1000 позицій.")
            items[key] = dict(sku=data.sku, site=data.site, name=data.name, qty=data.qty,
                              price=data.price, stock=row[0], url=row[1], chars=row[2],
                              category=row[3], unit="шт", markup=None)
        return write(c, u, Estimate(**p, rev=data.rev), jid)


class StageChange(BaseModel):
    rev: int = Field(ge=1)
    stage: int = Field(ge=0, lt=len(STAGES))


@router.patch("/{jid:int}/stage")
def change_stage(jid: int, data: StageChange, u=user):
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        _, payload = read(c, jid, u)
        # Keep the estimate on the server and use the same revision check,
        # history and team notifications as a full project edit.
        estimate = Estimate(**{**payload, "stage": data.stage, "rev": data.rev})
        return write(c, u, estimate, jid)


class CardChange(StageChange):
    name: str = Field(min_length=1, max_length=160)
    deadline: date | None
    priority: Literal["normal", "high", "urgent"]
    lead: int = Field(gt=0)


@router.patch("/{jid:int}/card")
def change_card(jid: int, data: CardChange, u=user):
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row, payload = read(c, jid, u)
        if data.lead != payload["lead"] and u["role"] != "admin" and row["owner"] != u["id"]:
            raise HTTPException(403, "Відповідального змінює власник або адміністратор")
        estimate = Estimate(**{**payload, **data.model_dump()})
        return write(c, u, estimate, jid)


@router.post("/{jid:int}/copy")
def copy_job(jid: int, rev: int, files: bool = False, u=user):
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row, p = read(c, jid, u)
        if row["rev"] != rev:
            raise HTTPException(409, "Оновіть проєкт перед копіюванням")
        p.update(
            lead=u["id"],
            team=[],
            stage=0,
            expires=None,
            deadline=None,
            priority="normal",
            name=p["name"][:150] + " · копія",
        )
        result = write(c, u, Estimate(**p))
        if files:
            require_action(u, "project_files")
            c.execute(
                "INSERT INTO docs(job,author,stamp,name,data) SELECT ?,?,?,name,data FROM docs WHERE job=?",
                (result["id"], u["id"], db.now(), jid),
            )
            audit(c, u, "Копіювання вкладень", result["id"])
        return result


def active_rules(rules):
    if not rules:
        return []
    with partner_index.items() as c:
        for r in rules:
            item = json.loads(r["item"])
            # Use today's 1C rate for new suggestions only. Saved estimates stay unchanged.
            live = c.execute(
                """SELECT i.name,i.sku,i.code,t.unit,t.rate FROM onec_items i
                LEFT JOIN onec_item_rates t ON t.ref_key=i.ref_key
                WHERE i.ref_key=? AND i.deleted=0 AND i.is_folder=0""",
                (item["ref_key"],),
            ).fetchone()
            if live:
                item.update(dict(live))
                r["title"] = item["name"]
            else:
                item["inactive"] = True
                r["title"] += " (відсутня в 1С)"
            r["item"] = json.dumps(item)
    return rules


@router.get("")
def overview(u=user, focus: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None) -> dict:
    tech = u["role"] == "installer"
    with (nullcontext() if sales_store.DSN else _bulk_reads), db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        people = [dict(r) for r in c.execute("SELECT id,name,role FROM users WHERE active=1 ORDER BY name")]
        telegram = c.execute("SELECT 1 FROM dispatch WHERE enabled=1 AND user_id=?", (u["id"],)).fetchone()
        rules = [] if tech else [dict(r) for r in c.execute("SELECT * FROM recipes")]
        notices = notifications.feed(c, u, recent_only=True)
        rows = project_views.board_jobs(c, u, focus)
    return dict(
        license=u.get("license"),
        rights=u.get("rights", {}),
        jobs=rows,
        today=date.today().isoformat(),
        stages=STAGES,
        role=u["role"],
        uid=u["id"],
        people=people,
        alerts=notices,
        telegram=bool(telegram),
        rules=active_rules(rules),
    )


@router.get("/{jid:int}")
def detail(jid: int, u=user):
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        row, p = read(c, jid, u)
        rev = row["rev"]
        del row  # Release the serialized estimate before building the response.
        files = [dict(r) for r in c.execute(
            "SELECT id,name,stamp,length(data) size FROM docs WHERE job=? ORDER BY id DESC",
            (jid,),
        )]
        if u["role"] == "installer":
            return dict(
                files=files,
                lines=[
                    {k: i.get(k) for k in ("name", "qty", "unit", "section", "code")}
                    for i in p["items"].values()
                ],
            )
        versions = [dict(r) for r in c.execute(
            "SELECT rev,author,stamp FROM revisions WHERE job=? ORDER BY rev DESC", (jid,)
        )]
        changes = project_views.price_changes(c, p["items"].values())
    return dict(p, rev=rev, files=files, versions=versions, finance=financial(p), changes=changes)


@router.post("/{jid:int}/version/{rev:int}")
def rollback(jid: int, rev: int, current: int, u=user):
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row, p = read(c, jid, u)
        old = c.execute(
            "SELECT payload FROM revisions WHERE job=? AND rev=?", (jid, rev)
        ).fetchone()
        if not old:
            raise HTTPException(404)
        data = json.loads(old[0])
        data.update(rev=current, team=p["team"], lead=p["lead"])
        return write(c, u, Estimate(**data), jid)


@router.post("/{jid:int}/archive")
def archive(jid: int, value: bool, rev: int, u=user):
    require_action(u, "project_archive")
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row, _ = read(c, jid, u, True)
        if row["owner"] != u["id"] and u["role"] != "admin":
            raise HTTPException(403)
        if row["rev"] != rev:
            raise HTTPException(409, "Оновіть список проєктів")
        c.execute("UPDATE jobs SET archived=? WHERE id=?", (int(value), jid))
        audit(c, u, "В кошик" if value else "Відновлення", jid)
    return {"ok": True}


@router.post("/{jid:int}/files")
def upload(jid: int, file: UploadFile, u=user):
    require_action(u, "project_files")
    data = file.file.read(20 * 1024 * 1024 + 1)
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(413, "Ліміт файлу 20 МБ")
    if Path(file.filename or "").suffix.lower() not in {
        ".jpg",
        ".png",
        ".jpeg",
        ".heic",
        ".webp",
        ".pdf",
        ".xlsx",
        ".docx",
        ".dwg",
        ".dxf",
    }:
        raise HTTPException(422, "Оберіть фото, PDF, Excel, Word, DWG або DXF")
    with db.connect() as c:
        read(c, jid, u)
        c.execute(
            "INSERT INTO docs(job,author,stamp,name,data) VALUES(?,?,?,?,?)",
            (jid, u["id"], db.now(), Path(file.filename).name, data),
        )
        audit(c, u, "Вкладення", jid)
    return {"ok": True}


@router.get("/{jid:int}/files/{fid:int}")
def download(jid: int, fid: int, u=user):
    with db.connect() as c:
        read(c, jid, u)
        row = c.execute(
            "SELECT * FROM docs WHERE job=? AND id=?", (jid, fid)
        ).fetchone()
        if not row:
            raise HTTPException(404)
    return Response(
        row["data"],
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row["name"]),
            "Cache-Control": "no-store",
        },
    )


@router.get("/activity")
def activity_feed(actor: int | None = None, job: int | None = None, start: date | None = None,
                  end: date | None = None, before: int | None = None, u=user):
    return activity.feed(u, actor, job, start, end, before)


@router.get("/activity/{event}")
def activity_changes(event: int, u=user):
    return activity.changes(u, event)


@router.get("/notifications")
def notification_center(u=user):
    return notifications.center(u)


@router.put("/notifications")
def notification_preferences(data: notifications.Options, account: int, u=user):
    notifications.check_account(account, u)
    db.kv_set(notifications.key(u), data.model_dump_json())
    return data


@router.post("/notifications/seen")
def notification_seen(data: notifications.Receipt, account: int, u=user):
    notifications.check_account(account, u)
    notifications.acknowledge(data, u)
    return {"ok": True}


@router.post("/alerts")
def preferences(telegram: bool, seen: bool = False, u=user):
    with db.connect() as c:
        if seen:
            c.execute("UPDATE alerts SET seen=1 WHERE recipient=?", (u["id"],))
        c.execute(
            "INSERT INTO dispatch VALUES(?,?,(SELECT coalesce(max(id),0) FROM alerts)) ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled,last_id=excluded.last_id",
            (u["id"], int(telegram)),
        )
    return {"ok": True}


class Rule(BaseModel):
    keyword: str = Field(min_length=2, max_length=100)
    factor: float = Field(gt=0, le=10000)
    ref: str
    work: bool = True


@router.post("/rules")
def rule(data: Rule, u=admin):
    if len(data.keyword.strip()) < 2:
        raise HTTPException(422, "Вкажіть фрагмент назви товару")
    with partner_index.items() as c:
        item = c.execute(
            "SELECT ref_key,name,sku,code FROM onec_items WHERE ref_key=? AND deleted=0 AND is_folder=0",
            (data.ref,),
        ).fetchone()
        if not item:
            raise HTTPException(404, "Немає позиції 1С")
        rate = c.execute(
            "SELECT rate,unit FROM onec_item_rates WHERE ref_key=?", (data.ref,)
        ).fetchone()
        out = dict(item, work=data.work)
        if rate:
            out.update(dict(rate))
    with db.connect() as c:
        for old in c.execute(
            "SELECT item FROM recipes WHERE keyword=?", (data.keyword.strip().lower(),)
        ):
            if json.loads(old["item"])["ref_key"] == data.ref:
                raise HTTPException(409, "Правило вже існує")
        c.execute(
            "INSERT INTO recipes(keyword,title,factor,item) VALUES(?,?,?,?)",
            (data.keyword.strip().lower(), item["name"], data.factor, json.dumps(out)),
        )
        audit(c, u, "Створення правила")
    return {"ok": True}


@router.delete("/rules/{rid:int}")
def delete_rule(rid: int, u=admin):
    with db.connect() as c:
        c.execute("DELETE FROM recipes WHERE id=?", (rid,))
        audit(c, u, "Видалення правила")
    return {"ok": True}


def observe(engine):
    with closing(engine._connect()) as source:
        prices = source.execute(
            """SELECT site_name,sku,MIN(price),in_stock FROM products
            WHERE sku<>'' AND site_name<>'' AND price>0 GROUP BY site_name,sku"""
        ).fetchall()
    refreshed = getattr(engine, "refreshed_sites", None)
    if refreshed is not None:
        prices = [r for r in prices if r[0] in refreshed]
    current = {(site, sku): (price, stock) for site, sku, price, stock in prices}
    day = date.today().isoformat()
    with db.connect() as c:
        c.executemany(
            "INSERT INTO observations VALUES(?,?,?,?,?) ON CONFLICT(site,sku,day) DO UPDATE SET price=excluded.price,stock=excluded.stock",
            ((day, *r) for r in prices),
        )
        c.execute(
            "DELETE FROM observations WHERE day<?",
            ((date.today() - timedelta(days=365)).isoformat(),),
        )
        for job in c.execute("SELECT id,payload FROM jobs WHERE archived=0"):
            p = json.loads(job["payload"])
            if p["stage"] == 5:
                continue
            for item in p["items"].values():
                site, sku = item.get("site"), item.get("sku")
                if not sku or not site or item.get("is_work"):
                    continue
                if refreshed is not None and site not in refreshed:
                    continue
                price, stock = current.get((site, sku), (0, ""))
                before = float(item.get("price") or 0)
                if not price:
                    msg = "немає в актуальному прайсі"
                elif not sync_engine.catalog_search._in_stock(
                    stock
                ) and sync_engine.catalog_search._in_stock(item.get("stock")):
                    msg = "змінилася наявність"
                elif before and abs(price - before) >= 0.01:
                    msg = f"ціна {'знизилась' if price<before else 'зросла'} з {before:g} до {price:g} грн"
                else:
                    continue
                alert(
                    c,
                    p["lead"],
                    f'№{job["id"]} · {site} · {sku}: {msg}',
                    f'{day}:{job["id"]}:{site}:{sku}:{msg}',
                )


@router.get("/history")
def history(site: str, sku: str, days: int = 30, u=user):
    manager(u)
    start = (date.today() - timedelta(days=max(1, min(90, days)) - 1)).isoformat()
    return db.q(
        "SELECT day,price,stock FROM observations WHERE site=? AND sku=? AND day>=? ORDER BY day",
        (site, sku, start),
    )


@router.get("/stock")
def stock(q: str, request: Request, u=user):
    if len(q.strip()) < 2:
        return []
    return [
        dict(
            sku=r[0],
            name=r[1],
            site=r[2],
            stock=r[4],
            **({} if u["role"] == "installer" else {"price": r[3]}),
        )
        for r in request.app.state.catalog.search_product(q[:160], limit=20)
    ]


@router.post("/service-assistant")
def service_help(data: service_assistant.ServiceQuestion, request: Request, u=user):
    manager(u)
    if u["role"] != "admin" and u.get("menu") != "service":
        raise HTTPException(403, "Потрібен сервісний профіль")
    return service_assistant.answer(data, request.app.state.catalog)


@router.post("/assistant")
def project_brief(data: project_assistant.Question, request: Request, u=user):
    manager(u)
    return project_assistant.answer(data, request.app.state.catalog, u)


class Brief(BaseModel):
    text: str = Field(min_length=3, max_length=1200)
    cameras: int = Field(0, ge=0, le=500)
    days: int = Field(0, ge=0, le=365)
    mbps: float = Field(0, ge=0, le=100)


@router.post("/engineer")
def engineer(data: Brief, request: Request, u=user):
    manager(u)
    engine = request.app.state.catalog
    result = {"queries": [], "questions": [], "checks": []}
    used = False
    if engine.ai_key:
        raw = engine._ask_ai(
            "Оціни запит для проєкту. Відповідь лише JSON без Markdown: "
            '{"queries":["назва для пошуку у прайсі"],"questions":["що уточнити"],'
            '"checks":["що перевірити для сумісності"]}. До 5 коротких рядків на список. '
            "Не вигадуй цін. Запит: " + data.text,
            max_tokens=1500,
        )
        try:
            obj = json.loads(raw)
            for k in result:
                if isinstance(obj.get(k), list):
                    result[k] = [
                        s[:180] for s in obj[k] if isinstance(s, str) and s.strip()
                    ][:5]
            used = bool(result["queries"])
        except (ValueError, TypeError, AttributeError):
            pass
    if not used:
        result["queries"] = (
            ["IP камера", "відеореєстратор", "жорсткий диск", "комутатор PoE"]
            if data.cameras
            else [data.text[:80]]
        )
        result["questions"] = [
            "Де встановлюємо обладнання?",
            "Який бюджет та довжина кабельних ліній?",
        ]
    if data.cameras:
        result["checks"].append(
            f"Потрібно щонайменше {data.cameras} каналів запису і {data.cameras*data.mbps:g} Мбіт/с вхідного потоку. Звірте PoE, кодек і дискові відсіки."
        )
    result["tb"] = math.ceil(data.cameras * data.mbps * 86400 * data.days / 80000) / 100
    result["cameras"] = data.cameras
    result["throughput"] = data.cameras * data.mbps
    result["ai"] = used
    result["options"] = []
    for query in result["queries"]:
        rows = engine.search_product(query, limit=4)
        result["options"].append(
            [dict(zip(("sku", "name", "site", "price", "stock"), r[:5])) for r in rows]
        )
    return result


def poll_deadlines():
    today = date.today()
    with db.connect() as c:
        for row in db.q(
            "SELECT id,assignee_id,title FROM tasks WHERE assignee_id IS NOT NULL AND status!='done' AND due_date<>'' AND due_date<?",
            (today.isoformat(),),
        ):
            alert(
                c,
                row["assignee_id"],
                f'Прострочена задача №{row["id"]}: {row["title"]}',
                f'task:{row["id"]}:{today}',
            )
        for j in c.execute("SELECT id,payload FROM jobs WHERE archived=0"):
            p = json.loads(j["payload"])
            deadline = p.get("deadline")
            if deadline and p["stage"] != 5 and deadline <= (today + timedelta(days=3)).isoformat():
                label = "Прострочено" if deadline < today.isoformat() else "Виконати до"
                alert(c, p["lead"], f'{label} {deadline} · №{j["id"]} · {p["name"]}',
                      f'deadline:{j["id"]}:{deadline}:{today}')
            if (
                p["stage"] < 3
                and p["expires"]
                and p["expires"] <= (today + timedelta(days=3)).isoformat()
            ):
                alert(
                    c,
                    p["lead"],
                    f'КП №{j["id"]} · термін дії до {p["expires"]}',
                    f'kp:{j["id"]}:{today}',
                )


def sync_alert(message):
    with db.connect() as c:
        for r in c.execute("SELECT id FROM users WHERE active=1 AND role='admin'"):
            alert(c, r["id"], message, f"sync:{date.today()}:{message}")


BACKUPS = Path(
    os.getenv("CVIT_BACKUPS", str(Path(settings.DB_PATH).parent / "backups"))
)
started = time.time()
health = {"backup": None, "error": None}


backup_lock = threading.Lock()
# Set only by the Railway launcher on small persistent volumes.
small_volume = False


def _rotate_small_volume(today, company):
    from crm import recovery

    # Count completed snapshots, not calendar days. Never prune a manual
    # directory, a recovery attempt, a different tenant or an unmarked backup.
    keep = 3
    for folder in sorted(BACKUPS.glob("????-??-??"), reverse=True):
        try:
            if date.fromisoformat(folder.name) > today or not recovery.ready(folder):
                continue
            manifest = folder / "work-v1"
            if manifest.is_symlink() or (folder / "complete").is_symlink():
                continue
            record = json.loads(manifest.read_text(encoding="utf8"))
            if (not isinstance(record, dict) or record.get("company") != company
                    or record.get("rotation") != "railway-3" or not recovery.intact(folder, record)):
                continue
            expected = {"work-v1", "complete"} | {n + ".db" for n in record["files"]}
            if expected != {p.name for p in folder.iterdir()}:
                continue
        except (OSError, ValueError, TypeError):
            continue
        if keep:
            keep -= 1
        else:
            shutil.rmtree(folder)

def backup():
    with backup_lock:
        _daily_backup()


def _daily_backup():
    day = date.today().isoformat()
    dest = BACKUPS / day
    from crm.company import COMPANY
    if dest.is_symlink():
        raise ValueError("Unexpected backup link")
    if (dest / "complete").exists():
        from crm import recovery
        try:
            record = json.loads((dest / "work-v1").read_text(encoding="utf8"))
        except (FileNotFoundError, ValueError):
            record = {}
        if not isinstance(record, dict):
            record = {}
        if record and record.get("company") != COMPANY:
            raise ValueError("Backup belongs to another company")
        if recovery.ready(dest) and recovery.intact(dest, record):
            health.update(backup=day, error=None)
            return
        dest.rename(dest.with_name(day + ".damaged-" + str(time.time_ns())))
    dest.mkdir(parents=True, exist_ok=True)
    files = []
    sources = [
        ("crm", settings.DB_PATH),
        ("catalog", sync_engine.DB_PATH),
        ("onec", onec.settings()["db_path"]),
        ("templates", kp_templates.DB_PATH),
    ]
    if small_volume:
        required = sum(f.stat().st_size for _, path in sources
                       for f in (Path(path), Path(str(path) + "-wal")) if f.is_file())
        if shutil.disk_usage(dest).free < required + 512 * 1024**2:
            raise OSError("Insufficient space for a daily snapshot and 512 MiB reserve")
    for name, path in sources:
        if name=="templates" and sales_store.DSN:
            with closing(sqlite3.connect(dest / "templates.db")) as dst:
                template_store.snapshot(dst)
                if dst.execute("PRAGMA quick_check").fetchone()[0]!="ok":
                    raise RuntimeError("Помилка перевірки копії шаблонів")
            files.append(name)
            continue
        if not Path(path).is_file():
            continue
        with closing(sqlite3.connect(path)) as src, closing(
            sqlite3.connect(dest / (name + ".db"))
        ) as dst:
            src.backup(dst)
            if name == "crm":
                db.snapshot(dst)
            if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Помилка перевірки копії")
        files.append(name)
    if "crm" not in files:
        raise RuntimeError("Missing CRM database")
    sizes = {name: (dest / (name + ".db")).stat().st_size for name in files}
    record = dict(company=COMPANY, files=files, sizes=sizes)
    if small_volume:
        record["rotation"] = "railway-3"
    (dest / "work-v1").write_text(json.dumps(record), encoding="utf8")
    (dest / "complete").write_text("CVIT daily backup", encoding="utf8")
    health.update(backup=day, error=None)
    if small_volume:
        _rotate_small_volume(date.fromisoformat(day), COMPANY)
        return
    for old in BACKUPS.glob("????-??-??"):
        if (
            old.name < (date.today() - timedelta(days=13)).isoformat()
            and not old.is_symlink()
            and (old / "work-v1").is_file()
            and (old / "complete").is_file()
            and (old / "complete").read_text() == "CVIT daily backup"
        ):
            try:
                owner = json.loads((old / "work-v1").read_text(encoding="utf8"))["company"]
            except (OSError, ValueError, TypeError, KeyError):
                continue
            if owner == COMPANY:
                shutil.rmtree(old)


async def maintain():
    from crm import main, bot

    while True:
        try:
            await asyncio.to_thread(backup)
        except Exception as exc:
            health["error"] = type(exc).__name__
        try:
            if not await asyncio.to_thread(licensing.writable):
                await asyncio.sleep(300)
                continue
            await asyncio.to_thread(poll_deadlines)
            try:
                if await asyncio.to_thread(licensing.writable, "finance"):
                    await asyncio.to_thread(poll_receivables)
            except Exception as exc:
                # A failed digest must not delay shipment tracking or other alerts.
                health["error"] = type(exc).__name__
            if await asyncio.to_thread(licensing.writable, "supply"):
                await asyncio.to_thread(track_shipments)
            if main.bot:
                for row in db.q(
                    """SELECT u.id,u.tg_user_id,d.last_id FROM users u JOIN dispatch d
                                 ON u.id=d.user_id WHERE d.enabled=1 AND u.active=1"""
                ):
                    chat = bot.dm_chat_for_user(row)
                    pending = db.q(
                        "SELECT id FROM alerts WHERE recipient=? AND id>? AND seen=0",
                        (row["id"], row["last_id"]),
                    )
                    if chat and pending:
                        sent = await main.bot.send(
                            chat,
                            f"CVIT CRM · Нових сповіщень: {len(pending)}. Перегляньте у вкладці Проєкти.",
                        )
                        if not sent:
                            continue
                        db.ex(
                            "UPDATE dispatch SET last_id=? WHERE user_id=?",
                            (max(x["id"] for x in pending), row["id"]),
                        )
        except Exception as exc:
            health["error"] = type(exc).__name__
        await asyncio.sleep(300)


@router.get("/admin")
def monitor(u=admin):
    return dict(
        health,
        uptime=int(time.time() - started),
        free=round(shutil.disk_usage(".").free / 1e9, 1),
        events=db.q("SELECT * FROM events ORDER BY id DESC LIMIT 80"),
    )


def channel(c, u, kind, target):
    if kind == "group":
        circle(c, target, u)
        return f"g:{target}"
    if kind == "team" and target == 0:
        return "team"
    if kind == "project":
        read(c, target, u)
        return f"p:{target}"
    if (
        kind == "dm"
        and target != u["id"]
        and c.execute(
            "SELECT 1 FROM users WHERE id=? AND active=1", (target,)
        ).fetchone()
    ):
        a, b = sorted([target, u["id"]])
        return f"d:{a}:{b}"
    raise HTTPException(404, "Чат недоступний")


def chat_members(c, u, kind, target):
    # Use the same visibility rules for suggestions, notifications and receipts.
    if kind == "group":
        ids = set(circle(c, target, u)["members"])
    elif kind == "dm":
        ids = {target, u["id"]}
    elif kind == "project":
        row, project = read(c, target, u)
    elif kind != "team":
        raise HTTPException(404)
    people = {}
    for person in c.execute("SELECT id,name,role FROM users WHERE active=1"):
        if kind == "project":
            if not allowed(dict(person), row, project):
                continue
        elif kind != "team" and person["id"] not in ids:
            continue
        people[person["id"]] = person["name"]
    return people


def chat_notify(room, people):
    notify_room(room)
    for uid in people:
        notify_room(f"inbox:{uid}")


@router.get("/chat")
def inbox(u=user, preview: bool = False):
    with (nullcontext() if sales_store.DSN else _bulk_reads), db.connect() as c:
        return project_views.inbox(c,u,preview)


@router.get("/chat/{kind}/{target}")
def messages(kind: str, target: int, after: int = 0, before: int = 0, u=user):
    with db.connect() as c:
        room = channel(c, u, kind, target)
        order = "ASC" if after else "DESC"
        rows = c.execute(
            f"""SELECT m.id,m.author,m.body,m.stamp,u.name,(SELECT mime FROM media WHERE mid=m.id) mime,
            original.id reply, substr(original.body,1,160) quote, sender.name quoted_by,
            l.mentions FROM messages m
            LEFT JOIN chat_links l ON l.mid=m.id
            LEFT JOIN messages original ON original.id=l.reply AND original.room=m.room
            LEFT JOIN users sender ON sender.id=original.author
            LEFT JOIN users u ON u.id=m.author WHERE m.room=? AND m.id>? AND m.id<?
            ORDER BY m.id {order} LIMIT 50""",
            (room, after, before or 9223372036854775807),
        ).fetchall()
        return [dict(x, mentions=json.loads(x["mentions"] or "[]"))
                for x in (rows if after else reversed(rows))]


class Message(BaseModel):
    reply: int | None = Field(None, gt=0)
    body: str = Field(min_length=1, max_length=4000)


@router.post("/chat/{kind}/{target}")
def send_message(kind: str, target: int, data: Message, u=user):
    if not data.body.strip():
        raise HTTPException(422, "Введіть повідомлення")
    with (nullcontext() if sales_store.DSN else _chat_writer), db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        room = channel(c, u, kind, target)
        people = chat_members(c, u, kind, target)
        if data.reply is not None:
            check_message(c, room, data.reply)
        mentions = [] if "@" not in data.body else [uid for uid, name in people.items()
                    if uid != u["id"] and re.search(
                        re.escape(f"@{name}#{uid}") + r"(?![0-9])", data.body)]
        mid = c.execute(
            "INSERT INTO messages(room,author,body,stamp) VALUES(?,?,?,?)",
            (room, u["id"], data.body.strip(), db.now()),
        ).lastrowid
        if data.reply or mentions:
            c.execute("INSERT INTO chat_links(mid,reply,mentions) VALUES(?,?,?)",
                      (mid, data.reply, json.dumps(mentions)))
    chat_notify(room, people)
    return {"id": mid}


@router.post("/chat/{kind}/{target}/seen")
def mark_seen(kind: str, target: int, upto: int, u=user):
    with db.connect() as c:
        room = channel(c, u, kind, target)
        changed = c.execute(
            """INSERT INTO chat_seen SELECT ?,room,id FROM messages WHERE room=? AND id=?
            ON CONFLICT(uid,room) DO UPDATE SET upto=excluded.upto WHERE chat_seen.upto<excluded.upto""",
            (u["id"], room, upto),
        ).rowcount
    if changed:
        notify_room(room)
        notify_room(f"inbox:{u['id']}")
    return {"ok": True}


def circle(c, gid, u, public=False):
    r = c.execute("SELECT * FROM circles WHERE id=?", (gid,)).fetchone()
    if not r or (
        u["id"] not in json.loads(r["members"]) and not (public and r["public"])
    ):
        raise HTTPException(403, "Група недоступна")
    return dict(r, members=json.loads(r["members"]), admins=json.loads(r["admins"]))


@router.get("/groups")
def groups(u=user):
    out = []
    with db.connect() as c:
        for r in c.execute("SELECT * FROM circles"):
            if u["id"] in json.loads(r["members"]):
                out.append(circle(c, r["id"], u))
            elif r["public"]:
                out.append(dict(id=r["id"], name=r["name"], icon=r["icon"], join=True))
    return out


class Group(BaseModel):
    name: str = Field(min_length=1, max_length=70)
    icon: str = Field(default="💬", max_length=12)
    public: bool = False
    members: set[int]
    admins: set[int]
    rev: int = 0


@router.post("/groups")
def edit_group(data: Group, gid: int = 0, u=user):
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if gid:
            old = circle(c, gid, u)
            if u["id"] not in old["admins"]:
                raise HTTPException(403)
            if old["rev"] != data.rev:
                raise HTTPException(409, "Оновіть список груп")
        data.members.add(u["id"])
        data.admins.add(u["id"])
        active = {x[0] for x in c.execute("SELECT id FROM users WHERE active=1")}
        if not data.name.strip() or not data.admins <= data.members <= active:
            raise HTTPException(422, "Перевірте назву й учасників")
        args = (
            data.name.strip(),
            data.icon,
            int(data.public),
            json.dumps(sorted(data.members)),
            json.dumps(sorted(data.admins)),
        )
        if gid:
            c.execute(
                "UPDATE circles SET name=?,icon=?,public=?,members=?,admins=?,rev=rev+1 WHERE id=?",
                (*args, gid),
            )
        else:
            gid = c.execute(
                "INSERT INTO circles(name,icon,public,members,admins,rev) VALUES(?,?,?,?,?,1)",
                args,
            ).lastrowid
        return {"id": gid}


@router.post("/groups/{gid}")
def membership(gid: int, join: bool, u=user):
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        g = circle(c, gid, u, join)
        members, admins = set(g["members"]), set(g["admins"])
        if join:
            members.add(u["id"])
        else:
            members.discard(u["id"])
            admins.discard(u["id"])
            if members and not admins:
                raise HTTPException(409, "Спершу призначте іншого адміністратора")
        c.execute(
            "UPDATE circles SET members=?,admins=?,public=?,rev=rev+1 WHERE id=?",
            (
                json.dumps(sorted(members)),
                json.dumps(sorted(admins)),
                int(bool(members and g["public"])),
                gid,
            ),
        )
    return {"ok": True}


def check_message(c, room, mid):
    if not c.execute(
        "SELECT 1 FROM messages WHERE room=? AND id=?", (room, mid)
    ).fetchone():
        raise HTTPException(404)


@router.post("/chat/{kind}/{target}/action")
def interact(kind: str, target: int, mid: int, op: str, u=user):
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        room = channel(c, u, kind, target)
        check_message(c, room, mid)
        if (
            op == "pin"
            and kind == "group"
            and u["id"] in circle(c, target, u)["admins"]
        ):
            c.execute(
                "UPDATE circles SET pin=CASE WHEN pin=? THEN NULL ELSE ? END WHERE id=?",
                (mid, mid, target),
            )
        elif op in ("👍", "❤️", "✅"):
            if not c.execute(
                "DELETE FROM reactions WHERE mid=? AND uid=? AND emoji=?",
                (mid, u["id"], op),
            ).rowcount:
                c.execute(
                    "INSERT INTO reactions VALUES(?,?,?) ON CONFLICT(mid,uid) DO UPDATE SET emoji=excluded.emoji", (mid, u["id"], op)
                )
        else:
            raise HTTPException(403)
    notify_room(room)
    return {"ok": True}


@router.get("/chat/{kind}/{target}/info")
def chat_info(kind: str, target: int, first: int, last: int, u=user):
    with db.connect() as c:
        room = channel(c, u, kind, target)
        now = int(time.time())
        c.execute(
            "INSERT INTO presence VALUES(?,?) ON CONFLICT(uid) DO UPDATE SET t=excluded.t WHERE presence.t<excluded.t-12",
            (u["id"], now),
        )
        pin = (
            c.execute(
                "SELECT body FROM messages WHERE room=? AND id=(SELECT pin FROM circles WHERE id=?)",
                (room, target),
            ).fetchone()
            if kind == "group"
            else None
        )
        people = chat_members(c, u, kind, target)
        return dict(
            members=[dict(id=uid, name=name) for uid, name in people.items() if uid != u["id"]],
            readers=[dict(uid=x["uid"], upto=x["upto"]) for x in c.execute(
                "SELECT uid,upto FROM chat_seen WHERE room=? AND uid<>?", (room, u["id"])
            ) if x["uid"] in people],
            pin=pin[0] if pin else None,
            online=[
                x[0]
                for x in c.execute("SELECT uid FROM presence WHERE t>?", (now - 40,))
                if x[0] in people
            ],
            reactions=[
                dict(x)
                for x in c.execute(
                    "SELECT mid,emoji,count(*) n FROM reactions JOIN messages ON messages.id=mid WHERE room=? AND mid BETWEEN ? AND ? GROUP BY mid,emoji",
                    (room, first, last),
                )
            ],
        )


@router.post("/chat/{kind}/{target}/media")
def add_media(kind: str, target: int, file: UploadFile, u=user, reply: int | None = None):
    mime = file.content_type.split(";")[0] if file.content_type else ""
    name = Path((file.filename or "").replace(chr(92), "/")).name
    document = Path(name).suffix.lower() in {".pdf", ".docx", ".xlsx", ".dwg", ".dxf"}
    if document:
        if len(name) > 240 or any(ord(ch) < 32 for ch in name):
            raise HTTPException(422, "Перевірте назву файлу")
        mime = "application/octet-stream"
    elif mime not in (
        "image/jpeg",
        "image/png",
        "image/webp",
        "audio/mp4",
        "audio/webm",
        "audio/ogg",
    ):
        raise HTTPException(422, "Оберіть фото, аудіо, PDF, DOCX, XLSX, DWG або DXF")
    data = file.file.read(10485761)
    if not data or len(data) > 10485760:
        raise HTTPException(413, "Ліміт 10 МБ")
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        room = channel(c, u, kind, target)
        mid = c.execute(
            "INSERT INTO messages(room,author,body,stamp) VALUES(?,?,?,?)",
            (
                room,
                u["id"],
                name if document else ("Фото" if mime.startswith("image") else "Голосове повідомлення"),
                db.now(),
            ),
        ).lastrowid
        if reply is not None:
            if reply >= mid:
                raise HTTPException(404)
            check_message(c, room, reply)
            c.execute("INSERT INTO chat_links(mid,reply,mentions) VALUES(?,?,?)",
                      (mid, reply, "[]"))
        c.execute("INSERT INTO media VALUES(?,?,?)", (mid, mime, data))
        people = chat_members(c, u, kind, target)
    chat_notify(room, people)
    return {"id": mid}


@router.get("/chat/{kind}/{target}/media/{mid}")
def get_media(kind: str, target: int, mid: int, u=user):
    with db.connect() as c:
        check_message(c, channel(c, u, kind, target), mid)
        r = c.execute("SELECT media.*,m.body FROM media JOIN messages m ON m.id=media.mid WHERE mid=?", (mid,)).fetchone()
        if not r:
            raise HTTPException(404)
        return Response(
            r["data"],
            media_type=r["mime"],
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                **({"Content-Disposition": "attachment; filename*=UTF-8''" + quote(r["body"])}
                   if r["mime"] == "application/octet-stream" else {}),
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )


# In-process wakeups. Message bodies always go through the regular authorized API.

_watchers = {}
_watch_lock = threading.Lock()


# WebSockets carry invalidations, not chat content. The client reads every
# message after its cursor. A fixed window cannot be postponed by new writes.
_pending_refresh = set()
_REFRESH_WINDOW = 0.15


def _flush_room(room, loop):
    with _watch_lock:
        _pending_refresh.discard((room, loop))
        events = [event for owner, event in _watchers.get(room, ()) if owner is loop]
    for event in events:
        event.set()


def notify_room(room):
    with _watch_lock:
        for loop in {owner for owner, _ in _watchers.get(room, ())}:
            key = (room, loop)
            if key in _pending_refresh or loop.is_closed():
                continue
            _pending_refresh.add(key)
            try:
                loop.call_soon_threadsafe(loop.call_later, _REFRESH_WINDOW, _flush_room, room, loop)
            except RuntimeError:
                _pending_refresh.discard(key)
                if not loop.is_closed():
                    raise


def live_access(ws, kind, target):
    u = auth.current_user(ws)
    if not u["rights"]["chat"]:
        raise HTTPException(403, "Чати вимкнено")
    if kind == "inbox" and target == 0:
        return f"inbox:{u['id']}"
    # The authenticated team room does not need another project DB session.
    with (nullcontext() if kind == "team" else db.connect()) as c:
        return channel(c, u, kind, target)


@router.websocket("/chat/{kind}/{target}/live")
async def live(ws: WebSocket, kind: str, target: int):
    origin = urlsplit(ws.headers.get("origin", ""))
    if origin.scheme not in ("http", "https") or origin.netloc != ws.headers.get(
        "host"
    ):
        await ws.close(code=1008)
        return
    try:
        room = await asyncio.to_thread(live_access, ws, kind, target)
    except HTTPException:
        await ws.close(code=1008)
        return
    event = asyncio.Event()
    key = (asyncio.get_running_loop(), event)
    await ws.accept()
    with _watch_lock:
        _watchers.setdefault(room, set()).add(key)
    disconnected = asyncio.create_task(ws.receive())
    changed = None
    try:
        while True:
            changed = asyncio.create_task(event.wait())
            done, _ = await asyncio.wait(
                [changed, disconnected], timeout=20, return_when=asyncio.FIRST_COMPLETED
            )
            if disconnected in done:
                if disconnected.result()["type"] != "websocket.disconnect":
                    await ws.close(code=1008)
                break
            if changed not in done:
                changed.cancel()
                if kind == "inbox":
                    if await asyncio.to_thread(live_access, ws, kind, target) != room:
                        break
                    continue
            event.clear()
            if await asyncio.to_thread(live_access, ws, kind, target) != room:
                break
            await ws.send_text("refresh")
    except HTTPException:
        await ws.close(code=1008)
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass
    finally:
        disconnected.cancel()
        if changed:
            changed.cancel()
        with _watch_lock:
            _watchers[room].discard(key)
            if not any(owner is key[0] for owner, _ in _watchers[room]):
                _pending_refresh.discard((room, key[0]))
            if not _watchers[room]:
                del _watchers[room]


@router.get("/workspace/item")
def workspace_item(ref: str, u=user):
    manager(u)
    with partner_index.items() as c:
        item = c.execute(
            "SELECT ref_key,name,sku,code FROM onec_items WHERE ref_key=? AND deleted=0 AND is_folder=0",
            (ref,),
        ).fetchone()
        if not item:
            raise HTTPException(404, "Позицію не знайдено")
        rate = c.execute("SELECT rate,unit FROM onec_item_rates WHERE ref_key=?", (ref,)).fetchone()
        return {**dict(item), **(dict(rate) if rate else {})}


def workspace_orders(c, term, ids):
    compact = re.sub(r"[\s-]", "", term)
    result = []
    for row in project_views.batch(c, """
        SELECT id, job, vendor, tracking, status FROM supplier_orders WHERE job IN ({})
    """, ids):
        number = re.sub(r"[\s-]", "", row["tracking"] or "").casefold()
        exact = term.lstrip("#№ ") == str(row["id"]) or bool(compact and compact == number)
        if exact or (compact and compact in number) or term in row["vendor"].casefold():
            result.append(dict(row, exact=exact, state=ORDER_STATES[row["status"]]))
    result.sort(key=lambda r: (r["exact"], r["id"]), reverse=True)
    return result[:20]


@router.get("/workspace")
def workspace(q: str = "", u=user):
    term = q.strip()[:160].casefold()
    uid = u["id"]
    tech = u["role"] == "installer"
    tasks = db.q(
        """SELECT t.id,t.title,t.due_date,t.status,t.priority,t.author_id,t.assignee_id,u.name assignee FROM tasks t
      LEFT JOIN users u ON u.id=t.assignee_id
      WHERE (? OR t.assignee_id=? OR t.author_id=?) ORDER BY t.id DESC""",
        (u["role"] == "admin", uid, uid),
    )
    tasks = (
        [
            t
            for t in tasks
            if (term in t["title"].casefold() or term.lstrip("#№ ") == str(t["id"]))
        ]
        if term
        else [t for t in tasks if t["due_date"]]
    )
    for task in tasks:
        task["can_delete"] = can_delete_task(u, task)
        task.pop("author_id")
        task.pop("assignee_id")
    jobs = []
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        visible = project_views.visible(c, u)
        customers = {}
        if not tech and u.get("rights", {}).get("customers", True):
            customers = {r["id"]: r["customer"] or "" for r in project_views.batch(
                c, "SELECT j.id,json_extract(j.payload,'$.meta.customer') customer "
                "FROM jobs j WHERE j.id IN ({})", visible)}
        for jid, row in visible.items():
            customer = str(customers.get(jid, ""))
            if term:
                if term not in (row["name"] + " " + customer).casefold() and term.lstrip("#№ ") != str(jid):
                    continue
            elif tech or not row["expires"] or row["stage"] >= 3:
                continue
            jobs.append(dict(id=jid, name=row["name"], expires=row["expires"], customer=customer))
        if not term:
            return dict(tasks=tasks, jobs=jobs)
        orders = workspace_orders(c, term, visible) if not tech and "supply" in u.get("license", {}).get("modules", ["supply"]) else []
    for rows in (tasks, jobs):
        rows.sort(key=lambda r: str(r["id"]) != term.lstrip("#№ "))
    return dict(tasks=tasks[:20], jobs=jobs[:20], orders=orders)


router.include_router(customer_router)


ORDER_STATES = ["Чернетка", "Замовлено", "В дорозі", "Отримано", "Скасовано"]


class Purchase(BaseModel):
    vendor: str = Field(min_length=1, max_length=120)
    keys: list[str] = Field(min_length=1, max_length=1000)
    rev: int


class Delivery(BaseModel):
    post_all: bool = False
    nova: bool = False
    version: int
    status: int = Field(ge=0, le=4)
    eta: date | None = None
    tracking: str = Field("", max_length=120)
    note: str = Field("", max_length=500)


def reservations(c, jid):
    return {
        x["key"]
        for r in c.execute(
            "SELECT lines FROM supplier_orders WHERE job=? AND status<>4", (jid,)
        )
        for x in json.loads(r["lines"])
    }


def goods(p):
    return {
        k: dict(
            key=k,
            name=x.get("name") or x.get("sku") or "Без назви",
            sku=x.get("sku"),
            site=x.get("site"),
            unit=x.get("unit") or "шт",
            qty=float(x.get("qty") or 1),
            price=float(x.get("price") or 0),
        )
        for k, x in p["items"].items()
        if not x.get("is_work")
    }


def insert_draft(c, u, job, rev, vendor, lines):
    require_action(u, "order_create")
    oid = c.execute(
        "INSERT INTO supplier_orders(job,source_rev,vendor,lines,status,version,updated,actor) VALUES(?,?,?,?,0,1,?,?)",
        (job, rev, vendor, json.dumps(lines), db.now(), u["id"]),
    ).lastrowid
    audit(c, u, f"Закупівля №{oid} · Чернетка · {vendor}", job)
    return oid


def draft_groups(c, u, job, rev, project):
    taken = reservations(c, job)
    groups = {}
    skipped = 0
    for key, line in goods(project).items():
        if key in taken:
            continue
        vendor = " ".join((line["site"] or "").split())
        if not vendor or len(vendor) > 120 or line["price"] <= 0:
            skipped += 1
            continue
        groups.setdefault(vendor.casefold(), (vendor, []))[1].append(line)
    ids = [insert_draft(c, u, job, rev, vendor, lines) for vendor, lines in groups.values()]
    if ids or skipped:
        msg = f"Проєкт №{job} · Нових чернеток закупівель: {len(ids)}"
        if skipped:
            msg += f" · Перевірте ціну або постачальника для {skipped} поз."
        alert(c, project["lead"], msg, f"drafts:{job}:{rev}:{ids[0] if ids else 0}")
    return dict(ids=ids, skipped=skipped)


@router.post("/orders/{job:int}/prepare")
def prepare_orders(job: int, rev: int, u=user):
    require_action(u, "order_create")
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row, project = read(c, job, u)
        if row["rev"] != rev or project["stage"] != 3:
            raise HTTPException(409, "Оновіть проєкт і перевірте етап погодження")
        return draft_groups(c, u, job, rev, project)


def compare_lines(items, lines):
    changes = []
    for index, line in enumerate(lines):
        current = items.get(line["key"])
        if current == line:
            continue
        change = {"index": index, "removed": current is None}
        if current:
            change["fields"] = {key: current[key] for key in current if current[key] != line.get(key)}
        changes.append(change)
    return changes


@router.get("/orders")
def procurement(job: int = 0, u=user) -> dict:
    manager(u)
    result = []
    available = []
    with (nullcontext() if sales_store.DSN else _bulk_reads), db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        if job:
            row, p = read(c, job, u)
            taken = reservations(c, job)
            available = [x for k, x in goods(p).items() if k not in taken]
        cache = {}
        for r, j, p, lines, watch, remaining, draft in project_views.orders(c, u, job):
            if r["job"] not in cache:
                cache[r["job"]] = goods(p)
            items = cache[r["job"]]
            name = j["name"]
            changes = compare_lines(items, lines)
            result.append(
                dict(
                    r,
                    lines=lines,
                    watch=dict(watch) if watch else None,
                    posted=not any(remaining),
                    partial=any(remaining)
                    and any(
                        n < Decimal(str(x["qty"])) for n, x in zip(remaining, lines)
                    ),
                    remaining=[float(n) for n in remaining],
                    draft=json.loads(draft["counts"]) if draft else None,
                    project=name,
                    archived=j["archived"],
                    changed=bool(changes),
                    changes=changes,
                    open_total=round(sum(float(q) * x["price"] for q, x in zip(remaining, lines)), 2),
                    total=round(sum(x["price"] * x["qty"] for x in lines), 2),
                    late=bool(
                        r["eta"]
                        and r["eta"] < date.today().isoformat()
                        and r["status"] < 3
                    ),
                )
            )
    return dict(
        orders=result,
        nova_ready=bool(os.getenv("NOVA_POSHTA_API_KEY", "").strip()),
        available=available,
        states=ORDER_STATES,
        rev=row["rev"] if job else None,
        approved=bool(job and json.loads(row["payload"])["stage"] == 3),
    )


@router.post("/orders/{job:int}")
def purchase(job: int, data: Purchase, u=user):
    require_action(u, "order_create")
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        r, p = read(c, job, u)
        items = goods(p)
        keys = set(data.keys)
        if r["rev"] != data.rev or keys & reservations(c, job):
            raise HTTPException(
                409, "Кошторис або закупівлі змінились. Оновіть список."
            )
        if (
            not data.vendor.strip()
            or not keys <= items.keys()
            or any(items[k]["price"] <= 0 for k in keys)
        ):
            raise HTTPException(
                422, "Перевірте постачальника і закупівельні ціни товарів"
            )
        lines = [x for k, x in items.items() if k in keys]
        oid = insert_draft(c, u, job, data.rev, data.vendor.strip(), lines)
    return {"id": oid}


@router.put("/orders/{oid:int}")
def delivery(oid: int, data: Delivery, u=user):
    require_action(u, "order_edit")
    if data.post_all:
        require_action(u, "receive")
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        r = c.execute("SELECT * FROM supplier_orders WHERE id=?", (oid,)).fetchone()
        if not r:
            raise HTTPException(404)
        _, p = read(c, r["job"], u, True)
        if data.status == 3 and r["status"] != 3:
            require_action(u, "receive")
        if (
            data.status in (3, 4)
            or re.sub(r"\s", "", data.tracking)
            != re.sub(r"\s", "", r["tracking"] or "")
        ) and c.execute(
            "SELECT 1 FROM receiving_drafts WHERE oid=?", (oid,)
        ).fetchone():
            raise HTTPException(
                409,
                "Спочатку відновіть чернетку приймання та завершіть або обнуліть підрахунок.",
            )
        if r["version"] != data.version or r["status"] == 4:
            raise HTTPException(409, "Оновіть список замовлень")
        c.execute(
            "UPDATE supplier_orders SET status=?,eta=?,tracking=?,note=?,version=version+1,updated=?,actor=? WHERE id=?",
            (
                data.status,
                data.eta.isoformat() if data.eta else None,
                data.tracking.strip(),
                data.note.strip(),
                db.now(),
                u["id"],
                oid,
            ),
        )
        if (
            data.status == 4
            or (data.status == 3)
            != (not any(outstanding(c, oid, json.loads(r["lines"]))))
        ) and c.execute("SELECT 1 FROM assets WHERE oid=?", (oid,)).fetchone():
            raise HTTPException(
                409, "Товар уже на складі. Змінити статус отримання неможливо."
            )
        if data.post_all:
            if data.status != 3:
                raise HTTPException(422, "Для оприбуткування підтвердьте отримання")
            left = outstanding(c, oid, json.loads(r["lines"]))
            if not any(left):
                raise HTTPException(409, "Уже оприбутковано")
            stock_in(c, oid, left, u)
        if data.nova and data.status != 4:
            number = re.sub(r"\s", "", data.tracking)
            if not re.fullmatch(r"[0-9]{14}", number):
                raise HTTPException(422, "Вкажіть 14 цифр ТТН Нової пошти")
            c.execute(
                "INSERT INTO np_watch(oid,number) VALUES(?,?) ON CONFLICT(oid) DO UPDATE SET number=excluded.number,status=NULL,checked=NULL WHERE np_watch.number<>excluded.number",
                (oid, number),
            )
        else:
            c.execute("DELETE FROM np_watch WHERE oid=?", (oid,))
        msg = f"Закупівля №{oid} · {ORDER_STATES[data.status]}"
        if data.post_all:
            msg += " · Оприбутковано повністю"
        details = []
        for title, old, new in (
            ("Статус", ORDER_STATES[r["status"]], ORDER_STATES[data.status]),
            ("ТТН", r["tracking"], data.tracking.strip()),
            ("Доставка", r["eta"], data.eta and data.eta.isoformat()),
        ):
            if (old or "") != (new or ""):
                details.append(f"{title} {old or '—'} → {new or '—'}")
        audit(c, u, " · ".join([msg, *details]), r["job"])
        if (data.post_all or r["status"] != data.status) and p["lead"] != u["id"]:
            alert(c, p["lead"], msg, f"order:{oid}:{data.version}")
    return {"ok": True}


def poll_receivables():
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        finance.reminders(c, date.today(), alert)


class ReminderRule(BaseModel):
    days: Literal[0, 8, 31, 61]


@router.post("/finance/reminder")
def set_reminder(data: ReminderRule, u=admin):
    finance.guard(u)
    db.kv_set(finance.preference(u["id"]), data.days)
    return {"days": data.days}


@router.get("/finance")
def finance_report(start: date | None = None, end: date | None = None,
                   lead: int | None = None, stage: int | None = None,
                   excel: bool = False, u=admin):
    finance.guard(u)
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        data = finance.report(c, financial, start, end, lead, stage)
        rule = c.execute("SELECT value FROM kv WHERE key=?", (finance.preference(u["id"]),)).fetchone()
        data["reminder"] = int(rule["value"]) if rule else 0
    return finance.export(data, STAGES) if excel else data


@router.post("/finance")
def add_finance(data: finance.Entry, u=admin):
    finance.guard(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        created = finance.post(c, data, u, db.now())
        if created:
            audit(c, u, f"{finance.KINDS[data.kind]} · {data.amount} грн · {data.token}", data.job)
    return dict(created=created)


@router.post("/finance/{token}/void")
def cancel_finance(token: str, u=admin):
    finance.guard(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT job FROM project_ledger WHERE token=?", (token,)).fetchone()
        if not row:
            raise HTTPException(404, "Запис не знайдено")
        finance.ensure_open(c, row["job"])
        if not c.execute("""UPDATE project_ledger SET void_by=?,void_at=?
                            WHERE token=? AND void_at IS NULL""", (u["id"], db.now(), token)).rowcount:
            raise HTTPException(409, "Операцію вже скасовано")
        audit(c, u, f"Скасовано фінансову операцію · {token}", row["job"])
    return {"ok": True}


@router.get("/dashboard")
def dashboard(u=admin):
    if u["role"] != "admin":
        raise HTTPException(403)
    today = date.today().isoformat()
    staff = db.q(
        """SELECT u.id,u.name,count(t.id) tasks,
        coalesce(sum(CASE WHEN t.due_date<>'' AND t.due_date<? THEN 1 ELSE 0 END),0) late
        FROM users u LEFT JOIN tasks t ON t.assignee_id=u.id AND t.status!='done'
        WHERE u.active=1 GROUP BY u.id,u.name ORDER BY tasks DESC,u.name""",
        (today,),
    )
    jobs = []
    for r in db.q(
        "SELECT id,payload FROM jobs WHERE archived=0 ORDER BY modified DESC"
    ):
        p = json.loads(r["payload"])
        jobs.append(
            dict(
                id=r["id"],
                name=p["name"],
                lead=p["lead"],
                stage=p["stage"],
                **financial(p),
            )
        )
    orders = db.q1(
        """SELECT count(*) pending,count(CASE WHEN status=2 THEN 1 END) transit,
        count(CASE WHEN eta<? THEN 1 END) late FROM supplier_orders WHERE status IN (1,2)""",
        (today,),
    )
    return dict(staff=staff, jobs=jobs, orders=orders)


def track_shipments():
    key = os.getenv("NOVA_POSHTA_API_KEY", "").strip()
    if not key:
        return
    rows = db.q(
        """SELECT w.* FROM np_watch w JOIN supplier_orders o ON w.oid=o.id WHERE o.status IN (1,2)"""
    )
    for offset in range(0, len(rows), 50):
        batch = rows[offset : offset + 50]
        docs = [{"DocumentNumber": n} for n in sorted({r["number"] for r in batch})]
        try:
            resp = httpx.post(
                "https://api.novaposhta.ua/v2.0/json/",
                json={
                    "apiKey": key,
                    "modelName": "TrackingDocument",
                    "calledMethod": "getStatusDocuments",
                    "methodProperties": {"Documents": docs},
                },
                timeout=12,
            )
            resp.raise_for_status()
            obj = resp.json()
            if not obj.get("success"):
                raise ValueError()
            results = {str(x["Number"]): x for x in obj["data"]}
        except (httpx.HTTPError, TypeError, KeyError, ValueError, AttributeError):
            results = {}
        with db.connect() as c:
            for row in batch:
                x = results.get(row["number"], {})
                status = str(x.get("Status") or "Не вдалося перевірити ТТН")[:300]
                oid = row["oid"]
                if not c.execute(
                    "UPDATE np_watch SET status=?,checked=? WHERE oid=? AND number=?",
                    (status, db.now(), oid, row["number"]),
                ).rowcount:
                    continue
                if str(x.get("StatusCode")) in ("7", "8", "9", "10", "11"):
                    j = c.execute(
                        "SELECT j.payload FROM jobs j JOIN supplier_orders o ON j.id=o.job WHERE o.id=? AND o.status IN (1,2)",
                        (oid,),
                    ).fetchone()
                    if j:
                        alert(
                            c,
                            json.loads(j["payload"])["lead"],
                            f"Нова пошта · закупівля №{oid} · {status}",
                            f"arrival:{oid}:{row['number']}",
                        )


def movement(c, aid, action, qty, u, holder=None):
    c.execute(
        "INSERT INTO movements(asset,action,qty,actor,holder,stamp) VALUES(?,?,?,?,?,?)",
        (aid, action, str(qty), u["id"], holder, db.now()),
    )


def outstanding(c, oid, lines):
    left = [Decimal(str(x["qty"])) for x in lines]
    for row in c.execute("SELECT line,qty FROM assets WHERE oid=?", (oid,)):
        left[row["line"]] -= Decimal(row["qty"])
    return left


class Receipt(BaseModel):
    number: str = Field(pattern=r"^[0-9]{14}$")
    counts: list[Decimal] = Field(min_length=1, max_length=1000)
    partial: bool = False


def receipt_order(c, oid, u, version=None):
    o = c.execute("SELECT * FROM supplier_orders WHERE id=?", (oid,)).fetchone()
    if not o:
        raise HTTPException(404)
    _, project = read(c, o["job"], u, True)
    if o["status"] == 4 or version is not None and version != o["version"]:
        raise HTTPException(409, "Замовлення змінилось. Повторно відкрийте приймання.")
    return o, project, json.loads(o["lines"])


def product_key(x):
    sku = str(x.get("sku") or "").strip().upper()
    return "sku:" + sku if sku else "name:" + x["name"].strip().casefold()


class Binding(BaseModel):
    code: str = Field(min_length=1, max_length=128)
    line: int = Field(ge=0)
    remove: bool = False


@router.get("/orders/{oid:int}/prices")
def order_prices(oid: int, request: Request, u=user):
    manager(u)
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        order, _, lines = receipt_order(c, oid, u)
    prices = []
    with closing(request.app.state.catalog._connect()) as source:
        source.execute("BEGIN")
        for line in lines:
            sku = str(line.get("sku") or "").strip()
            if not sku:
                prices.append(None)
                continue
            # Match the actual supplier and SKU. Never choose between conflicting prices.
            rows = source.execute(
                """SELECT DISTINCT price FROM products
                   WHERE sku=? AND site_name=? AND price>0 LIMIT 2""",
                (sku, order["vendor"]),
            ).fetchall()
            prices.append(float(rows[0][0]) if len(rows) == 1 else None)
    return dict(prices=prices, version=order["version"])


@router.post("/barcodes/{oid:int}")
def barcodes(oid: int, data: Binding | None = None, u=user):
    require_action(u, "receive")
    manager(u)
    with db.connect() as c:
        if data:
            c.execute("BEGIN IMMEDIATE")
        o, _, lines = receipt_order(c, oid, u)
        vendor = o["vendor"].strip().casefold()
        if data:
            code = data.code.strip().upper()
            if (
                data.line >= len(lines)
                or not code
                or code.startswith("CVIT-")
                or code == o["tracking"]
                or any(code == str(x.get("sku") or "").strip().upper() for x in lines)
            ):
                raise HTTPException(422, "Перевірте код і позицію")
            key = product_key(lines[data.line])
            if data.remove:
                if u["role"] != "admin":
                    raise HTTPException(403)
                c.execute(
                    "DELETE FROM barcode_map WHERE vendor=? AND product=? AND code=?",
                    (vendor, key, code),
                )
            else:
                try:
                    c.execute(
                        "INSERT INTO barcode_map VALUES(?,?,?,?)",
                        (vendor, code, key, u["id"]),
                    )
                except sqlite3.IntegrityError:
                    raise HTTPException(409, "Цей код уже прив’язано у постачальника")
            audit(
                c,
                u,
                "Видалення штрихкоду" if data.remove else "Прив’язка штрихкоду",
                o["job"],
            )
        keys = [product_key(x) for x in lines]
        return [
            {
                "code": r["code"],
                "indices": [i for i, k in enumerate(keys) if k == r["product"]],
            }
            for r in c.execute(
                "SELECT code,product FROM barcode_map WHERE vendor=?", (vendor,)
            )
            if r["product"] in keys
        ]


def check_counts(o, data, left):
    if re.sub(r"\s", "", o["tracking"] or "") != data.number:
        raise HTTPException(409, "ТТН змінилась")
    if len(data.counts) != len(left) or any(
        q < 0 or q > n or q.as_tuple().exponent < -10 for q, n in zip(data.counts, left)
    ):
        raise HTTPException(422, "Перевірте кількість і залишок закупівлі")


@router.put("/receive/{oid:int}/draft")
def save_count(oid: int, version: int, data: Receipt, u=user):
    require_action(u, "receive")
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        o, _, lines = receipt_order(c, oid, u, version)
        left = outstanding(c, oid, lines)
        if not any(left):
            raise HTTPException(409, "Уже оприбутковано")
        check_counts(o, data, left)
        if any(data.counts):
            c.execute(
                "INSERT INTO receiving_drafts VALUES(?,?,?,?) ON CONFLICT(oid) DO UPDATE SET counts=excluded.counts,author=excluded.author,stamp=excluded.stamp",
                (oid, json.dumps([float(v) for v in data.counts]), u["id"], db.now()),
            )
        else:
            c.execute("DELETE FROM receiving_drafts WHERE oid=?", (oid,))
        c.execute("UPDATE supplier_orders SET version=version+1 WHERE id=?", (oid,))
    return {"version": version + 1}


def stock_in(c, oid, counts, u):
    for n, qty in enumerate(counts):
        if not qty:
            continue
        aid = c.execute(
            "INSERT INTO assets(oid,line,qty,state,version) VALUES(?,?,?,0,1)",
            (oid, n, str(qty)),
        ).lastrowid
        movement(c, aid, "Приймання", qty, u)


@router.post("/receive/{oid:int}")
def receive(oid: int, version: int, u=user, receipt: Receipt | None = None):
    require_action(u, "receive")
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        o, project, lines = receipt_order(c, oid, u, version)
        left = outstanding(c, oid, lines)
        if not any(left):
            raise HTTPException(409, "Уже оприбутковано")
        if receipt:
            check_counts(o, receipt, left)
            counts = receipt.counts
            if not any(counts) or (not receipt.partial and counts != left):
                raise HTTPException(422, "Підтвердьте часткове приймання")
        else:
            if (
                o["status"] != 3
                or c.execute(
                    "SELECT 1 FROM receiving_drafts WHERE oid=?", (oid,)
                ).fetchone()
            ):
                raise HTTPException(409, "Відкрийте приймання за ТТН")
            counts = left
        complete = counts == left
        c.execute(
            "UPDATE supplier_orders SET status=?,version=version+1,updated=?,actor=? WHERE id=?",
            (3 if complete else 2, db.now(), u["id"], oid),
        )
        stock_in(c, oid, counts, u)
        c.execute("DELETE FROM receiving_drafts WHERE oid=?", (oid,))
        msg = (
            "Оприбутковано повністю" if complete else "Часткове приймання"
        ) + f" · закупівля №{oid}"
        if not complete:
            shortages = [f"{x['name'][:48]} × {n-q:g} {x['unit'][:8]}"
                         for x, n, q in zip(lines, left, counts) if n > q]
            msg += f" · Залишилось позицій: {len(shortages)} · " + ", ".join(shortages[:3])
        status = 3 if complete else 2
        transition = "" if status == o["status"] else (
            f" · Статус {ORDER_STATES[o['status']]} → {ORDER_STATES[status]}")
        audit(c, u, msg + transition, o["job"])
        if project["lead"] != u["id"]:
            alert(c, project["lead"], msg, f"receipt:{oid}:{version}")
    return {"ok": True, "complete": complete}


@router.get("/warehouse")
def warehouse(u=user) -> list[dict]:
    with (nullcontext() if sales_store.DSN else _bulk_reads), db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        rows = list(project_views.inventory(c, u))
    warranty_days(rows)
    return rows


def warranty_days(rows):
    today = date.today()
    for a in rows:
        a["days"] = (
            (date.fromisoformat(a["warranty"]) - today).days if a["warranty"] else None
        )


@router.get("/warehouse/overview")
def warehouse_overview(u=user) -> dict:
    with (nullcontext() if sales_store.DSN else _bulk_reads), db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        rows = list(project_views.inventory(c, u))
        tech = u["role"] == "installer"
        places = sorted({r["place"] for r in rows}) if tech else wh.locations(c)
        levels = [] if tech else wh.levels(c, rows)
    warranty_days(rows)
    return dict(rows=rows, places=places, levels=levels)


@router.post("/warehouse/places")
def add_place(data: wh.Place, u=user):
    require_action(u, "stock_edit")
    manager(u)
    name = " ".join(data.name.split())
    if not name:
        raise HTTPException(422, "Введіть назву складу")
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        if name.casefold() in {x.casefold() for x in wh.locations(c)}:
            raise HTTPException(409, "Такий склад уже є")
        c.execute("INSERT INTO stock_places(name) VALUES(?)", (name,))
        audit(c, u, "Створено склад · " + name)
    return dict(name=name)


@router.put("/warehouse/{aid:int}/minimum")
def set_minimum(aid: int, data: wh.Minimum, u=user):
    require_action(u, "stock_edit")
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        wh.require_place(c, data.place)
        row = c.execute("""SELECT a.line,o.lines,o.job FROM assets a
                         JOIN supplier_orders o ON o.id=a.oid WHERE a.id=?""", (aid,)).fetchone()
        if not row:
            raise HTTPException(404)
        read(c, row["job"], u, True)
        product, unit = wh.key(json.loads(row["lines"])[row["line"]])
        args = (data.place, product, unit)
        if data.amount:
            c.execute("""INSERT INTO stock_minimum VALUES(?,?,?,?)
              ON CONFLICT(place,product,unit) DO UPDATE SET minimum=excluded.minimum""",
                      (*args, str(data.amount)))
        else:
            c.execute("DELETE FROM stock_minimum WHERE place=? AND product=? AND unit=?", args)
        audit(c, u, f"Мінімум · {data.place} · {product} · {data.amount} {unit}", row["job"])
    return {"ok": True}


@router.post("/warehouse/count")
def count_inventory(data: wh.Stocktake, u=user):
    require_action(u, "stock_edit")
    manager(u)
    counts = {x.asset: x for x in data.counts}
    if len(counts) != len(data.counts):
        raise HTTPException(422, "Повтор партії у звірці")
    differences = 0
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        wh.require_place(c, data.place)
        jobs = set()
        for item in counts.values():
            row = c.execute("""SELECT a.*,o.job FROM assets a JOIN supplier_orders o
                               ON a.oid=o.id WHERE a.id=?""", (item.asset,)).fetchone()
            if not row:
                raise HTTPException(404)
            if row["job"] not in jobs:
                read(c, row["job"], u, True)
                jobs.add(row["job"])
            if (row["version"] != item.version or row["state"] > 1
                    or wh.place_for(c, item.asset) != data.place):
                raise HTTPException(409, "Партія змінилася. Оновіть склад перед звіркою.")
            diff = item.qty - Decimal(row["qty"])
            differences += int(bool(diff))
            action = f"Інвентаризація · {data.place} · облік {row['qty']} · факт {item.qty} · різниця {diff:+f}"
            movement(c, item.asset, action, item.qty, u)
            c.execute("UPDATE assets SET version=version+1 WHERE id=?", (item.asset,))
        audit(c, u, f"Інвентаризація · {data.place} · партій {len(counts)} · розбіжностей {differences}")
    return dict(checked=len(counts), differences=differences)


class Move(BaseModel):
    destination: str | None = Field(None, max_length=64)
    version: int
    action: str
    qty: Decimal = Field(gt=0, max_digits=24, decimal_places=10)
    serial: str = Field("", max_length=160)
    warranty: date | None = None
    holder: int | None = None


@router.post("/warehouse/{aid:int}")
def move(aid: int, data: Move, u=user):
    require_action(u, "stock_edit")
    manager(u)
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        a = c.execute(
            "SELECT a.*,o.job FROM assets a JOIN supplier_orders o ON a.oid=o.id WHERE a.id=?",
            (aid,),
        ).fetchone()
        if not a:
            raise HTTPException(404)
        _, p = read(c, a["job"], u, True)
        if a["version"] != data.version:
            raise HTTPException(409, "Оновіть залишки")
        transitions = {
            (0, "reserve"): (1, "Резерв"),
            (1, "release"): (0, "Зняття резерву"),
            (1, "issue"): (2, "Видача"),
            (2, "return"): (1, "Повернення"),
            (2, "install"): (3, "Встановлено"),
        }
        state, label = transitions.get(
            (a["state"], data.action),
            (a["state"], "Облік" if data.action == "edit" else None),
        )
        origin = wh.place_for(c, aid)
        if data.action == "transfer":
            wh.require_place(c, data.destination)
            if a["state"] > 1 or origin == data.destination:
                raise HTTPException(422, "Оберіть інший склад для вільної або резервної партії")
            label = f"Переміщення · {origin} → {data.destination}"
        holder = a["holder"] if state >= 2 else None
        if data.action == "issue":
            holder = data.holder
            if (
                holder not in p["team"]
                or not c.execute(
                    "SELECT 1 FROM users WHERE id=? AND role='installer' AND active=1",
                    (holder,),
                ).fetchone()
            ):
                raise HTTPException(422, "Додайте монтажника до команди проєкту")
        remain = Decimal(a["qty"]) - data.qty
        serial = (data.serial.strip().upper() or None) if "serial" in data.model_fields_set else a["serial"]
        warranty = (data.warranty.isoformat() if data.warranty else None) if "warranty" in data.model_fields_set else a["warranty"]
        if (
            not label
            or remain < 0
            or (remain and (a["state"] >= 2 or a["serial"]))
            or (serial and data.qty != 1)
        ):
            raise HTTPException(
                422,
                "Перевірте кількість та дію. Серійний номер задається для однієї одиниці.",
            )
        if remain:
            rest = c.execute(
                "INSERT INTO assets(oid,line,qty,state,warranty,version) VALUES(?,?,?,?,?,1)",
                (a["oid"], a["line"], str(remain), a["state"], a["warranty"]),
            ).lastrowid
            wh.put(c, rest, origin)
            movement(c, rest, f"Залишок з партії №{aid} · {origin}", remain, u)
        if data.action == "transfer":
            wh.put(c, aid, data.destination)
        try:
            c.execute(
                "UPDATE assets SET qty=?,state=?,holder=?,serial=?,warranty=?,version=version+1 WHERE id=?",
                (
                    str(data.qty),
                    state,
                    holder,
                    serial,
                    warranty,
                    aid,
                ),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Такий серійний номер уже є на складі")
        movement(c, aid, label, data.qty, u, holder or a["holder"])
        audit(c, u, f"{label} · партія №{aid}", a["job"])
    return {"ok": True}


class TrackingScan(BaseModel):
    number: str = Field(max_length=48)
    version: int
    replace: bool = False


@router.post("/orders/{oid:int}/scan")
def scan_tracking(oid: int, data: TrackingScan, u=user):
    require_action(u, "order_edit")
    manager(u)
    number = re.sub(r"\s", "", data.number)
    if not re.fullmatch(r"[0-9]{14}", number):
        raise HTTPException(422, "Потрібен штрихкод ТТН із 14 цифр")
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        order = c.execute("SELECT * FROM supplier_orders WHERE id=?", (oid,)).fetchone()
        if not order:
            raise HTTPException(404)
        read(c, order["job"], u)
        if order["version"] != data.version or order["status"] == 4:
            raise HTTPException(
                409, "Замовлення змінилось або скасоване. Оновіть сторінку."
            )
        old = re.sub(r"\s", "", order["tracking"] or "")
        if (
            old != number
            and c.execute(
                "SELECT 1 FROM receiving_drafts WHERE oid=?", (oid,)
            ).fetchone()
        ):
            raise HTTPException(
                409, "Завершіть або обнуліть підрахунок перед заміною ТТН"
            )
        if old and old != number and not data.replace:
            raise HTTPException(409, "У замовленні вже є ТТН")
        c.execute(
            "UPDATE supplier_orders SET tracking=?,version=version+1,updated=?,actor=? WHERE id=?",
            (number, db.now(), u["id"], oid),
        )
        c.execute(
            """INSERT INTO np_watch(oid,number) VALUES(?,?)
          ON CONFLICT(oid) DO UPDATE SET number=excluded.number,status=NULL,checked=NULL
          WHERE np_watch.number<>excluded.number""",
            (oid, number),
        )
        audit(c, u, f"Збережено ТТН сканером · закупівля №{oid} · {old or '—'} → {number}", order["job"])
    return {"number": number, "version": data.version + 1}
