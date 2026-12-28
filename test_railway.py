"""No network, provider login, production files or real deployments required."""
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import railway_start as launch
from railway_web import Edge

HOST = "cvit-test.up.railway.app"
ORIGIN = "https://" + HOST
HEADERS = {"origin": ORIGIN, "x-forwarded-proto": "https", "x-real-ip": "192.0.2.10"}


class EdgeTests(unittest.TestCase):
    def test_locked_mode_only_allows_probe(self):
        with TestClient(Edge(None, None), base_url=ORIGIN, headers=HEADERS) as client:
            self.assertEqual(client.get("/_health", headers={"host": "healthcheck.railway.app"}).text, "ok")
            self.assertEqual(client.get("/crm/").status_code, 503)
            self.assertEqual(client.post("/crm/api/login").status_code, 503)
            with self.assertRaises(WebSocketDisconnect), client.websocket_connect("/chat"):
                self.fail("locked mode accepted a WebSocket")

    def test_browser_boundary(self):
        client = TestClient(Edge(PlainTextResponse("ok"), HOST), base_url=ORIGIN, headers=HEADERS)
        for key, value in (("origin", "https://other.example"), ("host", "other.example"),
                           ("x-forwarded-proto", "http")):
            self.assertEqual(client.post("/crm/api/login", headers={key: value}).status_code, 403)
        with self.assertRaises(WebSocketDisconnect), client.websocket_connect(
                "/chat", headers={"origin": "https://other.example"}):
            self.fail("foreign origin accepted")
        r = client.get("/crm/api/me")
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertIn("max-age", r.headers["strict-transport-security"])
        with patch("railway_web.monotonic", return_value=5):
            for _ in range(12):
                self.assertEqual(client.post("/crm/api/login").status_code, 200)
            self.assertEqual(client.post("/crm/api/login/").status_code, 429)
            self.assertEqual(client.post("/crm/api/login", headers={"x-real-ip": "192.0.2.20"}).status_code, 200)
        with patch("railway_web.monotonic", return_value=66):
            self.assertEqual(client.post("/crm/api/login").status_code, 200)

    def test_empty_volume_cannot_create_new_crm(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "ADMIN_PASSWORD": secrets.token_urlsafe(), "RAILWAY_PUBLIC_DOMAIN": HOST}, clear=True):
            with self.assertRaises(FileNotFoundError):
                launch.configure_live(Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])
            os.environ["RAILWAY_PUBLIC_DOMAIN"] = "https://other.example/"
            with self.assertRaises(RuntimeError):
                launch.configure_live(Path(tmp))


class MigrationTest(unittest.TestCase):
    def test_primary_to_cloud_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            env = {k:v for k,v in os.environ.items() if k.upper() in {
                "PATH","HOME","LANG","TEMP","TMP","SYSTEMROOT","LOCALAPPDATA","USERPROFILE"}}
            env.update(ADMIN_PASSWORD=secrets.token_urlsafe(), CRM_ADMIN_PASSWORD=secrets.token_urlsafe(),
                       RAILWAY_PUBLIC_DOMAIN=HOST, PYTHONUTF8="1", SYNC_INTERVAL_HOURS="0")
            root = Path(__file__).parent
            for pattern in ("*.py", "crm/*.py", "templates/*.html", "requirements*.txt", "portal_extract.js"):
                for path in root.glob(pattern):
                    dest = base / path.relative_to(root)
                    dest.parent.mkdir(exist_ok=True)
                    shutil.copyfile(path, dest)
            for name in ("crm/static", "static/kp_logos", "prices"):
                (base / name).mkdir(parents=True)
            for step in ("seed", "write", "read"):
                subprocess.run([sys.executable, "-c", f"import test_railway as t; t.{step}()"],
                               env=env, cwd=tmp, timeout=90, check=True)


