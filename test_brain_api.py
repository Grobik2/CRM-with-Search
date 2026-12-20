from contextlib import closing, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import brain_api as brain
import sync_engine as se

ENV = dict(SUP_BRAIN_LOGIN="demo", SUP_BRAIN_PASSWORD="dummy", SUP_BRAIN_ENABLED="1",
           SUP_BRAIN_STORAGE_TOKEN="isolated-test-value", MEGATECH_API_KEY="")
ITEM = dict(productID=12, articul="ST4000VX016", name="HDD", price_uah="4250.55",
            retail_price_uah="5100", price=100, options=[dict(name="Тип", value="HDD")])
CATS = [dict(categoryID=10, parentID=1), dict(categoryID=11, parentID=10),
        dict(categoryID=12, parentID=1, realcat=10)]
CATS = [dict(c, name="Диски") for c in CATS]


def ok(value):
    return dict(status=1, result=value)


@patch.dict(os.environ, ENV)
class BrainTests(unittest.TestCase):
    def setUp(self):
        pause = patch.object(brain, "_auth_pause", 0)
        pause.start()
        self.addCleanup(pause.stop)

    def test_separate_storage_and_session_refresh(self):
        with patch.object(brain, "_request", side_effect=[
            ok("abc"), dict(status=0, error_code=5), ok("new"), ok(ITEM), ok("1")
        ]) as call:
            product = brain.lookup("ST4000VX016")
        self.assertEqual(product["stock"], "Залишок невідомий")
        self.assertEqual(product["price"], 4250.55)
        self.assertIn("Тип: HDD", product["chars"])
        self.assertIn("product/articul/ST4000VX016/new?", call.call_args_list[3].args[1])
        self.assertEqual(call.call_args.args, ("POST", "logout/new"))
        output = StringIO()
        with redirect_stdout(output):
            brain.report()
        self.assertIn("not sent or verified", output.getvalue())
        for secret in ("dummy", ENV["SUP_BRAIN_STORAGE_TOKEN"]):
            self.assertNotIn(secret, str(call.call_args_list) + output.getvalue())

    def test_no_password_no_auth(self):
        with patch.dict(os.environ, SUP_BRAIN_PASSWORD=""), patch.object(brain, "_request") as call:
            with self.assertRaises(brain.BrainError):
                brain.lookup("ST4000VX016")
            call.assert_not_called()

    def test_denied(self):
        with patch.object(brain, "_request", return_value=dict(status=0, error_code=6,
                                                              error_message="private")) as call:
            for _ in range(2):
                with self.assertRaises(brain.BrainError) as error:
                    brain.lookup("ST4000VX016")
                self.assertNotIn("private", str(error.exception))
            self.assertEqual(call.call_count, 1)

    def test_catalog_and_interrupted_sync(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(se, "PRICES_DIR", tmp), \
                patch.object(se, "DB_PATH", str(Path(tmp) / "catalog.db")):
            engine = se.PartnerSyncEngine()
            Path(tmp, "prior.xlsx").touch()
            page = ok(dict(count=2, list=[dict(ITEM, available={"1": 3})]))
            end = ok(dict(count=2, list=[dict(ITEM, productID=13, articul="OTHER")]))
            with patch.object(brain, "_request", side_effect=[ok("sid"), ok(CATS), page, end, ok(1)]) as call:
                self.assertEqual(engine._load_all_prices(), [])
                self.assertIn("offset=1", call.call_args_list[3].args[1])
            self.assertEqual(engine.brain_status, "API")
            self.assertEqual(engine.search_product("ST4000VX016", in_stock_only=True)[0][3], 4250.55)
            with patch.object(brain, "_request", side_effect=[
                    ok("sid"), ok(CATS), page, ok(dict(count=2, list=[])), ok(1)]):
                with self.assertRaises(RuntimeError):
                    engine._load_all_prices()
            with closing(engine._connect()) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0], 2)

    def test_initial_excel_fallback(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(se, "PRICES_DIR", tmp), \
                patch.object(se, "DB_PATH", str(Path(tmp) / "catalog.db")):
            engine = se.PartnerSyncEngine()
            wb = se.openpyxl.Workbook()
            wb.active.append(["Header"])
            line = [None] * 27
            line[3], line[6], line[26] = "ST4000VX016", "HDD", 4500
            wb.active.append(line)
            wb.save(Path(tmp, "prior.xlsx"))
            with patch.object(brain, "_request", side_effect=brain.BrainError("offline")):
                engine._load_all_prices()
            self.assertTrue(engine.brain_status.startswith("Excel"))
            self.assertEqual(engine.search_product("ST4000VX016")[0][3], 4500)

    def test_launcher_check_does_not_start_or_import(self):
        import json
        import run_primary
        output = StringIO()
        config = json.dumps(dict(port=8000, source="old"))
        with patch("sys.argv", ["run_primary.py", "--brain-test", "ST4000VX016"]), \
                patch.object(run_primary, "configure"), patch.object(os, "chdir"), \
                patch.object(Path, "is_file", return_value=True), \
                patch.object(Path, "read_text", return_value=config), \
                patch.object(brain, "_request", side_effect=[ok("abc"), ok(ITEM), ok(1)]), \
                redirect_stdout(output):
            run_primary.main()
        self.assertIn("Brain API OK: ST4000VX016", output.getvalue())
        self.assertNotIn(ENV["SUP_BRAIN_STORAGE_TOKEN"], output.getvalue())
        self.assertNotIn("4250", output.getvalue())

    def test_transport_never_follows_redirect(self):
        with patch.object(brain, "HTTPSConnection") as factory, patch.object(brain.time, "sleep"):
            connection = factory.return_value
            connection.getresponse.return_value.status = 302
            with self.assertRaises(brain.BrainError):
                brain.lookup("ST4000VX016")
            factory.assert_called_once_with("api.brain.com.ua", timeout=15)
            connection.request.assert_called_once()
            connection.close.assert_called_once()

    def test_auth_404_is_not_a_missing_sku(self):
        with patch.object(brain, "HTTPSConnection") as factory, patch.object(brain.time, "sleep"):
            response = factory.return_value.getresponse.return_value
            response.status = 404
            response.read.return_value = b"<html>private</html>"
            with self.assertRaisesRegex(brain.BrainError, "POST auth HTTP 404") as error:
                brain.lookup("ST4000VX016")
            self.assertNotIn("private", str(error.exception))
            self.assertEqual(factory.call_count, 1)

    def test_api_error_code_preserved_without_body(self):
        with patch.object(brain, "HTTPSConnection") as factory, patch.object(brain.time, "sleep"):
            response = factory.return_value.getresponse.return_value
            response.status = 404
            response.read.return_value = b'{"status":0,"error_code":6,"error_message":"private"}'
            with self.assertRaisesRegex(brain.BrainError, "POST auth .*HTTP 404 .*код API 6") as error:
                brain.lookup("ST4000VX016")
            self.assertNotIn("private", str(error.exception))

    def test_product_404_fallback(self):
        import json
        from unittest.mock import Mock
        def reply(status, data):
            response = Mock(status=status)
            response.read.return_value = json.dumps(data).encode()
            return response
        messages = []
        with patch.object(brain, "HTTPSConnection") as factory, patch.object(brain.time, "sleep"):
            factory.return_value.getresponse.side_effect = [
                reply(200, ok("privateSID")), reply(404, None), reply(200, ok(CATS)),
                reply(200, ok(dict(list=[dict(ITEM, articul="ST4000VX016X", price_uah=2), ITEM]))),
                reply(200, ok(1))]
            result = brain.lookup("ST4000VX016", report=messages.append)
            self.assertEqual(result["price"], 4250.55)
            self.assertIn("GET product/articul HTTP 404", str(messages))
            self.assertNotIn("privateSID", str(messages))
            self.assertEqual(factory.call_count, 5)

    def test_stop_mid_sync_preserves_previous_catalog(self):
        import threading
        stop = threading.Event()
        with tempfile.TemporaryDirectory() as tmp, patch.object(se, "PRICES_DIR", tmp), \
                patch.object(se, "DB_PATH", str(Path(tmp) / "catalog.db")):
            engine = se.PartnerSyncEngine()
            with closing(engine._connect()) as conn, conn:
                conn.execute("INSERT INTO products(site_name,name) VALUES('Brain','original')")
            def pages():
                yield [("a", "first", "Brain", 1, "", "", "", "")]
                stop.set()
                yield [("b", "second", "Brain", 2, "", "", "", "")]
            with patch.object(brain, "_request", side_effect=[ok("sid"), ok(1)]) as call, \
                    patch.object(brain.Catalog, "pages", side_effect=pages), \
                    patch.object(tempfile, "tempdir", tmp):
                with self.assertRaises(se.SyncStopped):
                    engine._load_all_prices(stop=stop)
                self.assertEqual(call.call_args.args, ("POST", "logout/sid"))
            self.assertFalse(list(Path(tmp).rglob("brain.db")))
            with closing(engine._connect()) as conn:
                self.assertEqual(conn.execute("SELECT name FROM products").fetchall(), [("original",)])

    def test_transient_read_and_no_repeated_login(self):
        with patch.object(brain, "HTTPSConnection") as factory, patch.object(brain.time, "sleep"):
            connection = factory.return_value
            connection.getresponse.side_effect = ConnectionResetError("sensitive")
            with self.assertRaises(brain.TransportError) as error:
                brain._request("GET", "products/123/private")
            self.assertEqual(connection.close.call_count, 2)
            self.assertIn("ConnectionResetError", str(error.exception))
            self.assertNotIn("private", str(error.exception))
            self.assertNotIn("sensitive", str(error.exception))
            with self.assertRaises(brain.TransportError):
                brain._request("POST", "auth")
            self.assertEqual(connection.close.call_count, 3)

    def test_hdd_prioritized_and_failed_category_skipped(self):
        cats = CATS + [dict(categoryID=56, parentID=11, name="Жорсткі диски")]
        with patch.object(brain, "_request", side_effect=[
            ok("sid"), brain.ProductMissing("404"), ok(cats),
            brain.TransportError("timeout"), ok(dict(list=[ITEM])), ok(1)
        ]) as call:
            self.assertEqual(brain.lookup("ST4000VX016")["sku"], "ST4000VX016")
            self.assertTrue(call.call_args_list[3].args[1].startswith("products/56/"))
            self.assertTrue(call.call_args_list[4].args[1].startswith("products/10/"))
