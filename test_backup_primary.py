from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import backup_primary as b
import run_primary


class BackupTests(unittest.TestCase):
    password = "fixture-only-123"

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "live"
        self.old = self.base / "old"
        self.dest = self.base / "restored"
        self.old.mkdir()
        self.disk = self.base / "external drive"
        self.disk.mkdir()
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        (self.old / ".env").write_text("SUP_KVAZAR_CERT=old.pfx\nSUP_X_PASSWORD=sample-secret\n",
                                       encoding="utf-8-sig")
        (self.old / "old.pfx").write_bytes(b"fixture")
        for name in (*b.REQUIRED, "prices/test.xlsx", "static/kp_logos/logo.png",
                     "crm/data/avatars/a.png", "data/portals/state.json",
                     "data/portals/sessions/private.json", "crm/data/backups/old.db"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"sample-content")
        (self.root / b.MARKER).write_text(json.dumps(dict(source=str(self.old), port=8000,
                                                         databases=list(b.DBS))))
        for name in b.DBS.values():
            with closing(sqlite3.connect(self.root / name)) as db:
                db.executescript("""
                CREATE TABLE users(role,active);
                INSERT INTO users VALUES('admin',1);
                CREATE TABLE kv(key);
                CREATE TABLE products(id);
                INSERT INTO products VALUES(1);
                CREATE TABLE messages(body);
                INSERT INTO messages VALUES('original');
                """)

    def make(self):
        return b.backup(self.root, self.disk, self.password)

    def test_roundtrip_wal_and_independent_configuration(self):
        with closing(sqlite3.connect(self.root / b.DBS["CRM_DB_PATH"])) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO messages VALUES('recent')")
            db.commit()
            archive = self.make()
        self.assertNotIn(b"sample-secret", archive.read_bytes())
        shutil.rmtree(self.old)
        shutil.rmtree(self.root)
        info = b.restore(archive, self.password, self.dest)
        self.assertEqual(info["tables"]["CRM_DB_PATH"]["messages"], 2)
        app = self.dest / "app"
        marker = json.loads((app / b.MARKER).read_text())
        run_primary.configure(Path(marker["source"]), app, restored=marker["restored"])
        self.assertEqual(os.environ["SUP_X_PASSWORD"], "sample-secret")
        self.assertEqual(Path(os.environ["SUP_KVAZAR_CERT"]).read_bytes(), b"fixture")
        for name in ("prices/test.xlsx", "static/kp_logos/logo.png", "crm/data/avatars/a.png",
                     "data/portals/state.json", "app.py"):
            self.assertEqual((app / name).read_bytes(), b"sample-content")
        self.assertFalse((app / "data/portals/sessions").exists())
        self.assertFalse((app / "crm/data/backups").exists())
        b.backup(app, self.disk, self.password)

    def test_invalid_archive_and_password(self):
        archive = self.make()
        with self.assertRaises(ValueError):
            b.restore(archive, "wrong", self.dest)
        archive.write_bytes(archive.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            b.restore(archive, self.password, self.dest)
        self.assertFalse(self.dest.exists())

    def test_existing_target_and_nested_backup(self):
        with self.assertRaises(FileExistsError):
            b.restore(self.make(), self.password, self.root)
        with self.assertRaises(ValueError):
            b.backup(self.root, self.old, self.password)

    def test_broken_database_leaves_no_archive(self):
        (self.root / "onec.db").write_bytes(b"broken")
        with self.assertRaises(sqlite3.DatabaseError):
            self.make()
        self.assertFalse(list(self.disk.iterdir()))

    def test_counts_checked_before_publish(self):
        real = b.counts
        def mismatch(path, key):
            result = real(path, key)
            if path.parent.parent.parent.name == "app" and key == "CRM_DB_PATH":
                result["messages"] += 1
            return result
        with patch.object(b, "counts", mismatch), self.assertRaisesRegex(ValueError, "Row counts"):
            self.make()
        self.assertFalse(list(self.disk.iterdir()))

    def test_postgres_and_missing_cert(self):
        with patch.dict(os.environ, {"CRM_POSTGRES_DSN": "fixture"}), self.assertRaises(ValueError):
            self.make()
        (self.old / "old.pfx").unlink()
        with self.assertRaises(FileNotFoundError):
            self.make()
        self.assertFalse(list(self.disk.iterdir()))
