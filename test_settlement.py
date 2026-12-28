"""Financial close, reopening, reconciliation and director totals on disposable databases."""
from datetime import date, timedelta
from io import BytesIO
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException
from openpyxl import load_workbook

from crm import finance, project_flow as flow, settlement as s
import projects as p
import test_project_flow as fixtures
import test_projects


class SettlementTests(unittest.TestCase):
    def setUp(self):
        test_projects.ProjectTests.setUp(self)
        self.admin = {"role":"admin","id":1}
        self.today = date.today()
        self.yesterday = self.today-timedelta(days=1)
        self.admin_only = {**self.admin, "license":{"modules":["finance"]}}

    def entry(self, kind, amount, job=None, when=None):
        data = finance.Entry(job=job or self.j,kind=kind,amount=amount,token=uuid4(),day=when or self.today)
        p.add_finance(data,self.admin)
        return data

    def prepare(self):
        p.change_stage(self.j,p.StageChange(rev=1,stage=4),self.u)
        lines = flow.preview_file(fixtures.file(fixtures.CSV.encode()), self.admin)["lines"]
        for x in lines:
            x.order.paid=x.order.amount
        flow.apply_orders(flow.Batch(lines=lines), self.admin)
        flow.report(self.j,fixtures.image(),"Огляд",self.tech)
        flow.update(self.j,flow.Change(rev=2,version=0,checks=list(range(6)),advance=True,
            settings=dict(crew=[3],schedule=dict(start=self.yesterday,finish=self.today))),self.u)

    def finish(self, stamp=None, **kwargs):
        data = s.closing(self.j,self.admin)
        card = flow.register(self.admin)["jobs"][0]
        review = dict(stamp=stamp or data["stamp"],verified=True,outcome="Звірено",service="Сервіс",
                      contact=self.today,improvement="Перевірити строки")
        review.update(kwargs)
        flow.update(self.j,flow.Change(rev=card["rev"],version=card["flow"]["version"],checks=list(range(6)),
            advance=True,review=review),self.admin)

    def test_bas_total_not_revenue_and_role_checks(self):
        self.prepare()
        report = s.director(u=self.admin)
        self.assertEqual(report["counts"]["amount"],127573)
        self.assertEqual(report["rows"][0]["sales"],0)
        self.assertEqual(report["total"]["debt"],0)
        self.assertIn("orders",report["rows"][0]["risks"])
        for u in (self.tech,self.u,{**self.admin, "license":{"modules":["dashboard"]}}):
            with self.assertRaises(HTTPException):
                s.closing(self.j,u)
            with self.assertRaises(HTTPException):
                s.reopen(self.j,s.Reopen(version=1,reason="Тест"),u)
        for u in (self.u,self.tech,self.admin_only):
            with self.assertRaises(HTTPException):
                s.director(excel=True,u=u)

    def test_unbalanced_advance_stale_journal_and_missing_cost(self):
        self.prepare()
        self.entry("paid","1275.73")
        with self.assertRaises(HTTPException):
            self.finish(no_cost=True)
        self.entry("goods","1275.72")
        with self.assertRaises(HTTPException):
            self.finish(no_cost=True)
        self.entry("work","0.01")
        with self.assertRaises(HTTPException):
            self.finish()
        before=s.closing(self.j,self.admin)
        self.entry("purchases","900.17")
        with self.assertRaises(HTTPException) as stale:
            self.finish(before["stamp"])
        self.assertEqual(stale.exception.status_code,409)
        with self.assertRaises(HTTPException):
            self.finish(verified=False)
        self.assertFalse(s.closing(self.j,self.admin)["locked"])
        self.finish()
        d=s.closing(self.j,self.admin)
        self.assertTrue(d["locked"])
        self.assertEqual(d["actual"]["result"],37556)
        self.assertEqual(d["actual"]["result"]-d["plan"]["result"], d["comparison"]["delta"])
        self.assertNotIn("Перевірити строки",str(flow.register(self.u)))

    def test_close_block_changes_and_reopen(self):
        self.prepare()
        self.entry("goods","1275.73")
        self.entry("paid","1275.73")
        cost=self.entry("wages","90.08")
        self.finish(outcome="=SUM(A2:A5)")
        p.init()
        result=s.director(u=self.admin)
        self.assertEqual(result["counts"]["verified"],1)
        self.assertIn("contact",result["rows"][0]["risks"])
        workbook=load_workbook(BytesIO(s.director(u=self.admin,excel=True).body))
        self.assertEqual(workbook["Проєкти"]["S2"].data_type,"s")
        self.assertEqual(workbook["Проєкти"]["I2"].value,1185.65)
        self.assertTrue(p.finance_report(u=self.admin)["projects"][0]["locked"])
        self.assertFalse(p.add_finance(cost,self.admin)["created"])
        with self.assertRaises(HTTPException):
            p.cancel_finance(str(cost.token),self.admin)
        with self.assertRaises(HTTPException):
            self.entry("wages",50)
        with self.assertRaises(HTTPException):
            p.update(self.j,p.Estimate(name="Замінено",stage=5,rev=3),self.admin)
        first=s.closing(self.j,self.admin)
        v=first["history"][0]["version"]
        with self.assertRaises(HTTPException):
            s.reopen(self.j,s.Reopen(version=v,reason="   "),self.admin)
        req=s.Reopen(version=v,reason="Помилка у вартості робіт")
        s.reopen(self.j,req,self.admin)
        with self.assertRaises(HTTPException):
            s.reopen(self.j,req,self.admin)
        p.cancel_finance(str(cost.token),self.admin)
        self.entry("wages","95.08")
        self.finish()
        d=s.closing(self.j,self.admin)
        self.assertEqual(len(d["history"]),2)
        self.assertEqual(d["history"][1]["reason"],req.reason)
        self.assertEqual(d["history"][1]["result"]-d["actual"]["result"],500)
        self.assertEqual(d["actual"]["result"],s.director(u=self.admin)["total"]["result"])

    def test_director_period_debts_and_project_scope(self):
        other=p.create(p.Estimate(name="Інший",lead=2,deadline=self.yesterday), self.other)["id"]
        self.entry("work","250.15",when=self.yesterday)
        self.entry("paid","50.05")
        self.entry("paid","90.00",other)
        self.entry("travel","60.03",other)
        gone=self.entry("purchases",200)
        p.cancel_finance(str(gone.token),self.admin)
        d=s.director(start=self.today,u=self.admin)
        self.assertEqual(d["total"]["debt"],20010)
        self.assertEqual(d["total"]["advance"],9000)
        self.assertEqual(d["total"]["sales"],0)
        self.assertEqual(d["total"]["result"],-6003)
        self.assertEqual(d["counts"]["late"],1)
        self.assertEqual(d["total"],p.finance_report(start=self.today,u=self.admin)["total"])
        selected=s.director(lead=2,u=self.admin)
        self.assertEqual([r["id"] for r in selected["rows"]],[other])
        self.assertEqual(selected["total"]["debt"],0)
        self.assertIsNone(selected["unlinked"])

    def test_pg_snapshot_reopen(self):
        from test_commercial import postgres_server
        from crm import db as local
        from contextlib import closing
        import sqlite3
        self.prepare()
        self.entry("goods","1275.73")
        self.entry("paid","1275.73")
        self.finish(no_cost=True)
        with postgres_server() as dsn,patch.object(p.sales_store,"DSN",dsn),patch.dict(
                os.environ,ONEC_DB_PATH=str(self.root/"directory.db")):
            p.init()
            data=s.closing(self.j,self.admin)
            self.assertTrue(data["locked"])
            version=data["history"][0]["version"]
            s.reopen(self.j,s.Reopen(version=version,reason="Коригування"),self.admin)
            self.entry("travel","10.12")
            self.finish()
            self.assertEqual(s.director(u=self.admin)["total"]["cost"],1012)
            with local.connect() as src, closing(sqlite3.connect(":memory:")) as dst:
                src.backup(dst)
                p.db.snapshot(dst)
                self.assertEqual(dst.execute("SELECT count(*) FROM job_settlements").fetchone()[0],2)


    def test_original_approval_and_latest_plan_are_distinct(self):
        self.data.stage = 3
        self.data.rev = 1
        self.data.travel = 140
        p.update(self.j,self.data,self.u)
        self.data.rev = 2
        self.data.travel = 210
        p.update(self.j,self.data,self.u)
        data = s.closing(self.j,self.admin)
        self.assertEqual(data["baselines"]["first"]["plan"]["travel"],1000)
        self.assertEqual(data["baselines"]["approved"]["plan"]["travel"],14000)
        self.assertEqual(data["plan"]["travel"],21000)

