import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from crm import auth, db, main, identity, sales_store


def exercise_accounts(case):
    db.ex(
        "INSERT INTO users(login,name,role,password_hash,created_at) VALUES(?,?,?,?,?)",
        ("owner", "Олена", "admin", auth.hash_password("test-owner"), db.now()),
    )
    admin, worker, second = [TestClient(main.app) for _ in range(3)]
    for client in (admin, worker, second):
        case.addCleanup(client.close)

    def login(client, name, password):
        result = client.post("/api/login", json=dict(login=name, password=password))
        case.assertEqual(result.status_code, 200, result.text)
        case.assertNotIn("password_hash", result.json())
        case.assertNotIn("auth_version", result.json())

    login(admin, "Owner", "test-owner")
    created = admin.post(
        "/api/users", json=dict(name="Менеджер", login="manager", password="first-test")
    )
    case.assertEqual(created.status_code, 200, created.text)
    path = "/api/users/" + str(created.json()["id"])
    for client in (worker, second):
        login(client, "manager", "first-test")
    case.assertEqual(worker.get("/api/manage").status_code, 403)
    case.assertEqual(
        admin.put(
            "/api/manage/profile", json={"name": "Тест", "code": "234"}
        ).status_code,
        200,
    )
    case.assertEqual(worker.get("/api/company").json(), {"name": "Тест", "logo": ""})
    case.assertEqual(
        admin.post("/api/manage/logo", files={"file": ("bad.png", b"bad")}).status_code,
        422,
    )
    from PIL import Image
    from io import BytesIO

    image = BytesIO()
    Image.new("RGB", (48, 48), "blue").save(image, "PNG")
    case.assertEqual(
        admin.post(
            "/api/manage/logo", files={"file": ("logo.png", image.getvalue())}
        ).status_code,
        200,
    )
    case.assertTrue(
        worker.get("/api/company").json()["logo"].startswith("data:image/png;base64,")
    )
    role = admin.put(
        "/api/manage/roles", json={"name": "Виїзд", "costs": False}
    ).json()["key"]
    case.assertEqual(
        admin.put(
            "/api/manage" + path.removeprefix("/api"),
            json={"role": role, "restrict": {"chat": False}},
        ).status_code,
        200,
    )
    me = worker.get("/api/me").json()
    case.assertEqual(me["role"], "installer")
    case.assertFalse(any(me["rights"].values()))
    case.assertEqual(
        admin.put("/api/manage" + path.removeprefix("/api"), json={}).status_code, 200
    )
    case.assertEqual(worker.get("/api/me").json()["role"], "member")
    case.assertEqual(worker.patch(path, json=dict(role="admin")).status_code, 403)
    case.assertEqual(
        worker.post(
            "/api/me/password",
            json=dict(old_password="first-test", new_password="second-test"),
        ).status_code,
        200,
    )
    case.assertEqual(second.get("/api/me").status_code, 401)
    case.assertEqual(worker.get("/api/me").status_code, 200)
    case.assertEqual(
        second.post(
            "/api/login", json=dict(login="manager", password="first-test")
        ).status_code,
        401,
    )
    case.assertEqual(admin.patch(path, json=dict(role="installer")).status_code, 200)
    case.assertEqual(worker.get("/api/me").status_code, 401)
    login(worker, "manager", "second-test")
    case.assertEqual(worker.get("/api/me").json()["role"], "installer")
    case.assertEqual(worker.get("/api/me").json()["permissions"], ["view_projects"])
    if sales_store.DSN:
        case.assertFalse(db.q("SELECT * FROM sessions"))
        with sales_store.connect() as pg:
            case.assertEqual(
                pg.execute("SELECT count(*) n FROM public.crm_sessions").fetchone()[
                    "n"
                ],
                2,
            )
    case.assertEqual(admin.patch(path, json=dict(active=False)).status_code, 200)
    case.assertEqual(admin.patch(path, json=dict(active=True)).status_code, 200)
    case.assertEqual(worker.get("/api/me").status_code, 401)
    login(worker, "manager", "second-test")
    sessions = admin.get("/api/manage/sessions").json()
    case.assertEqual(len(sessions), 2)
    for entry in sessions:
        case.assertNotIn("token", entry)
        status = admin.delete("/api/manage/sessions/" + entry["key"]).status_code
        case.assertEqual(status, 400 if entry["current"] else 200)
    case.assertEqual(worker.get("/api/me").status_code, 401)
    case.assertTrue(admin.get("/api/manage/history").json())
    login(worker, "manager", "second-test")
    case.assertEqual(worker.post("/api/logout").status_code, 200)
    case.assertEqual(worker.get("/api/me").status_code, 401)
    case.assertEqual(admin.get("/api/me").status_code, 200)


class IdentityTest(unittest.TestCase):
    def test_local_identity(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(
            db.settings, "DB_PATH", str(Path(folder) / "auth.db")
        ), patch.object(sales_store, "DSN", ""):
            db.init()
            identity.init()
            exercise_accounts(self)
