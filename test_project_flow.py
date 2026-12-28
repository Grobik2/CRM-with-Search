"""Isolated project workflow tests. No online OData, production data or accounts."""
from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException, UploadFile
import openpyxl
from PIL import Image
import projects as p
import test_projects
from crm import project_flow as flow, buyer_import as bas

HEADER = "Дата;Номер;Стан;Покупець;Сума;Дата відвантаження;Проект;Коментар;Оплачено"
CSV = HEADER + """
25.12.2026;ПП-001;В роботі;Клієнт;1 240,23;04.01.2027;Test;Приватно;100
25.12.2026;00002;В роботі;Клієнт;35,50;;Test;;
"""


def file(data, name="bas.csv"):
    return UploadFile(filename=name, file=BytesIO(data))


def image():
    b = BytesIO()
    Image.new("RGB", (80, 40)).save(b, "PNG")
    return file(b.getvalue(), "test.png")


class FlowTests(unittest.TestCase):
    def setUp(self):
        test_projects.ProjectTests.setUp(self)
        self.admin = dict(id=1, role="admin")

    def card(self):
        return flow.register(self.admin)["jobs"][0]

    def add_orders(self):
        lines = flow.preview_file(file(CSV.encode()), self.admin)["lines"]
        self.assertEqual([line.job for line in lines], [self.j, self.j])
        self.assertEqual(flow.apply_orders(flow.Batch(lines=lines), self.admin)["changed"], 2)

    def test_register_visibility_and_repeat_import(self):
        self.add_orders()
        p.init()
        self.assertEqual(flow.register(self.other)["jobs"], [])
        self.assertEqual(flow.register(self.other)["orders"], [])
        self.assertEqual(flow.register({**self.u, "rights":{"customers":False}})["orders"], [])
        mgr = flow.register(self.u)["orders"]
        self.assertEqual(len(mgr), 2)
        self.assertTrue(all("paid" not in x["order"] and "comment" not in x["order"] for x in mgr))
        self.assertEqual(flow.register(self.tech)["orders"], [])
        for k in ("total", "profit", "customer"):
            self.assertNotIn(k, flow.register(self.tech)["jobs"][0])
        data = flow.preview_file(file(CSV.encode("cp1251")), self.admin)
        self.assertEqual(flow.apply_orders(flow.Batch(**data), self.admin)["unchanged"], 2)
        reduced = "Дата;Номер;Покупець;Сума\n25.12.2026;ПП-001;Клієнт;1400"
        line = flow.preview_file(file(reduced.encode()), self.admin)["lines"][0]
        self.assertEqual(line.order.paid,100)
        self.assertEqual(line.order.comment,"Приватно")
        self.assertEqual(line.job,self.j)

    def test_excel_unmatched_duplicates_and_rollback(self):
        b = BytesIO()
        wb = openpyxl.Workbook()
        wb.active.append(["Звіт"])
        wb.active.append(HEADER.split(";"))
        wb.active.append(["02.12.2026", 31, "В роботі", "Клієнт", 1500.10, None, "Інший"])
        wb.active["B3"].number_format="000000"
        wb.save(b)
        x = flow.Batch(**flow.preview_file(file(b.getvalue(), "orders.xlsx"), self.admin))
        self.assertIsNone(x.lines[0].job)
        self.assertEqual(x.lines[0].order.number, "000031")
        with self.assertRaises(HTTPException):
            flow.apply_orders(flow.Batch(lines=x.lines*2),self.admin)
        self.assertEqual(flow.register(self.admin)["orders"], [])
        flow.apply_orders(x,self.admin)
        self.assertEqual(flow.register(self.u)["orders"], [])
        with self.assertRaises(HTTPException) as stale:
            flow.apply_orders(x,self.admin)
        self.assertEqual(stale.exception.status_code,409)
        self.assertEqual(len(flow.register(self.admin)["orders"]),1)
        for raw in (CSV+CSV.splitlines()[1],CSV.replace("1 240,23","USD 10"),CSV.replace("ПП-001","")):
            with self.assertRaises(HTTPException):
                flow.preview_file(file(raw.encode()),self.admin)
        p.create(self.data,self.u)
        self.assertTrue(all(x.job is None for x in flow.preview_file(file(CSV.encode()), self.admin)["lines"]))

    def test_mock_odata_and_block_unverified_transport(self):
        src=self.root/"orders.json"
        src.write_text(json.dumps({"Doc":[dict(Ref_Key="a", Date="2026-12-25T12:30:00", Number="00002",
              Client="Клієнт", Amount=35.50), dict(Ref_Key="b",DeletionMark=True)]}),encoding="utf8")
        with patch.dict(os.environ,dict(ONEC_ORDERS_ENTITY="Doc",ONEC_MOCK_FILE=str(src),
                       ONEC_ORDERS_FIELDS='{"customer":"Client"}')):
            lines=flow.preview_online(self.admin)["lines"]
            self.assertEqual(len(lines),1)
            self.assertEqual(lines[0].order.ref,"a")
            self.assertEqual(flow.register(self.admin)["orders"],[])
        with patch.dict(os.environ,dict(ONEC_ORDERS_ENTITY="Doc",ONEC_MOCK_FILE="",ONEC_ODATA_URL="http://localhost")):
            with self.assertRaises(HTTPException) as ex:
                flow.preview_online(self.admin)
            self.assertEqual(ex.exception.status_code,409)

    def test_gates_reports_and_payment(self):
        self.add_orders()
        config = dict(source="Рекомендація", crew=[3], schedule=dict(start="2027-01-01",finish="2027-01-04"),
                      technical="Камери", note="Внутрішнє")
        def advance(user=None,review=None):
            j=self.card()
            f=j["flow"]
            change=flow.Change(rev=j["rev"], version=f["version"],checks=list(range(len(flow.TASKS[f["phase"]]))),
                               advance=True,settings=config,review=review)
            flow.update(self.j,change,user or self.u)
        advance()
        with self.assertRaises(HTTPException):
            p.change_stage(self.j,p.StageChange(rev=self.card()["rev"],stage=5),self.admin)
        advance()
        self.assertEqual(self.card()["stage"],3)
        with self.assertRaises(HTTPException):
            advance()
        self.assertEqual(self.card()["flow"]["phase"],2)
        with self.assertRaises(HTTPException):
            flow.report(self.j,file(b"unreadable"),"",self.tech)
        token=flow.report(self.j,image(),"Монтаж",self.tech)["token"]
        self.assertEqual(flow.photo(self.j,token,self.admin).body[:2],b"\xff\xd8")
        with self.assertRaises(HTTPException):
            flow.photo(self.j,token,self.other)
        info=flow.register(self.tech)
        self.assertNotIn("Внутрішнє",str(info))
        self.assertIn("Камери",str(info))
        job=info["jobs"][0]
        change=flow.Change(rev=job["rev"],version=job["flow"]["version"],checks=[4])
        with self.assertRaises(HTTPException):
            flow.update(self.j,change.model_copy(update={"advance":True}),self.tech)
        flow.update(self.j,change,self.tech)
        with self.assertRaises(HTTPException) as stale:
            flow.update(self.j,change,self.tech)
        self.assertEqual(stale.exception.status_code,409)
        advance()
        self.assertEqual(self.card()["stage"],4)
        for user in (self.u,self.admin):
            with self.assertRaises(HTTPException):
                advance(user)
        lines = flow.preview_file(file(CSV.encode()), self.admin)["lines"]
        for x in lines:
            x.order.paid=x.order.amount
        flow.apply_orders(flow.Batch(lines=lines),self.admin)
        with self.assertRaises(HTTPException):
            advance(self.admin)
        from uuid import uuid4
        from datetime import date
        from crm import settlement
        for kind in ("goods","paid"):
            p.add_finance(p.finance.Entry(token=uuid4(),day=date.today(),job=self.j,kind=kind,
                                         amount=sum(x.order.amount for x in lines)),self.admin)
        review = dict(stamp=settlement.closing(self.j,self.admin)["stamp"],verified=True,
                      no_cost=True,outcome="Замовлення виконано")
        advance(self.admin,review)
        self.assertTrue(settlement.closing(self.j,self.admin)["locked"])
        self.assertEqual(self.card()["stage"],5)
        self.assertEqual(self.card()["flow"]["phase"],4)
        with self.assertRaises(HTTPException):
            flow.report(self.j,image(),"Пізно",self.tech)

    def test_untracked_legacy_and_team(self):
        self.assertEqual(self.card()["flow"]["version"],0)
        p.change_stage(self.j,p.StageChange(rev=1,stage=2),self.u)
        self.assertEqual(self.card()["flow"]["phase"],1)
        for settings in ({"backup":2},{"crew":[2]},{"schedule":{"start":"2026-12-12","finish":"2026-11-11"}}):
            with self.assertRaises(HTTPException):
                flow.update(self.j,flow.Change(rev=2,version=0,checks=[],settings=settings),self.u)
        change=flow.Change(rev=2,version=0,checks=[])
        with self.assertRaises(HTTPException):
            flow.update(self.j,change,{**self.u,"rights":{"project_edit":False}})
        self.assertEqual(self.card()["flow"]["version"],0)


    def test_postgres_import_and_snapshot(self):
        from test_commercial import postgres_server
        from crm import db as local_db
        self.add_orders()
        token = flow.report(self.j,image(),"Фото",self.tech)["token"]
        with postgres_server() as dsn, patch.object(p.sales_store, "DSN", dsn), patch.dict(
                os.environ,ONEC_DB_PATH=str(self.root/"directory.db")):
            p.init()
            self.assertEqual(len(flow.register(self.admin)["orders"]),2)
            change = flow.Change(rev=1,version=0,checks=[0],settings={"source":"Пошук","crew":[3]})
            flow.update(self.j,change,self.u)
            p.init()
            self.assertEqual(self.card()["flow"]["settings"]["source"],"Пошук")
            self.assertEqual(flow.photo(self.j,token,self.tech).body[:2],b"\xff\xd8")
            from contextlib import closing
            import sqlite3
            with local_db.connect() as src, closing(sqlite3.connect(":memory:")) as dst:
                src.backup(dst)
                p.db.snapshot(dst)
                self.assertEqual(dst.execute("SELECT count(*) FROM job_flow").fetchone()[0],1)

    def test_xlsx_template_blank_columns_and_archive(self):
        book = openpyxl.load_workbook(BytesIO(flow.template(self.admin).body))
        book.active.append(["01.12.2026","000002","В роботі","Клієнт",230,None,"Test"])
        b = BytesIO()
        book.save(b)
        doc = flow.preview_file(file(b.getvalue(),"template.xlsx"),self.admin)["lines"][0]
        self.assertEqual(doc.order.number,"000002")
        self.assertEqual(doc.job,self.j)
        raw = "\n".join(";;;"+line for line in CSV.splitlines())
        self.assertEqual(len(flow.preview_file(file(raw.encode()),self.admin)["lines"]),2)
        self.add_orders()
        p.archive(self.j,True,1,self.u)
        self.assertEqual(flow.register(self.admin)["orders"],[])
        with self.assertRaises(HTTPException):
            flow.preview_file(file(CSV.encode()),self.admin)
        p.archive(self.j,False,1,self.u)
        self.assertEqual(len(flow.register(self.admin)["orders"]),2)


    def test_intake_assigns_backup_and_enforces_first_gate(self):
        new = flow.Intake(name="Офіс", customer="Компанія", source="Сайт", lead=1, backup=2)
        result = flow.intake(new,self.u)
        card = flow.register(self.other)["jobs"][0]
        self.assertEqual(card["id"],result["id"])
        self.assertEqual(card["customer"],"Компанія")
        self.assertEqual(card["flow"]["settings"]["source"],"Сайт")
        self.assertEqual(card["flow"]["settings"]["backup"],2)
        with self.assertRaises(HTTPException):
            p.change_stage(result["id"],p.StageChange(rev=1,stage=3),self.u)
        for invalid in ({"backup":1},{"backup":3},{"lead":3}):
            with self.assertRaises(HTTPException):
                flow.intake(new.model_copy(update=invalid),self.u)
        with self.assertRaises(HTTPException):
            flow.intake(new,{**self.u,"rights":{"project_create":False}})
        self.assertEqual(len(flow.register(self.admin)["jobs"]),2)

