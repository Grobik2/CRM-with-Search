"""Wizard UI and deployment contract. No Docker resources are changed."""
from io import BytesIO
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import deploy
import installer


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.object(deploy, "ROOT", self.root))
        self.enterContext(patch("shutil.which", return_value="docker"))
        self.docker = self.enterContext(patch("subprocess.check_output", side_effect=self.inspect))
        self.calls = []
        self.enterContext(patch("subprocess.run", side_effect=self.execute))
        opener = self.enterContext(patch("urllib.request.build_opener"))
        opener.return_value.open.return_value = BytesIO(b'{"name":"Demo"}')
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.data = dict(company="demo", name="Demo", login="manager", password=secrets.token_hex(),
                         port=str(port), public="a"*64, code="aa."+"b"*128)
        self.env = self.root / ".env.cvit-demo-local"

    def inspect(self, cmd, **kw):
        return "linux" if cmd[1] == "info" else ""

    def execute(self, cmd, **kw):
        self.calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, stdout=b'{"plan":"Team","until":"2030-01-01","warning":""}')

    def test_setup(self):
        result = installer.install(self.data, lambda _: None)
        config = self.env.read_text(encoding="utf8")
        self.assertIn("CRM_ADMIN_LOGIN=manager", config)
        self.assertIn(self.data["password"], config)
        self.assertNotIn(self.data["code"], config)
        self.assertEqual(result["login"], "manager")
        self.assertEqual(result["plan"], "Team")
        self.assertEqual(self.calls[-1][1]["input"], self.data["code"].encode())
        self.assertTrue(any("crm.check_install" in args for args, _ in self.calls))
        self.assertTrue(any("--prepare" in args for args, _ in self.calls))
        for field in ("password", "code"):
            self.assertNotIn(self.data[field], str(result))
            self.assertNotIn(self.data[field], str([cmd for cmd, _ in self.calls]))
        with self.assertRaises(ValueError):
            installer.install(self.data, lambda _: None)
        self.assertEqual(self.env.read_text(encoding="utf8"), config)

    def test_invalid_and_existing(self):
        for key, value in (("public", ""), ("company", "a/b"), ("login", "a b"),
                           ("name", "x\ny"), ("password", "short"), ("port", "80")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                installer.install(dict(self.data, **{key: value}), print)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            with self.assertRaisesRegex(ValueError, "Порт"):
                installer.install(dict(self.data, port=str(s.getsockname()[1])), print)
        self.docker.side_effect = lambda cmd, **kw: "linux" if cmd[1] == "info" else "cvit-demo-local_state"
        with self.assertRaisesRegex(ValueError, "томи"):
            installer.install(self.data, print)
        (self.root / ".cvit-primary.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "чисту"):
            installer.install(self.data, print)
        self.assertFalse(self.env.exists())
        self.assertFalse(self.calls)


class InstallerBrowser(unittest.TestCase):
    @unittest.skipUnless(os.getenv("CRM_CHROMIUM_PATH"), "Requires Chromium")
    def test_wizard(self):
        from playwright.sync_api import expect, sync_playwright
        wizard = self.enterContext(installer.Wizard())
        thread = threading.Thread(target=wizard.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(wizard.shutdown)
        progress = threading.Event()
        release = threading.Event()

        def setup(data, notify):
            progress.set()
            release.wait(6)
            return dict(login=data["login"], config=".env.cvit-demo-local", plan="Пробна",
                        until="2030-01-01", warning="", url="http://127.0.0.1:8010/crm/")

        with sync_playwright() as pw, patch.object(installer, "install", side_effect=setup) as setup_mock:
            browser = pw.chromium.launch(executable_path=os.environ["CRM_CHROMIUM_PATH"])
            page = browser.new_page(viewport={"width": 320, "height": 812})
            page.goto(wizard.origin + wizard.path)
            page.wait_for_load_state("networkidle")
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)
            page.locator("[name=name]").fill("Демо")
            page.locator("[name=company]").fill("demo")
            page.locator("[name=password]").fill(secrets.token_urlsafe())
            page.locator("button").click()
            self.assertTrue(progress.wait(3))
            expect(page.locator("#busy")).to_be_visible()
            page.reload()
            expect(page.locator("#busy")).to_be_visible()
            release.set()
            expect(page.locator("#done")).to_be_visible()
            expect(page.locator("#plan")).to_contain_text("Пробна")
            expect(page.locator("#open")).to_have_attribute("href", "http://127.0.0.1:8010/crm/")
            self.assertEqual(setup_mock.call_count, 1)
            self.assertEqual(page.locator("[name=password]").input_value(), "")
            browser.close()
