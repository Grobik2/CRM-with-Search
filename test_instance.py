"""Exercise volume ownership without Docker or any real company data."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from crm import instance


class InstanceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.other = self.root / "other"
        for root in (self.root, self.other):
            for sub in instance.VOLUMES.values():
                (root / sub).mkdir(parents=True)
        for change in (patch.dict(os.environ, CVIT_INSTANCE="cvit-alpha-local"),
                       patch.object(instance, "COMPANY", "alpha")):
            change.start()
            self.addCleanup(change.stop)

    def test_switch_and_missing_volume(self):
        instance.volumes(self.root, initialize=True)
        instance.volumes(self.root)
        for change in (patch.dict(os.environ, CVIT_INSTANCE="cvit-alpha-restore"),
                       patch.object(instance, "COMPANY", "beta")):
            with change, self.assertRaisesRegex(RuntimeError, "mismatch"):
                instance.volumes(self.root, initialize=True)
        marker = self.root / "prices" / instance.MARK
        marker.unlink()
        with self.assertRaisesRegex(RuntimeError, "Missing"):
            instance.volumes(self.root, initialize=True)
        self.assertFalse(marker.exists())

    def test_mixup_even_when_names_match(self):
        for root in (self.root, self.other):
            instance.volumes(root, initialize=True)
        for sub in instance.VOLUMES.values():
            with self.subTest(volume=sub):
                path = self.root / sub / instance.MARK
                original = path.read_bytes()
                path.write_bytes((self.other / sub / instance.MARK).read_bytes())
                with self.assertRaisesRegex(RuntimeError, "Wrong company"):
                    instance.volumes(self.root, adopt=True)
                path.write_bytes(original)
        instance.volumes(self.root)

    def test_adoption_requires_matching_legacy_db(self):
        path = self.root / "state/crm.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT)")
            db.execute("INSERT INTO kv VALUES('commercial.sales.v1', 'alpha/example/ready')")
        with self.assertRaisesRegex(RuntimeError, "Unmarked"):
            instance.volumes(self.root, initialize=True)
        with patch.object(instance, "COMPANY", "beta"), self.assertRaisesRegex(RuntimeError, "match"):
            instance.volumes(self.root, adopt=True)
        self.assertFalse(list(self.root.rglob(instance.MARK)))
        instance.volumes(self.root, adopt=True)
        instance.volumes(self.root)

    def test_restore_checks_owner_and_empty_destination(self):
        source = self.root / "copy"
        source.mkdir()
        (source / "crm.db").write_bytes(b"fixture")
        manifest = source / "ready.json"
        manifest.write_text('{"company":"beta"}')
        with self.assertRaisesRegex(RuntimeError, "Wrong company"):
            instance.restore(source, self.other)
        manifest.write_text('{"company":"alpha"}')
        existing = self.other / "data" / "keep"
        existing.write_bytes(b"unchanged")
        with self.assertRaisesRegex(RuntimeError, "overwrite"):
            instance.restore(source, self.other)
        self.assertEqual(existing.read_bytes(), b"unchanged")
        self.assertFalse(list(self.other.rglob(instance.MARK)))

    def test_cookie_names(self):
        original = instance.cookie_name()
        with patch.dict(os.environ, CVIT_INSTANCE="cvit-alpha-copy"):
            self.assertNotEqual(instance.cookie_name(), original)
        del os.environ["CVIT_INSTANCE"]
        self.assertEqual(instance.cookie_name(), "crm_session")
