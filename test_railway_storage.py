"""Small-volume rotation tests use only generated SQLite data."""
from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import projects
import railway_start
from crm import recovery


class RailwayStorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.backups = self.root / "snapshots"
        self.today = date.today()
        for file in ("crm.db", "catalog.db", "onec.db", "templates.db"):
            with closing(sqlite3.connect(self.root / file)) as db:
                db.executescript("CREATE TABLE items(id); INSERT INTO items VALUES(1);")
        for change in (
            patch.object(projects, "BACKUPS", self.backups),
            patch.object(projects, "small_volume", True),
            patch.dict(projects.health),
            patch.object(projects.settings, "DB_PATH", self.root / "crm.db"),
            patch.object(projects.sync_engine, "DB_PATH", self.root / "catalog.db"),
            patch.object(projects.onec, "settings", return_value={"db_path": self.root/"onec.db"}),
            patch.object(projects.kp_templates, "DB_PATH", self.root/"templates.db"),
            patch.object(projects.sales_store, "DSN", ""),
            patch.object(projects.db, "snapshot"),
        ):
            change.start()
            self.addCleanup(change.stop)

    def snapshot(self, age):
        day = self.today - timedelta(days=age)
        with patch.object(projects, "date", wraps=date) as clock:
            clock.today.return_value = day
            projects.backup()
        return self.backups / day.isoformat()

    def test_retains_last_three_complete_same_company_snapshots(self):
        with patch.object(projects, "small_volume", False):
            original = self.snapshot(12)
        foreign = self.snapshot(11)
        manifest = foreign / "work-v1"
        manifest.write_text(json.dumps(dict(json.loads(manifest.read_bytes()), company="another")))
        manual = self.snapshot(10)
        (manual / "keep.txt").touch()
        old = self.snapshot(9)
        newer = [self.snapshot(i) for i in (7, 2, 0)]
        self.assertFalse(old.exists())
        for folder in [original, foreign, manual, *newer]:
            self.assertTrue(recovery.ready(folder))
            self.assertTrue(recovery.intact(folder, json.loads((folder/"work-v1").read_bytes())))

    def test_low_space_preserves_all_and_retries(self):
        old = [self.snapshot(i) for i in (4, 3, 1)]
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=512*1024**2)):
            with self.assertRaisesRegex(OSError, "Insufficient space"):
                self.snapshot(0)
        self.assertTrue(all(recovery.ready(f) for f in old))
        self.assertTrue(recovery.ready(self.snapshot(0)))
        self.assertFalse(old[0].exists())

    def test_import_refuses_small_volume_before_extracting(self):
        archive = self.root / "transfer.cvit"
        archive.write_bytes(b"test")
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=100)):
            with self.assertRaisesRegex(RuntimeError, "Resize"):
                railway_start.import_once(self.root, "fixture")
        self.assertEqual(archive.read_bytes(), b"test")
        self.assertFalse((self.root / "live").exists())
