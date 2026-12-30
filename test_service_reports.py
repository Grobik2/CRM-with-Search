import unittest
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

import openpyxl
from fastapi import FastAPI
from fastapi.testclient import TestClient

from crm import auth, db, service_reports as sr
from crm.config import settings


class ServiceReports(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(settings, "DB_PATH", directory.name + "/crm.db"))
        self.enterContext(patch.object(sr.work.sales_store, "DSN", ""))
        db.init()
        app = FastAPI()
        app.include_router(sr.router)
        self.user = dict(role="member", menu="service", rights={}, license={"readonly": False})
        app.dependency_overrides[auth.current_user] = lambda: self.user
        self.client = self.enterContext(TestClient(app))
        self.path = "/api/service-reports/2026-12/it"
        self.body = dict(version=0, lines=[
            dict(day="2026-12-21", kind="work", store="Львів", name="Заміна",
                 unit="год", qty="1.5", price="101.11"),
            dict(day="2026-12-20", kind="goods", name="=1+1", unit="шт.",
                 qty=2, price="12.34", note="Камера"),
        ])

    def test_names_and_history(self):
        names = self.client.get("/api/service-reports/2026-12").json()["templates"]
        self.assertEqual(list(names.values()), [
            "ЛПП_IT_12_26", "МНС ІНВЕСТМЕНТ 12 2026", "CCC_12_2026", "ЛПП СЕС 12 2026"])
        self.assertEqual(sr.title("ses", "2027-01"), "ЛПП СЕС 01 2027")
        self.assertEqual(sr.title("it", "2027-01"), "ЛПП_IT_01_27")
        self.assertEqual(self.client.put(self.path, json=self.body).status_code, 200)
        self.assertEqual(self.client.put(self.path, json=self.body).status_code, 409)
        for path in ["2026-12/ccc", "2027-01/it"]:
            self.assertEqual(self.client.get("/api/service-reports/"+path).json()["lines"], [])
        self.assertEqual(self.client.get("/api/service-reports/2027-01").json()["history"],
                         [dict(period="2026-12", code="it", title="ЛПП_IT_12_26")])
        self.assertEqual(self.client.get(self.path+"/excel?version=0").status_code, 409)
        data = self.client.get(self.path+"/excel?version=1")
        self.assertEqual(data.status_code, 200)
        sheet = openpyxl.load_workbook(BytesIO(data.content)).active
        self.assertEqual(sheet.title, names["it"])
        self.assertEqual(sheet["C8"].data_type, "s")
        self.assertEqual(sheet["C8"].value, "=1+1")
        self.assertEqual([sheet[f"G{n}"].value for n in [6, 9, 10]], [151.67, 24.68, 176.35])

    def test_restrictions(self):
        for changes in [dict(menu="projects"), dict(role="installer"),
                        dict(rights={"customers": False}), dict(rights={"costs": False})]:
            with patch.dict(self.user, changes):
                for path in ["/service-reports", self.path, self.path+"/excel?version=1"]:
                    self.assertEqual(self.client.get(path).status_code, 403)
                self.assertEqual(self.client.put(self.path, json=self.body).status_code, 403)
        self.user.update(role="admin", menu="auto")
        self.assertEqual(self.client.put(self.path, json=self.body).status_code, 200)

    def test_bad_line(self):
        for change in [dict(day="2026-11-30"), dict(price=-1), dict(qty=0), dict(name="   ")]:
            with patch.dict(self.body["lines"][0], change):
                self.assertEqual(self.client.put(self.path, json=self.body).status_code, 422)
