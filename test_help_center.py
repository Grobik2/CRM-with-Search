import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from crm import auth, help_center
from crm.main import Workspace


class HelpTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(help_center.router)
        self.client = self.enterContext(TestClient(self.app))

    def topics(self, role, *, modules=("supply", "chat", "finance", "dashboard"), readonly=False,
               customers=True, chat=True, costs=True, kind="paid"):
        self.app.dependency_overrides[auth.current_user] = lambda: dict(
            role=role, rights=dict(customers=customers, chat=chat, costs=costs),
            license=dict(modules=modules, readonly=readonly, kind=kind))
        r = self.client.get("/api/help")
        self.assertEqual(r.status_code, 200)
        self.assertIn("no-store", r.headers["cache-control"])
        return r.json()["topics"]

    def test_login_and_personalization(self):
        self.assertEqual(self.client.get("/api/help").status_code, 401)
        self.assertEqual(Workspace(order=["help"], favorites=["help"]).favorites, ["help"])

    def test_retired_shortcuts_keep_other_preferences(self):
        prefs = Workspace.model_validate_json(
            '{"accent":"teal","order":["/bulk","/search","/excel","/crm/"],"favorites":["/excel","/projects","/bulk"]}'
        )
        self.assertEqual(prefs.order, ["/search", "/crm/"])
        self.assertEqual(prefs.favorites, ["/projects"])
        self.assertEqual(prefs.accent, "teal")

    def test_roles(self):
        installer = self.topics("installer")
        self.assertEqual({t["href"] for t in installer}, {"/crm/", "/crm/?view=board",
                         "/projects", "/projects?chat", "/projects?section=warehouse"})
        member = self.topics("member", chat=False, customers=False)
        self.assertIn("/search", {t["href"] for t in member})
        self.assertFalse(any(t["group"] == "Керування" or t["href"] in ("/clients", "/projects?chat")
                             for t in member))
        self.assertNotIn("/proposal", {t["href"] for t in self.topics("member", costs=False)})

    def test_module_and_license_filters(self):
        topics = self.topics("admin", modules=(), readonly=True)
        urls = {t["href"] for t in topics}
        self.assertTrue({"/crm/manage#license", "/crm/manage#monitor"} <= urls)
        self.assertFalse(any("?" in url and url.startswith("/projects") for url in urls))
        self.assertFalse(urls & {"/proposal", "/admin", "/templates", "/portals"})
        self.assertNotIn("/crm/manage#license", {t["href"] for t in self.topics("admin", kind="internal")})

    def test_catalog(self):
        topics = self.topics("admin")
        self.assertFalse({"/excel", "/bulk"} & {t["href"] for t in topics})
        self.assertEqual(len({t["title"] for t in topics}), len(topics))
        for t in topics:
            self.assertGreaterEqual(len(t["steps"]), 3)
            self.assertRegex(t["href"], r"^/[a-z]")
