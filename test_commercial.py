import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from crm import db, sales_store as store
import projects


from contextlib import contextmanager


@contextmanager
def postgres_server():
    try:
        import pgserver
    except ImportError:
        raise unittest.SkipTest(
            "Install pgserver and psycopg[binary] for PostgreSQL integration"
        )
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as data:
        import socket, subprocess, secrets

        binaries = Path(pgserver.__file__).parent / "pginstall/bin"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        password = secrets.token_hex(20)
        pw = Path(data) / "pw"
        pw.write_text(password)
        subprocess.run(
            [
                binaries / "initdb",
                "-D",
                folder,
                "-U",
                "postgres",
                "-A",
                "scram-sha-256",
                "--pwfile",
                str(pw),
                "-E",
                "UTF8",
                "--no-locale",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        ctl = [binaries / "pg_ctl", "-D", folder, "-w"]
        subprocess.run(
            ctl
            + [
                "-l",
                str(Path(data) / "pg.log"),
                "-o",
                f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''",
                "start",
            ],
            check=True,
        )
        try:
            yield f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres"
        finally:
            subprocess.run(ctl + ["stop"], check=True)


class MigrationTest(unittest.TestCase):
    def test_postgres(self):
        with postgres_server() as server, tempfile.TemporaryDirectory() as data:
            with patch.object(
                projects.kp_templates, "DB_PATH", str(Path(data) / "templates.db")
            ), patch.object(
                db.settings, "DB_PATH", str(Path(data) / "crm.db")
            ), patch.object(
                store, "DSN", ""
            ), patch.dict(
                "os.environ", ONEC_DB_PATH=str(Path(data) / "directory.db")
            ):
                db.init()
                projects.init()
                store.add(("a", "2026-01-01", "A", "Тест", 10**12, 1))
                legacy = db.create_task(title="До переходу")
                db.ex(
                    "INSERT INTO comments(task_id,text,created_at) VALUES(?,?,?)",
                    (legacy, "Старий коментар", db.now()),
                )
                kt = projects.kp_templates
                quote = kt.save_template(
                    dict(
                        name="Камери",
                        show_retail=True,
                        items=[
                            dict(name="Камера", qty=2, purchase=100, markup_pct=25),
                            dict(name="Кабель", discount_pct=5),
                        ],
                    )
                )
                removed = kt.save_template(dict(name="Архів"))["id"]
                kt.delete_template(removed)
                store.DSN = server
                projects.init()
                tpl = kt.get_template(quote["id"])
                self.assertEqual(
                    [x["name"] for x in tpl["items"]], ["Камера", "Кабель"]
                )
                self.assertEqual(tpl["items"][1]["discount_pct"], 5)
                self.assertEqual(tpl["items"][0]["markup_pct"], 25)
                self.assertGreater(kt.save_template(dict(name="Новий"))["id"], removed)
                tpl["items"].reverse()
                kt.save_template(tpl, "Іван")
                self.assertEqual(
                    kt.get_template(quote["id"])["items"][0]["name"], "Кабель"
                )
                self.assertEqual(len(kt.list_templates()), 2)
                kt.delete_template(quote["id"])
                self.assertFalse(kt.get_template(quote["id"]))
                self.assertEqual(projects.db.q("SELECT * FROM kp_template_items"), [])
                store.add(("a", "2026-01-02", "B", "Other", 1, 2))
                projects.init()
                self.assertEqual(
                    [x["id"] for x in store.list_sales("a", True, 1)], [2, 1]
                )
                self.assertEqual(
                    [x["cents"] for x in store.list_sales("a", False, 1)], [10**12]
                )
                with self.assertRaises(store.Duplicate):
                    store.add(("a", "2026-01-02", "B", "Other", 1, 1))
                with sqlite3.connect(":memory:") as dst:
                    dst.executescript(projects.SCHEMA)
                    store.snapshot(dst)
                    self.assertEqual(
                        dst.execute("SELECT count(*) FROM client_sales").fetchone()[0],
                        2,
                    )
                self.assertEqual(db.get_task(legacy)["title"], "До переходу")
                self.assertEqual(
                    projects.db.q("SELECT text FROM comments")[0]["text"],
                    "Старий коментар",
                )
                from test_identity import exercise_accounts

                exercise_accounts(self)
                from crm.check_install import verify_storage

                self.assertEqual(verify_storage(), 35)
                self.check_directory()
                with self.assertRaisesRegex(RuntimeError, "different CRM"):
                    verify_storage()
                self.check_core(Path(data))
                self.project_cases(store.DSN)
                with patch.object(
                    store, "COMPANY", "other-company-2"
                ), self.assertRaises(RuntimeError):
                    projects.init()
                with patch.object(store, "DSN", ""), self.assertRaises(RuntimeError):
                    projects.init()
                with patch.object(
                    db.settings, "DB_PATH", str(Path(data) / "another.db")
                ):
                    db.init()
                    with self.assertRaises(RuntimeError):
                        projects.init()

    def project_cases(self, server):
        import psycopg
        import test_projects

        class PgCases(test_projects.ProjectTests):
            def setUp(self):
                super().setUp()
                database = "work_" + self._testMethodName
                with psycopg.connect(server, autocommit=True) as pg:
                    pg.execute(
                        psycopg.sql.SQL("CREATE DATABASE {}").format(
                            psycopg.sql.Identifier(database)
                        )
                    )
                store.DSN = server.rsplit("/", 1)[0] + "/" + database
                directory = patch.dict(
                    "os.environ", ONEC_DB_PATH=str(self.root / "onec.db")
                )
                directory.start()
                self.addCleanup(directory.stop)
                projects.init()

            def test_profile_upgrade(self):
                from crm import bot, administration, identity
                from crm import project_store as work
                import json

                with store.connect() as pg:
                    pg.execute("""DROP VIEW crm_work_v1.identity_versions;
                         DROP TABLE crm_work_v1.profile_photos,crm_work_v1.admin_history,
                         crm_work_v1.kv,crm_work_v1.tg_users,crm_work_v1.users;
                         DROP FUNCTION crm_work_v1.profile_changed()""")
                db.ex("DELETE FROM kv WHERE key=?", (work.profile_schema.KEY,))
                db.kv_set("admin.profile", json.dumps({"name": "Тестова компанія"}))
                db.kv_set("admin.logo", json.dumps("data:image/png;base64,AAAA"))
                name = "u1_abcdefgh.png"
                (db.avatars_dir() / name).write_bytes(b"legacy")
                db.ex(
                    "UPDATE users SET name=?,avatar=?,tg_username=? WHERE id=1",
                    ("Богдан", name, "worker"),
                )
                db.init()
                projects.init()
                self.assertEqual(administration.public()["name"], "Тестова компанія")
                self.assertTrue(administration.public()["logo"])
                self.assertEqual(
                    work.q1("SELECT data FROM profile_photos WHERE user_id=1")["data"],
                    b"legacy",
                )
                bot.remember_tg_user(
                    {"id": 5000000001, "username": "worker"}, 5000000001
                )
                self.assertEqual(
                    work.q1("SELECT tg_user_id FROM users WHERE id=1")["tg_user_id"],
                    5000000001,
                )
                work.ex("UPDATE users SET name=? WHERE id=1", ("Богдан К.",))
                work.kv_set("admin.profile", json.dumps({"name": "Оновлено"}))
                db.kv_set("admin.profile", "{}")
                projects.init()
                self.assertEqual(administration.public()["name"], "Оновлено")
                self.assertEqual(identity.login_user("1")["name"], "Богдан К.")
                self.assertEqual(
                    db.q1("SELECT name FROM users WHERE id=1")["name"], "Богдан"
                )
                self.assertEqual(work.q1("SELECT count(*) n FROM tg_users")["n"], 1)
                with store.connect() as pg:
                    pg.execute(
                        "DROP TABLE crm_work_v1.profile_photos,crm_work_v1.users"
                    )
                with self.assertRaisesRegex(
                    RuntimeError, "Missing PostgreSQL profiles"
                ):
                    projects.init()

            def test_upgrade_from_project_only_schema(self):
                # This fixture owns a dedicated disposable database.
                with store.connect() as pg:
                    pg.execute("DROP TABLE crm_work_v1.comments, crm_work_v1.tasks")
                db.ex("DELETE FROM kv WHERE key=?", (projects.db.TASK_KEY,))
                db.ex(
                    "INSERT INTO tasks(id,title,assignee_id,created_at,updated_at) VALUES(55,'Монтаж',1,?,?)",
                    (db.now(), db.now()),
                )
                db.ex(
                    "INSERT INTO comments(task_id,user_id,text,created_at) VALUES(55,1,'Готово',?)",
                    (db.now(),),
                )
                projects.init()
                self.assertEqual(db.get_task(55)["assignee_id"], 1)
                self.assertEqual(db.create_task(title="Новий запис"), 56)
                projects.db.ex(
                    "UPDATE tasks SET title=? WHERE id=?", ("Зміна після переходу", 55)
                )
                projects.init()
                self.assertEqual(db.get_task(55)["title"], "Зміна після переходу")
                self.assertEqual(
                    projects.db.q1("SELECT count(*) n FROM comments")["n"], 1
                )
                self.assertEqual(projects.detail(self.j, self.u)["rev"], 1)
                with store.connect() as pg:
                    pg.execute("DROP TABLE crm_work_v1.comments, crm_work_v1.tasks")
                with self.assertRaisesRegex(RuntimeError, "Restore missing task"):
                    projects.init()

            def test_concurrent_edit(self):
                from concurrent.futures import ThreadPoolExecutor
                from fastapi import HTTPException

                def change(i):
                    try:
                        data = self.data.model_copy(
                            update={"rev": 1, "name": f"Edit {i}"}
                        )
                        projects.update(self.j, data, self.u)
                        return 200
                    except HTTPException as error:
                        return error.status_code

                with ThreadPoolExecutor(max_workers=6) as pool:
                    codes = list(pool.map(change, range(6)))
                self.assertEqual(sorted(codes), [200, 409, 409, 409, 409, 409])
                projects.init()
                self.assertEqual(projects.detail(self.j, self.u)["rev"], 2)

        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(PgCases).run(result)
        self.assertTrue(
            result.wasSuccessful(),
            "\n".join(
                str(case) + "\n" + reason
                for case, reason in result.errors + result.failures
            ),
        )

    def check_core(self, root):
        import onec
        from crm.migrate_core import migrate
        from crm import partner_index
        from psycopg.errors import DuplicateSchema

        partner_file = root / "onec.db"
        with patch.dict("os.environ", ONEC_DB_PATH=str(partner_file)):
            c = onec.connect()
            with c:
                c.execute(
                    "INSERT INTO onec_meta VALUES(?,?)",
                    (partner_index.BINDING, db.kv_get(store.KEY)),
                )
                c.execute(
                    "INSERT INTO onec_partners(ref_key,name,details) VALUES('C1','Камелія','{}')"
                )
            c.close()
        db.ex(
            "INSERT INTO users(id,name,login,password_hash,created_at) VALUES(8,'Іван','member','',?)",
            (db.now(),),
        )
        db.ex("INSERT INTO docs(data) VALUES(?)", (bytes(range(256)),))
        db.ex(
            "INSERT INTO jobs(owner,rev,payload,modified) VALUES(8,1,'{}',?)",
            (db.now(),),
        )
        with self.assertRaisesRegex(ValueError, "summary"):
            migrate(db.settings.DB_PATH, partner_file, True)
        db.ex("INSERT INTO job_summary(job,rev,name) VALUES(1,1,'Проєкт')")
        self.assertEqual(migrate(db.settings.DB_PATH, partner_file)["docs"], 1)
        result = migrate(db.settings.DB_PATH, partner_file, True)
        self.assertEqual(result["onec_partners"], 1)
        self.assertEqual(result["jobs"], 1)
        with self.assertRaises(DuplicateSchema):
            migrate(db.settings.DB_PATH, partner_file, True)
        with store.connect() as pg:
            row = pg.execute(
                "INSERT INTO crm_stage_v2.users(login,name,password_hash,created_at) VALUES('test','test','','') RETURNING id"
            ).fetchone()
            self.assertEqual(row["id"], 9)

    def check_directory(self):
        import io
        import onec
        import openpyxl
        from crm import partner_index

        wb = openpyxl.Workbook()
        wb.active.append(["Код", "Найменування", "ЄДРПОУ", "Телефон"])
        wb.active.append(["A1", "Камелія", "12345678", "101"])
        wb.active.append(["A2", "Камелія сервіс", "98765432", "102"])
        buf = io.BytesIO()
        wb.save(buf)
        self.assertTrue(onec.import_excel(buf.getvalue(), "partners")["ok"])
        self.assertEqual(onec.search_partners("КАМЕЛІЯ")[0]["code"], "A1")
        self.assertEqual(onec.search_partners("12345678")[0]["ref_key"], "code:A1")
        self.assertEqual(onec.get_partner("code:A1")["details"]["Телефон"], "101")
        self.assertFalse(onec.search_partners("!!!"))
        from crm.customers import directory
        admin = {"role": "admin", "id": 1}
        self.assertEqual(directory("КАМЕЛІЯ", sort="-code", u=admin)["rows"][0]["code"], "A2")
        self.assertEqual(directory("9876", u=admin)["total"], 1)
        with store.connect() as pg:
            self.assertEqual(
                pg.execute("SELECT count(*) AS n FROM partner_directory").fetchone()[
                    "n"
                ],
                2,
            )
        wb = openpyxl.Workbook()
        wb.active.append(["Код", "Найменування", "Од. вим.", "Тариф", "Артикул"])
        wb.active.append(["R101", "Монтаж камери", "год", "1 200,50 грн", "AB-100"])
        buf = io.BytesIO()
        wb.save(buf)
        self.assertTrue(onec.import_excel(buf.getvalue(), "items")["ok"])
        self.assertEqual(onec.search_items("МО")[0]["rate"], 1200.5)
        self.assertEqual(onec.search_items("ab100")[0]["unit"], "год")
        self.assertEqual(onec.match_items([{"sku": "AB100"}])[0]["status"], "sku")
        with store.connect() as pg:
            before = pg.execute(
                "SELECT items_generation FROM partner_generation"
            ).fetchone()
        self.assertTrue(onec.link_item("Brain", "local", "code:R101")["ok"])
        product = {"site": "Brain", "sku": "local"}
        self.assertEqual(onec.match_items([product])[0]["status"], "linked")
        with store.connect() as pg:
            self.assertEqual(
                before,
                pg.execute(
                    "SELECT items_generation FROM partner_generation"
                ).fetchone(),
            )
            self.assertEqual(
                pg.execute("SELECT rate FROM bas_rates").fetchone()["rate"], 1200.5
            )
        items = [
            dict(
                Ref_Key="work",
                Code="R101",
                Description="Монтаж камери",
                Price=1400,
                Unit="шт",
            )
        ]
        partners = [
            dict(Ref_Key="new", Code="N1", Description="Тестовий клієнт"),
            dict(
                Ref_Key="deleted",
                Code="D1",
                Description="Тестовий архів",
                DeletionMark=True,
            ),
            dict(
                Ref_Key="folder", Code="F1", Description="Тестова група", IsFolder=True
            ),
        ]
        with patch.object(
            onec, "fetch_all", side_effect=[items, partners]
        ), patch.object(store, "connect", side_effect=OSError("offline")):
            self.assertTrue(onec.sync()["ok"])
            with self.assertRaises(OSError):
                onec.search_partners("Камелія")
        with store.connect() as pg:
            self.assertEqual(
                pg.execute("SELECT rate FROM bas_rates").fetchone()["rate"], 1200.5
            )
        self.assertEqual(onec.search_items("R101")[0]["rate"], 1400)
        self.assertEqual(onec.match_items([product])[0]["onec"]["ref_key"], "work")
        self.assertFalse(onec.search_partners("Камелія"))
        self.assertEqual([r["code"] for r in onec.search_partners("ТЕСТ")], ["N1"])
        self.assertEqual(onec.get_partner("new")["details"]["Code"], "N1")
        projects.init()
        self.assertEqual(onec.search_partners("N1")[0]["ref_key"], "new")
        c = onec.connect()
        with c:
            c.execute(
                "UPDATE onec_meta SET value='wrong' WHERE key=?",
                (partner_index.BINDING,),
            )
        c.close()
        with self.assertRaisesRegex(RuntimeError, "different CRM"):
            partner_index.init()


class LocalPartnerTest(unittest.TestCase):
    def test_local_search(self):
        import onec

        with tempfile.TemporaryDirectory() as folder, patch.dict(
            "os.environ", ONEC_DB_PATH=str(Path(folder) / "onec.db")
        ), patch.object(store, "DSN", ""):
            c = onec.connect()
            with c:
                c.executemany(
                    "INSERT INTO onec_partners(ref_key,name,name_norm,code,ipn) VALUES(?,?,?,?,?)",
                    [
                        ("1", "Аква", "аква", "123", ""),
                        ("2", "123", "123", "X", "123"),
                        ("3", "А_Б", "а_б", "Y", ""),
                        ("4", "АББ", "абб", "Z", ""),
                    ],
                )
            c.close()
            self.assertEqual(
                [r["ref_key"] for r in onec.search_partners("123")], ["1", "2"]
            )
            self.assertEqual([r["ref_key"] for r in onec.search_partners("А_Б")], ["3"])
            self.assertEqual(onec.get_partner("1")["details"], {})
            self.assertEqual(onec.search_partners("%"), [])
