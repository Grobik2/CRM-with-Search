from contextlib import closing
import json
import time
from datetime import date
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import backup_primary as b
import detach_primary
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
                CREATE TABLE sessions(id); INSERT INTO sessions VALUES(1);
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
            self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0], 1)
        self.assertNotIn(b"sample-secret", archive.read_bytes())
        shutil.rmtree(self.old)
        shutil.rmtree(self.root)
        info = b.restore(archive, self.password, self.dest)
        self.assertEqual(info["tables"]["CRM_DB_PATH"]["messages"], 2)
        self.assertEqual(info["tables"]["CRM_DB_PATH"]["sessions"], 0)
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

    def prepare_detach(self):
        import socket
        (self.old / "app.py").touch()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            marker = self.root / b.MARKER
            marker.write_text(json.dumps(dict(json.loads(marker.read_bytes()), port=sock.getsockname()[1])))
        self.private = self.base / "private"
        return marker

    def detach(self):
        detach_primary.switch(self.root, self.private, directory=self.disk, password=self.password)

    def test_detach_roundtrip(self):
        marker = self.prepare_detach()
        raw = marker.read_bytes()
        env = self.old / ".env"
        with env.open("a", encoding="utf8") as f:
            f.write(f"CATALOG_DB_PATH={self.old / 'partner_prices.db'}\n")
        initial = env.read_bytes()
        files = {n: (self.root / n).read_bytes() for n in b.DBS.values()}
        self.detach()
        config = Path(json.loads(marker.read_bytes())["source"])
        self.assertTrue(config.is_relative_to(self.private))
        self.assertEqual(env.read_bytes(), initial)
        with self.assertRaises(ValueError):
            self.detach()
        moved = self.base / "offline"
        self.old.rename(moved)
        new_env = detach_primary.check_config(config, self.root, True)
        self.assertEqual(new_env["SUP_X_PASSWORD"], "sample-secret")
        self.assertEqual(Path(new_env["SUP_KVAZAR_CERT"]).read_bytes(), b"fixture")
        for key, name in b.DBS.items():
            self.assertEqual(Path(new_env[key]), self.root / name)
            self.assertEqual(files[name], (self.root / name).read_bytes())
        self.make()
        with self.assertRaises(FileNotFoundError):
            detach_primary.switch(self.root, self.private, undo=True)
        moved.rename(self.old)
        detach_primary.switch(self.root, self.private, undo=True)
        self.assertEqual(marker.read_bytes(), raw)

    def test_detach_abort(self):
        import socket
        marker = self.prepare_detach()
        raw = marker.read_bytes()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", json.loads(raw)["port"]))
            sock.listen()
            with self.assertRaisesRegex(ValueError, "Port"):
                self.detach()
        with patch.object(b, "verify", side_effect=ValueError("failed verification")):
            with self.assertRaisesRegex(ValueError, "verification"):
                self.detach()
        self.assertEqual(list(self.disk.iterdir()), [])
        with (self.old / ".env").open("a", encoding="utf8") as f:
            f.write(f"ONEC_MOCK_FILE={self.old / 'mock.json'}\n")
        with self.assertRaisesRegex(ValueError, "ONEC_MOCK_FILE"):
            self.detach()
        self.assertEqual(marker.read_bytes(), raw)
        self.assertEqual(len(list(self.disk.glob("*.cvit"))), 1)

    def test_report_ignores_unmarked_snapshots(self):
        marker = self.prepare_detach()
        raw = marker.read_bytes()
        for day in ("2026-12-27", "2026-12-28"):
            folder = self.root / "crm/data/backups" / day
            folder.mkdir()
            (folder / "catalog.db").write_bytes(b"sample")
        (folder / "complete").write_bytes(b"CVIT daily backup")
        with patch("builtins.print") as log:
            detach_primary.report(self.root)
        log.assert_any_call("Daily catalog copies: 1, 0.00 MiB")
        self.assertNotIn("sample-secret", str(log.call_args_list))
        self.assertEqual(marker.read_bytes(), raw)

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

    def test_scheduled_status(self):
        from crm.monitoring import external_status
        folder = self.root / "crm/data"
        self.assertEqual(external_status(folder, time.time()), "off")
        b.scheduled(self.root, self.disk, self.password)
        self.assertEqual(external_status(folder, time.time()), "ok")
        self.assertEqual(external_status(folder, time.time()+31*3600), "error")
        with self.assertRaises(FileNotFoundError):
            b.scheduled(self.root, self.disk / "missing", self.password)
        self.assertEqual(external_status(folder, time.time()), "error")

    def test_local_backup_rebuilt_after_truncation(self):
        import projects
        from crm import monitoring, recovery
        folder = self.base / "backups"
        with patch.object(projects, "BACKUPS", folder), patch.dict(projects.health), \
                patch.object(projects.settings, "DB_PATH", self.root / b.DBS["CRM_DB_PATH"]), \
                patch.object(projects.sync_engine, "DB_PATH", self.root / "partner_prices.db"), \
                patch.object(projects.onec, "settings", return_value={"db_path": self.root/"onec.db"}), \
                patch.object(projects.kp_templates, "DB_PATH", self.root/"templates.db"), \
                patch.object(projects.sales_store, "DSN", ""):
            projects._daily_backup()
            day = folder / date.today().isoformat()
            catalog = day / "catalog.db"
            catalog.write_bytes(b"broken")
            self.assertEqual(monitoring.daily(folder, monitoring.time.time())["state"], "missing")
            projects._daily_backup()
            self.assertTrue(recovery.ready(day))
            self.assertEqual(monitoring.daily(folder, monitoring.time.time())["state"], "ok")
            self.assertEqual(run_primary.inspect_db(catalog, "CATALOG_DB_PATH"), 1)
            self.assertEqual(len(list(folder.glob("*.damaged-*"))), 1)
