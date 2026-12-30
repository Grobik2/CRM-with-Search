"""Commercial license lifecycle in a disposable installation."""
from datetime import timedelta
from pathlib import Path
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class LicenseTest(unittest.TestCase):
    def test_lifecycle(self):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "site"
            for sub in ("crm/static", "static", "templates", "prices"):
                (dest / sub).mkdir(parents=True)
            for pattern in ("*.py", "crm/*.py"):
                for src in root.glob(pattern):
                    shutil.copyfile(src, dest / src.relative_to(root))
            env = {k: v for k, v in os.environ.items() if k.upper() in {
                "PATH", "SYSTEMROOT", "HOME", "USERPROFILE", "TEMP", "TMP", "LOCALAPPDATA", "LANG"}}
            env.update(CRM_COMPANY_ID="sample", CRM_ADMIN_LOGIN="office-admin", CRM_ADMIN_PASSWORD=secrets.token_urlsafe(),
                       SYNC_INTERVAL_HOURS="0", PYTHONUTF8="1", PYTHON_DOTENV_DISABLED="1")
            public = subprocess.check_output(
                [sys.executable, "issue_license.py", "--key", "../issuer", "--init"],
                cwd=dest, env=env, text=True)
            env["CRM_LICENSE_PUBLIC_KEY"] = public.strip().split("=")[1]
            subprocess.run([sys.executable, "-c", "from test_licensing import exercise; exercise()"],
                           cwd=dest, env=env, check=True, timeout=90)


def exercise():
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient
    from app import app
    from crm import licensing as lic
    from crm.first_run import verify
    check = unittest.TestCase()
    now = lic.today()

    def issue(company="sample", seats=2, days=15):
        return subprocess.check_output([
            sys.executable, "issue_license.py", "--key", "../issuer", "--company", company,
            "--seats", str(seats), "--plan", "Team", "--until", str(now + timedelta(days=days)),
            "--modules", "finance"], text=True).strip()

    endpoint = "/crm/api/manage/license"
    login = dict(login=os.environ["CRM_ADMIN_LOGIN"], password=os.environ["CRM_ADMIN_PASSWORD"])
    with TestClient(app) as client:
        trial = verify(client, company="sample", code="", **login)
        check.assertEqual(trial["plan"], "Пробна")
        check.assertFalse(trial["warning"])
        check.assertEqual(client.get("/crm/api/me").status_code, 401)
        client.post("/crm/api/login", json=login).raise_for_status()
        check.assertEqual(client.get(endpoint).json()["days"], 14)
        with patch.object(lic, "today", return_value=now + timedelta(days=13)):
            lic.initialize()
            check.assertEqual(client.get(endpoint).json()["days"], 1)
        with patch.object(lic, "today", return_value=now + timedelta(days=14)):
            check.assertEqual(client.post("/api/projects", json={"name": "test"}).status_code, 403)
        check.assertEqual(client.put(endpoint, json={"code": issue("other")}).status_code, 422)
        code = issue()
        wrong = verify(client, company="sample", code=issue("other"), **login)
        check.assertTrue(wrong["warning"])
        check.assertEqual(wrong["plan"], "Пробна")
        paid = verify(client, company="sample", code=code, **login)
        check.assertEqual(paid["plan"], "Team")
        check.assertFalse(paid["warning"])
        check.assertEqual(client.get("/crm/api/me").status_code, 401)
        client.post("/crm/api/login", json=login).raise_for_status()
        info = client.get(endpoint).raise_for_status().json()
        check.assertEqual(info["modules"], ["finance"])
        for section in ("chat", "groups", "warehouse", "orders", "dashboard"):
            check.assertEqual(client.get("/api/projects/" + section).status_code, 403)
        check.assertEqual(client.get("/api/projects/finance").status_code, 200)
        def add(name):
            return client.post("/crm/api/users", json=dict(
                login=name, name=name, password=secrets.token_urlsafe()))
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(add, ["test1", "test2"]))
        check.assertEqual(sorted(r.status_code for r in results), [200, 409])
        uid = next(r.json()["id"] for r in results if r.status_code == 200)
        check.assertEqual(client.put(endpoint, json={"code": issue(seats=1)}).status_code, 409)
        user = f"/crm/api/users/{uid}"
        client.patch(user, json={"active": False}).raise_for_status()
        add("test3").raise_for_status()
        check.assertEqual(client.patch(user, json={"active": True}).status_code, 409)
        client.post("/api/projects", json={"name": "Existing"}).raise_for_status()
    with patch.object(lic, "today", return_value=now + timedelta(days=16)), TestClient(app) as client:
        client.post("/crm/api/login", json=login).raise_for_status()
        check.assertTrue(client.get(endpoint).json()["readonly"])
        check.assertEqual(client.get("/api/projects").json()["jobs"][0]["name"], "Existing")
        check.assertEqual(client.post("/crm/api/tasks", json={"title": "test"}).status_code, 403)
        check.assertEqual(client.post("/api/kp-templates", json={"name": "test"}).status_code, 403)
        line = dict(name="Work", qty=1, purchase=100, client_price=120)
        result = client.post("/api/export-kp", json={"items": [line], "fmt": "xlsx"})
        check.assertEqual(result.content[:2], b"PK")
        client.put(endpoint, json={"code": issue(days=45)}).raise_for_status()
        client.post("/api/projects", json={"name": "Renewed"}).raise_for_status()
