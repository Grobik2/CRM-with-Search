"""Transactional PostgreSQL read model for the SQLite BAS import."""

from contextlib import closing
import logging

from . import sales_store, db

log = logging.getLogger(__name__)
FIELDS = "ref_key,code,name,name_norm,edrpou,ipn,is_folder,deleted,seen_at,details"
REVISION = "partner_index_generation"
LOCK = 27340102
BINDING = "partner_index_deployment"


def mark_changed(c):
    # Commit the generation and the import together, even in SQLite-only mode.
    c.execute(
        """INSERT INTO onec_meta(key,value) VALUES(?,hex(randomblob(16)))
        ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
        (REVISION,),
    )


def generation(c):
    row = c.execute("SELECT value FROM onec_meta WHERE key=?", (REVISION,)).fetchone()
    return row[0] if row else None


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
        pg.execute(
            """CREATE TABLE IF NOT EXISTS public.partner_directory(
            ref_key text PRIMARY KEY,code text,name text,name_norm text,
            edrpou text,ipn text,is_folder integer,deleted integer,seen_at text,details text);
            CREATE INDEX IF NOT EXISTS directory_code ON public.partner_directory(code);
            CREATE INDEX IF NOT EXISTS directory_edrpou ON public.partner_directory(edrpou);
            CREATE INDEX IF NOT EXISTS directory_ipn ON public.partner_directory(ipn);
            CREATE TABLE IF NOT EXISTS public.partner_generation(
                singleton boolean PRIMARY KEY CHECK(singleton), generation text NOT NULL)"""
        )
        with closing(onec.connect()) as src:
            if not pg.execute("SELECT 1 FROM public.partner_generation").fetchone():
                src.execute(
                    "INSERT OR IGNORE INTO onec_meta(key,value) VALUES(?,?)",
                    (BINDING, binding),
                )
            check_source(src, binding)
            if not generation(src):
                mark_changed(src)
            src.commit()
            refresh(pg, src)


def current(pg, src):
    row = pg.execute(
        "SELECT generation FROM public.partner_generation WHERE singleton"
    ).fetchone()
    return row and row["generation"] == generation(src)


def refresh(pg, src):
    if current(pg, src):
        return
    pg.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    # Re-read after waiting. An older import must never overwrite a newer one.
    src.execute("BEGIN")
    try:
        if current(pg, src):
            return
        token = generation(src)
        if not token:
            raise RuntimeError("Uninitialized partner directory")
        pg.execute("DELETE FROM public.partner_directory")
        with pg.cursor().copy(
            "COPY public.partner_directory(" + FIELDS + ") FROM STDIN"
        ) as stream:
            for row in src.execute("SELECT " + FIELDS + " FROM onec_partners"):
                stream.write_row(tuple(row))
        pg.execute(
            """INSERT INTO public.partner_generation VALUES(true,%s)
            ON CONFLICT(singleton) DO UPDATE SET generation=excluded.generation""",
            (token,),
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
        log.warning("Partner index refresh pending. Will retry on next read.")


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
