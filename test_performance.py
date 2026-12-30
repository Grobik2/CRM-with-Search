import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException, Request

import sync_engine
from benchmark_crm import p95
from crm import auth


class PerformanceTests(unittest.TestCase):
    def test_nearest_rank(self):
        for size, expected in ((1, 1), (19, 19), (20, 19), (60, 57)):
            self.assertEqual(p95(list(range(size, 0, -1))), expected)

    def test_identity_is_request_local(self):
        first = Request({"type": "http", "headers": []})
        first.state.crm_user = {"id": 7}
        self.assertEqual(auth.current_user(first)["id"], 7)
        with self.assertRaises(HTTPException) as denied:
            auth.current_user(Request({"type": "http", "headers": []}))
        self.assertEqual(denied.exception.status_code, 401)

    def test_catalog_publish_does_not_block_open_reader(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            sync_engine, "DB_PATH", str(Path(folder) / "catalog.db")
        ):
            engine = sync_engine.PartnerSyncEngine()
            with closing(engine._connect()) as reader, closing(engine._connect()) as writer:
                writer.execute("PRAGMA busy_timeout=100")
                writer.execute("INSERT INTO products(sku,name,price) VALUES('CAM','Camera',100)")
                writer.commit()
                query = "SELECT price FROM products WHERE sku='CAM'"
                reader.execute("BEGIN")
                self.assertEqual(reader.execute(query).fetchone()[0], 100)
                writer.execute("UPDATE products SET price=101")
                writer.commit()
                self.assertEqual(reader.execute(query).fetchone()[0], 100)
                reader.commit()
                self.assertEqual(reader.execute(query).fetchone()[0], 101)
