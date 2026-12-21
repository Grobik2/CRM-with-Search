import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl

import cms_price
import sync_engine as se


def workbook(path, kopos=False, value=1000):
    book = openpyxl.Workbook()
    book.active.title = "ЛОТКИ KOPOS(ЧЕХ)" if kopos else "CMS"
    sheet = book.create_sheet("Загальний прайс")
    if kopos:
        sheet["E5"] = "Артикул"
        sheet["M5"] = "Ціни відпускні з ПДВ в грн, 1 шт/м"
        for code, price in [("8595057624658", value), ("4820080461067", 200)]:
            sheet.append([None, 1, None, code, "KOP001", "Труба", "км",
                          None, None, None, "EUR", 58000, price])
    else:
        sheet["D5"] = "Роздріб"
        sheet["D6"] = "грн з ПДВ"
        sheet.append(["CMS001", "Кабель", "м", value, 20, 300])
        sheet.append(["CMS001", "Кабель", "м", value, 20, 300])
        sheet.append(["CMS002", "Короб", "м", "нема"])
    book.save(path)
    book.close()


class CmsTest(unittest.TestCase):
    def test_rounding_and_invalid_prices(self):
        for value, expected in [(1000, "650.00"), ("1 000,10", "650.07"), (235.759251963748, "153.24")]:
            self.assertEqual(str(cms_price.purchase_price(value)), expected)
        for value in (None, "нема", 0, -1, "NaN", "Inf"):
            self.assertIsNone(cms_price.purchase_price(value))

    def test_two_sources_and_repeat_import(self):
        with tempfile.TemporaryDirectory() as td, patch.object(se, "DB_PATH", td+"/db"), \
                patch.object(se, "PRICES_DIR", td), patch.object(se.brain_api, "configured", return_value=False):
            root = Path(td)
            engine = se.PartnerSyncEngine()
            engine.megatech_key = ""
            workbook(root/"CMS price 12.12.2026.xlsx")
            workbook(root/"CMS price 09.09.2026.xlsx", value=500)
            kopos = root/"ПРАЙС 17_11_2026 КОПОС.xlsx"
            workbook(kopos, True)
            quote = openpyxl.Workbook()
            quote.active.title = "КП"
            quote.create_sheet("Деталі (внутрішнє)")
            quote.save(root/"proposal.xlsx")
            quote.close()
            for _ in range(2):
                self.assertEqual(engine._load_all_prices(), [])
                self.assertEqual(dict(engine.list_sites()), {"CMS":1, "CMS KOPOS":2})
                self.assertEqual(engine.get_product("CMS001")["price"], 650)
                self.assertFalse(engine.search_product("CMS001", in_stock_only=True))
                found = engine.search_product("KOP001")
                self.assertEqual(sorted(r[3] for r in found), [130, 650])
                self.assertEqual(len(set(r[0] for r in found)), 2)
            kopos.write_bytes(b"bad")
            with self.assertLogs(se.logger, level="ERROR"):
                self.assertEqual(engine._load_all_prices(), ["CMS KOPOS"])
            self.assertEqual(engine.count_products(), 3)

    def test_quote_unit_price_only(self):
        from io import BytesIO
        from zipfile import ZipFile
        quote = openpyxl.Workbook()
        quote.active.title = "КП"
        quote.active.append(["PRIVATE_CUSTOMER"])
        quote.active.append([1, "Кабель", 8, "м", 1000, 8000])
        quote.active.append([2, "Робота", 4, "шт", 30, 120])
        details = quote.create_sheet("Деталі (внутрішнє)")
        details.append(["№", "Назва", "Артикул", "Код 1С", "Закупка", "Ціна клієнту", "Сума"])
        details.append([1, "Кабель", None, "00015", 300, 1000, 8000])
        details.append([2, "Робота", None, None, 0, 30, 120])
        data = BytesIO()
        quote.save(data)
        quote.close()
        self.assertEqual(cms_price.identify(data), cms_price.QUOTE)
        cleaned = cms_price.quote_catalog(data)
        with ZipFile(BytesIO(cleaned)) as book:
            self.assertFalse(any(b"PRIVATE_CUSTOMER" in book.read(f) for f in book.namelist()))
        site = cms_price.identify(BytesIO(cleaned))
        self.assertEqual(site, "CMS КП")
        rows = cms_price.parse(BytesIO(cleaned), site)
        self.assertEqual([(r[0], r[3]) for r in rows], [("00015", 650), ("CVIT-KP-2", 19.5)])
