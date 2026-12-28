import asyncio
import os
from contextlib import closing, contextmanager
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from crm import db
import projects as p
import sync_engine as se


class ChatRefreshTests(unittest.IsolatedAsyncioTestCase):
    def test_burst_schedules_one_refresh_per_loop_and_room(self):
        loop = Mock()
        loop.is_closed.return_value = False
        loop.call_soon_threadsafe.side_effect = lambda callback, *args: callback(*args)
        first, second, other = Mock(), Mock(), Mock()
        rooms = {"team": {(loop, first), (loop, second)}, "p:1": {(loop, other)}}
        with patch.object(p, "_watchers", rooms), patch.object(p, "_pending_refresh", set()):
            for _ in range(50):
                p.notify_room("team")
            loop.call_later.assert_called_once_with(p._REFRESH_WINDOW, p._flush_room, "team", loop)
            first.set.assert_not_called()
            _, callback, *args = loop.call_later.call_args.args
            callback(*args)
            first.set.assert_called_once_with()
            second.set.assert_called_once_with()
            other.set.assert_not_called()
            p.notify_room("team")
            self.assertEqual(loop.call_later.call_count, 2)

    async def test_revoked_user_does_not_receive_pending_refresh(self):
        ws = AsyncMock()
        ws.headers = {"origin": "http://crm.test", "host": "crm.test"}
        ready = asyncio.Event()
        ws.accept.side_effect = ready.set
        ws.receive.side_effect = asyncio.Event().wait
        users = [{"rights": {"chat": True}}, {"rights": {"chat": False}}]
        with (
            patch.object(p.auth, "current_user", side_effect=users),
            patch.object(p.db, "connect", side_effect=AssertionError),
            patch.object(p, "_REFRESH_WINDOW", 0.01),
            patch.object(p, "_watchers", {}),
            patch.object(p, "_pending_refresh", set()),
        ):
            task = asyncio.create_task(p.live(ws, "team", 0))
            await asyncio.wait_for(ready.wait(), 2)
            p.notify_room("team")
            await asyncio.wait_for(task, 2)
            ws.send_text.assert_not_awaited()
            ws.close.assert_awaited_once_with(code=1008)
            self.assertFalse(p._watchers)
            self.assertFalse(p._pending_refresh)


