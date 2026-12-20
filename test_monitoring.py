from datetime import date
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx

from crm import monitoring as m
from watch_crm import probe


class MonitoringTests(unittest.TestCase):
    def test_access(self):
        app = FastAPI()
        app.include_router(m.router)
        monitor = app.state.monitor = m.Monitor(lambda: ({}, False))
        monitor.alerts.token = "private"
        monitor.report = dict(issues=[])
        with TestClient(app) as client:
            path = "/api/manage/monitor"
            self.assertEqual(client.get(path).status_code, 401)
            with patch.object(m.auth, "current_user", return_value={"role":"member"}):
                self.assertEqual(client.get(path).status_code, 403)
            with patch.object(m.auth, "current_user", return_value={"role":"admin"}):
                r = client.get(path)
                self.assertEqual(r.status_code, 200)
                self.assertNotIn("private", r.text)
                self.assertEqual(r.headers["cache-control"], "no-store")

    def test_backup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / date.today().isoformat()
            folder.mkdir()
            now = time.time()
            (folder/"complete").write_text(m.recovery.MARKER)
            (folder/"work-v1").write_text(json.dumps(dict(company=m.COMPANY, files=["crm","catalog"])))
            (folder/"crm.db").touch()
            self.assertEqual(m.daily(root, now)["state"], "missing")
            (folder/"partner_prices.db").touch()
            self.assertEqual(m.daily(root, now + 1)["state"], "ok")
            self.assertEqual(m.daily(root, now + 31*3600)["state"], "late")

    def test_thresholds_and_redaction(self):
        import supplier_portals
        item = dict(name="Demo", enabled=True, available=True, locked_min=0,
                    last=dict(status="login_failed", message="secret"))
        with patch.object(m, "metrics", return_value=dict(cpu=95, ram=72, free=1, disk=91)), \
             patch.object(supplier_portals, "portals_view", return_value=[item]), \
             patch.object(m, "daily", return_value=dict(state="missing")), \
             patch.object(m, "databases", return_value=([dict(state="error")], [])):
            data, issues = m.collect(lambda: (dict(ok=False, message="secret"), False), 900)
            self.assertEqual(issues, {"db", "disk", "cpu", "backup", "sync"})
            self.assertNotIn("secret", json.dumps(data))
            self.assertEqual(data["portals"][0]["state"], "login_failed")
            self.assertNotIn("backup", m.collect(lambda: ({}, True), 60)[1])


class AlertTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with patch.dict(os.environ, CRM_MONITOR_BOT_TOKEN="123:fake", CRM_MONITOR_CHAT_ID="-123"):
            self.alerts = m.Alerts()
        self.alerts.send = AsyncMock(return_value=True)

    async def test_dedup_and_recovery(self):
        for issues in [{"cpu"}, set(), {"cpu"}, {"cpu"}]:
            await self.alerts.tick(issues)
        self.alerts.send.assert_not_awaited()
        for _ in range(4):
            await self.alerts.tick({"cpu"})
        self.alerts.send.assert_awaited_once()
        await self.alerts.tick(set())
        self.assertEqual(self.alerts.send.await_count, 2)
        self.assertIn("Відновлено", self.alerts.send.await_args.args[0])

    async def test_delivery_retry_and_off(self):
        self.alerts.send.side_effect = [False, True]
        await self.alerts.tick({"db"})
        await self.alerts.tick({"db"})
        self.assertEqual(self.alerts.state, "failed")
        await self.alerts.tick({"db"})
        self.assertEqual(self.alerts.state, "sent")
        with patch.dict(os.environ, CRM_MONITOR_BOT_TOKEN="", CRM_MONITOR_CHAT_ID=""):
            alerts = m.Alerts()
            alerts.send = AsyncMock()
            for _ in range(3):
                await alerts.tick({"db"})
            alerts.send.assert_not_awaited()

    async def test_no_false_recovery_after_collector_failure(self):
        for issues in ({"db"}, {"db"}, {"monitor"}, {"monitor"}, {"db"}):
            await self.alerts.tick(issues)
        self.assertEqual(self.alerts.sent, {"db"})
        self.assertNotIn("Бази доступні", self.alerts.send.await_args.args[0])

    async def test_watch(self):
        for code, data, expected in [(200, {"name":"Demo"}, True), (200, [], False), (503, {}, False)]:
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda req: httpx.Response(code, json=data))) as client:
                self.assertEqual(await probe(client, 8000), expected)
