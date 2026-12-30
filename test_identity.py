import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from crm import auth, db, main, identity, sales_store


def exercise_accounts(case):
    from crm import project_store

    project_store.ex(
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
    account = dict(name="Менеджер", login="manager", password="first-test")
    case.assertEqual(admin.post("/api/users", json=dict(account, assignment={"role": "missing"})).status_code, 404)
    profile = admin.put("/api/manage/roles", json={
        "name": "Проєктна група", "order_create": False, "menu": "projects",
    }).json()["key"]
    account["assignment"] = {"role": profile, "restrict": {"stock_edit": False}}
    case.assertEqual(admin.post("/api/users", json=dict(account, role="admin")).status_code, 400)
    with patch.object(main.administration, "save_assignment", side_effect=main.HTTPException(409)):
        case.assertEqual(admin.post("/api/users", json=account).status_code, 409)
    case.assertIsNone(project_store.q1("SELECT id FROM users WHERE login=?", ("manager",)))
    created = admin.post("/api/users", json=account)
    case.assertEqual(created.status_code, 200, created.text)
    path = "/api/users/" + str(created.json()["id"])
    for client in (worker, second):
        login(client, "manager", "first-test")
    first = worker.get("/api/me").json()
    case.assertEqual(first["profile_name"], "Проєктна група")
    case.assertFalse(first["rights"]["order_create"])
    case.assertFalse(first["rights"]["stock_edit"])
    case.assertEqual(worker.post("/api/users", json=account).status_code, 403)
    workspace = "/api/me/workspace?account=" + str(created.json()["id"])
    prefs = dict(accent="teal", compact=True, favorites=["/projects"], order=["/search","/crm/"], actions=False,
                 widgets=["tasks","metrics","actions","greeting"], widths={"metrics":3,"tasks":6},
                 metrics=False, task_rows=10)
    case.assertEqual(worker.put(workspace, json=prefs).status_code, 200)
    case.assertEqual(admin.put(workspace, json={}).status_code, 409)
    for invalid in ({"accent":"orange"}, {"favorites":["https://example.org"]},
                    {"tasks":False,"actions":False}, {"order":["/crm/","/crm/"]}, {"id":1},
                    {"widgets":["tasks","tasks","metrics","actions"]}, {"widgets":["actions"]},
                    {"widths":{"tasks":5}}, {"widths":{"unknown":3}}, {"task_rows":-1}):
        case.assertEqual(worker.put(workspace, json=invalid).status_code, 422)
    restored = second.get("/api/me").json()["workspace"]
    for key, value in prefs.items():
        case.assertEqual(restored[key], value)
    case.assertEqual(admin.get("/api/me").json()["workspace"]["accent"], "indigo")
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
    uploaded = worker.post(
        path + "/avatar", files={"file": ("photo.png", image.getvalue())}
    )
    case.assertEqual(uploaded.status_code, 200, uploaded.text)
    url = "/" + uploaded.json()["avatar_url"]
    case.assertEqual(admin.get(url).content, image.getvalue())
    case.assertEqual(worker.delete(path + "/avatar").status_code, 200)
    case.assertEqual(admin.get(url).status_code, 404)
    positions = admin.get("/api/manage").json()["positions"]
    case.assertEqual(len(positions), 6)
    endpoint = "/api/manage" + path.removeprefix("/api")
    for key, profile in positions.items():
        case.assertEqual(admin.put(endpoint, json={"role": key}).status_code, 200)
        me = worker.get("/api/me").json()
        case.assertEqual(me["profile_name"], profile["name"])
        case.assertEqual(me["menu"], profile["menu"])
        case.assertEqual(me["role"], "installer" if key == "job:installer" else "member")
        row = next(r for r in admin.get("/api/users").json() if r["id"] == me["id"])
        case.assertEqual(row["profile_name"], profile["name"])
        case.assertNotIn("policy", row)
    case.assertEqual(admin.put(endpoint, json={"role": "job:admin"}).status_code, 404)
    case.assertEqual(worker.put(endpoint, json={"role":"job:projects"}).status_code, 403)
    case.assertEqual(admin.put(endpoint, json={"role":"job:projects","restrict":{"costs":False}}).status_code, 200)
    limited = worker.get("/api/me").json()
    case.assertEqual(limited["role"], "installer")
    case.assertFalse(limited["rights"]["customers"])
    case.assertEqual(limited["profile_name"], "Проджект-менеджер")
    field = admin.put("/api/manage/roles", json={
        "name": "Бригада", "menu": "installer", "costs": True,
    }).json()["key"]
    case.assertEqual(admin.put(endpoint, json={"role": field, "restrict": {"costs": True}}).status_code, 200)
    crew = worker.get("/api/me").json()
    case.assertEqual(crew["role"], "installer")
    case.assertFalse(crew["rights"]["costs"])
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
    case.assertEqual({k for k, v in me["rights"].items() if v},
                     {"task_create", "task_assign", "task_delete", "project_files"})
    custom = admin.put("/api/manage/roles", json={
        "name": "Оцінка", "order_create": False, "task_assign": False,
    }).json()["key"]
    case.assertEqual(admin.put(endpoint, json={"role": custom, "restrict": {
        "task_create": False, "project_edit": False, "order_create": True,
    }}).status_code, 200)
    rights = worker.get("/api/me").json()["rights"]
    for key in ("task_create", "task_assign", "order_create", "project_edit"):
        case.assertFalse(rights[key])
    case.assertTrue(rights["costs"])
    case.assertEqual(worker.post("/api/tasks", json={"title":"Test"}).status_code, 403)
    case.assertEqual(
        admin.put("/api/manage" + path.removeprefix("/api"), json={}).status_code, 200
    )
    case.assertEqual(worker.get("/api/me").json()["role"], "member")
    exercise_tasks(case, admin, worker, created.json()["id"])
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
    for invalid in ({"name": "   "}, {"login": " "}, {"login": " Owner "}):
        case.assertEqual(admin.patch(path, json=invalid).status_code, 400)
    case.assertEqual(admin.patch(path, json={"name": "Олег", "login": "manager",
                                            "tg_username": "@oleh"}).json()["tg_username"], "oleh")
    case.assertEqual(worker.get("/api/me").status_code, 200)
    case.assertEqual(admin.patch(path, json={"login": "crew-new"}).status_code, 200)
    case.assertEqual(worker.get("/api/me").status_code, 401)
    login(worker, "crew-new", "second-test")
    changed = admin.patch(path, json={"password":"updated-test"})
    case.assertEqual(changed.status_code, 200)
    case.assertNotIn("password_hash", changed.json())
    case.assertEqual(worker.get("/api/me").status_code, 401)
    case.assertEqual(worker.post("/api/login", json={"login":"crew-new", "password":"second-test"}).status_code, 401)
    login(worker, "crew-new", "updated-test")
    case.assertEqual(admin.patch(path, json=dict(active=False)).status_code, 200)
    case.assertEqual(worker.get("/api/me").status_code, 401)
    case.assertEqual(worker.post("/api/login", json={"login":"crew-new", "password":"updated-test"}).status_code, 401)
    case.assertEqual(admin.patch(path, json=dict(active=True)).status_code, 200)
    case.assertEqual(worker.get("/api/me").status_code, 401)
    login(worker, "crew-new", "updated-test")
    sessions = admin.get("/api/manage/sessions").json()
    case.assertEqual(len(sessions), 2)
    for entry in sessions:
        case.assertNotIn("token", entry)
        status = admin.delete("/api/manage/sessions/" + entry["key"]).status_code
        case.assertEqual(status, 400 if entry["current"] else 200)
    case.assertEqual(worker.get("/api/me").status_code, 401)
    case.assertTrue(admin.get("/api/manage/history").json())
    login(worker, "crew-new", "updated-test")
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


def exercise_tasks(case, admin, worker, uid):
    from crm import project_store
    import projects

    owner = admin.get("/api/me").json()["id"]
    payload = {
        "title": "Доставка диска",
        "due_date": "2020-01-01",
        "assignee_id": uid,
        "description": "ST4000VX016",
    }
    result = admin.post("/api/tasks", json=payload)
    case.assertEqual(result.status_code, 200, result.text)
    tid = result.json()["id"]
    path = f"/api/tasks/{tid}"
    if sales_store.DSN:
        from crm import notifications
        actor = {"id":uid,"role":"member"}
        projects.send_message("dm", uid, projects.Message(body="Оновлення"), {"id":owner,"role":"admin"})
        center = notifications.center(actor)
        case.assertEqual(center["messages"],1)
        case.assertTrue(any(a["href"].endswith(f"#task-{tid}") for a in center["items"]))
        notifications.acknowledge(notifications.Receipt(upto=center["upto"],chat=center["chat"]),actor)
        case.assertEqual(notifications.center(actor)["unread"],0)
    case.assertFalse(worker.get(path).json()["can_delete"])
    case.assertEqual(worker.delete(path).status_code, 403)
    case.assertEqual(worker.get("/api/tasks?q=ST4000").json()[0]["id"], tid)
    case.assertGreaterEqual(worker.get("/api/tasks/counts").json()["overdue"], 1)
    case.assertTrue(
        any(u["id"] == uid and u["open_tasks"] for u in admin.get("/api/users").json())
    )
    case.assertEqual(
        worker.post(path + "/comments", json={"text": "Передати"}).status_code, 200
    )
    case.assertEqual(
        worker.patch(path, json={"status": "in_progress"}).status_code, 200
    )
    case.assertEqual(worker.patch(path, json={"assignee_id": owner}).status_code, 200)
    case.assertEqual(worker.get(path).status_code, 404)
    case.assertEqual(len(admin.get(path).json()["comments"]), 3)
    case.assertEqual(admin.patch(path, json={"status": "done"}).status_code, 200)
    case.assertTrue(
        any(r["id"] == tid for r in admin.get("/api/tasks?status=done").json())
    )
    case.assertEqual(admin.delete(path).status_code, 200)
    case.assertEqual(admin.delete(path).status_code, 404)
    own = worker.post("/api/tasks", json={"title": "Personal", "due_date":"2025-01-02"}).json()["id"]
    personal = f"/api/tasks/{own}"
    case.assertTrue(worker.get(personal).json()["can_delete"])
    case.assertTrue(worker.get("/api/tasks?q=Personal").json()[0]["can_delete"])
    actor = {"id":uid, "role":"member"}
    if sales_store.DSN:
        case.assertTrue(next(r for r in projects.workspace("", actor)["tasks"] if r["id"] == own)["can_delete"])
    case.assertEqual(worker.delete(personal).status_code, 200)
    case.assertFalse(project_store.q("SELECT id FROM alerts WHERE token LIKE ?", (f"assigned:{own}:%",)))
    shared = worker.post("/api/tasks", json={"title":"Shared", "assignee_id":owner}).json()["id"]
    case.assertEqual(worker.delete(f"/api/tasks/{shared}").status_code, 403)
    case.assertEqual(admin.delete(f"/api/tasks/{shared}").status_code, 200)
    case.assertFalse(project_store.q("SELECT * FROM comments WHERE task_id=?", (tid,)))
    pending = db.create_task(
        title="З Telegram",
        pending_tg_key="u:worker",
        source="telegram",
        tg_chat_id=-12345678901,
    )
    case.assertEqual(db.assign_pending_tasks(dict(id=uid, tg_username="Worker")), 1)
    case.assertEqual(db.get_task(pending)["assignee_id"], uid)
    if sales_store.DSN:
        case.assertFalse(db.q("SELECT * FROM tasks WHERE id=?", (pending,)))
        case.assertTrue(projects.dashboard({"role": "admin", "id": owner})["staff"])
        case.assertEqual(
            projects.workspace("Telegram", dict(id=uid, role="member"))["tasks"][0][
                "id"
            ],
            pending,
        )
