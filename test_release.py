"""Commercial startup, restart and recovery across isolated company databases."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


class ReleaseTest(unittest.TestCase):
    def test_deployments(self):
        from test_commercial import postgres_server

        with postgres_server() as server, tempfile.TemporaryDirectory() as folder:
            import psycopg

            base = Path(folder).resolve()
            source = Path(__file__).resolve().parent
            with psycopg.connect(server, autocommit=True) as pg:
                pg.execute("CREATE DATABASE second")
                pg.execute("CREATE DATABASE restored")
            passwords = {key: secrets.token_urlsafe() for key in ("alpha", "beta")}

            def prepare(company, database):
                root = base / database
                state = root / "state"
                if not root.exists():
                    for sub in ("crm/static", "static", "templates", "prices", "static/kp_logos", "data"):
                        (root / sub).mkdir(parents=True)
                    for pattern in ("*.py", "crm/*.py"):
                        for f in source.glob(pattern):
                            shutil.copyfile(f, root / f.relative_to(source))
                state.mkdir(exist_ok=True)
                env = {
                    k: v
                    for k, v in os.environ.items()
                    if k.upper()
                    in (
                        "PATH",
                        "SYSTEMROOT",
                        "HOME",
                        "USERPROFILE",
                        "TEMP",
                        "TMP",
                        "LANG",
                        "LOCALAPPDATA",
                    )
                }
                env.update(
                    CVIT_INSTANCE="cvit-" + database,
                    CRM_COMPANY_ID=company,
                    CRM_COMPANY_NAME=company,
                    CRM_ADMIN_PASSWORD=passwords[company],
                    ADMIN_PASSWORD=passwords[company],
                    CRM_POSTGRES_DSN=server.rsplit("/", 1)[0] + "/" + database,
                    CRM_DB_PATH=str(state / "crm.db"),
                    ONEC_DB_PATH=str(state / "onec.db"),
                    CATALOG_DB_PATH=str(state / "partner_prices.db"),
                    KP_TEMPLATES_DB=str(state / "templates.db"),
                    SYNC_INTERVAL_HOURS="0",
                    CRM_PROTECT_SITE="1",
                    PYTHONUTF8="1",
                    PYTHON_DOTENV_DISABLED="1",
                )
                return dict(cwd=root, env=env)

            alpha = prepare("alpha", "postgres")
            beta = prepare("beta", "second")
            clone = prepare("alpha", "restored")

            def run(site, action):
                subprocess.run(
                    [sys.executable, "-c", f"from test_release import exercise; exercise({action!r})"],
                    **site, check=True, timeout=90,
                )

            run(alpha, "save")
            run(beta, "seed")
            run(alpha, "restart")
            (recovered,) = (alpha["cwd"] / "state/manual").glob("recovered-*")
            subprocess.run(
                [sys.executable, "-c",
                 "import sys; from pathlib import Path; from crm.instance import restore; restore(Path(sys.argv[1]))", str(recovered)],
                **clone, check=True, timeout=90,
            )

            import httpx

            def verify(client, url, company, login=False):
                if login:
                    client.post(url + "/crm/api/login", json={
                        "login": "admin", "password": passwords[company],
                    }).raise_for_status()
                client.get(url + "/crm/api/me").raise_for_status()
                messages = client.get(url + "/api/projects/chat/team/0").raise_for_status().json()
                self.assertEqual([message["body"] for message in messages], [company])
                quote = client.get(url + "/api/kp-templates/1").raise_for_status().json()
                self.assertEqual(quote["name"], company)
                rows = client.get(url + "/api/nomenclature?q=SKU1").raise_for_status().json()
                self.assertEqual([item["name"] for item in rows["results"]], [company])

            with httpx.Client(trust_env=False, timeout=15) as client, live(beta) as b:
                verify(client, b, "beta", login=True)
                with live(alpha) as a:
                    verify(client, a, "alpha", login=True)
                    verify(client, b, "beta")
                with live(alpha) as a, live(clone) as restored:
                    verify(client, restored, "alpha", login=True)
                    verify(client, a, "alpha")
                    verify(client, b, "beta")
                    for url, company in ((a, "alpha"), (b, "beta")):
                        logo = client.get(url + "/static/kp_logos/tpl_1.png").raise_for_status()
                        self.assertEqual(logo.content, company.encode())
                    client.post(restored + "/crm/api/logout").raise_for_status()
                    verify(client, a, "alpha")
                    verify(client, b, "beta")
            run(clone, "restore")
            run(beta, "restart")


@contextmanager
def live(site):
    port = site["cwd"] / "port"
    port.unlink(missing_ok=True)
    process = subprocess.Popen(
        [sys.executable, "-c", "from test_release import serve; serve()"], **site,
    )
    try:
        for _ in range(600):
            if process.poll() is not None:
                raise RuntimeError("CRM test instance failed to start")
            if port.exists():
                yield "http://127.0.0.1:" + port.read_text()
                return
            time.sleep(.05)
        raise RuntimeError("CRM test instance startup timed out")
    finally:
        process.terminate()
        process.wait(timeout=15)


def serve():
    import socket
    import uvicorn
    from crm.instance import volumes
    volumes()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))

        class Server(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if self.started:
                    Path("port.tmp").write_text(str(sock.getsockname()[1]))
                    Path("port.tmp").replace("port")

        Server(uvicorn.Config("app:app", log_level="error", access_log=False)).run(sockets=[sock])


def exercise(action):
    from crm.instance import volumes
    volumes(initialize=True)
    from fastapi.testclient import TestClient
    import app, projects, onec
    from crm import db, recovery, check_install, licensing
    from datetime import timedelta
    from unittest.mock import patch

    check = unittest.TestCase()
    company = os.environ["CRM_COMPANY_ID"]
    state = Path(os.environ["CRM_DB_PATH"]).parent
    # Start alpha's trial three days earlier so a reset during recovery is visible.
    when = licensing.today() - timedelta(days=3 if action == "save" else 0)
    with patch.object(licensing, "today", return_value=when), TestClient(app.app) as client:
        check.assertEqual(client.get("/crm/api/company").json()["name"], company)
        check.assertEqual(
            client.post(
                "/crm/api/login",
                json={"login": "admin", "password": os.environ["CRM_ADMIN_PASSWORD"]},
            ).status_code,
            200,
        )
        check.assertEqual(client.get("/crm/api/me").status_code, 200)
        plan = client.get("/crm/api/manage/license").raise_for_status().json()
        check.assertEqual(plan["kind"], "trial")
        if action == "restore":
            check.assertIn(plan["days"], (10, 11))  # may cross UTC midnight
        else:
            check.assertIn(plan["days"], (10, 11, 13, 14))
        check.assertEqual(check_install.verify_storage(catalog=True), 35)
        if action in ("save", "seed"):
            check.assertIsNone(db.get_task(1))
            job = client.post("/api/projects", json={"name": company}).json()["id"]
            result = client.post("/api/projects/finance", json={
                "job": job, "day": "2025-01-02", "kind": "paid", "amount": "12.34",
                "token": secrets.token_hex(16), "note": company})
            check.assertEqual(result.status_code, 200)
            client.post("/api/projects/finance/reminder", json={"days": 8}).raise_for_status()
            projects.poll_receivables()
            report = client.get("/api/projects/finance").raise_for_status().json()
            check.assertEqual(report["aging"]["totals"], [0, 0, 0, 0])
            check.assertEqual(report["reminder"], 8)
            check.assertEqual(db.create_task(title=company), 1)
            check.assertEqual(
                client.post("/api/projects/chat/team/0", json={"body": company}).status_code,
                200,
            )
            quote = client.post("/api/kp-templates", json={
                "name": company,
                "items": [{"name": f"Service {company}", "qty": 2, "client_price": 101.25}],
            })
            check.assertEqual(quote.status_code, 200)
            check.assertEqual(quote.json(), {"ok": True, "id": 1, "items": 1})
            Path("static/kp_logos/tpl_1.png").write_bytes(company.encode())
            Path("data/portals").mkdir()
            Path("data/portals/fixture").write_text(company)
            Path("prices/test.xml").write_text(
                f"<offers><offer><code>SKU1</code><name>{company}</name><price>80</price></offer></offers>",
                encoding="utf8",
            )
            app.engine._load_all_prices()
            with patch.object(
                onec,
                "fetch_all",
                side_effect=[
                    [dict(Ref_Key="1", Code="001", Description=company, Price=25)],
                    [dict(Ref_Key="2", Code="002", Description=company)],
                ],
            ):
                check.assertTrue(onec.sync()["ok"])
        if action != "restore":
            check.assertEqual(Path("data/portals/fixture").read_text(), company)
            check.assertIn(f"<name>{company}</name>", Path("prices/test.xml").read_text())
        # The same record IDs belong to different companies in separate installations.
        messages = client.get("/api/projects/chat/team/0").raise_for_status().json()
        check.assertEqual([row["body"] for row in messages], [company])
        templates = client.get("/api/kp-templates").raise_for_status().json()["results"]
        check.assertEqual([(t["id"], t["name"]) for t in templates], [(1, company)])
        items = client.get("/api/kp-templates/1").raise_for_status().json()["items"]
        check.assertEqual(
            [(it["name"], it["qty"], it["client_price"]) for it in items],
            [(f"Service {company}", 2, 101.25)],
        )
        ledger = client.get("/api/projects/finance").json()
        check.assertEqual(ledger["total"]["advance"], 1234)
        check.assertEqual(ledger["journal"][0]["note"], company)
        check.assertEqual(db.get_task(1)["title"], company)
        check.assertEqual(app.engine.get_product("SKU1")["name"], company)
        check.assertEqual(onec.search_items("001")[0]["name"], company)
        check.assertEqual(onec.get_partner("2")["name"], company)
        check.assertEqual(check_install.verify_storage(catalog=True), 35)
        if action == "restore":
            from crm import sales_store

            with sales_store.connect() as pg:
                pg.execute("DELETE FROM public.catalog_products")
            with check.assertRaisesRegex(RuntimeError, "Catalog row count mismatch"):
                check_install.verify_storage(catalog=True)
        if action == "save":
            with patch.object(projects, "BACKUPS", state / "manual"):
                projects.backup()
                folder = next(projects.BACKUPS.glob("????-??-??"))
                from fastapi import HTTPException
                with patch.object(recovery, "COMPANY", "beta"):
                    with check.assertRaises(HTTPException) as denied:
                        recovery.build(folder)
                    check.assertEqual(denied.exception.status_code, 409)
                    check.assertFalse(list(projects.BACKUPS.glob("recovered-*")))
                recovery.build(folder)
