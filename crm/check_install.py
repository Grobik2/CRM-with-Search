"""Read-only post-deployment check for commercial installations."""

import json
import os
from contextlib import closing
from urllib.request import urlopen

from dotenv import load_dotenv


def verify_storage(*, catalog=False):
    from . import db, partner_index, project_store as work, sales_store
    from .migrate_core import readonly
    import onec
    from . import template_store

    if "CVIT_INSTANCE" in os.environ:
        from .instance import volumes
        volumes()
    if not sales_store.DSN:
        raise RuntimeError("CRM_POSTGRES_DSN is required for the commercial check")
    with sales_store.connect() as pg:
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        binding = partner_index.check_deployment(pg)
        work.check(pg, binding)
        if any(
            db.kv_get(key) != binding
            for key in (
                work.KEY,
                work.TASK_KEY,
                work.profile_schema.KEY,
                template_store.KEY,
            )
        ):
            raise RuntimeError("Incomplete CRM migration")
        with closing(readonly(onec.settings()["db_path"])) as source:
            partner_index.check_source(source, binding)
            if not partner_index.current(pg, source):
                raise RuntimeError("BAS directory refresh pending")
            for group in partner_index.GROUPS.values():
                for local, remote, _ in group[1]:
                    expected = source.execute(
                        f"SELECT count(*) FROM {local}"
                    ).fetchone()[0]
                    if (
                        pg.execute(
                            f"SELECT count(*) AS n FROM public.{remote}"
                        ).fetchone()["n"]
                        != expected
                    ):
                        raise RuntimeError(f"BAS row count mismatch in {remote}")
        if catalog:
            from sync_engine import DB_PATH

            with closing(readonly(DB_PATH)) as source:
                cache = source.execute(
                    "SELECT deployment,generation FROM catalog_cache WHERE id=1"
                ).fetchone()
                state = pg.execute(
                    "SELECT deployment,generation FROM public.catalog_state WHERE id=1"
                ).fetchone()
                if (
                    not state
                    or state["deployment"] != binding
                    or cache != (binding, state["generation"])
                ):
                    raise RuntimeError("Catalog deployment or generation mismatch")
                expected = source.execute("SELECT count(*) FROM products").fetchone()[0]
                if (
                    pg.execute(
                        "SELECT count(*) AS n FROM public.catalog_products"
                    ).fetchone()["n"]
                    != expected
                ):
                    raise RuntimeError("Catalog row count mismatch")
        tables = (
            *work.TABLES,
            *work.warehouse.TABLES,
            "chat_links",
            "project_ledger",
            *work.TASK_TABLES,
            *work.profile_schema.TABLES,
            "kv",
            *template_store.TABLES,
        )
        for table in tables:
            pg.execute(f"SELECT 1 FROM crm_work_v1.{table} LIMIT 0")
        for table in ("client_sales", "crm_sessions", "partner_directory"):
            pg.execute(f"SELECT 1 FROM public.{table} LIMIT 0")
        actors = {
            u["id"]: u["version"]
            for u in pg.execute(
                "SELECT id,version FROM public.crm_identities WHERE active AND role='admin'"
            )
        }
        if not any(
            actors.get(u["id"]) == u["version"]
            for u in pg.execute(
                """SELECT u.id,v.version FROM crm_work_v1.users u JOIN crm_work_v1.identity_versions v ON v.user_id=u.id
                 WHERE u.active=1 AND u.role='admin'"""
            )
        ):
            raise RuntimeError("Administrator profile and login directory do not match")
        return len(tables)


def verify(url="http://127.0.0.1:8000"):
    with urlopen(url + "/crm/api/company", timeout=8) as response:
        if not json.load(response).get("name"):
            raise RuntimeError("Company configuration unavailable")
    count = verify_storage(catalog=True)
    print(
        f"CRM ready: HTTP, deployment binding, administrator, catalog, BAS directories and {count} work tables verified."
    )


if __name__ == "__main__":
    load_dotenv()
    verify()
