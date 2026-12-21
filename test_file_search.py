from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock

import openpyxl
from pypdf import PdfWriter

import file_search as fs


class SearchDocuments(TestCase):
    def test_excel_catalog(self):
        book = openpyxl.Workbook()
        book.active.append(["ЗМІСТ"])
        sheet = book.create_sheet("Загальний прайс")
        sheet.append(["№ по", "Опис"])
        sheet.append(["каталогу"])
        sheet.append(["Розділ"])
        sheet.append(["001234", "Кабель"])
        buf = BytesIO()
        book.save(buf)
        book.close()
        engine = Mock()
        engine.search_product.return_value = [("001234", "Кабель", "CMS", 44.85)]
        result = fs.search(buf.getvalue(), ".xlsm", engine, site="CMS")
        self.assertEqual(len(result["rows"]), 1)
        self.assertTrue(result["rows"][0]["offer"]["exact"])
        engine.search_product.assert_called_once_with("001234", limit=5, site="CMS")

    def test_limit_and_no_catalog_writes(self):
        book = openpyxl.Workbook()
        book.active.append(["SKU"])
        for i in range(201):
            book.active.append(["ARTICLE-"+str(i)])
        buf = BytesIO()
        book.save(buf)
        book.close()
        engine = Mock()
        engine.search_product.return_value = []
        result = fs.search(buf.getvalue(), ".xlsx", engine)
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["rows"]), 200)
        self.assertEqual(len(engine.method_calls), 200)

    def test_unreadable_files(self):
        blank = PdfWriter()
        blank.add_blank_page(width=100, height=100)
        buf = BytesIO()
        blank.write(buf)
        with self.assertRaisesRegex(fs.DocumentError, "немає тексту"):
            fs.search(buf.getvalue(), ".pdf", None)
        for data, ext in [(b"broken", ".xlsx"), (b"", ".exe"), (bytes(fs.MAX_BYTES+1), ".pdf")]:
            with self.assertRaises(fs.DocumentError):
                fs.search(data, ext, None)
