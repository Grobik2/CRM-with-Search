"""Personal notification feed. Bell acknowledgements never create chat receipts."""
import re

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

import project_views
from . import project_store as db


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tasks: bool = True
    projects: bool = True
    prices: bool = True
    chats: bool = True
    other: bool = True
    sound: bool = False


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    upto: int = Field(ge=0, le=2**63-1)
    chat: int = Field(ge=0, le=2**63-1)


def check_account(account, u):
    if u["id"] != account:
        raise HTTPException(409, "Змінився користувач. Оновіть сторінку.")


def key(u):
    return f"workspace.v1.notifications.{u['id']}"


def preferences(c, u):
    row = c.execute("SELECT value FROM kv WHERE key=?", (key(u),)).fetchone()
    return Options.model_validate_json(row["value"]) if row else Options()


def feed(c, u, recent_only=False):
    uid = u["id"]
    sql = "SELECT id,stamp,msg,token,seen FROM alerts WHERE recipient=?"
    if recent_only:
        rows = c.execute(sql + " ORDER BY id DESC LIMIT 60", (uid,))
    else:
        rows = c.execute(sql + """ AND (seen=0 OR id IN (
            SELECT id FROM alerts WHERE recipient=? ORDER BY id DESC LIMIT 60))
            ORDER BY id DESC""", (uid, uid))
    items = [dict(row) for row in rows]
    tasks, jobs = set(), set()
    for a in items:
        token = a.pop("token") or ""
        parts = token.split(":", 3)
        kind = parts[0]
        a.update(category="other", href="")
        if kind in ("assigned", "task"):
            a["task"] = int(parts[1])
            tasks.add(a["task"])
        elif kind in ("kp", "deadline", "share", "drafts") or re.fullmatch(r"\d{4}-\d\d-\d\d", kind):
            a["job"] = int(parts[1])
            jobs.add(a["job"])
            a["category"] = "prices" if kind[0].isdigit() else "projects"
            if kind == "deadline":
                a["deadline"] = parts[2]
        elif kind == "aging":
            if u["role"] != "admin" or "finance" not in u.get("license", {}).get("modules", ["finance"]):
                a["hidden"] = True
            else:
                a["href"] = "/projects?section=finance"
        elif kind == "sync" and u["role"] != "admin":
            a["hidden"] = True
        elif kind in ("arrival", "order", "receipt"):
            a["href"] = "/projects?section=orders"
    titles = {r["id"]: r["title"] for r in project_views.batch(
        c, "SELECT id,title,assignee_id FROM tasks WHERE id IN ({})", tasks)
        if r["assignee_id"] == uid}
    visible = project_views.visible(c, u, board=True, ids=jobs)
    result = []
    for a in items:
        if a.pop("hidden", False):
            continue
        if "task" in a:
            tid = a.pop("task")
            if tid not in titles:
                continue
            a.update(category="tasks", href=f"/crm/?view=board#task-{tid}")
            if a["msg"].startswith("Призначено"):
                a["msg"] += " · " + titles[tid]
        elif "job" in a:
            jid = a.pop("job")
            job = visible.get(jid)
            if not job or (a["category"] == "prices" and job["lead"] != uid):
                continue
            if "deadline" in a and (job["stage"] == 5 or job["deadline"] != a.pop("deadline")):
                continue
            a["href"] = f"/projects?job={jid}"
        if u["role"] == "installer" and a["category"] in ("prices", "other"):
            continue
        result.append(a)
    return result


def center(u):
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        options = preferences(c, u)
        items = [a for a in feed(c, u) if getattr(options, a["category"])]
        upto = max((a["id"] for a in items), default=0)
        rooms = project_views.inbox(c, u, False, center=True) if u.get("rights", {}).get("chat", True) else []
        row = c.execute("SELECT value FROM kv WHERE key=?", (key(u)+".seen",)).fetchone()
        seen = int(row["value"]) if row else 0
        chat = 0
        for room in rooms:
            if not options.chats or room["latest"] <= seen:
                continue
            chat = max(chat, room["latest"])
            label = room["label"]
            title = room["title"] or "Чат"
            items.append(dict(id=room["latest"], category="chats", stamp=room["stamp"],
                              msg=f"{title} · непрочитаних повідомлень {room['n']}",
                              href="/projects?chat="+label, seen=0))
    items.sort(key=lambda a: (not a["seen"], a["stamp"], a["id"]), reverse=True)
    return dict(account=u["id"], options=options, items=items[:60], upto=upto, chat=chat,
                unread=sum(not a["seen"] for a in items), messages=sum(r["n"] for r in rooms))


def acknowledge(data, u):
    with db.connect() as c:
        c.execute("BEGIN IMMEDIATE")
        options = preferences(c, u)
        ids = [(u["id"], a["id"]) for a in feed(c, u)
               if not a["seen"] and a["id"] <= data.upto and getattr(options, a["category"])]
        if ids:
            c.executemany("UPDATE alerts SET seen=1 WHERE recipient=? AND id=?", ids)
        if data.chat and options.chats and u.get("rights", {}).get("chat", True):
            ceiling = c.execute("SELECT coalesce(max(id),0) FROM messages").fetchone()[0]
            c.execute("""INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE
                SET value=excluded.value WHERE CAST(kv.value AS BIGINT)<CAST(excluded.value AS BIGINT)""",
                (key(u)+".seen", str(min(data.chat, ceiling))))