def seed():
    from contextlib import closing
    import json
    import backup_primary
    from app import engine
    from crm import db, auth

    root = Path.cwd()
    volume = root / "vault"
    volume.mkdir()
    config = root / "fixture"
    config.mkdir()
    (config / ".env").write_text("CRM_COOKIE_SECURE=0\nCRM_PROTECT_SITE=0\nCRM_BOT_TOKEN=disabled\n")
    db.init()
    auth.ensure_admin()
    with closing(engine._connect()) as conn, conn:
        conn.execute("INSERT INTO products (sku,name,site_name,price,in_stock) VALUES ('CAM1','Camera','Lab',50,'yes')")
    (root / backup_primary.MARKER).write_text(json.dumps({
        "source": str(config), "databases": ["CRM_DB_PATH","CATALOG_DB_PATH"], "port": 8000}))
    (root / "prices/control.xml").write_text("fixture")
    (root / "static/kp_logos/logo.png").write_bytes(b"logo")
    password = secrets.token_urlsafe()
    archive = volume / launch.TRANSFER
    # Create the archive outside the two installations, as required by backup_primary.
    with tempfile.TemporaryDirectory() as storage:
        shutil.copyfile(backup_primary.backup(root, Path(storage), password), archive)
    with unittest.TestCase().assertRaises(ValueError):
        launch.import_once(volume, "wrong")
    assert not (volume / "live").exists()
    launch.import_once(volume, password)
    with unittest.TestCase().assertRaises(FileExistsError):
        launch.import_once(volume, password)
    with unittest.TestCase().assertRaises(RuntimeError):
        launch.configure_live(volume)
    archive.unlink()
    record = json.loads((volume / "live/app" / backup_primary.MARKER).read_text())
    assert Path(record["source"]) == volume / "live/config"
    assert (volume / "live/app/prices/control.xml").read_text() == "fixture"
    (root / "static/kp_logos/logo.png").unlink()
    if os.name == "posix":
        for name in ("prices", "static/kp_logos", "data"):
            if (root / name).exists():
                shutil.rmtree(root / name)
            (root / name).symlink_to(volume / "live/app" / name, target_is_directory=True)
    (volume / "live/app/app.py").write_text("raise AssertionError('Archive code executed')")


def exercise(write):
    import uvicorn
    volume = Path.cwd() / "vault"

    def check(site, **kw):
        assert kw["workers"] == 1 and not kw["proxy_headers"]
        assert os.environ["CRM_BOT_TOKEN"] == ""
        assert os.environ["CRM_DB_PATH"] == str(volume / "live/app/crm/data/crm.db")
        if os.name == "posix":
            assert Path("prices/control.xml").read_text() == "fixture"
        with TestClient(site, base_url=ORIGIN, headers=HEADERS) as client:
            assert client.get("/_health").status_code == 200
            assert client.get("/api/projects").status_code == 401
            response = client.post("/crm/api/login", json={
                "login": "admin", "password": os.environ["CRM_ADMIN_PASSWORD"]})
            response.raise_for_status()
            cookie = response.headers["set-cookie"].lower()
            assert "secure" in cookie and "httponly" in cookie
            assert client.get("/static/kp_logos/logo.png").content == b"logo"
            path = "/api/projects"
            room = path + "/chat/team/0"
            if write:
                job = client.post(path, json={"name":"Cloud fixture"}).raise_for_status().json()
                (volume / "job").write_text(str(job["id"]))
                with client.websocket_connect("wss://" + HOST + room + "/live", headers=HEADERS) as ws:
                    client.post(room, json={"body":"Test after transfer"}).raise_for_status()
                    assert ws.receive_text() == "refresh"
            else:
                job = client.get(path + "/" + (volume / "job").read_text()).raise_for_status().json()
                assert job["name"] == "Cloud fixture"
                assert client.get(room).raise_for_status().json()[-1]["body"] == "Test after transfer"

    with patch.object(launch, "VOLUME", volume), patch.object(uvicorn, "run", side_effect=check):
        launch.serve("live")


def write():
    exercise(True)


def read():
    exercise(False)
