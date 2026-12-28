import sqlite3
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

import sync_engine


class SearchFilters(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "prices.db"
        override = patch.object(sync_engine, "DB_PATH", str(db))
        override.start()
        self.addCleanup(override.stop)
        self.engine = sync_engine.PartnerSyncEngine.__new__(sync_engine.PartnerSyncEngine)
        self.engine.fts = False
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE products(id INTEGER PRIMARY KEY,sku,name,site_name,price REAL,in_stock,url,characteristics,category)")
        con.executemany("INSERT INTO products VALUES(NULL,?, 'Testmodel', ?, ?, ?, '', '', '')", [
            ("A1", "A", 100, "Немає в наявності"),
            ("B2", "B", 200, "В наявності (3 шт)"),
            ("C3", "B", 150, "Закінчується"),
            ("D4", "B", 110, "not available"),
        ] + [("E", "A", 50, "available")] * 160 + [("F", "C", 300, "10+")])
        con.commit()
        con.close()
        self.search = self.engine.search_product

    def test_bulk_reuses_connection_and_preserves_rows(self):
        from bulk_text import search_bulk
        products = [dict(name=sku, sku=sku, qty=i + 1)
                    for i, sku in enumerate(("B2", "B2", "missing", "missing", "A1"))]
        with patch.object(self.engine, "_connect", wraps=self.engine._connect) as connect, \
                patch.object(self.engine, "_search_product", wraps=self.engine._search_product) as lookup:
            rows = search_bulk(products, self.engine)
        self.assertEqual(connect.call_count, 1)
        self.assertEqual(lookup.call_count, 3)
        self.assertEqual([r["qty"] for r in rows], [1, 2, 3, 4, 5])
        self.assertEqual([r["found"] for r in rows], [True, True, False, False, True])
        self.assertEqual(rows[1]["best_supplier"]["price"], 200)
        with self.assertRaises(sqlite3.ProgrammingError):
            lookup.call_args.args[0].execute("SELECT 1")

    def test_lookup_releases_snapshot_and_cache_between_batches(self):
        from catalog_search import batch_lookup
        self.engine.fts = True
        with patch("catalog_search.search", side_effect=sqlite3.OperationalError("index unavailable")):
            with batch_lookup(self.engine, site="B", in_stock_only=True) as lookup:
                self.assertEqual(lookup("B2")[0][3], 200)
                self.assertEqual({r[0] for r in lookup("Testmodel")}, {"B2", "C3"})
                with sqlite3.connect(sync_engine.DB_PATH, timeout=0.2) as writer:
                    writer.execute("UPDATE products SET price=300 WHERE sku='B2'")
                writer.close()
                self.assertEqual(lookup("B2")[0][3], 200)
            with batch_lookup(self.engine, site="B") as lookup:
                self.assertEqual(lookup("B2")[0][3], 300)

    def test_sku_site(self):
        self.assertEqual(self.search("B2", site="A"), [])

    def test_sku_price(self):
        self.assertFalse(self.search("B2", price_max=199))
        self.assertFalse(self.search("B2", price_min=201))
        self.assertEqual(self.search("b2", price_min=200, price_max=200)[0][0], "B2")

    def test_sku_stock(self):
        for sku in ("A1", "D4"):
            self.assertFalse(self.search(sku, in_stock_only=True))

    def test_name_stock(self):
        rows = self.search("Testmodel", site="B", in_stock_only=True)
        self.assertEqual({r[0] for r in rows}, {"B2", "C3"})

    def test_filter_before_limit(self):
        rows = self.search("Testmodel", site="C", limit=1, in_stock_only=True)
        self.assertEqual([r[0] for r in rows], ["F"])

    def add_item(self, sku, name, site="C", price=900):
        con = self.engine._connect()
        con.execute("INSERT INTO products VALUES(NULL,?,?,?,?,'В наявності','','','')",
                    (sku, name, site, price))
        con.commit()
        con.close()

    def test_numeric_sku(self):
        self.add_item("12345", "Router")
        self.assertEqual(self.search("12345")[0][0], "12345")

    def test_resolution(self):
        self.add_item("X", "Display 4K", price=16000)
        self.assertEqual(self.search("Display 4K")[0][0], "X")

    def test_model(self):
        self.add_item("X", "Router 12345")
        self.add_item("Y", "Router 12346")
        self.assertEqual([r[0] for r in self.search("Router 12345")], ["X"])

    def test_dashes(self):
        self.add_item("AB-123", "Router")
        self.assertEqual(self.search("AB 123")[0][0], "AB-123")
        self.assertFalse(self.search("AB123", site="B"))

    def test_price_cap(self):
        self.add_item("X", "Router", price=100)
        self.add_item("Y", "Router", price=3100)
        self.assertEqual([r[0] for r in self.search("Router до 3к")], ["X"])

    def test_site_card(self):
        self.add_item("B2", "Other", site="C")
        self.assertEqual(self.engine.get_product("B2", site="C")["name"], "Other")

    def test_st4000vx016_across_suppliers(self):
        self.add_item("ST4000VX016", "Seagate ST4000VX016", "Brain", 4000)
        self.add_item("internal1", "HDD Seagate (ST4000VX016)", "Supplier B", 4200)
        self.add_item("ST-4000-VX016", "Seagate 4TB", "Supplier C", 4300)
        self.add_item("internal2", "HDD ST 4000 VX016", "Supplier D", 4400)
        self.add_item("internal3", "HDD ST4000VX0160", "Other", 4000)
        rows = self.search("ST4000VX016")
        self.assertEqual([r[2] for r in rows], ["Brain", "Supplier B", "Supplier C", "Supplier D"])
        self.assertEqual(len(self.search("st4000vx016", price_max=4250)), 2)
        self.assertEqual(len(self.search("ST-4000-VX016", site="Supplier B")), 1)
        self.assertEqual(self.search("ST4000VX016", limit=1)[0][2], "Brain")


    def test_infotech_hryvnia_and_stock(self):
        import infotech_price as info
        import json
        import os
        products = [dict(name="Товар", price=price, QNT=stock, QNTNBD=other)
                    for price, stock, other in [("21 899", 0, 0), (27001, 0, "2"), (31999, 5, 0)]]
        with TemporaryDirectory() as folder, patch.dict(os.environ, INFOTECH_PRICE_DIVISOR=""):
            path = Path(folder) / "test.json"
            path.write_text(json.dumps({"products": products}), encoding="utf8")
            result = info.parse(path)
            self.assertEqual(result["divisor"], 1)
            self.assertEqual([r[3] for r in result["rows"]], [21899, 27001, 31999])
            self.assertEqual([sync_engine.catalog_search.stock_state(r[4]) for r in result["rows"]],
                             ["out", "low", "available"])
            self.assertEqual(info.detect_divisor([40500, 40540.5, 40581]), 40.5)
            self.assertEqual(info.detect_divisor([31999] * 20), 1)
            os.environ["INFOTECH_PRICE_DIVISOR"] = "100"
            self.assertEqual(info.parse(path)["rows"][0][3], 218.99)
            for invalid in ("nan", "-1", "0", "inf"):
                os.environ["INFOTECH_PRICE_DIVISOR"] = invalid
                with self.assertRaises(ValueError):
                    info.parse(path)

    def test_supplier_file_prices_and_stock(self):
        import openpyxl
        with TemporaryDirectory() as folder:
            book = openpyxl.Workbook()
            sheet = book.active
            sheet.append(["Заголовок"])
            for index, state in enumerate(["немає", "0,00", "false", "під замовлення", "3 шт", "так"]):
                row = [None] * 27
                row[3], row[6], row[24], row[26] = f"BC{index}", "Камера", state, "1 234,50 грн"
                sheet.append(row)
            source = Path(folder) / "brain.xlsx"
            book.save(source)
            book.close()
            cms = openpyxl.Workbook()
            cms.active["D3"] = "cms.ua"
            cms.save(Path(folder) / "CMS price 09.09.2026.xlsx")
            cms.close()
            (Path(folder) / "~$brain.xlsx").touch()
            xml = Path(folder) / "video.xml"
            xml.write_text("""<offers>
              <offer available="true"><code>XM1</code><name>Камера</name><price>28</price><price_uah>1 239,99</price_uah></offer>
              <offer><code>XM2</code><name>Камера</name><price>5</price><stock>14</stock></offer>
              <offer available="true"><code>XM3</code><name>Камера</name><price>6</price><stock>0</stock></offer>
              <offer><code>XM4</code><name>Камера</name><price>50</price><price_uah/></offer>
              </offers>""", encoding="utf8")
            self.engine.megatech_key = ""
            with patch.object(sync_engine, "PRICES_DIR", folder), \
                    patch.object(sync_engine.brain_api, "configured", return_value=False):
                self.assertEqual(self.engine._load_all_prices(), [])
            self.assertEqual(self.search("XM4")[0][3], 0)
            rows = self.search("Камера", in_stock_only=True)
            self.assertEqual({r[0]:r[3] for r in rows},
                             {"BC4":1234.5, "BC5":1234.5, "XM1":1239.99, "XM2":5})

    def test_bad_prices_preserve_last_catalog(self):
        with TemporaryDirectory() as folder, patch.object(sync_engine, "PRICES_DIR", folder), \
                patch.object(sync_engine.brain_api, "configured", return_value=False):
            self.engine.megatech_key = ""
            self.add_item("VI100", "Камера", "Viatec Video", 700)
            xml = Path(folder) / "video.xml"
            xml.write_text("<offers><offer><code>VI100</code><name>Камера</name>"
                           "<price>NaN</price></offer></offers>", encoding="utf8")
            with self.assertLogs(sync_engine.logger, level="ERROR"), self.assertRaises(RuntimeError):
                self.engine._load_all_prices()
            self.assertEqual(self.search("VI100")[0][3], 700)

    def test_import_model_separate_from_sku(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "video.xml"
            path.write_text("""<offers><offer><code>local7</code><name>HDD</name>
                <vendorCode>vendor56</vendorCode><model>ST4000VХ016</model>
                <price>4040</price><available>yes</available></offer></offers>""", encoding="utf8")
            self.assertEqual(self.engine._load_xml(path), 1)
        self.add_item("ST4000VX016", "Disk", "Brain")
        self.add_item("local8", "ST4000VX0160", "Other")
        rows = self.search("ST4000VX016", in_stock_only=True)
        self.assertEqual([r[0] for r in rows], ["ST4000VX016", "local7"])
        self.assertEqual(self.search("vendor56")[0][0], "local7")
        self.assertEqual(len(self.search("ST4000VX016", price_max=4000)), 1)

    def test_supplier_aliases_in_price_comparison(self):
        from model_index import comparison_groups
        with TemporaryDirectory() as folder:
            path = Path(folder) / "video.xml"
            path.write_text("""<offers xmlns:g="urn:example">
              <offer><code>local7</code><name>HDD</name><vendorCode>vendor56</vendorCode>
                <model>ST4000VХ016</model><price>3800</price><available>yes</available></offer>
              <offer><code>local8</code><name>HDD</name><param name="Артикул виробника">ST4000VX016</param>
                <price>4100</price><available>yes</available></offer>
              <offer mpn="ST-4000-VX016"><code>local9</code><name>HDD</name><price>3000</price></offer>
              <offer><code>local10</code><name>HDD</name><g:part_number>ST4000VX016</g:part_number>
                <price>4300</price><available>yes</available></offer>
              <offer><code>cable</code><name>Кабель</name><param name="Сумісність">ST4000VX016</param></offer>
            </offers>""", encoding="utf8")
            self.assertEqual(self.engine._load_xml(path), 5)
        self.add_item("ST4000VX016", "Disk", "Brain", 4000)
        query = "ST4000VX016"
        offers = [dict(sku=sku, name=name, site=site, price=price, stock=stock, chars=chars)
                  for sku, name, site, price, stock, _, chars in self.search(query)]
        groups = comparison_groups(query, offers)
        self.assertEqual(len(groups), 1)
        self.assertEqual([o["sku"] for o in groups[0]],
                         ["local7", query, "local8", "local10", "local9"])
        self.assertEqual([o["delta_cents"] for o in groups[0]], [0, 20000, 30000, 50000, None])
        self.assertEqual([r[0] for r in self.search(query, site="Viatec Video",
                         price_max=4050, in_stock_only=True)], ["local7"])

    def test_model_priority_before_limit(self):
        self.add_item("CAB01", "Кабель для (ST4000VX016)", "Accessories", 10)
        self.add_item("CAB02", "Tray compatible with ST4000VX016", "Accessories", 15)
        self.add_item("PRO01", "HDD ST4000VX016-PRO", "Other", 20)
        self.add_item("HDD01", "Disk ST4000VX016", "Disk", 4000)
        self.assertEqual(self.search("ST4000VX016", limit=1)[0][0], "HDD01")

    def test_supplier_formatting(self):
        self.add_item("ST4000VX016", "Disk", "Brain")
        self.add_item("local", "Disk ST\u200b4000_VX\u202f016", "Other")
        self.add_item("bad", "XST4000VX016", "Wrong")
        self.assertEqual({r[2] for r in self.search("ST4000VХ016")}, {"Brain", "Other"})

    def test_stock_modes_before_limit(self):
        con = self.engine._connect()
        self.addCleanup(con.close)
        con.executemany("INSERT INTO products VALUES(NULL,'ST4000VX016','Disk',?,10,?,'','','')",
                        [("A", "10+"), ("B", "Закінчується"), ("C", "0 шт"), ("D", "Уточнити")])
        con.commit()
        for mode, site in [("low", "B"), ("out", "C"), ("unknown", "D")]:
            rows = self.search("ST4000VX016", stock_filter=mode, limit=1)
            self.assertEqual([r[2] for r in rows], [site])
        for mode, sku in [("low", "C3"), ("out", "D4")]:
            rows = self.search("Testmodel", stock_filter=mode, site="B", limit=1)
            self.assertEqual([r[0] for r in rows], [sku])

    def test_compare_only_available_same_model(self):
        from model_index import comparison_groups
        model = "ST4000VX016"
        def disk(price, stock="10+", title=model):
            return dict(name=title, price=price, stock=stock, sku="", chars="")
        items = [disk(3978.22), disk(3950.12, "Закінчується"), disk(3950.115),
                 disk(3600, "?"), disk(3900, "Немає"), disk(0),
                 disk(250, title="Кабель для " + model), disk(300, title=model + "-PRO")]
        groups = comparison_groups(model, items)
        self.assertEqual([len(g) for g in groups], [6, 1, 1])
        self.assertEqual([x["delta_cents"] for x in items], [2810, 0, 0] + [None]*5)
        self.assertEqual([i for i,x in enumerate(items) if x["best"]], [1, 2])

    def test_supplier_stock(self):
        con = self.engine._connect()
        for site, status in [("Infotech", "Закінчується (2 шт)"), ("Neoservice", "В наявності (менше 5 шт.)"), ("Empty", "Закінчується (0 шт)")]:
            con.execute("INSERT INTO products VALUES(NULL, 'ST4000VX016', 'Disk', ?, 10, ?, '', '', '')", (site, status))
        con.commit()
        con.close()
        self.assertEqual({r[2] for r in self.search("ST4000VX016", in_stock_only=True)}, {"Infotech", "Neoservice"})


class IndexedSearch(SearchFilters):
    def setUp(self):
        super().setUp()
        self.engine.fts = True
        self.reindex()

    def reindex(self):
        con = self.engine._connect()
        try:
            if not sync_engine.catalog_search.ensure_index(con):
                self.skipTest("SQLite FTS5 trigram unavailable")
            sync_engine.catalog_search.rebuild_index(con)
            sync_engine.model_index.prepare(con)
            self.engine.model_indexed = True
            con.commit()
        finally:
            con.close()

    def add_item(self, *args, **kwargs):
        super().add_item(*args, **kwargs)
        self.reindex()

    def test_sku_indexes_and_pending_import(self):
        self.add_item("ЇЖАК-Я", "Інша назва")
        self.assertEqual(self.search("їжак-я")[0][0], "ЇЖАК-Я")
        self.add_item("123-456 78", "Other")
        self.assertEqual(self.search("12345678")[0][0], "123-456 78")
        # The model index is intentionally stale until the next sync.
        SearchFilters.add_item(self, "1234-5678", "New", site="Fresh")
        self.assertEqual(self.search("12345678", site="Fresh")[0][0], "1234-5678")

    def test_rank_before_fetching_descriptions(self):
        conn = self.engine._connect()
        try:
            conn.executemany("INSERT INTO products VALUES(NULL,?,?,?,?,'10+',?,?,?)", (
                (f"X{i}", "Камера", "A", 2000-i, f"url-{i}", f"spec-{i}", "Відео")
                for i in range(1100)))
            conn.commit()
        finally:
            conn.close()
        self.reindex()
        with patch.object(sync_engine.catalog_search, "_fetch",
                          wraps=sync_engine.catalog_search._fetch) as read:
            rows = self.search("камера", limit=3)
        self.assertEqual([x[0] for x in rows], ["X1099", "X1098", "X1097"])
        self.assertEqual(rows[0][5:], ("url-1099", "spec-1099"))
        details = [args[1] for args, _ in read.call_args_list if "characteristics" in args[2]]
        self.assertEqual([len(ids) for ids in details], [3])
        self.assertEqual(self.search("камера", limit=1100)[:3], rows)
