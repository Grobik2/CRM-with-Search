import io
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import openpyxl
import onec


class WorkRates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"ONEC_DB_PATH": str(Path(tmp.name) / "test.db")})
        env.start()
        self.addCleanup(env.stop)

    def upload(self, columns, values):
        book = openpyxl.Workbook()
        book.active.append(["Код", "Найменування", *columns])
        book.active.append(["R101", "Монтаж камери", *values])
        data = io.BytesIO()
        book.save(data)
        result = onec.import_excel(data.getvalue(), "items")
        self.assertTrue(result["ok"], result)
        return onec.search_items("монтаж")[0]

    def test_unit_and_rate(self):
        item = self.upload(["Од. вим.", "Тариф"], ["год", "1 200,50 грн"])
        self.assertEqual((item["unit"], item["rate"]), ("год", 1200.5))
        self.assertEqual(onec.search_items("R101")[0]["ref_key"], item["ref_key"])

    def test_missing_rate(self):
        item = self.upload([], [])
        self.assertIsNone(item["rate"])
        self.assertEqual(item["unit"], "")

    def test_do_not_use_purchase(self):
        self.assertIsNone(self.upload(["Ціна закупівлі"], [100])["rate"])

    def test_catalog_with_no_rates(self):
        conn = onec.connect()
        try:
            conn.execute("INSERT INTO onec_items(ref_key,code,name,name_norm) VALUES('id','R102','Монтаж','монтаж')")
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(onec.search_items("R102")[0]["name"], "Монтаж")
