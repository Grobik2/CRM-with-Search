"""PostgreSQL catalog with a rebuildable SQLite search replica."""

from contextlib import closing
from uuid import uuid4
from . import sales_store, partner_index

FIELDS = "id,sku,name,site_name,price,in_stock,url,characteristics,category"


def locked(pg):
    pg.execute("SELECT pg_advisory_xact_lock(27340105)")
    return partner_index.check_deployment(pg)


def publish(pg, local, binding, sites=None):
    sql = "SELECT " + FIELDS + " FROM products"
    args = ()
    if sites is not None:
        args = tuple(sorted(sites))
        pg.execute(
            "DELETE FROM public.catalog_products WHERE site_name=ANY(%s)", (list(args),)
        )
        sql += " WHERE site_name IN (" + ",".join("?" for _ in args) + ")"
    with pg.cursor().copy(
        "COPY public.catalog_products ("
        + FIELDS
        + ",sku_key,name_key,site_key) FROM STDIN"
    ) as stream:
        for row in local.execute(sql, args):
            stream.write_row((*row, *((row[i] or "").lower() for i in (1, 2, 3))))
    generation = uuid4().hex
    pg.execute(
        """INSERT INTO public.catalog_state VALUES(1,%s,%s)
        ON CONFLICT(id) DO UPDATE SET generation=excluded.generation""",
        (binding, generation),
    )
    local.execute(
        "INSERT OR REPLACE INTO catalog_cache VALUES(1,?,?)", (binding, generation)
    )
    return generation


def init(engine):
    if not sales_store.DSN:
        return
    with closing(engine._connect()) as c, c, sales_store.connect() as pg:
        c.execute("BEGIN IMMEDIATE")
        binding = locked(pg)
        c.execute(
            "CREATE TABLE IF NOT EXISTS catalog_cache(id INTEGER PRIMARY KEY,deployment TEXT,generation TEXT)"
        )
        cache = c.execute(
            "SELECT deployment,generation FROM catalog_cache WHERE id=1"
        ).fetchone()
        if cache and cache[0] != binding:
            raise RuntimeError("Catalog belongs to another deployment")
        pg.execute(
            """CREATE TABLE IF NOT EXISTS public.catalog_state(
            id int PRIMARY KEY CHECK(id=1),deployment text NOT NULL,generation text NOT NULL)"""
        )
        state = pg.execute("SELECT * FROM public.catalog_state WHERE id=1").fetchone()
        if not state:
            if cache:
                raise RuntimeError(
                    "Missing PostgreSQL catalog. Restore the matching database."
                )
            pg.execute("""CREATE TABLE public.catalog_products(
                id bigint PRIMARY KEY,sku text,name text,site_name text,price double precision,
                in_stock text,url text,characteristics text,category text,
                sku_key text,name_key text,site_key text)""")
            for field in ("sku_key,site_key", "site_name", "name,id"):
                pg.execute("CREATE INDEX ON public.catalog_products(" + field + ")")
            publish(pg, c, binding)
            if (
                pg.execute(
                    "SELECT count(*) AS n FROM public.catalog_products"
                ).fetchone()["n"]
                != c.execute("SELECT count(*) FROM products").fetchone()[0]
            ):
                raise RuntimeError("Catalog migration count mismatch")
        else:
            if state["deployment"] != binding:
                raise RuntimeError("Catalog deployment mismatch")
            count = pg.execute(
                "SELECT count(*) AS n FROM public.catalog_products"
            ).fetchone()["n"]
            if (
                not cache
                or cache[1] != state["generation"]
                or count != c.execute("SELECT count(*) FROM products").fetchone()[0]
            ):
                c.execute("DELETE FROM products")
                with pg.cursor(name="catalog_restore") as cur:
                    cur.execute(
                        "SELECT " + FIELDS + " FROM public.catalog_products ORDER BY id"
                    )
                    c.executemany(
                        "INSERT INTO products("
                        + FIELDS
                        + ") VALUES(?,?,?,?,?,?,?,?,?)",
                        (tuple(row.values()) for row in cur),
                    )
                engine._reindex(c)
                c.execute(
                    "INSERT OR REPLACE INTO catalog_cache VALUES(1,?,?)",
                    (binding, state["generation"]),
                )
    engine.pg_catalog = True


def update(c, sites):
    with sales_store.connect() as pg:
        binding = locked(pg)
        state = pg.execute(
            "SELECT deployment,generation FROM public.catalog_state WHERE id=1"
        ).fetchone()
        cache = c.execute(
            "SELECT deployment,generation FROM catalog_cache WHERE id=1"
        ).fetchone()
        if (
            not state
            or state["deployment"] != binding
            or cache != (binding, state["generation"])
        ):
            raise RuntimeError("Stale catalog. Restart to refresh the search index.")
        publish(pg, c, binding, sites)


def browse(q, site, limit, offset):
    clauses, params = [], []
    if q:
        clauses.append("(name_key LIKE %s OR sku_key LIKE %s)")
        params.extend(["%" + q.lower() + "%"] * 2)
    if site:
        clauses.append("site_key LIKE %s")
        params.append("%" + site.lower() + "%")
    source = " FROM public.catalog_products"
    if clauses:
        source += " WHERE " + " AND ".join(clauses)
    with sales_store.connect() as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        partner_index.check_deployment(pg)
        total = pg.execute("SELECT count(*) AS n" + source, params).fetchone()["n"]
        rows = pg.execute(
            "SELECT "
            + FIELDS[3:]
            + source
            + ' ORDER BY name COLLATE "C" NULLS FIRST,id LIMIT %s OFFSET %s',
            (*params, limit, offset),
        )
        return total, [tuple(r.values()) for r in rows]


def product(sku, name, site):
    with sales_store.connect() as pg:
        partner_index.check_deployment(pg)
        for field, value, supplier in (
            ("sku_key", (sku or "").lower(), (site or "").lower()),
            ("name", name, site),
        ):
            if not value:
                continue
            sql = (
                "SELECT "
                + FIELDS
                + " FROM public.catalog_products WHERE "
                + field
                + "=%s"
            )
            args = [value]
            if supplier:
                sql += " AND site_key=%s" if field == "sku_key" else " AND site_name=%s"
                args.append(supplier)
            row = pg.execute(sql + " ORDER BY id LIMIT 1", args).fetchone()
            if row:
                return tuple(row.values())
    return None
