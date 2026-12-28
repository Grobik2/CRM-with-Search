"""Exercise the HTTPS path without touching Windows, Railway, or real credentials."""
import hashlib
import io
import json
import secrets
import time
import unittest
from unittest.mock import patch

import httpx
from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient

import railway_publish as pub
from railway_inbox import CHUNK, Inbox, PATH, receipt
from railway_web import Edge
import test_backup_primary as fixtures
from test_railway import HOST, ORIGIN

PROXY = {"x-forwarded-proto": "https"}


class UploadTests(unittest.TestCase):
    def setUp(self):
        fixture = fixtures.BackupTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.root, self.volume, self.out = fixture.root, fixture.dest, fixture.disk
        self.volume.mkdir()
        marker = self.root / pub.MARKER
        marker.write_text(json.dumps({**json.loads(marker.read_bytes()), "port": 0}))
        self.edge = Edge(None, None, Inbox(self.volume, HOST, ""))
        self.settings = dict(CVIT_MODE="prepare", RAILWAY_PUBLIC_DOMAIN=HOST)
        self.commands = []

    def cli(self, *args, secret=None, capture=False):
        self.commands.append(args)
        if args[0] == "link":
            return
        if args[:2] == ("volume", "list"):
            return json.dumps(dict(environment="production", volumes=[
                dict(id="volume", serviceName="cvit-crm", mountPath="/vault")]))
        if args[:2] == ("variable", "list"):
            return json.dumps(self.settings)
        self.assertEqual(args[:2], ("variable", "set"))
        if args[2] == pub.VAR:
            self.assertIn("--stdin", args)
            self.settings[pub.VAR] = secret.decode()
            self.edge.inbox = Inbox(self.volume, HOST, secret.decode())
        elif args[2] == "ADMIN_PASSWORD":
            self.assertIn("--skip-deploys", args)
            self.assertGreaterEqual(len(secret), 16)
        else:
            self.assertIn("CVIT_MODE=live", args)
            self.assertIn("CVIT_ENABLE_INTEGRATIONS=0", args)
            self.assertIn(pub.VAR + "=disabled", args)
            self.assertEqual(receipt(self.volume), self.settings[pub.VAR].split(".")[0])
            self.edge.site = PlainTextResponse("login")
            self.edge.host = HOST
            self.edge.inbox = None

    def client(self):
        return TestClient(self.edge, base_url=ORIGIN, headers=PROXY)

    def test_publish_and_resume(self):
        price = self.root / "prices/test.xlsx"
        with price.open("wb") as f:
            f.truncate(CHUNK + 1)
        client = self.client()
        put = client.put
        offsets = []
        def interrupted(*args, **kwargs):
            offsets.append(kwargs["headers"]["X-CVIT-Offset"])
            response = put(*args, **kwargs)
            if len(offsets) == 1:
                self.assertEqual(response.status_code, 200)
                raise httpx.ReadTimeout("lost ACK")
            return response

        sleep = time.sleep
        with (patch.object(pub, "ROOT", self.root), patch.object(pub.httpx, "Client", return_value=client),
              patch.object(client, "put", side_effect=interrupted), patch("builtins.input", return_value="START"),
              patch.object(pub.time, "sleep", side_effect=lambda _: sleep(0.03)),
              patch("sys.stdout", new_callable=io.StringIO) as output):
            pub.publish(self.cli, self.out, "project", "volume")
        self.assertIn("LIVE " + ORIGIN, output.getvalue())
        self.assertNotIn(self.settings[pub.VAR], output.getvalue())
        self.assertEqual(offsets, ["0", str(CHUNK)])
        self.assertEqual(price.stat().st_size, (self.volume / "live/app/prices/test.xlsx").stat().st_size)
        self.assertTrue((self.volume / "live/config/.env").is_file())
        self.assertFalse((self.volume / "transfer.cvit").exists())
        self.assertFalse(any("files" in a or "ssh" in a for a in self.commands))
        self.assertEqual(Inbox(self.volume, HOST, self.settings[pub.VAR]).state, "verified")

    def test_never_overwrite_or_send_when_not_ready(self):
        (self.volume / "live").mkdir()
        with (patch.object(pub.httpx, "Client", return_value=self.client()),
              patch("builtins.input") as question, self.assertRaisesRegex(SystemExit, "not ready")):
            pub.publish(self.cli, self.out, "project", "volume")
        question.assert_not_called()
        self.assertFalse(any("set" in a for a in self.commands))

    def test_boundary(self):
        data = b"fixture"
        digest = hashlib.sha256(data).hexdigest()
        token = secrets.token_urlsafe(32)
        def configure(seconds):
            ticket = f"{digest}.{len(data)}.{int(time.time())+seconds}.{token}.{secrets.token_urlsafe(32)}"
            self.edge.inbox = Inbox(self.volume, HOST, ticket)
        auth = {"Authorization": "Bearer " + token, "X-CVIT-Offset": "0"}
        with self.client() as http:
            self.assertEqual(http.get("/crm/").status_code, 503)
            self.assertEqual(http.get("/_health").headers["x-cvit-mode"], "closed")
            self.assertEqual(http.put(PATH, content=data, headers=auth).status_code, 403)
            configure(-30)
            self.assertEqual(http.put(PATH, content=data, headers=auth).status_code, 403)
            configure(7200)
            for bad in ({"Host": "other"}, {"Origin": ORIGIN}, {"x-forwarded-proto": "http"},
                        {"Authorization": "Bearer invalid"}):
                self.assertEqual(http.put(PATH, content=data, headers={**auth, **bad}).status_code, 403)
            self.assertEqual(http.put(PATH, content=data).status_code, 403)
            self.assertEqual(http.put(PATH, content=b"x", headers=auth).status_code, 413)
            self.assertEqual(http.put(PATH, content=data, headers={**auth, "X-CVIT-Offset": "1"}).status_code, 409)
            self.assertIsNone(self.edge.inbox.stream)
            (self.volume / "live").mkdir()
            self.assertEqual(http.put(PATH, content=data, headers=auth).status_code, 409)

    def test_invalid_or_corrupt_archive_does_not_activate(self):
        for data in (b"fixture", b"changed"):
            token = secrets.token_urlsafe(32)
            digest = hashlib.sha256(b"fixture").hexdigest()
            ticket = f"{digest}.7.{int(time.time())+7200}.{token}.{secrets.token_urlsafe(32)}"
            self.edge.inbox = Inbox(self.volume, HOST, ticket)
            auth = {"Authorization": "Bearer " + token, "X-CVIT-Offset": "0"}
            with self.client() as http:
                self.assertEqual(http.put(PATH, content=data, headers=auth).status_code, 200)
                for _ in range(100):
                    if http.get(PATH, headers=auth).json()["state"] == "failed":
                        break
                    time.sleep(0.02)
                self.assertEqual(self.edge.inbox.state, "failed")
                self.assertTrue(self.edge.inbox.stream.closed)
                self.assertFalse(list(self.volume.iterdir()))
                self.assertEqual(http.get("/crm/").status_code, 503)

    def test_invalid_hostname_or_enabled_integrations(self):
        for values in ({"RAILWAY_PUBLIC_DOMAIN": "a.up.railway.app.example.org"},
                       {"CVIT_ENABLE_INTEGRATIONS": "1"}, {"ADMIN_PASSWORD": ""}):
            with self.assertRaises(SystemExit):
                pub.prepare({**self.settings, **values})
