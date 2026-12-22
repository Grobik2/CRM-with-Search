"""Offline PostgreSQL rehearsal. Run only on an isolated, stopped deployment."""

import argparse
import re
import sqlite3
from contextlib import closing
from itertools import zip_longest
from pathlib import Path

from dotenv import load_dotenv

from .core_schema import DDL


def readonly(path):
    source = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    source.execute("BEGIN")
    return source


def copy_table(pg, src, table, schema="crm_stage_v2"):
    from psycopg.rows import tuple_row

    columns = pg.execute(
        """SELECT column_name, is_identity FROM information_schema.columns
        WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position""",
        (schema, table),
    ).fetchall()
    # Only identifiers defined in the application schema are interpolated.
    names = [col["column_name"] for col in columns]
    info = list(src.execute(f"PRAGMA table_info({table})"))
    if set(names) != {r[1] for r in info}:
        raise ValueError(f"Unexpected source schema: {table}")
    order = ",".join(r[1] for r in sorted(info, key=lambda r: r[5]) if r[5])
    fields = ",".join(names)
    query = f"SELECT {fields} FROM {table} ORDER BY {order}"
    with pg.cursor().copy(f"COPY {table} ({fields}) FROM STDIN") as writer:
        for row in src.execute(query):
            writer.write_row(row)
    count = 0
    with pg.cursor(name="verify_rows", row_factory=tuple_row) as cursor:
        cursor.execute(query)
        for original, copied in zip_longest(src.execute(query), cursor):
            if original is None or tuple(original) != copied:
                raise ValueError(f"Row verification failed: {table}")
            count += 1
    if any(col["is_identity"] == "YES" for col in columns):
        pg.execute(f"""SELECT setval(pg_get_serial_sequence('{table}','id'),
            greatest(coalesce(max(id),0)+1,1),false) FROM {table}""")
    return count


def migrate(crm_path, partners_path, keep=False):
    from . import sales_store as sales, partner_index

    if not sales.DSN:
        raise RuntimeError("CRM_POSTGRES_DSN required")
    counts = {}
    with closing(readonly(crm_path)) as crm, closing(
        readonly(partners_path)
    ) as partners, sales.connect() as pg:
        binding = crm.execute(
            "SELECT value FROM kv WHERE key=?", (sales.KEY,)
        ).fetchone()
        target = pg.execute(
            "SELECT deployment FROM public.crm_migrations WHERE version=1"
        ).fetchone()
        if (
            not binding
            or not target
            or binding[0] != target["deployment"]
            or not binding[0].startswith(sales.COMPANY + "/")
        ):
            raise RuntimeError("Deployment mismatch")
        partner_index.check_source(partners, binding[0])
        if crm.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("SQLite foreign key check failed")
        pg.execute("CREATE SCHEMA crm_stage_v2")
        pg.execute("SET LOCAL search_path TO crm_stage_v2")
        pg.execute(DDL)
        for table in re.findall(r"CREATE TABLE (\w+)", DDL):
            counts[table] = copy_table(
                pg, partners if table == "onec_partners" else crm, table
            )
        if pg.execute("""SELECT 1 FROM jobs j LEFT JOIN job_summary s
             ON s.job=j.id AND s.rev=j.rev WHERE s.job IS NULL LIMIT 1""").fetchone():
            raise ValueError("Missing or outdated project summary")
        if not keep:
            pg.rollback()
    return counts


if __name__ == "__main__":
    load_dotenv()
    from .config import settings
    import onec

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--keep", action="store_true", help="Persist the verified staging schema once"
    )
    args = parser.parse_args()
    counts = migrate(settings.DB_PATH, onec.settings()["db_path"], args.keep)
    print("Saved" if args.keep else "Verified and rolled back", counts)
