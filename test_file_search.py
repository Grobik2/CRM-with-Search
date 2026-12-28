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

    def test_printed_quote_only_sends_goods_to_search(self):
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "TDSheet"
        sheet["N3"] = "Контактна особа"
        sheet["N5"] = "email: contact@example.org"
        sheet["B11"] = "Комерційна пропозиція № 1"
        sheet["B15"] = "Замовник:"
        sheet["F15"] = "Назва підприємства"
        sheet["B17"], sheet["D17"] = "№", "Дата"
        sheet["G17"], sheet["R17"] = "Товари (роботи, послуги)", "Кіл-ть"
        sheet.merge_cells("G17:Q18")
        sheet["U17"], sheet["W17"] = "Од.", "Ціна"
        sheet["B19"], sheet["AD19"] = "Обладнання", 400
        for i, n, name, qty in [(20, 1, "Відеореєстратор DS-7616NI-Q2(D)", 2),
                                (22, 2, "Кабель", 10), (24, 3, "Кабель", 3),
                                (27, 1, "Влаштування мережі", 1)]:
            sheet[f"B{i}"], sheet[f"D{i}"] = n, "12.10.26"
            sheet[f"G{i}"], sheet[f"R{i}"] = name, qty
            sheet[f"U{i}"], sheet[f"W{i}"] = "шт", 50
        sheet["Z21"] = 10
        sheet["B26"] = "Роботи"
        sheet["AC30"], sheet["AD30"] = "Разом:", 400
        sheet["B31"] = "Чотириста гривень"
        data = BytesIO()
        book.save(data)
        book.close()
        engine = Mock()
        engine.search_product.return_value = []
        rows = fs.search(data.getvalue(), ".xlsx", engine)["rows"]
        self.assertEqual([r["qty"] for r in rows], [2, 10, 3])
        self.assertEqual([c.args[0] for c in engine.search_product.call_args_list],
                         ["DS-7616NI-Q2(D)", "Відеореєстратор DS-7616NI-Q2(D)", "Кабель"])

    def test_unrecognized_quote_never_searches_contacts(self):
        self.assertEqual(list(fs.sheet_items([["Ім’я менеджера"], ["Комерційна пропозиція № 2"],
                                              ["телефон: 12345"]])), [])

    def test_dated_pdf_goods_across_pages(self):
        pages = [
            "Контактні дані\n№ Дата Товари (роботи, послуги) Кіл-ть Од. Ціна Сума\n"
            "Мережа 200,00\n1 01.02.26 Конектори набір 100 шт\n3 шт 20,00 60,00\n"
            "2 01.02.26 Кабель\n1 200 м 2,00 2 400,00\n"
            "3 01.02.26 Диск TEST-550(A) 2 шт 70,00 140,00 120,00",
            "3 01.02.26 Диск TEST-550(A) 2 шт 70,00 120,00\n20,00\n"
            "4 01.02.26 Диск TEST-550(A) 2 шт 70,00 120,00\n"
            "Роботи 300,00\n1 01.02.26 Встановлення 1 шт 300,00 300,00\n"
            "Разом: 500,00\nВ тому числі ПДВ: 80,00",
        ]
        from unittest.mock import patch
        with patch("pypdf.PdfReader") as reader:
            reader.return_value.is_encrypted = False
            reader.return_value.pages = [Mock(extract_text=Mock(return_value=p)) for p in pages]
            rows = list(fs.pdf(b""))
        self.assertEqual([x["qty"] for x in rows], [3, 1200, 2, 2])
        self.assertEqual(rows[0]["name"], "Конектори набір 100 шт")
        self.assertEqual(rows[2]["sku"], "TEST-550(A)")

    def test_scanned_table(self):
        from unittest.mock import patch
        rows = [("Диск TEST-550", "2", ""), ("Кабель", "1 200", ""),
                ("", "", "Роботи"), ("Прокладання", "1", "")]
        with patch("pypdf.PdfReader") as reader, patch("scan_ocr.read_pages", return_value={0:(rows, "")}):
            reader.return_value.is_encrypted = False
            reader.return_value.pages = [Mock(extract_text=Mock(return_value=""))]
            items = list(fs.pdf(b""))
        self.assertEqual([i["qty"] for i in items], [2, 1200])
        self.assertEqual(items[0]["sku"], "TEST-550")
        self.assertTrue(all(i["ocr"] for i in items))

    def test_ocr_not_needed_for_text(self):
        from unittest.mock import patch
        with patch("pypdf.PdfReader") as reader, patch("scan_ocr.read_pages") as ocr:
            reader.return_value.is_encrypted = False
            reader.return_value.pages = [Mock(extract_text=Mock(return_value="TEST550 x 2"))]
            self.assertEqual(list(fs.pdf(b""))[0]["qty"], 2)
            ocr.assert_not_called()