class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for obj, k, v in [
            (db.settings, "DB_PATH", str(self.root / "crm.db")),
            (se, "DB_PATH", str(self.root / "catalog.db")),
            (se, "PRICES_DIR", str(self.root)),
            (p, "BACKUPS", self.root / "backup"),
            (p.kp_templates, "DB_PATH", str(self.root / "tpl.db")),
        ]:
            override = patch.object(obj, k, v)
            override.start()
            self.addCleanup(override.stop)
        isolate = patch.object(p.sales_store, "DSN", "")
        isolate.start()
        self.addCleanup(isolate.stop)
        db.init()
        p.init()
        self.u = {"id": 1, "role": "member"}
        self.other = {"id": 2, "role": "member"}
        self.tech = {"id": 3, "role": "installer"}
        for u in [self.u, self.other, self.tech]:
            db.ex(
                "INSERT INTO users(id,name,role,password_hash,created_at,login) VALUES(?,?,?,'',?,?)",
                (u["id"], u["role"], u["role"], db.now(), str(u["id"])),
            )
        self.data = p.Estimate(
            name="Test",
            team=[3],
            travel=10,
            items={
                "a": dict(
                    name="Camera", sku="A1", site="Brain", price=100, markup=20, qty=2
                ),
                "b": dict(
                    name="Install", price=20, qty=1.5, is_work=True, client_price=50
                ),
            },
        )
        self.j = p.create(self.data, self.u)["id"]

    def test_individual_action_limits(self):
        purchase = p.Purchase(vendor="Brain", keys=["a"], rev=1)
        oid = p.purchase(self.j, purchase, self.u)["id"]
        for key, action, args in [
            ("project_create", p.create, (self.data,)),
            ("project_edit", p.update, (self.j, self.data)),
            ("project_archive", p.archive, (self.j, True, 1)),
            ("project_files", p.upload, (self.j, None)),
            ("order_create", p.prepare_orders, (self.j, 1)),
            ("order_create", p.purchase, (self.j, purchase)),
            ("order_edit", p.delivery, (oid, p.Delivery(version=1, status=2))),
            ("receive", p.delivery, (oid, p.Delivery(version=1, status=3, post_all=True))),
            ("receive", p.delivery, (oid, p.Delivery(version=1, status=3))),
            ("receive", p.receive, (oid, 1)),
            ("stock_edit", p.move, (1, None)),
        ]:
            with self.subTest(key=key), self.assertRaises(HTTPException) as denied:
                action(*args, u=dict(self.u, rights={key: False}))
            self.assertEqual(denied.exception.status_code, 403)
        p.delivery(oid, p.Delivery(version=1, status=2), dict(self.u, rights={"receive": False}))

    def test_installer_project_prices(self):
        with db.connect() as c:
            for board in (False, True):
                job = p.project_views.visible(c, self.tech, board=board)[self.j]
                self.assertTrue({"total", "profit"}.isdisjoint(job))
        view = p.detail(self.j, self.tech)
        self.assertEqual(set(view), {"files", "lines"})
        self.assertEqual({line["name"]: line["qty"] for line in view["lines"]},
                         {"Camera": 2, "Install": 1.5})
        for line in view["lines"]:
            self.assertEqual(set(line), {"name", "qty", "unit", "section", "code"})
        self.assertEqual(p.detail(self.j, self.u)["items"]["b"]["client_price"], 50)

    def test_focused_board_visibility(self):
        second = p.create(self.data, self.u)["id"]
        self.assertEqual(p.overview(self.u, focus=0)["jobs"], [])
        self.assertEqual(p.overview(self.other, focus=self.j)["jobs"], [])
        for actor in (self.u, self.tech):
            cards = p.overview(actor)["jobs"]
            self.assertEqual({r["id"] for r in cards}, {self.j, second})
            focused = p.overview(actor, focus=self.j)["jobs"]
            self.assertEqual(focused, [r for r in cards if r["id"] == self.j])
            self.assertNotIn("team", focused[0])
        p.archive(self.j, True, 1, self.u)
        self.assertFalse(p.overview(self.tech, focus=self.j)["jobs"])
        self.assertTrue(p.overview(self.u, focus=self.j)["jobs"][0]["archived"])

    def test_detail_batches_price_history(self):
        items = {str(i): dict(name=f"Product {i}", site="Vendor", sku=f"A{i}", price=5, qty=1)
                 for i in range(500)}
        items.update({
            "duplicate": dict(items["0"], name="Again", price=10),
            "same": dict(items["0"], price=7, stock="yes"),
            "work": dict(items["0"], is_work=True),
            "other": dict(items["0"], site="Other", name="Stock only"),
            "missing": dict(items["0"], sku="Unknown"),
        })
        job = p.create(p.Estimate(name="Large", items=items, team=[3]), self.u)["id"]
        with p.db.connect() as c:
            c.executemany("INSERT INTO observations VALUES(?,?,?,?,?)",
                          [(day, "Vendor", f"A{i}", price, "yes")
                           for i in range(500) for day, price in [("2026-12-02", 7), ("2026-12-01", 9)]])
            c.execute("INSERT INTO observations VALUES('2026-12-01','Other','A0',5,'no')")
        connections = []
        connect = p.db.connect

        @contextmanager
        def traced(**kwargs):
            with connect(**kwargs) as c:
                connections.append(Mock(wraps=c))
                yield connections[-1]

        with patch.object(p.db, "connect", side_effect=traced):
            changes = p.detail(job, self.u)["changes"]
            self.assertEqual(len(connections), 1)
            sql = [call.args[0] for call in connections[0].execute.call_args_list]
            self.assertEqual(sum("FROM observations" in s for s in sql), 2)
            self.assertNotIn("changes", p.detail(job, self.tech))
            sql = [call.args[0] for call in connections[-1].execute.call_args_list]
            self.assertFalse(any("observations" in s or "revisions" in s for s in sql))
        self.assertEqual(len(changes), 502)
        self.assertEqual([r["name"] for r in changes[:500]], [f"Product {i}" for i in range(500)])
        self.assertEqual(changes[-2], dict(name="Again", site="Vendor", sku="A0", before=10,
                                           day="2026-12-02", price=7, stock="yes"))
        self.assertEqual(changes[-1]["stock"], "no")

    def test_project_card(self):
        before = p.snapshot(self.j, self.u)
        card = p.CardChange(rev=1, stage=2, name="Офіс", lead=2,
                            priority="urgent", deadline="2026-12-18")
        for actor in (self.other, self.tech):
            with self.assertRaises(HTTPException) as forbidden:
                p.change_card(self.j, card, actor)
            self.assertEqual(forbidden.exception.status_code, 403)
        self.assertEqual(p.change_card(self.j, card, self.u)["rev"], 2)
        self.assertEqual(p.snapshot(self.j, self.u)["items"], before["items"])
        with self.assertRaises(HTTPException) as stale:
            p.change_card(self.j, card, self.u)
        self.assertEqual(stale.exception.status_code, 409)
        with self.assertRaises(HTTPException) as forbidden:
            p.change_card(self.j, card.model_copy(update={"rev":2,"lead":1}), self.other)
        self.assertEqual(forbidden.exception.status_code, 403)
        db.ex("DROP TABLE job_cards")
        p.init()
        row = p.overview(self.other)["jobs"][0]
        self.assertEqual((row["deadline"],row["priority"],row["profit"]),("2026-12-18","urgent",75))
        tech = p.overview(self.tech)["jobs"][0]
        self.assertNotIn("profit", tech)
        self.assertNotIn("total", tech)
        self.assertEqual(tech["deadline"], "2026-12-18")
        p.change_stage(self.j, p.StageChange(stage=5, rev=2), self.u)
        self.assertEqual(p.overview(self.u)["jobs"][0]["priority"], "urgent")

    def test_stage_change(self):
        before = p.snapshot(self.j, self.u)
        move = p.StageChange(stage=4, rev=before["rev"])
        for actor in (self.tech, self.other):
            with self.assertRaises(HTTPException) as denied:
                p.change_stage(self.j, move, actor)
            self.assertEqual(denied.exception.status_code, 403)
        result = p.change_stage(self.j, move, self.u)
        self.assertEqual(result["rev"], before["rev"] + 1)
        self.assertEqual(p.snapshot(self.j, self.u), {**before, "rev":result["rev"], "stage":4})
        self.assertEqual(p.overview(self.tech)["jobs"][0]["stage"],4)
        self.assertNotIn("total",p.overview(self.tech)["jobs"][0])
        with self.assertRaises(HTTPException) as stale:
            p.change_stage(self.j, p.StageChange(stage=1,rev=move.rev), self.u)
        self.assertEqual(stale.exception.status_code,409)
        self.assertEqual(p.snapshot(self.j,self.u)["stage"],4)

    def test_supplier_comparison(self):
        from types import SimpleNamespace
        from model_index import comparison_groups
        engine=se.PartnerSyncEngine()
        req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(catalog=engine)))
        rows=[("ST4000VX016","HDD","A",80,"Немає"),("B1","HDD ST 4000 VX016","B",110,"В наявності"),("C1","ST4000VХ016","C",100,"10+"),("D1","ST4000VX0160","D",20,"10+")]
        with engine._connect() as c:
            c.executemany("INSERT INTO products(sku,name,site_name,price,in_stock) VALUES(?,?,?,?,?)",rows)
        groups=comparison_groups("ST4000VX016",[dict(sku=k,name=n,site=s,price=v,stock=t,chars="") for k,n,s,v,t in rows])
        self.assertEqual(len(groups),2)
        self.assertEqual([x["site"] for x in groups[0] if x["best"]],["C"])
        item=p.CatalogAddition(rev=1,site="B",sku="B1",name=rows[1][1],price=110,qty=2)
        for actor in (self.tech,self.other):
            with self.assertRaises(HTTPException) as denied:
                p.add_catalog_item(self.j,item,req,actor)
            self.assertEqual(denied.exception.status_code,403)
        p.add_catalog_item(self.j,item,req,self.u)
        with self.assertRaises(HTTPException) as stale:
            p.add_catalog_item(self.j,item,req,self.u)
        self.assertEqual(stale.exception.status_code,409)
        item.rev=2
        p.add_catalog_item(self.j,item,req,self.u)
        result=p.snapshot(self.j,self.u)["items"]
        self.assertEqual(len(result),3)
        self.assertEqual(result["B1||B||HDD ST 4000 VX016"]["qty"],4)
        self.assertTrue(result["b"]["is_work"])
        item.rev=3
        item.price=90
        with self.assertRaises(HTTPException) as changed:
            p.add_catalog_item(self.j,item,req,self.u)
        self.assertEqual(changed.exception.status_code,409)

    def test_aging_and_daily_digest(self):
        from uuid import uuid4
        from datetime import date, timedelta
        today = date.today()
        admin = dict(self.u, role="admin")
        p.db.ex("UPDATE users SET role='admin' WHERE id=1")

        def post(days, amount, kind="goods"):
            entry = p.finance.Entry(job=self.j, token=uuid4(), kind=kind, amount=amount,
                                    day=today-timedelta(days=days))
            p.add_finance(entry, admin)
            return str(entry.token)

        for age in (0, 7, 8, 30, 31, 60, 61):
            post(age, 10)
        payment = post(0, "12.50", "paid")
        post(90, 200, "expenses")
        report = p.finance_report(start=today, u=admin)
        self.assertEqual(report["aging"]["totals"], [2000, 2000, 1750, 0])
        self.assertEqual(sum(report["aging"]["totals"]), report["total"]["debt"])
        self.assertEqual(p.finance_report(end=today-timedelta(days=1),u=admin)["total"]["debt"], 6000)

        def count():
            return p.db.q1("SELECT count(*) n FROM alerts WHERE token=?", (f"aging:{today}",))["n"]

        p.poll_receivables()
        self.assertEqual(count(), 0)
        with self.assertRaises(HTTPException):
            p.set_reminder(p.ReminderRule(days=8), self.u)
        p.set_reminder(p.ReminderRule(days=61), admin)
        p.poll_receivables()
        self.assertEqual(count(), 0)
        p.cancel_finance(payment, admin)
        p.poll_receivables()
        p.poll_receivables()
        self.assertEqual(count(), 1)
        with p.db.connect() as c:
            self.assertTrue(any(a["href"] == "/projects?section=finance"
                                for a in p.notifications.feed(c, admin)))
            self.assertFalse(any("неоплачені" in a["msg"] for a in p.notifications.feed(c, self.u)))
            with patch.object(p, "alert") as notify:
                p.finance.reminders(c, today+timedelta(days=1), notify)
                notify.assert_called_once()
        post(0, 100, "paid")
        with p.db.connect() as c, patch.object(p, "alert") as notify:
            p.finance.reminders(c, today+timedelta(days=1), notify)
            notify.assert_not_called()
        self.assertEqual(p.finance_report(u=admin)["aging"]["totals"], [0]*4)
        p.set_reminder(p.ReminderRule(days=0), admin)
        self.assertEqual(p.finance_report(u=admin)["reminder"], 0)

    def test_equipment_and_draft(self):
        from unittest.mock import Mock
        engine = Mock(ai_key=True)
        engine.search_product.return_value = [("ABC", "Camera", "site", 500)]
        data = p.service_assistant.ServiceQuestion(model="ABC", symptom="offline")
        req = Mock()
        req.app.state.catalog = engine
        for u in [self.u, self.tech]:
            with self.assertRaises(HTTPException):
                p.service_help(data, req, u)
        user = dict(self.u, menu="service")
        with patch.object(p.service_assistant, "_ddg") as lookup:
            result = p.service_help(data, req, user)
            lookup.assert_not_called()
            engine._ask_ai.assert_not_called()
            self.assertIn("offline", result["draft"])
            self.assertEqual(result["products"], [{"name":"Camera","sku":"ABC"}])
            data.web = data.ai = True
            lookup.return_value = [{"href":"javascript:void(0)"}, {"href":"https://example.org/manual"}]
            engine._ask_ai.return_value = '{"note":"manual [1]","draft":"confirm model"}'
            result = p.service_help(data, req, user)
            self.assertNotIn("offline", lookup.call_args.args[0])
            self.assertTrue(result["ai"])
            self.assertEqual(len(result["sources"]), 1)
            self.assertEqual(result["draft"], "confirm model")
            engine._ask_ai.return_value = "unavailable"
            self.assertFalse(p.service_help(data, req, user)["ai"])

    def test_assistant_scoped_and_optional(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from datetime import date, timedelta
        engine = Mock(ai_key=True)
        req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(catalog=engine)))
        def ask(text, user=self.u, cloud=False):
            return p.project_brief(p.project_assistant.Question(text=text, use_ai=cloud), req, user)
        today = date.today()
        job = p.create(p.Estimate(name="Private", deadline=today-timedelta(days=1),
                                  expires=today, priority="urgent"), self.u)["id"]
        p.create(p.Estimate(name="Finished", stage=5, priority="urgent"), self.u)
        for phrase in ("Що потребує уваги?", "КП", "Прострочені", "Пріоритет"):
            self.assertEqual([r["id"] for r in ask(phrase)["items"]], [job])
        self.assertEqual(ask("КП", self.other)["count"], 0)
        with self.assertRaises(HTTPException):
            ask("КП", self.tech, True)
        engine._ask_ai.assert_not_called()
        engine._ask_ai.return_value = "quotes"
        self.assertTrue(ask("Що оновити?", cloud=True)["ai"])
        self.assertNotIn("Private", engine._ask_ai.call_args.args[0])
        engine._ask_ai.return_value = "unsupported"
        self.assertFalse(ask("КП", cloud=True)["ai"])
        self.assertEqual(ask("невідомо")["items"], [])

    def test_finance_journal(self):
        from uuid import uuid4
        from io import BytesIO
        from openpyxl import load_workbook
        from datetime import date
        admin = dict(self.u, role="admin")
        def entry(kind, amount, day="2025-01-15", job=self.j):
            return p.finance.Entry(job=job, token=uuid4(), kind=kind, amount=amount,
                                   day=day, note="=1+1")
        sale = entry("goods", "250.15")
        for user in (self.tech, self.u):
            with self.assertRaises(HTTPException):
                p.add_finance(sale, user)
            with self.assertRaises(HTTPException):
                p.finance_report(excel=True, u=user)
        self.assertTrue(p.add_finance(sale, admin)["created"])
        self.assertFalse(p.add_finance(sale, admin)["created"])
        with self.assertRaises(HTTPException):
            p.add_finance(sale.model_copy(update={"kind":"work"}), admin)
        for kind, amount in [("purchases", "200.15"), ("work", 100), ("wages", 70), ("travel", 10)]:
            p.add_finance(entry(kind, amount), admin)
        pay = entry("paid", "150.15", "2025-02-01")
        p.add_finance(pay, admin)
        other = p.create(p.Estimate(name="Advance"), self.u)["id"]
        p.add_finance(entry("paid", 75, job=other), admin)
        report = p.finance_report(u=admin)
        self.assertEqual(report["total"]["result"], 7000)
        self.assertEqual(report["total"]["debt"], 20000)
        self.assertEqual(report["total"]["advance"], 7500)
        self.assertEqual(report["managers"][0]["debt"], 20000)
        self.assertEqual(len(report["months"]), 2)
        self.assertEqual(p.finance_report(end=date(2025,1,31),u=admin)["total"]["debt"],35015)
        period = p.finance_report(start=date(2025,2,1), u=admin)
        self.assertEqual(period["total"]["sales"], 0)
        self.assertEqual(period["total"]["debt"], 20000)
        self.assertEqual(period["total"]["paid"], 15015)
        self.assertFalse(p.finance_report(lead=3,u=admin)["projects"])
        book = load_workbook(BytesIO(p.finance_report(excel=True,u=admin).body))
        self.assertEqual(book["Вік боргу"]["I2"].value, 200)
        self.assertEqual(book["Журнал"]["E2"].data_type, "s")
        self.assertEqual(book["Огляд"]["D2"].value, 350.15)
        self.assertEqual(book["За категоріями"]["K3"].value, 30)
        with self.assertRaises(HTTPException):
            p.cancel_finance(str(pay.token), self.u)
        p.cancel_finance(str(pay.token), admin)
        with self.assertRaises(HTTPException):
            p.cancel_finance(str(pay.token), admin)
        self.assertEqual(p.finance_report(u=admin)["total"]["debt"], 35015)
        p.archive(self.j, True, 1, self.u)
        self.assertEqual(p.finance_report(u=admin)["total"]["debt"], 35015)
        with self.assertRaises(HTTPException):
            p.add_finance(entry("paid",1),admin)

    def test_costs(self):
        f = p.detail(self.j, self.u)["finance"]
        self.assertEqual((f["total"], f["profit"], f["work"]), (315, 75, 75))
        self.data.items["b"]["price"] = 0
        self.assertIsNone(p.financial(self.data.model_dump())["profit"])

    def test_team(self):
        self.assertNotIn("finance", p.detail(self.j, self.tech))
        self.assertNotIn("price", p.detail(self.j, self.tech)["lines"][0])
        with self.assertRaises(HTTPException):
            p.snapshot(self.j, self.tech)
        with self.assertRaises(HTTPException):
            p.detail(self.j, self.other)

    def test_conflict_rollback_archive(self):
        self.data.rev = 1
        self.data.stage = 2
        p.update(self.j, self.data, self.u)
        with self.assertRaises(HTTPException) as e:
            p.update(self.j, self.data, self.u)
        self.assertEqual(e.exception.status_code, 409)
        self.assertEqual(p.rollback(self.j, 1, 2, self.u)["rev"], 3)
        self.assertEqual(p.detail(self.j, self.u)["stage"], 0)
        p.archive(self.j, True, 3, self.u)
        with self.assertRaises(HTTPException):
            p.detail(self.j, self.u)
        p.archive(self.j, False, 3, self.u)
        self.assertEqual(p.detail(self.j, self.u)["rev"], 3)

    def test_snapshot_and_alert(self):
        engine = se.PartnerSyncEngine()
        with engine._connect() as c:
            c.execute(
                "INSERT INTO products(sku,name,site_name,price,in_stock) VALUES('A1','Camera','Brain',90,'available')"
            )
        p.observe(engine)
        p.observe(engine)
        self.assertEqual(len(p.overview(self.u)["alerts"]), 1)
        self.assertEqual(p.history("Brain", "A1", 30, self.u)[0]["price"], 90)
        with patch.object(
            p.onec, "settings", return_value={"db_path": str(self.root / "no.db")}
        ):
            p.backup()
        with sqlite3.connect(next(p.BACKUPS.glob("*/crm.db"))) as saved:
            self.assertEqual(
                saved.execute("SELECT count(*) FROM jobs").fetchone()[0], 1
            )

    def test_recovery(self):
        from crm import recovery

        self.data.rev = 1
        self.data.name = "Збережена версія"
        p.update(self.j, self.data, self.u)
        p.send_message("team", 0, p.Message(body="Повідомлення"), self.u)
        p.db.kv_set("admin.profile", '{"name":"Тест"}')
        p.db.ex(
            "UPDATE users SET name=?, avatar=? WHERE id=1", ("Іван", "u1_abcdefgh.png")
        )
        p.db.ex(
            "INSERT INTO profile_photos VALUES(?,?,?)",
            (1, "u1_abcdefgh.png", b"sample-photo"),
        )
        quote = p.kp_templates.save_template(
            {
                "name": "Тест КП",
                "items": [{"name": "Монтаж", "qty": 3, "client_price": 101.25}],
            }
        )
        task = db.create_task(title="Відновлення", assignee_id=1)
        p.db.ex(
            "INSERT INTO comments(task_id,user_id,text,created_at) VALUES(?,?,?,?)",
            (task, 1, "коментар", db.now()),
        )
        p.sales_store.add(("ref", "2026-01-01", "Doc", "Sale", 1200, 1))
        with patch.dict(os.environ, ONEC_DB_PATH=str(self.root / "onec.db")):
            p.backup()
        folder = next(p.BACKUPS.glob("????-??-??"))
        report = recovery.build(folder)
        self.assertEqual(
            report["counts"],
            dict(jobs=1, revisions=2, assets=0, messages=1, client_sales=1),
        )
        restored = p.BACKUPS / report["folder"]
        with sqlite3.connect(restored / "crm.db") as c:
            self.assertEqual(
                c.execute("SELECT text FROM comments").fetchone()[0], "коментар"
            )
            self.assertEqual(c.execute("SELECT rev FROM jobs").fetchone()[0], 2)
            self.assertFalse(c.execute("SELECT * FROM sessions").fetchall())
            self.assertFalse(
                c.execute("SELECT * FROM kv WHERE key LIKE 'commercial.%'").fetchall()
            )
        if p.sales_store.DSN:
            import psycopg

            with psycopg.connect(p.sales_store.DSN, autocommit=True) as pg:
                pg.execute("CREATE DATABASE recovered")
            with patch.object(
                p.sales_store, "DSN", p.sales_store.DSN.rsplit("/", 1)[0] + "/recovered"
            ), patch.object(
                db.settings, "DB_PATH", str(restored / "crm.db")
            ), patch.object(
                p.kp_templates, "DB_PATH", str(restored / "templates.db")
            ), patch.dict(
                os.environ, ONEC_DB_PATH=str(restored / "onec.db")
            ):
                db.init()
                p.init()
                tpl = p.kp_templates.get_template(quote["id"])
                self.assertEqual(tpl["items"][0]["client_price"], 101.25)
                self.assertEqual(tpl["items"][0]["qty"], 3)
                self.assertEqual(p.db.kv_get("admin.profile"), '{"name":"Тест"}')
                self.assertEqual(
                    p.db.q1("SELECT name FROM users WHERE id=1")["name"], "Іван"
                )
                self.assertEqual(
                    p.db.q1("SELECT data FROM profile_photos WHERE user_id=1")["data"],
                    b"sample-photo",
                )
                self.assertEqual(db.get_task(task)["title"], "Відновлення")
                self.assertEqual(
                    p.db.q("SELECT text FROM comments")[0]["text"], "коментар"
                )
                self.assertEqual(p.detail(self.j, self.u)["rev"], 2)
                self.assertEqual(len(p.messages("team", 0, u=self.u)), 1)
                self.assertEqual(
                    p.sales_store.list_sales("ref", True, 1)[0]["cents"], 1200
                )
        (folder / "crm.db").write_bytes(b"invalid backup")
        with self.assertRaises(sqlite3.DatabaseError):
            recovery.build(folder)
        self.assertEqual(p.detail(self.j, self.u)["rev"], 2)

    def test_copy(self):
        p.db.ex(
            "INSERT INTO docs(job,author,stamp,name,data) VALUES(?,?,?,?,?)",
            (self.j, 1, db.now(), "file.jpg", b"test"),
        )
        j = p.copy_job(self.j, 1, True, self.u)["id"]
        self.assertEqual(len(p.detail(j, self.u)["files"]), 1)
        self.assertEqual(p.detail(j, self.u)["team"], [])
        j = p.copy_job(self.j, 1, False, self.u)["id"]
        self.assertFalse(p.detail(j, self.u)["files"])

    def test_partial_sync(self):
        engine = se.PartnerSyncEngine()
        engine.megatech_key = ""
        with engine._connect() as c:
            c.execute(
                "INSERT INTO products(sku,name,site_name,price) VALUES('AA','Disk','Brain',90)"
            )
        (self.root / "a.xlsx").touch()
        (self.root / "b.xml").touch()

        def load(stage, path):
            with stage._connect() as c:
                c.execute(
                    "INSERT INTO products(sku,name,site_name,price) VALUES('BB','Camera','Viatec',70)"
                )
            return 1

        with patch.object(
            se.PartnerSyncEngine, "_load_brain_xlsx", return_value=0
        ), patch.object(se.PartnerSyncEngine, "_load_xml", load), self.assertLogs(
            se.logger, level="ERROR"
        ):
            self.assertIn("Brain", engine._load_all_prices())
        self.assertEqual(engine.count_products(), 2)
        p.observe(engine)
        self.assertEqual(p.history("Brain", "AA", 30, self.u), [])
        self.assertEqual(p.overview(self.u)["alerts"], [])
        self.assertTrue(engine.search_product("Camera"))

    def test_notification_center(self):
        from datetime import date, timedelta
        from crm import notifications as n
        self.data.deadline = date.today() + timedelta(days=3)
        self.data.rev = 1
        p.update(self.j, self.data, self.u)
        p.poll_deadlines()
        p.poll_deadlines()
        p.send_message("dm", 1, p.Message(body="Привіт"), self.other)
        with p.db.connect() as c:
            p.alert(c, 1, "Ціна 80 грн", f"2026-12-20:{self.j}:Site:ABC:80")
        feed = n.center(self.u)
        self.assertEqual(feed["unread"], 3)
        self.assertEqual({x["category"] for x in feed["items"]}, {"projects","chats","prices"})
        self.assertEqual(n.center({**self.u, "rights":{"chat":False}})["messages"], 0)
        tech = {**self.u, "role":"installer"}
        self.assertNotIn("prices", {x["category"] for x in n.center(tech)["items"]})
        self.assertNotIn("Ціна 80", str(p.overview(tech)["alerts"]))
        p.send_message("dm", 1, p.Message(body="Нове"), self.other)
        db.create_task(title="Доставка", assignee_id=1)
        n.acknowledge(n.Receipt(upto=feed["upto"],chat=feed["chat"]), self.u)
        latest = n.center(self.u)
        self.assertEqual(latest["unread"], 2)
        self.assertEqual(latest["messages"], 2)
        self.assertEqual(p.inbox(self.u), {"dm/2":2})
        n.acknowledge(n.Receipt(upto=latest["upto"],chat=latest["chat"]), self.u)
        self.assertEqual(n.center(self.u)["unread"], 0)
        self.assertEqual(p.inbox(self.u), {"dm/2":2})
        self.assertEqual(n.center(self.other)["unread"], 0)
        p.notification_preferences(n.Options(chats=False, sound=True), 1, self.u)
        p.send_message("dm", 1, p.Message(body="Ще одне"), self.other)
        self.assertEqual(n.center(self.u)["unread"], 0)
        self.assertTrue(n.center(self.u)["options"].sound)
        with self.assertRaises(HTTPException):
            p.notification_seen(n.Receipt(upto=1,chat=0), 2, self.u)
        p.change_stage(self.j, p.StageChange(stage=5,rev=2), self.u)
        self.assertFalse(any(x["category"]=="projects" for x in n.center(self.u)["items"]))

    def test_chat(self):
        m = p.Message(body="Привіт")
        mid = p.send_message("dm", 3, m, self.u)["id"]
        self.assertEqual(p.inbox(self.tech), {"dm/1": 1})
        self.assertEqual(p.inbox(self.other), {})
        self.assertEqual(p.messages("dm", 3, u=self.other), [])
        self.assertEqual(p.messages("dm", 1, u=self.tech)[0]["id"], mid)
        p.mark_seen("dm", 1, mid, self.tech)
        self.assertFalse(p.inbox(self.tech))
        p.send_message("project", self.j, m, self.tech)
        self.assertEqual(p.inbox(self.u), {f"project/{self.j}": 1})
        with self.assertRaises(HTTPException):
            p.messages("project", self.j, u=self.other)
        self.data.rev = 1
        self.data.team = []
        p.update(self.j, self.data, self.u)
        with self.assertRaises(HTTPException):
            p.send_message("project", self.j, m, self.tech)

    def test_thread_context_and_receipts(self):
        mid = p.send_message("dm", 3, p.Message(body="Тільки тут"), self.u)["id"]
        with self.assertRaises(HTTPException):
            p.send_message("team", 0, p.Message(body="quote", reply=mid), self.u)
        with self.assertRaises(HTTPException):
            p.send_message("dm", 2, p.Message(body="quote", reply=mid), self.u)
        reply = p.Message(body="@member#1 @member#2 глянь", reply=mid)
        rid = p.send_message("dm", 1, reply, self.tech)["id"]
        row = p.messages("dm", 3, after=mid, u=self.u)[0]
        self.assertEqual(row["quote"], "Тільки тут")
        self.assertEqual(row["mentions"], [1])
        self.assertTrue(p.inbox(self.u, True)["dm/3"]["mentioned"])
        self.assertFalse(p.inbox(self.other, True))
        info = p.chat_info("dm", 1, mid, rid, self.tech)
        self.assertEqual(info["readers"], [])
        p.mark_seen("dm", 3, rid, self.u)
        self.assertFalse(p.inbox(self.u, True)["dm/3"]["mentioned"])
        info = p.chat_info("dm", 1, mid, rid, self.tech)
        self.assertEqual(info["readers"], [dict(uid=1, upto=rid)])
        info = p.chat_info("project", self.j, 0, 0, self.u)
        self.assertEqual([x["id"] for x in info["members"]], [3])
        p.send_message("project", self.j, p.Message(body="@installer#30 @member#2"), self.u)
        self.assertFalse(p.inbox(self.tech, True)[f"project/{self.j}"]["mentioned"])

    def test_chat_documents(self):
        from io import BytesIO
        from starlette.datastructures import UploadFile

        file = UploadFile(BytesIO(b"%PDF-1.4"), filename="Кошторис.pdf")
        original = p.send_message("dm", 1, p.Message(body="Документи?"), self.tech)["id"]
        mid = p.add_media("dm", 3, file, self.u, reply=original)["id"]
        self.assertEqual(p.messages("dm", 1, u=self.tech)[-1]["quote"], "Документи?")
        download = p.get_media("dm", 1, mid, self.tech)
        self.assertEqual(download.body, b"%PDF-1.4")
        self.assertIn("attachment", download.headers["content-disposition"])
        self.assertIn(p.quote("Кошторис.pdf"), download.headers["content-disposition"])
        with self.assertRaises(HTTPException):
            p.get_media("dm", 1, mid, self.other)
        with self.assertRaises(HTTPException):
            p.add_media("dm", 3, UploadFile(BytesIO(b"text"), filename="a.html"), self.u)

    def test_team_history(self):
        for i in range(51):
            p.send_message("team", 0, p.Message(body=str(i)), self.u)
        page = p.messages("team", 0, u=self.tech)
        self.assertEqual(len(page), 50)
        self.assertEqual(
            p.messages("team", 0, before=page[0]["id"], u=self.tech)[0]["body"], "0"
        )
        self.assertEqual(p.messages("team", 0, after=page[-1]["id"], u=self.tech), [])

    def test_private_group(self):
        from io import BytesIO
        from starlette.datastructures import Headers, UploadFile

        data = p.Group(name="Test", members={3}, admins=set())
        gid = p.edit_group(data, u=self.u)["id"]
        self.assertEqual(p.groups(self.other), [])
        with self.assertRaises(HTTPException):
            p.membership(gid, True, self.other)
        mid = p.send_message("group", gid, p.Message(body="pin"), self.tech)["id"]
        with self.assertRaises(HTTPException):
            p.interact("group", gid, mid, "pin", self.tech)
        p.interact("group", gid, mid, "pin", self.u)
        p.interact("group", gid, mid, "👍", self.tech)
        info = p.chat_info("group", gid, 1, mid, self.tech)
        self.assertEqual(info["pin"], "pin")
        self.assertEqual(info["reactions"][0]["n"], 1)
        file = UploadFile(
            BytesIO(b"audio"), headers=Headers({"content-type": "audio/webm"})
        )
        fid = p.add_media("group", gid, file, self.tech)["id"]
        self.assertEqual(p.get_media("group", gid, fid, self.u).body, b"audio")
        p.membership(gid, False, self.tech)
        with self.assertRaises(HTTPException):
            p.get_media("group", gid, fid, self.tech)

    def test_public_group(self):
        data = p.Group(name="Sales", members=set(), admins=set(), public=True)
        gid = p.edit_group(data, u=self.u)["id"]
        self.assertTrue(p.groups(self.tech)[0]["join"])
        with self.assertRaises(HTTPException):
            p.messages("group", gid, u=self.tech)
        p.membership(gid, True, self.tech)
        with self.assertRaises(HTTPException):
            p.membership(gid, False, self.u)
        data.rev = 2
        data.members = {3}
        data.admins = {3}
        p.edit_group(data, gid, self.u)
        p.membership(gid, False, self.u)
        self.assertEqual(p.groups(self.tech)[0]["admins"], [3])

    def test_preview_access(self):
        p.send_message("dm", 3, p.Message(body="private"), self.u)
        p.send_message("project", self.j, p.Message(body="project"), self.u)
        self.assertFalse(p.inbox(self.other, True))
        preview = p.inbox(self.tech, True)
        self.assertEqual(preview["dm/1"]["snippet"], "private")
        self.assertEqual({k:v["unread"] for k,v in preview.items() if v["unread"]}, p.inbox(self.tech))
        self.assertEqual(p.inbox(self.u, True)["dm/3"]["unread"], 0)
        p.mark_seen("dm", 1, preview["dm/1"]["id"], self.tech)
        self.assertEqual(p.inbox(self.tech, True)["dm/1"]["unread"], 0)
        self.assertIn(f"project/{self.j}", p.inbox(self.tech, True))

    def test_activity_center(self):
        today = p.date.today()
        self.data.rev = 1
        self.data.items["a"].update(price=125, qty=4)
        self.data.meta = {"customer": "Камелія", "private": "hidden"}
        self.data.stage = 3
        p.update(self.j, self.data, self.u)
        oid = p.procurement(self.j, self.u)["orders"][0]["id"]
        p.delivery(oid, p.Delivery(version=1, status=2, tracking="20450000000001"), self.u)
        data = p.activity_feed(actor=1, job=self.j, start=today, end=today, u=self.u)
        self.assertEqual(data["events"][0]["order"], oid)
        self.assertIn("ТТН — → 20450000000001", data["events"][0]["action"])
        event = next(x["id"] for x in data["events"] if x["rev"] == 2)
        changes = p.activity_changes(event, self.u)
        self.assertIn(("100.0", "125.0"), [(x["old"], x["new"]) for x in changes])
        self.assertIn(("2.0", "4.0"), [(x["old"], x["new"]) for x in changes])
        self.assertNotIn("hidden", str(changes))
        self.assertNotIn("Камелія", str(p.activity_changes(event, dict(self.u, rights={"customers": False}))))
        self.assertFalse(p.activity_feed(actor=2, u=self.u)["events"])
        self.assertFalse(p.activity_feed(end=today-p.timedelta(days=1), u=self.u)["events"])
        self.assertFalse(p.activity_feed(job=self.j, u=self.other)["jobs"])
        self.assertFalse(p.activity_feed(u=self.other)["events"])
        with self.assertRaises(HTTPException):
            p.activity_changes(event, self.other)
        with self.assertRaises(HTTPException):
            p.activity_feed(u=self.tech)
        with p.db.connect() as c:
            p.audit(c, self.u, "Тільки адміністратор", self.j)
        self.assertNotIn("Тільки адміністратор", str(p.activity_feed(u=self.u)))
        self.assertIn("Тільки адміністратор", str(p.activity_feed(u=dict(self.other, role="admin"))))
        with patch.object(p.activity, "PAGE", 2):
            page = p.activity_feed(u=self.u)
            more = p.activity_feed(before=page["before"], u=self.u)
            self.assertEqual(page["events"] + more["events"], data["events"])

    def test_workspace_item(self):
        with patch.dict(os.environ, ONEC_DB_PATH=str(self.root / "onec.db")):
            with closing(p.onec.connect()) as c, c:
                c.executemany("INSERT INTO onec_items(ref_key,name,sku,deleted) VALUES(?,?,?,?)", [
                    ("active", "Камера", "A1", 0), ("old", "Стара", "A1", 1)])
                p.partner_index.mark_changed(c, p.partner_index.ITEMS)
            self.assertEqual(p.workspace_item("active", self.u)["name"], "Камера")
            with self.assertRaises(HTTPException) as exc:
                p.workspace_item("old", self.u)
            self.assertEqual(exc.exception.status_code, 404)

    def test_workspace_orders(self):
        self.data.stage = 3
        self.data.rev = 1
        p.update(self.j, self.data, self.u)
        oid = p.procurement(self.j, self.u)["orders"][0]["id"]
        p.scan_tracking(oid, p.TrackingScan(number="20450000000001", version=1), self.u)
        for query in ("2045 0000-0000 01", "bRAin", f"№{oid}", "#"+str(oid)):
            rows = p.workspace(query, self.u)["orders"]
            self.assertEqual([x["id"] for x in rows], [oid])
            self.assertNotIn("lines", rows[0])
        for other in (self.other, self.tech):
            self.assertFalse(p.workspace("20450000000001", other)["orders"])
        with self.assertRaises(HTTPException):
            p.workspace_item("item", self.tech)

    def test_workspace_access(self):
        self.data.meta = {"customer_ref": "C1", "customer": "Камелія"}
        self.data.rev = 1
        self.data.expires = p.date.today()
        p.update(self.j, self.data, self.u)
        self.assertEqual(len(p.workspace("КАМЕЛІЯ", self.u)["jobs"]), 1)
        self.assertFalse(p.workspace("Камелія", self.tech)["jobs"])
        limited = dict(self.u, rights={"customers": False})
        self.assertFalse(p.workspace("Камелія", limited)["jobs"])
        self.assertEqual(p.workspace("Test", limited)["jobs"][0]["customer"], "")
        self.assertFalse(p.workspace("Test", self.other)["jobs"])
        self.assertEqual(len(p.workspace("", self.u)["jobs"]), 1)
        with patch.object(p.onec, "get_partner", return_value={"ref_key": "C1"}):
            data = p.Sale(
                ref="C1",
                day=p.date.today(),
                document="12",
                description="Камера",
                cents=101,
            )
            p.sale(data, self.u)
            self.assertEqual(p.client("C1", self.u)["sales"][0]["cents"], 101)
            self.assertFalse(p.client("C1", self.other)["sales"])
            self.assertFalse(p.client("C1", self.other)["jobs"])
            with self.assertRaises(HTTPException):
                p.client("C1", self.tech)
            with self.assertRaises(HTTPException):
                p.sale(data, self.u)

    def test_customer_index(self):
        from crm.customers import customer_jobs

        self.data.meta = {"customer_ref": "C1"}
        self.data.rev = 1
        self.data.team = [2]
        p.update(self.j, self.data, self.u)
        self.assertEqual(
            customer_jobs("C1", self.other)[0]["total"],
            p.detail(self.j, self.u)["finance"]["total"],
        )
        self.assertFalse(customer_jobs("C2", self.other))
        self.data.rev = 2
        self.data.meta = {"customer_ref": "C2"}
        self.data.team = []
        self.data.lead = 2
        p.update(self.j, self.data, self.u)
        self.assertFalse(customer_jobs("C1", self.u))
        self.assertEqual(customer_jobs("C2", self.other)[0]["id"], self.j)
        p.archive(self.j, True, 3, self.u)
        self.assertFalse(customer_jobs("C2", self.u))
        self.assertFalse(customer_jobs("C2", dict(id=99, role="admin")))

    def test_approval_drafts(self):
        self.data.items.update({
            "c": dict(site=" brain ", price=50, qty=2, name="Кабель"),
            "d": dict(site="MTI", price=80, name="Мережа"),
            "e": dict(site="", price=120),
            "f": dict(site="MTI", price=0),
        })
        self.data.stage = 3
        self.data.rev = 1
        p.update(self.j, self.data, self.u)
        view = p.procurement(self.j, self.u)
        self.assertTrue(view["approved"])
        self.assertEqual({r["vendor"]: r["total"] for r in view["orders"]}, {"Brain": 300, "MTI": 80})
        self.assertEqual({r["key"] for r in view["available"]}, {"e", "f"})
        self.assertFalse(p.prepare_orders(self.j, 2, self.u)["ids"])
        for who in (self.other, self.tech):
            with self.assertRaises(HTTPException):
                p.prepare_orders(self.j, 2, who)
        self.data.items["a"]["price"] = 140
        self.data.items["e"]["site"] = "ELKO"
        self.data.rev = 2
        p.update(self.j, self.data, self.u)
        with self.assertRaises(HTTPException):
            p.prepare_orders(self.j, 2, self.u)
        self.assertEqual(len(p.prepare_orders(self.j, 3, self.u)["ids"]), 1)
        brain = next(r for r in p.procurement(self.j, self.u)["orders"] if r["vendor"] == "Brain")
        self.assertEqual(brain["open_total"], 300)
        self.assertEqual(brain["changes"][0]["fields"], {"price": 140})
        p.change_stage(self.j, p.StageChange(rev=3, stage=2), self.u)
        p.change_stage(self.j, p.StageChange(rev=4, stage=3), self.u)
        self.assertEqual(len(p.procurement(self.j, self.u)["orders"]), 3)

    def test_approval_preserves_manual_order(self):
        p.purchase(self.j, p.Purchase(vendor="Manual", keys=["a"], rev=1), self.u)
        p.change_stage(self.j, p.StageChange(rev=1, stage=3), self.u)
        self.assertEqual([r["vendor"] for r in p.procurement(self.j, self.u)["orders"]], ["Manual"])

    def test_confirmed_delivery_is_atomic(self):
        p.change_stage(self.j, p.StageChange(rev=1, stage=3), self.u)
        oid = p.procurement(self.j, self.u)["orders"][0]["id"]
        update = p.Delivery(version=1, status=3, post_all=True, nova=True, tracking="bad")
        with self.assertRaises(HTTPException):
            p.delivery(oid, update, self.u)
        self.assertFalse(p.warehouse(self.u))
        update.nova = False
        update.tracking = ""
        p.delivery(oid, update, self.u)
        for version in (1, 2):
            update.version = version
            with self.assertRaises(HTTPException):
                p.delivery(oid, update, self.u)
        self.assertEqual(len(p.warehouse(self.u)), 1)
        self.assertEqual(p.procurement(self.j, self.u)["orders"][0]["open_total"], 0)

    def test_order_prices_and_shortage_notice(self):
        from types import SimpleNamespace
        self.data.lead = self.other["id"]
        self.data.stage = 3
        self.data.rev = 1
        p.update(self.j, self.data, self.u)
        oid = p.procurement(self.j, self.u)["orders"][0]["id"]
        catalog = se.PartnerSyncEngine()
        with closing(catalog._connect()) as conn, conn:
            conn.executemany("INSERT INTO products(site_name,sku,price) VALUES(?,?,?)",
                             [("MTI", "A1", 50), ("Brain", "A1", 130)])
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(catalog=catalog)))
        self.assertEqual(p.order_prices(oid, request, self.u)["prices"], [130])
        with self.assertRaises(HTTPException):
            p.order_prices(oid, request, self.tech)
        with closing(catalog._connect()) as conn, conn:
            conn.execute("INSERT INTO products(site_name,sku,price) VALUES('Brain','A1',99)")
        self.assertEqual(p.order_prices(oid, request, self.u)["prices"], [None])
        number = "20450000000001"
        p.scan_tracking(oid, p.TrackingScan(number=number, version=1), self.u)
        p.receive(oid, 2, self.u, p.Receipt(number=number, counts=[1], partial=True))
        self.assertTrue(any("Camera × 1" in a["msg"] for a in p.overview(self.other)["alerts"]))

    def test_procurement(self):
        order = p.Purchase(vendor="Brain", keys=["a"], rev=1)
        for who in [self.tech, self.other]:
            with self.assertRaises(HTTPException):
                p.purchase(self.j, order, who)
        with self.assertRaises(HTTPException):
            p.purchase(self.j, p.Purchase(vendor="Brain", keys=["b"], rev=1), self.u)
        oid = p.purchase(self.j, order, self.u)["id"]
        with self.assertRaises(HTTPException):
            p.purchase(self.j, order, self.u)
        self.assertFalse(p.procurement(self.j, self.u)["available"])
        self.assertFalse(p.procurement(0, self.other)["orders"])
        self.data.items["a"]["price"] = 150
        self.data.rev = 1
        p.update(self.j, self.data, self.u)
        r = p.procurement(self.j, self.u)["orders"][0]
        self.assertTrue(r["changed"])
        self.assertEqual(r["total"], 200)
        d = p.Delivery(status=2, version=1, eta=p.date(2001, 1, 1), tracking="ABC")
        p.delivery(oid, d, self.u)
        with self.assertRaises(HTTPException):
            p.delivery(oid, d, self.u)
        with self.assertRaises(HTTPException):
            p.dashboard(self.u)
        dash = p.dashboard(dict(self.u, role="admin"))
        self.assertEqual(dash["orders"]["late"], 1)
        self.assertEqual(dash["orders"]["transit"], 1)
        p.delivery(oid, p.Delivery(version=2, status=4), self.u)
        self.assertEqual(len(p.procurement(self.j, self.u)["available"]), 1)

    def test_stock_locations(self):
        oid = p.purchase(self.j, p.Purchase(vendor="Brain", keys=["a"], rev=1), self.u)["id"]
        p.delivery(oid, p.Delivery(version=1, status=3, post_all=True), self.u)
        overview = lambda: p.warehouse_overview(self.u)
        aid = overview()["rows"][0]["id"]
        main = "Основний"
        self.assertEqual(overview()["rows"][0]["place"], main)
        with self.assertRaises(HTTPException):
            p.add_place(p.wh.Place(name="Схід"), self.tech)
        p.add_place(p.wh.Place(name="Схід"), self.u)
        with self.assertRaises(HTTPException):
            p.add_place(p.wh.Place(name=" схід "), self.u)
        minimum = p.wh.Minimum(place=main, amount=2)
        with self.assertRaises(HTTPException):
            p.set_minimum(aid, minimum, self.other)
        p.set_minimum(aid, minimum, self.u)
        self.assertEqual(overview()["levels"][0]["shortage"], "0")
        transfer = p.Move(version=1, action="transfer", destination="Схід", qty=1,
                          serial="sn1", warranty="2031-02-01")
        p.move(aid, transfer, self.u)
        with self.assertRaises(HTTPException):
            p.move(aid, transfer, self.u)
        self.assertEqual(float(overview()["levels"][0]["shortage"]), 1)
        self.assertFalse(p.warehouse_overview(self.other)["levels"])
        self.assertEqual({x["place"] for x in overview()["rows"]}, {main, "Схід"})
        p.move(aid, p.Move(version=2, action="reserve", qty=1), self.u)
        p.move(aid, p.Move(version=3, action="transfer", destination=main, qty=1), self.u)
        lot = next(x for x in overview()["rows"] if x["id"] == aid)
        self.assertEqual((lot["serial"], lot["warranty"], lot["state"]), ("SN1", "2031-02-01", 1))
        self.assertEqual(float(overview()["levels"][0]["shortage"]), 1)
        counts = [dict(asset=x["id"], version=x["version"], qty=0) for x in overview()["rows"]]
        def check(items, actor=self.u, place=main):
            return p.count_inventory(p.wh.Stocktake(place=place, counts=items), actor)
        before = overview()
        with self.assertRaises(HTTPException):
            check(counts, self.tech)
        with self.assertRaises(HTTPException):
            check(counts, place="Схід")
        with self.assertRaises(HTTPException):
            check(counts * 2)
        with self.assertRaises(HTTPException):
            check([counts[0], dict(counts[1], version=-1)])
        self.assertEqual(overview(), before)
        self.assertEqual(check(counts), dict(checked=2, differences=2))
        for row in overview()["rows"]:
            self.assertEqual(float(row["qty"]), 1)
            self.assertIn("факт 0", row["history"][0]["action"])

    def test_inventory_and_tracking(self):
        oid = p.purchase(self.j, p.Purchase(vendor="Brain", keys=["a"], rev=1), self.u)[
            "id"
        ]
        n = "20450000000001"
        p.delivery(oid, p.Delivery(version=1, status=2, tracking=n, nova=True), self.u)
        with patch.dict(os.environ, {"NOVA_POSHTA_API_KEY": "test"}), patch.object(
            p.httpx, "post"
        ) as post:
            post.return_value.json.return_value = {
                "success": True,
                "data": [{"Number": n, "Status": "Прибуло", "StatusCode": 7}],
            }
            p.track_shipments()
            p.track_shipments()
            self.assertEqual(len(p.overview(self.u)["alerts"]), 1)
            self.assertEqual(
                p.procurement(0, self.u)["orders"][0]["watch"]["status"], "Прибуло"
            )
        with self.assertRaises(HTTPException):
            p.receive(oid, 2, self.u)
        p.delivery(oid, p.Delivery(version=2, status=3), self.u)
        p.receive(oid, 3, self.u)
        with self.assertRaises(HTTPException):
            p.receive(oid, 3, self.u)
        with self.assertRaises(HTTPException):
            p.delivery(oid, p.Delivery(version=3, status=4), self.u)
        aid = p.warehouse(self.u)[0]["id"]
        self.assertFalse(p.warehouse(self.tech))

        def change(id, v, act):
            p.move(
                id,
                p.Move(
                    version=v,
                    action=act,
                    qty=1,
                    holder=3,
                    serial="ab1",
                    warranty=p.date.today(),
                ),
                self.u,
            )

        change(aid, 1, "reserve")
        rest = next(x for x in p.warehouse(self.u) if x["id"] != aid)
        with self.assertRaises(HTTPException):
            change(rest["id"], 1, "edit")
        change(aid, 2, "issue")
        self.assertEqual(p.warehouse(self.tech)[0]["days"], 0)
        self.assertNotIn("price", p.warehouse(self.tech)[0])
        change(aid, 3, "return")
        change(aid, 4, "issue")
        change(aid, 5, "install")
        self.assertEqual(p.warehouse(self.tech)[0]["state"], 3)
        self.assertEqual(sum(float(x["qty"]) for x in p.warehouse(self.u)), 2)

    def test_scan_tracking(self):
        oid = p.purchase(self.j, p.Purchase(vendor="Brain", keys=["a"], rev=1), self.u)[
            "id"
        ]

        def scan(n, v=1, user=self.u, replace=False):
            return p.scan_tracking(
                oid, p.TrackingScan(number=n, version=v, replace=replace), user
            )

        n = "20450000000001"
        for user in (self.other, self.tech):
            with self.assertRaises(HTTPException):
                scan(n, user=user)
        with self.assertRaises(HTTPException):
            scan("bad")
        scan(n)
        with self.assertRaises(HTTPException):
            scan(n)
        with self.assertRaises(HTTPException):
            scan("20450000000002", 2)
        scan("20450000000002", 2, replace=True)
        order = p.procurement(0, self.u)["orders"][0]
        self.assertEqual(order["watch"]["number"], order["tracking"])
        self.assertEqual(order["status"], 0)

    def test_receiving_check(self):
        oid = p.purchase(self.j, p.Purchase(vendor="Brain", keys=["a"], rev=1), self.u)[
            "id"
        ]
        n = "20450000000114"
        p.scan_tracking(oid, p.TrackingScan(number=n, version=1), self.u)

        def receive(counts, number=n, user=self.u):
            return p.receive(oid, 2, user, p.Receipt(number=number, counts=counts))

        for counts in [[1], [3], [2, 1]]:
            with self.assertRaises(HTTPException):
                receive(counts)
        with self.assertRaises(HTTPException):
            receive([2], "20450000000115")
        with self.assertRaises(HTTPException):
            receive([2], user=self.tech)
        self.assertEqual(p.warehouse(self.u), [])
        receive([2])
        self.assertEqual(p.procurement(0, self.u)["orders"][0]["status"], 3)
        with self.assertRaises(HTTPException):
            receive([2])
        self.assertEqual(len(p.warehouse(self.u)), 1)

    def test_partial_receipt(self):
        oid = p.purchase(self.j, p.Purchase(vendor="Brain", keys=["a"], rev=1), self.u)[
            "id"
        ]
        n = "20450000000011"
        p.scan_tracking(oid, p.TrackingScan(number=n, version=1), self.u)
        binding = p.Binding(code="AX001", line=0)
        p.barcodes(oid, binding, self.u)
        self.assertEqual(p.barcodes(oid, None, self.u)[0]["indices"], [0])
        with self.assertRaises(HTTPException):
            p.barcodes(oid, binding, self.other)
        data = p.Receipt(number=n, counts=[1], partial=True)
        p.save_count(oid, 2, data, self.u)
        with self.assertRaises(HTTPException):
            p.save_count(oid, 2, data, self.u)
        self.assertEqual(p.procurement(0, self.u)["orders"][0]["draft"], [1])
        self.assertFalse(p.receive(oid, 3, self.u, data)["complete"])
        order = p.procurement(0, self.u)["orders"][0]
        self.assertEqual(order["remaining"], [1])
        self.assertTrue(order["partial"])
        self.assertIsNone(order["draft"])
        with self.assertRaises(HTTPException):
            p.receive(oid, 4, self.u, p.Receipt(number=n, counts=[2]))
        self.assertTrue(p.receive(oid, 4, self.u, data)["complete"])
        self.assertEqual(len(p.warehouse(self.u)), 2)
        self.assertTrue(p.procurement(0, self.u)["orders"][0]["posted"])

    def test_summary_backfill_and_permissions(self):
        db.ex("DROP TABLE job_summary")
        p.init()
        p.init()
        self.assertEqual(p.overview(self.u)["jobs"][0]["total"], 315)
        self.assertNotIn("total", p.overview(self.tech)["jobs"][0])
        self.data.rev = 1
        self.data.team = [2]
        self.data.items["a"]["qty"] = 1
        p.update(self.j, self.data, self.u)
        self.assertFalse(p.overview(self.tech)["jobs"])
        self.assertEqual(p.overview(self.other)["jobs"][0]["total"], 195)
        p.rollback(self.j, 1, 2, self.u)
        self.assertEqual(p.overview(self.other)["jobs"][0]["total"], 315)

    def test_model_index_refresh(self):
        engine = se.PartnerSyncEngine()
        if not engine.fts:
            self.skipTest("No FTS5")
        from contextlib import closing

        with closing(engine._connect()) as c, c:
            for sku, name in [
                ("X", "HDD ST-4000 VX016"),
                ("ST4000VX016", "HDD"),
                ("Y", "ST4000VX0160"),
            ]:
                c.execute(
                    "INSERT INTO products(sku,name,site_name,price) VALUES(?,?,?,?)",
                    (sku, name, sku, 80),
                )
        engine._init_db()
        self.assertEqual(
            [r[0] for r in engine.search_product("ST4000VX016")], ["ST4000VX016", "X"]
        )
        self.assertEqual(
            [r[0] for r in engine.search_product("st-4000vx016", site="X")], ["X"]
        )
        with closing(engine._connect()) as c, c:
            c.execute("UPDATE products SET name='New ST4000VX016' WHERE sku='Y'")
        self.assertEqual(len(engine.search_product("ST4000VX016")), 3)
        engine._init_db()
        self.assertEqual(len(engine.search_product("ST4000VX016")), 3)
