"""Read the project audit log and compare saved estimates on demand."""
import json
import re

from fastapi import HTTPException

from . import project_store as db
from .access import manager
from .customers import STAGES

PAGE = 30
SOURCES = """ FROM events e
    LEFT JOIN jobs j ON j.id=e.job
    LEFT JOIN job_summary s ON s.job=j.id AND s.rev=j.rev
    LEFT JOIN users a ON a.id=e.actor """
PROJECT_ACTIONS = (
    "Версія ", "Закупівля №", "Збережено ТТН сканером", "Оприбутковано повністю",
    "Часткове приймання", "Вкладення", "Копіювання вкладень", "Прив’язка штрихкоду",
    "Видалення штрихкоду", "Відновлення",
)


def scope(u):
    manager(u)
    if u["role"] == "admin":
        return "1=1", []
    # Unknown and administrative actions stay private by default.
    prefixes = " OR ".join(f"substr(e.action,1,{len(p)})=?" for p in PROJECT_ACTIONS)
    return """j.archived=0 AND (j.owner=? OR s.lead=? OR
        EXISTS(SELECT 1 FROM json_each(s.team) WHERE value=?)) AND (""" + prefixes + ")", (
        [u["id"]] * 3 + list(PROJECT_ACTIONS))


def revision(action):
    match = re.fullmatch(r"Версія ([1-9][0-9]{0,9})", action)
    return int(match[1]) if match else None


def feed(u, actor, job, start, end, before):
    where, args = scope(u)
    if start and end and start > end:
        raise HTTPException(422, "Початкова дата має бути не пізніше кінцевої")
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        result = {}
        if not before:
            for key, fields in (("people", "e.actor AS id,a.name"), ("jobs", "e.job AS id,s.name")):
                sql = "SELECT DISTINCT " + fields + SOURCES + " WHERE " + where + " ORDER BY 2,1"
                result[key] = [dict(r) for r in c.execute(sql, tuple(args)) if r["id"] is not None]
        for condition, value in (("e.actor=?", actor), ("e.job=?", job), ("e.id<?", before),
                                 ("e.stamp>=?", start and start.isoformat()),
                                 ("substr(e.stamp,1,10)<=?", end and end.isoformat())):
            if value is not None:
                where += " AND " + condition
                args.append(value)
        sql = """SELECT e.id,e.stamp,e.actor,a.name AS person,e.action,e.job,
                 s.name AS project,j.archived""" + SOURCES + " WHERE " + where + " ORDER BY e.id DESC LIMIT ?"
        rows = [dict(r) for r in c.execute(sql, (*args, PAGE+1))]
    for row in rows:
        rev = revision(row["action"])
        row["rev"] = rev
        if rev:
            row["action"] = "Створено проєкт" if rev == 1 else f"Оновлено проєкт · версія {rev}"
        order = re.search(r"Закупівля №(\d{1,18})\b", row["action"], re.I)
        row["order"] = int(order[1]) if order else None
    return dict(result, events=rows[:PAGE], before=rows[PAGE-1]["id"] if len(rows)>PAGE else None)


FIELDS = {"name": "Назва", "stage": "Етап", "priority": "Пріоритет", "lead": "Керівник",
          "team": "Команда", "deadline": "Термін", "expires": "Строк КП",
          "travel": "Виїзд, грн", "expenses": "Витрати, грн"}
ITEM = {"name": "Назва", "site": "Постачальник", "sku": "Артикул", "unit": "Одиниця",
        "qty": "Кількість", "price": "Закупівельна ціна, грн", "client_price": "Ціна клієнта, грн",
        "retail": "Роздрібна ціна, грн", "markup": "Націнка, %", "discount_pct": "Знижка, %"}
PRIORITIES = {"normal": "Звичайний", "high": "Високий", "urgent": "Терміновий"}


def changes(u, event):
    where, args = scope(u)
    with db.connect(snapshot_read=True) as c:
        c.execute("BEGIN")
        row = c.execute("SELECT e.action,e.job" + SOURCES + " WHERE " + where + " AND e.id=?",
                        (*args, event)).fetchone()
        rev = revision(row["action"]) if row else None
        if not rev:
            raise HTTPException(404, "Подію не знайдено")
        versions = {r["rev"]: json.loads(r["payload"]) for r in c.execute(
            "SELECT rev,payload FROM revisions WHERE job=? AND rev IN (?,?)", (row["job"], rev-1, rev))}
        if rev not in versions or (rev > 1 and rev-1 not in versions):
            raise HTTPException(404, "Збереженої версії немає")
        names = {r["id"]: r["name"] for r in c.execute("SELECT id,name FROM users")}

    def display(k, v):
        if v is None:
            return None
        if k == "stage":
            return STAGES[v]
        if k == "priority":
            return PRIORITIES.get(v, v)
        if k == "lead":
            return names.get(v, f"№{v}")
        if k == "team":
            return ", ".join(names.get(i, f"№{i}") for i in v)
        return str(v)[:300]

    rows = []

    def compare(old, new, fields, group):
        for key, label in fields.items():
            if old.get(key) != new.get(key):
                rows.append(dict(group=group, label=label, old=display(key, old.get(key)),
                                 new=display(key, new.get(key))))

    old, new = versions.get(rev-1, {}), versions[rev]
    compare(old, new, FIELDS, "Проєкт")
    meta = {"tpl_markup": "Націнка КП, %", "tpl_discount": "Знижка КП, %"}
    if u.get("rights", {}).get("customers", True):
        meta["customer"] = "Замовник"
    compare(old.get("meta", {}), new.get("meta", {}), meta, "Проєкт")
    a, b = old.get("items", {}), new.get("items", {})
    for key in dict.fromkeys([*a, *b]):
        x, y = a.get(key, {}), b.get(key, {})
        if x == y:
            continue
        label = (y or x).get("name") or str(key)[:100]
        if key not in a or key not in b:
            label = ("Додано · " if key in b else "Видалено · ") + label
        compare(x, y, ITEM, label[:180])
    return rows
