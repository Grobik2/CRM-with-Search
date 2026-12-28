"""Small project summaries and batched inventory reads. Use within one DB transaction."""

import json
from collections import defaultdict
from decimal import Decimal

SCHEMA = """
CREATE TABLE IF NOT EXISTS job_summary(
 job INTEGER PRIMARY KEY, rev INTEGER, name TEXT, stage INTEGER, lead INTEGER,
 team TEXT, expires TEXT, total REAL);
CREATE INDEX IF NOT EXISTS messages_count ON messages(room,id,author);
CREATE INDEX IF NOT EXISTS movements_asset ON movements(asset,id);
CREATE INDEX IF NOT EXISTS docs_job ON docs(job,id);
CREATE INDEX IF NOT EXISTS alerts_user ON alerts(recipient,id);
CREATE INDEX IF NOT EXISTS sales_client ON client_sales(ref,day);
CREATE INDEX IF NOT EXISTS jobs_customer ON jobs(
 json_extract(payload,'$.meta.customer_ref'), modified DESC, id DESC) WHERE archived=0;
CREATE INDEX IF NOT EXISTS jobs_modified ON jobs(modified,id);
"""


def save(c, jid, rev, p, total):
    c.execute(
        "INSERT INTO job_summary VALUES(?,?,?,?,?,?,?,?) "
        "ON CONFLICT(job) DO UPDATE SET rev=excluded.rev,name=excluded.name,stage=excluded.stage,"
        "lead=excluded.lead,team=excluded.team,expires=excluded.expires,total=excluded.total",
        (
            jid,
            rev,
            p["name"],
            p["stage"],
            p["lead"],
            json.dumps(p["team"]),
            p["expires"],
            total,
        ),
    )


def migrate(c, financial):
    c.executescript(SCHEMA)
    c.execute("BEGIN IMMEDIATE")
    for row in c.execute(
        """SELECT j.id,j.rev,j.payload FROM jobs j LEFT JOIN job_summary s
              ON j.id=s.job WHERE s.job IS NULL OR j.rev!=s.rev"""
    ):
        p = json.loads(row["payload"])
        save(c, row["id"], row["rev"], p, financial(p)["total"])


def save_card(c, jid, rev, payload, profit):
    c.execute(
        """INSERT INTO job_cards(job,rev,priority,deadline,profit) VALUES(?,?,?,?,?)
        ON CONFLICT(job) DO UPDATE SET rev=excluded.rev,priority=excluded.priority,
        deadline=excluded.deadline,profit=excluded.profit""",
        (jid, rev, payload.get("priority", "normal"), payload.get("deadline"), profit),
    )


def init_cards(c, financial):
    # Derived data only. Rebuild from the active store after a restore or migration.
    c.execute("BEGIN IMMEDIATE")
    c.execute("""CREATE TABLE IF NOT EXISTS job_cards(
        job BIGINT PRIMARY KEY, rev BIGINT, priority TEXT, deadline TEXT, profit DOUBLE PRECISION)""")
    for row in c.execute("""SELECT j.id,j.rev,j.payload FROM jobs j
        LEFT JOIN job_cards b ON b.job=j.id WHERE b.job IS NULL OR b.rev<>j.rev"""):
        payload = json.loads(row["payload"])
        save_card(c, row["id"], row["rev"], payload, financial(payload)["profit"])


def visible(c, u, include_archived=False, board=False, ids=None):
    return {r["id"]: dict(r) for r in _visible_rows(c, u, include_archived, board, ids)}


def board_jobs(c, u, focus=None):
    """A missing focus requests the board. Zero requests navigation without cards."""
    ids = None if focus is None else ([focus] if focus else [])
    return [dict(r) for r in _visible_rows(c, u, True, True, ids, cards_only=True)]


