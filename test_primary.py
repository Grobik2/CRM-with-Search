from contextlib import closing
import io
from contextlib import redirect_stdout
import os
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import run_primary as primary


class PrimaryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old = Path(tmp.name) / "old crm"
        self.new = Path(tmp.name) / "new crm"
        self.old.mkdir()
        self.new.mkdir()
        (self.old / "app.py").touch()
        (self.old / ".env").write_text(
            "SUP_ELKO_LOGIN=sample\nSUP_ELKO_PASSWORD=fixture-only\n"
            "SUP_KVAZAR_CERT=cert.pfx\nCRM_PROTECT_SITE=0\n", encoding="utf-8-sig")
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.paths = primary.configure(self.old, self.new)
        for src in self.paths.values():
            src.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(src)) as db:
                db.executescript("""
                    CREATE TABLE kv(key);
                    CREATE TABLE users(role,active);
                    INSERT INTO users VALUES('admin',1);
                    CREATE TABLE products(id);
                    INSERT INTO products VALUES(1);
                """)
        (self.old / "prices").mkdir()
        (self.old / "prices/test.xml").write_text("test")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]

    def prepare(self):
        primary.copy_installation(self.old, self.new, self.paths, self.port)

    def test_private_config_and_separate_data(self):
        self.assertEqual(os.getenv("SUP_ELKO_PASSWORD"), "fixture-only")
        self.assertEqual(os.getenv("CRM_PROTECT_SITE"), "1")
        self.assertEqual(Path(os.environ["SUP_KVAZAR_CERT"]), self.old / "cert.pfx")
        with redirect_stdout(io.StringIO()) as out:
            self.prepare()
        self.assertNotIn("fixture-only", out.getvalue())
        self.assertFalse((self.new / ".env").exists())
        self.assertNotIn("fixture-only", (self.new / primary.MARKER).read_text())
        self.assertEqual((self.new / "prices/test.xml").read_text(), "test")
        with closing(sqlite3.connect(os.environ["CATALOG_DB_PATH"])) as conn:
            conn.execute("INSERT INTO products VALUES (2)")
            conn.commit()
        with self.assertRaises(SystemExit):
            self.prepare()
        self.assertEqual(primary.inspect_db(self.paths["CATALOG_DB_PATH"], "CATALOG_DB_PATH"), 1)
        self.assertEqual(primary.inspect_db(Path(os.environ["CATALOG_DB_PATH"]), "CATALOG_DB_PATH"), 2)

    def test_refuse_occupied_port_and_postgres(self):
        with socket.socket() as s:
            s.bind(("0.0.0.0", self.port))
            s.listen()
            with self.assertRaises(SystemExit):
                self.prepare()
        os.environ["CRM_POSTGRES_DSN"] = "configured"
        with self.assertRaises(SystemExit):
            primary.configure(self.old, self.new)

    def test_no_empty_crm(self):
        self.paths["CRM_DB_PATH"].unlink()
        with self.assertRaises(SystemExit):
            self.prepare()
        self.assertFalse((self.new / primary.MARKER).exists())

    def test_preserve_preexisting_assets(self):
        for folder in ("prices", "static/kp_logos", "crm/data/avatars"):
            dest = self.new / folder
            dest.mkdir(parents=True)
            (dest / "test.xml").write_text("existing")
        primary.installation_plan(self.old, self.new, self.paths)
        self.assertFalse(list(self.new.glob(".cvit-preserved-*")))
        self.prepare()
        saved, = self.new.glob(".cvit-preserved-*")
        for folder in ("prices", "static/kp_logos", "crm/data/avatars"):
            self.assertEqual((saved / folder / "test.xml").read_text(), "existing")
        self.assertEqual((self.new / "prices/test.xml").read_text(), "test")
        self.assertEqual((self.old / "prices/test.xml").read_text(), "test")
        self.assertFalse((self.new / "static/kp_logos/test.xml").exists())

    def test_interrupted_publish_can_retry(self):
        prices = self.new / "prices"
        prices.mkdir()
        (prices / "old.xml").write_text("original")
        rename = Path.rename

        def fail_once(src, dest):
            if dest == self.new / primary.MARKER:
                raise PermissionError("simulated")
            return rename(src, dest)

        with patch.object(Path, "rename", fail_once), self.assertRaises(PermissionError):
            self.prepare()
        self.assertEqual((prices / "old.xml").read_text(), "original")
        self.assertFalse((self.new / primary.MARKER).exists())
        self.assertFalse((self.new / "partner_prices.db").exists())
        self.prepare()
        self.assertTrue((self.new / primary.MARKER).exists())
