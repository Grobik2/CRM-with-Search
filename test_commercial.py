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