def _visible_rows(c, u, include_archived, board, ids, *, cards_only=False):
    uid = u["id"]
    where = [] if include_archived else ["j.archived=0"]
    args = []
    if ids is not None:
        keys = list(ids)
        if len(keys) > 400:
            for start in range(0, len(keys), 400):
                yield from _visible_rows(c, u, include_archived, board, keys[start:start+400],
                                         cards_only=cards_only)
            return
        if not keys:
            return
        where.append("j.id IN (" + ",".join("?" for _ in keys) + ")")
        args.extend(keys)
    if u["role"] != "admin":
        where.append(
            "(j.owner=? OR s.lead=? OR EXISTS(SELECT 1 FROM json_each(s.team) WHERE value=?))"
        )
        args.extend([uid] * 3)
        if cards_only:
            where.append("(j.archived=0 OR j.owner=?)")
            args.append(uid)
    sql = "SELECT j.id,j.owner,j.archived,j.rev,j.modified,s.name,s.stage,s.lead,s.expires"
    if not cards_only:
        sql += ",s.team"
    if u["role"] != "installer":
        sql += ",s.total"
    if board:
        sql += ",b.priority,b.deadline"
        if u["role"] != "installer":
            sql += ",b.profit"
    sql += " FROM jobs j JOIN job_summary s ON s.job=j.id AND s.rev=j.rev"
    if board:
        sql += " LEFT JOIN job_cards b ON b.job=j.id AND b.rev=j.rev"
    if where:
        sql += " WHERE " + " AND ".join(where)
    yield from c.execute(sql + " ORDER BY j.modified DESC,j.id DESC", args)


def price_changes(c, items):
    """Use the (site, sku, day) index without loading the entire price history."""
    products = [x for x in items if x.get("site") and x.get("sku") and not x.get("is_work")]
    changes = []
    # Two bound parameters per key. Keep the query below legacy SQLite limits.
    for start in range(0, len(products), 400):
        group = products[start:start + 400]
        keys = dict.fromkeys((x["site"], x["sku"]) for x in group)
        values = ",".join(["(?,?)"] * len(keys))
        sql = f"""WITH wanted(site,sku) AS (VALUES {values})
            SELECT o.site,o.sku,o.day,o.price,o.stock FROM wanted w
            JOIN observations o ON o.site=w.site AND o.sku=w.sku AND o.day=(
                SELECT h.day FROM observations h WHERE h.site=w.site AND h.sku=w.sku
                ORDER BY h.day DESC LIMIT 1)"""
        latest = {(r["site"], r["sku"]): r for r in c.execute(sql, [v for pair in keys for v in pair])}
        for item in group:
            row = latest.get((item["site"], item["sku"]))
            if row and (row["price"] != item.get("price") or row["stock"] != item.get("stock")):
                changes.append(dict(name=item.get("name", ""), before=item.get("price"), **dict(row)))
    return changes


def batch(c, sql, ids):
    keys = list(ids)
    for start in range(0, len(keys), 400):
        group = keys[start : start + 400]
        yield from c.execute(sql.format(",".join("?" for _ in group)), group)


def inventory(c, u):
    jobs = visible(c, u, True)
    orders = {
        r["id"]: r
        for r in batch(
            c, "SELECT id,job,lines FROM supplier_orders WHERE job IN ({})", jobs
        )
    }
    assets = defaultdict(list)
    ids = []
    for asset in batch(c, "SELECT * FROM assets WHERE oid IN ({}) ORDER BY id", orders):
        if u["role"] == "installer" and asset["holder"] != u["id"]:
            continue
        assets[asset["oid"]].append(asset)
        ids.append(asset["id"])
    places = {r["asset"]: r["place"] for r in batch(
        c, "SELECT asset,place FROM stock_bins WHERE asset IN ({})", ids
    )}
    history = defaultdict(list)
    for m in batch(
        c, "SELECT * FROM movements WHERE asset IN ({}) ORDER BY id DESC", ids
    ):
        history[m["asset"]].append(dict(m))
    for oid in sorted(assets, reverse=True):
        o = orders[oid]
        j = jobs[o["job"]]
        team = json.loads(j["team"]) if u["role"] != "installer" else []
        lines = json.loads(o["lines"])
        for a in assets[oid]:
            x = lines[a["line"]]
            yield dict(
                a,
                job=j["id"],
                team=team,
                project=j["name"],
                name=x["name"],
                unit=x["unit"],
                sku=x["sku"],
                history=history[a["id"]],
                place=places.get(a["id"], "Основний"),
            )


