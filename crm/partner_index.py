"""Transactional PostgreSQL directories for BAS imports and supplier mappings."""

from contextlib import closing, contextmanager
import logging

from . import sales_store, db

log = logging.getLogger(__name__)
FIELDS = "ref_key,code,name,name_norm,edrpou,ipn,is_folder,deleted,seen_at,details"
REVISION = "partner_index_generation"
LOCK = 27340102
BINDING = "partner_index_deployment"


ITEMS = "bas_items_generation"
LINKS = "bas_links_generation"
# Each group has a separate version so linking one SKU never recopies the catalog.
GROUPS = {
    REVISION: ("generation", (("onec_partners", "partner_directory", FIELDS),)),
    ITEMS: (
        "items_generation",
        (
            (
                "onec_items",
                "bas_items",
                "ref_key,code,name,sku,sku_norm,name_norm,is_folder,deleted,seen_at",
            ),
            ("onec_item_rates", "bas_rates", "ref_key,unit,rate"),
        ),
    ),
    LINKS: (
        "links_generation",
        (("onec_links", "bas_links", "supplier,sku_norm,ref_key,created_at"),),
    ),
}


def mark_changed(c, *keys):
    for key in keys or GROUPS:
        c.execute(
            """INSERT INTO onec_meta(key,value) VALUES(?,hex(randomblob(16)))
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (key,),
        )


def versions(c):
    return dict(
        c.execute("SELECT key,value FROM onec_meta WHERE key IN (?,?,?)", tuple(GROUPS))
    )


def check_deployment(pg):
    binding = db.kv_get(sales_store.KEY)
    target = pg.execute(
        "SELECT deployment FROM public.crm_migrations WHERE version=1"
    ).fetchone()
    if (
        not target
        or not binding
        or target["deployment"] != binding
        or not binding.startswith(sales_store.COMPANY + "/")
    ):
        raise RuntimeError("Partner index deployment mismatch")
    return binding


def check_source(src, binding):
    row = src.execute("SELECT value FROM onec_meta WHERE key=?", (BINDING,)).fetchone()
    if not row or row[0] != binding:
        raise RuntimeError("BAS database belongs to a different CRM deployment")


def init():
    if not sales_store.DSN:
        return
    import onec

    with sales_store.connect() as pg:
        binding = check_deployment(pg)
        pg.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        pg.execute("""CREATE TABLE IF NOT EXISTS public.partner_directory(
            ref_key text PRIMARY KEY,code text,name text,name_norm text,
            edrpou text,ipn text,is_folder integer,deleted integer,seen_at text,details text);
            CREATE INDEX IF NOT EXISTS directory_code ON public.partner_directory(code);
            CREATE INDEX IF NOT EXISTS directory_edrpou ON public.partner_directory(edrpou);
            CREATE INDEX IF NOT EXISTS directory_ipn ON public.partner_directory(ipn);
            CREATE TABLE IF NOT EXISTS public.partner_generation(
                singleton boolean PRIMARY KEY CHECK(singleton), generation text NOT NULL);
            ALTER TABLE public.partner_generation ADD COLUMN IF NOT EXISTS items_generation text;
            ALTER TABLE public.partner_generation ADD COLUMN IF NOT EXISTS links_generation text;
            CREATE TABLE IF NOT EXISTS public.bas_items(
                ref_key text PRIMARY KEY,code text,name text,sku text,sku_norm text,name_norm text,
                is_folder integer,deleted integer,seen_at text);
            CREATE INDEX IF NOT EXISTS bas_items_sku ON public.bas_items(sku_norm);
            CREATE INDEX IF NOT EXISTS bas_items_code ON public.bas_items(code);
            CREATE INDEX IF NOT EXISTS bas_items_name ON public.bas_items(name_norm);
            CREATE TABLE IF NOT EXISTS public.bas_rates(ref_key text PRIMARY KEY,unit text,rate double precision);
            CREATE TABLE IF NOT EXISTS public.bas_links(supplier text,sku_norm text,ref_key text NOT NULL,
                created_at text,PRIMARY KEY(supplier,sku_norm))""")
        with closing(onec.connect()) as src:
            if not pg.execute("SELECT 1 FROM public.partner_generation").fetchone():
                src.execute(
                    "INSERT OR IGNORE INTO onec_meta(key,value) VALUES(?,?)",
                    (BINDING, binding),
                )
            check_source(src, binding)
            if not GROUPS.keys() <= versions(src).keys():
                mark_changed(src)
            src.commit()
            refresh(pg, src)


def pending(pg, src):
    state = (
        pg.execute("SELECT * FROM public.partner_generation WHERE singleton").fetchone()
        or {}
    )
    tokens = versions(src)
    return [
        key
        for key, (column, _) in GROUPS.items()
        if not tokens.get(key) or tokens[key] != state.get(column)
    ]


def current(pg, src):
    return not pending(pg, src)


def refresh(pg, src):
    if current(pg, src):
        return
    pg.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    src.execute("BEGIN")
    try:
        changed = pending(pg, src)
        if not changed:
            return
        tokens = versions(src)
        if not all(tokens.get(key) for key in GROUPS):
            raise RuntimeError("Uninitialized BAS directories")
        for key in changed:
            for source, target, fields in GROUPS[key][1]:
                pg.execute("DELETE FROM public." + target)
                with pg.cursor().copy(
                    f"COPY public.{target}({fields}) FROM STDIN"
                ) as stream:
                    for row in src.execute(f"SELECT {fields} FROM {source}"):
                        stream.write_row(tuple(row))
        pg.execute(
            """INSERT INTO public.partner_generation(singleton,generation,items_generation,links_generation)
            VALUES(true,%s,%s,%s) ON CONFLICT(singleton) DO UPDATE SET
            generation=excluded.generation,items_generation=excluded.items_generation,links_generation=excluded.links_generation""",
            (tokens[REVISION], tokens[ITEMS], tokens[LINKS]),
        )
    finally:
        src.rollback()


def after_import(src):
    if not sales_store.DSN:
        return
    try:
        with sales_store.connect() as pg:
            binding = check_deployment(pg)
            check_source(src, binding)
            refresh(pg, src)
    except Exception:
        # The SQLite transaction has committed. A subsequent read retries the copy.
        log.warning("BAS refresh pending. Will retry on next read.")


def query(src, sql, args):
    if not sales_store.DSN:
        return [dict(row) for row in src.execute(sql, args)]
    with sales_store.connect() as pg:
        binding = check_deployment(pg)
        check_source(src, binding)
        refresh(pg, src)
        return pg.execute(
            sql.replace("onec_partners", "public.partner_directory").replace("?", "%s"),
            args,
        ).fetchall()


class ItemReader:
    def __init__(self, pg):
        self.pg = pg

    def execute(self, sql, params=()):
        # Only internal, parameterized item queries are passed here.
        for key in (ITEMS, LINKS):
            for source, target, _ in GROUPS[key][1]:
                sql = sql.replace(source, "public." + target)
        return self.pg.execute(sql.replace("?", "%s"), params)


@contextmanager
def items():
    import onec

    with closing(onec.connect()) as src:
        if not sales_store.DSN:
            src.execute("BEGIN")
            yield src
            return
        with sales_store.connect() as pg:
            check_source(src, check_deployment(pg))
            refresh(pg, src)
            pg.commit()
            # Keep item lookup, link resolution and rates on the same snapshot.
            pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            yield ItemReader(pg)
