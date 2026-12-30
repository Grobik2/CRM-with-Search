import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
from test_commercial import postgres_server
from crm import db, sales_store, catalog_store
import sync_engine as se


class CatalogMigration(unittest.TestCase):
    def test_catalog(self):
        with postgres_server() as dsn, tempfile.TemporaryDirectory() as folder, patch.object(
            db.settings, "DB_PATH", folder + "/crm.db"
        ), patch.object(
            sales_store, "DSN", dsn
        ), patch.object(
            se, "DB_PATH", folder + "/prices.db"
        ), patch.object(
            se, "PRICES_DIR", folder
        ):
            db.init()
            db.ex(
                "CREATE TABLE client_sales(id INTEGER PRIMARY KEY,ref,day,document,description,cents,author)"
            )
            sales_store.init()
            engine = se.PartnerSyncEngine()
            engine.megatech_key = ""
            with closing(engine._connect()) as c, c:
                c.execute(
                    "INSERT INTO products(sku,name,site_name,price) VALUES('ST4000VX016','Диск','Brain',100)"
                )
            catalog_store.init(engine)
            self.assertEqual(engine.list_nomenclature("диск", "BRAIN")["count"], 1)
            path = Path(folder) / "video.xml"
            xml = "<offers><offer><code>local1</code><model>ST4000VX016</model><name>Диск</name><price>200</price></offer></offers>"
            path.write_text(xml, encoding="utf8")
            engine._load_all_prices()
            self.assertEqual(
                engine.list_nomenclature(limit=1, offset=1)["results"][0]["price"], 200
            )
            path.write_text(xml.replace("200", "300"), encoding="utf8")
            with patch.object(
                catalog_store, "publish", side_effect=RuntimeError("offline")
            ), self.assertRaisesRegex(RuntimeError, "offline"):
                engine._load_all_prices()
            self.assertEqual(engine.get_product("local1")["price"], 200)
            with patch.object(se, "DB_PATH", folder + "/fresh.db"):
                restored = se.PartnerSyncEngine()
                catalog_store.init(restored)
                self.assertEqual(
                    [r[3] for r in restored.search_product("ST4000VX016")], [100, 200]
                )
                restored.megatech_key = ""
                restored._load_all_prices()
                self.assertEqual(
                    restored.list_nomenclature(site="Viatec")["results"][0]["price"],
                    300,
                )
            with self.assertRaisesRegex(RuntimeError, "Stale catalog"):
                engine._load_all_prices()
            catalog_store.init(engine)
            self.assertEqual(engine.get_product("local1")["price"], 300)
