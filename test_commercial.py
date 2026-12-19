import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from crm import db, sales_store as store
import projects


class MigrationTest(unittest.TestCase):
    def test_postgres(self):
        try:
            import pgserver
        except ImportError:
            self.skipTest(
                "Install pgserver and psycopg[binary] for PostgreSQL integration"
            )
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as data:
            import socket, subprocess, secrets

            binaries = Path(pgserver.__file__).parent / "pginstall/bin"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            password = secrets.token_hex(20)
            pw = Path(data) / "pw"
            pw.write_text(password)
            subprocess.run(
                [
                    binaries / "initdb",
                    "-D",
                    folder,
                    "-U",
                    "postgres",
                    "-A",
                    "scram-sha-256",
                    "--pwfile",
                    str(pw),
                    "-E",
                    "UTF8",
                    "--no-locale",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            ctl = [binaries / "pg_ctl", "-D", folder, "-w"]
            subprocess.run(
                ctl
                + [
                    "-l",
                    str(Path(data) / "pg.log"),
                    "-o",
                    f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
                    "start",
                ],
                check=True,
            )
            try:
                with patch.object(
                    db.settings, "DB_PATH", str(Path(data) / "crm.db")
                ), patch.object(store, "DSN", ""):
                    db.init()
                    projects.init()
                    store.add(("a", "2026-01-01", "A", "Тест", 10**12, 1))
                    store.DSN = (
                        f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"
                    )
                    projects.init()
                    store.add(("a", "2026-01-02", "B", "Other", 1, 2))
                    projects.init()
                    self.assertEqual(
                        [x["id"] for x in store.list_sales("a", True, 1)], [2, 1]
                    )
                    self.assertEqual(
                        [x["cents"] for x in store.list_sales("a", False, 1)], [10**12]
                    )
                    with self.assertRaises(store.Duplicate):
                        store.add(("a", "2026-01-02", "B", "Other", 1, 1))
                    with sqlite3.connect(":memory:") as dst:
                        dst.executescript(projects.SCHEMA)
                        store.snapshot(dst)
                        self.assertEqual(
                            dst.execute("SELECT count(*) FROM client_sales").fetchone()[
                                0
                            ],
                            2,
                        )
                    self.check_core(Path(data))
                    with patch.object(
                        store, "COMPANY", "other-company-2"
                    ), self.assertRaises(RuntimeError):
                        projects.init()
                    with patch.object(store, "DSN", ""), self.assertRaises(
                        RuntimeError
                    ):
                        projects.init()
                    with patch.object(
                        db.settings, "DB_PATH", str(Path(data) / "another.db")
                    ):
                        db.init()
                        with self.assertRaises(RuntimeError):
                            projects.init()
            finally:
                subprocess.run(ctl + ["stop"], check=True)

    def check_core(self, root):
        import onec
        from crm.migrate_core import migrate
        from psycopg.errors import DuplicateSchema

        partner_file = root / "onec.db"
        with patch.dict("os.environ", ONEC_DB_PATH=str(partner_file)):
            c = onec.connect()
            with c:
                c.execute(
                    "INSERT INTO onec_partners(ref_key,name,details) VALUES('C1','Камелія','{}')"
                )
            c.close()
        db.ex(
            "INSERT INTO users(id,name,login,password_hash,created_at) VALUES(8,'Іван','member','',?)",
            (db.now(),),
        )
        db.ex("INSERT INTO docs(data) VALUES(?)", (bytes(range(256)),))
        db.ex(
            "INSERT INTO jobs(owner,rev,payload,modified) VALUES(8,1,'{}',?)",
            (db.now(),),
        )
        with self.assertRaisesRegex(ValueError, "summary"):
            migrate(db.settings.DB_PATH, partner_file, True)
        db.ex("INSERT INTO job_summary(job,rev,name) VALUES(1,1,'Проєкт')")
        self.assertEqual(migrate(db.settings.DB_PATH, partner_file)["docs"], 1)
        result = migrate(db.settings.DB_PATH, partner_file, True)
        self.assertEqual(result["onec_partners"], 1)
        self.assertEqual(result["jobs"], 1)
        with self.assertRaises(DuplicateSchema):
            migrate(db.settings.DB_PATH, partner_file, True)
        with store.connect() as pg:
            row = pg.execute(
                "INSERT INTO crm_stage_v2.users(login,name,password_hash,created_at) VALUES('test','test','','') RETURNING id"
            ).fetchone()
            self.assertEqual(row["id"], 9)