def orders(c, u, job):
    visible_jobs = visible(c, u, True)
    ids = [job] if job and job in visible_jobs else ([] if job else visible_jobs)
    orders = {
        r["id"]: r
        for r in batch(c, "SELECT * FROM supplier_orders WHERE job IN ({})", ids)
    }
    payloads = {
        r["id"]: json.loads(r["payload"])
        for r in batch(
            c,
            "SELECT id,payload FROM jobs WHERE id IN ({})",
            {r["job"] for r in orders.values()},
        )
    }
    watches = {
        r["oid"]: dict(r)
        for r in batch(c, "SELECT * FROM np_watch WHERE oid IN ({})", orders)
    }
    drafts = {
        r["oid"]: r
        for r in batch(c, "SELECT * FROM receiving_drafts WHERE oid IN ({})", orders)
    }
    received = defaultdict(list)
    for a in batch(c, "SELECT oid,line,qty FROM assets WHERE oid IN ({})", orders):
        received[a["oid"]].append(a)
    for oid in sorted(orders, reverse=True):
        r = orders[oid]
        lines = json.loads(r["lines"])
        remaining = [Decimal(str(x["qty"])) for x in lines]
        for a in received[oid]:
            remaining[a["line"]] -= Decimal(a["qty"])
        yield r, visible_jobs[r["job"]], payloads[r["job"]], lines, watches.get(
            oid
        ), remaining, drafts.get(oid)


def inbox(c, u, preview, *, center=False):
    # Authorize rooms and read their messages in the same SQLite snapshot.
    rooms = """WITH rooms(room,label,title) AS (
        SELECT 'team','team/0','Команда'
        UNION ALL SELECT 'd:'||min(id,:uid)||':'||max(id,:uid),'dm/'||id,name
        FROM users WHERE active=1 AND id<>:uid
        UNION ALL SELECT 'g:'||g.id,'group/'||g.id,g.name FROM circles g
        WHERE EXISTS(SELECT 1 FROM json_each(g.members) WHERE value=:uid)
        UNION ALL SELECT 'p:'||j.id,'project/'||j.id,s.name
        FROM jobs j JOIN job_summary s ON s.job=j.id AND s.rev=j.rev
        WHERE j.archived=0 AND (:admin OR j.owner=:uid OR s.lead=:uid
        OR EXISTS(SELECT 1 FROM json_each(s.team) WHERE value=:uid))
    ) """
    args = {"uid": u["id"], "admin": u["role"] == "admin"}
    if center:
        sql = rooms + """SELECT r.label,r.title,count(*) n,max(m.id) latest,max(m.stamp) stamp
            FROM rooms r LEFT JOIN chat_seen s ON s.room=r.room AND s.uid=:uid
            JOIN messages m ON m.room=r.room AND m.id>coalesce(s.upto,0) AND m.author<>:uid
            GROUP BY r.label,r.title"""
        return [dict(row) for row in c.execute(sql, args)]
    if preview:
        sql = rooms + """SELECT r.label,m.room,m.id,m.stamp,substr(m.body,1,90) snippet,
            (SELECT count(*) FROM messages unread WHERE unread.room=r.room
             AND unread.id>coalesce(s.upto,0) AND unread.author<>:uid) unread,
            EXISTS(SELECT 1 FROM messages x JOIN chat_links l ON l.mid=x.id
                   WHERE x.room=r.room AND x.id>coalesce(s.upto,0)
                   AND EXISTS(SELECT 1 FROM json_each(l.mentions) WHERE value=:uid)) mentioned
            FROM rooms r LEFT JOIN chat_seen s ON s.room=r.room AND s.uid=:uid
            JOIN messages m ON m.id=(
              SELECT id FROM messages WHERE room=r.room ORDER BY id DESC LIMIT 1)"""
        result = {}
        for row in c.execute(sql, args):
            item = dict(row)
            key = item.pop("label")
            result[key] = item
        return result
    sql = rooms + """SELECT r.label,(SELECT count(*) FROM messages m
        WHERE m.room=r.room AND m.id>coalesce(s.upto,0) AND m.author<>:uid) n
        FROM rooms r LEFT JOIN chat_seen s ON s.room=r.room AND s.uid=:uid"""
    return {r["label"]: r["n"] for r in c.execute(sql, args) if r["n"]}
