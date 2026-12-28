from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import openpyxl

import pilot_check as pilot


class PilotCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def setup_db(self, key, sql):
        path = self.root / pilot.DBS[key]
        path.parent.mkdir(exist_ok=True, parents=True)
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript(sql)
        return path

    def test_missing_data_creates_nothing(self):
        result = pilot.inspect(self.root)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertTrue(all("стан" in row for row in result.values()))

    def test_catalog_checks_price_stock_and_multiplicity(self):
        folder = self.root / "prices"
        folder.mkdir()
        entry = dict(name="Camera", partNumber="TEST", QNT=5, price=12500)
        (folder / "price.json").write_text(json.dumps(dict(
            products=[entry], date_generation="28.09.2026 13:01:05")))
        path = self.setup_db("CATALOG_DB_PATH", """
            CREATE TABLE products(sku,name,site_name,price,in_stock);
            INSERT INTO products VALUES('TEST','Camera','Infotech',125,'В наявності (5 шт)');
        """)
        with patch.dict("os.environ", INFOTECH_PRICE_DIVISOR="100"):
            result = pilot.infotech(self.root)
            self.assertEqual(result["стан"], "Збіг")
            self.assertEqual(result["вік у днях"], (date.today()-date(2026,9,28)).days)
            with closing(sqlite3.connect(path)) as conn:
                conn.executescript("""
                    INSERT INTO products SELECT * FROM products;
                    UPDATE products SET price=126 WHERE rowid=1;
                    UPDATE products SET in_stock='0' WHERE rowid=2;
                """)
            result = pilot.infotech(self.root)
            self.assertEqual(result["немає точного збігу в CRM"], 1)
            self.assertEqual(result["немає точного збігу в прайсі"], 2)

    def test_bas_work_rates_and_independent_timestamps(self):
        today = date.today()
        path = self.setup_db("ONEC_DB_PATH", f"""
            CREATE TABLE onec_meta(key,value);
            INSERT INTO onec_meta VALUES('last_sync','{{"ok":true}}');
            CREATE TABLE onec_items(ref_key,code,seen_at,deleted,is_folder);
            CREATE TABLE onec_item_rates(ref_key,unit,rate);
            INSERT INTO onec_items VALUES(1,'007','{today-timedelta(days=20)}',0,0);
            INSERT INTO onec_items VALUES(2,'007','{today}',1,0);
            INSERT INTO onec_item_rates VALUES(1,'год',125.5);
            CREATE TABLE onec_partners(seen_at,deleted,is_folder);
            INSERT INTO onec_partners VALUES('{today}',0,0);
        """)
        before = path.read_bytes()
        book = openpyxl.Workbook()
        sample = self.root / "sample.xlsx"
        sheet = book.active
        sheet.append(["Код", "Од. вим.", "Тариф"])
        sheet.append(["007","год","125,50"])
        book.save(sample)
        result = pilot.bas(self.root, sample)
        self.assertEqual(result["номенклатура"]["днів тому"], 20)
        self.assertEqual(result["контрагенти"]["днів тому"], 0)
        self.assertEqual(result["контроль тарифів"]["стан"], "Збіг")
        for code, unit, rate in [("7","год",125.5), ("007","шт",125.5), ("007","год",125)]:
            sheet["A2"], sheet["B2"], sheet["C2"] = code, unit, rate
            book.save(sample)
            self.assertEqual(pilot.bas(self.root, sample)["контроль тарифів"]["розбіжностей"], 1)
        sheet.append(["007","год",125.5])
        book.save(sample)
        self.assertNotIn("розбіжностей", pilot.bas(self.root, sample)["контроль тарифів"])
        book.close()
        self.assertEqual(path.read_bytes(), before)

    def test_accounts_do_not_export_logins_or_include_inactive_staff(self):
        self.setup_db("CRM_DB_PATH", """
            CREATE TABLE kv(key,value);
            CREATE TABLE users(login,role,active);
            INSERT INTO users VALUES ('owner','admin',1), ('person','member',1),
                ('absent','member',0), ('tech','installer',1);
        """)
        self.assertEqual(pilot.accounts(self.root),
                         {"активних працівників": 2, "активний адміністратор": True})

    def test_old_or_future_data_never_satisfies_requested_age_limit(self):
        result = {
            "Облікові записи": {"активний адміністратор": True, "активних працівників": 5},
            "Infotech": {"стан": "Збіг", "вік у днях": 2},
            "BAS": {"останній обмін успішний": True, "контроль тарифів": {"стан": "Збіг"},
                    "номенклатура": {"днів тому": 0}, "контрагенти": {"днів тому": 1}},
        }
        self.assertEqual(list(pilot.pending(result, 2)), [])
        self.assertEqual(len(list(pilot.pending(result, 1))), 1)
        result["BAS"]["номенклатура"]["днів тому"] = -1
        self.assertEqual(len(list(pilot.pending(result, 1))), 2)
