"""Exercise the real CRM over loopback with disposable databases and synthetic data."""
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent
SERVER = """
import socket
from contextlib import closing
from pathlib import Path
import uvicorn
from app import app, engine
with closing(engine._connect()) as c, c:
    c.execute("INSERT INTO products(sku,name,site_name,price,in_stock) VALUES(?,?,?,?,?)",
              ("ST4000VX016", "Seagate SkyHawk", "Demo", 4100, "10+"))
    engine._reindex(c)
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    class TestServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                Path("port.tmp").write_text(str(sock.getsockname()[1]))
                Path("port.tmp").replace("port")
    TestServer(uvicorn.Config(app, log_level="error", access_log=False)).run(sockets=[sock])
"""


@unittest.skipUnless(os.getenv("CRM_CHROMIUM_PATH"), "Set CRM_CHROMIUM_PATH for UI checks")
class WorkspaceFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        tmp = Path(folder.name)
        for pattern in ("*.py", "crm/*.py", "static/*", "crm/static/*", "templates/*.html"):
            for src in ROOT.glob(pattern):
                if src.is_file() and src.suffix in {".py", ".css", ".html", ".js", ".webmanifest", ".svg", ".png"}:
                    dest = tmp / src.relative_to(ROOT)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dest)
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "USERPROFILE", "HOME", "LOCALAPPDATA", "TEMP", "TMP", "LANG"}}
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        cls.issuer = Ed25519PrivateKey.generate()
        env["CRM_LICENSE_PUBLIC_KEY"] = cls.issuer.public_key().public_bytes_raw().hex()
        cls.password = secrets.token_urlsafe()
        env.update(CRM_CHROMIUM_PATH=os.environ["CRM_CHROMIUM_PATH"],
                   CRM_ADMIN_PASSWORD=cls.password, ADMIN_PASSWORD=cls.password,
                   SYNC_INTERVAL_HOURS="0", PYTHONUTF8="1")
        server = subprocess.Popen([sys.executable, "-c", SERVER], cwd=tmp, env=env)
        cls.addClassCleanup(server.wait, timeout=10)
        cls.addClassCleanup(server.terminate)
        for _ in range(300):
            if server.poll() is not None:
                raise RuntimeError("Test server exited")
            if (tmp / "port").exists() and (tmp / "port").read_text():
                break
            time.sleep(.05)
        else:
            raise RuntimeError("Test server startup timed out")
        cls.url = "http://127.0.0.1:" + (tmp / "port").read_text()
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.environ["CRM_CHROMIUM_PATH"])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = page = self.browser.new_page(
            base_url=self.url, viewport={"width": 1280, "height": 850},
            http_credentials={"username": "admin", "password": self.password, "origin": self.url})
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append((page.url, str(e))))
        page.on("response", lambda r: self.errors.append((r.url, r.status)) if r.status >= 500 else None)
        page.goto("/crm/")
        page.locator("#loginForm [name=login]").fill("admin")
        page.locator("#loginForm [name=password]").fill(self.password)
        page.locator("#loginForm [name=password]").press("Enter")
        page.locator(".dash-hero").wait_for()

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_project_milestones_and_order_import(self):
        from io import BytesIO
        from PIL import Image
        page = self.page
        page.goto("/projects")
        page.locator('[data-fn="tab:flow"]').click()
        page.locator("#pf-q").wait_for()
        page.locator("#create").click()
        page.locator('#newEstimate [name=name]').fill("Сервіс Північ 91")
        page.locator('#newEstimate [name=customer]').fill("Тест")
        page.locator('#newEstimate [name=source]').fill("Сайт")
        page.locator('#newEstimate [type=submit]').click()
        expect(page.locator('#pf-save [name=source]')).to_have_value("Сайт")
        job = int(page.url.split("flowjob=")[1])
        page.locator('[data-pf=back]').click()
        page.locator('#pf-q').fill("Північ 91")
        page.locator(f'[data-pf="open:{job}"]').click()
        page.locator('#pf-save [name=source]').fill("Телефон")
        page.locator('#pf-save [name=start]').fill("2027-01-04")
        page.locator('#pf-save [name=finish]').fill("2027-01-05")
        page.locator('#pf-save [name=contractor]').fill("Бригада")
        picture = BytesIO()
        Image.new("RGB", (40, 40)).save(picture, "PNG")
        page.locator('#pf-photo [name=file]').set_input_files(
            dict(name="test.png",mimeType="image/png",buffer=picture.getvalue()))
        page.locator("#pf-photo button").click()
        expect(page.locator("#pf-gallery img")).to_be_visible()
        expect(page.locator('#pf-save [name=source]')).to_have_value("Телефон")
        for box in page.locator('#pf-save [name=checks]').all():
            box.check()
        page.once("dialog", lambda d: d.accept())
        page.locator('[value="advance"]').click()
        expect(page.locator("#pf-message")).to_contain_text("Віху завершено")
        page.locator('[data-pf="view:orders"]').click()
        csv = ("Дата;Номер;Покупець;Сума;Проект\n"
               "01.01.2027;000010;Тест;150,15;Сервіс Північ 91\n"
               "01.01.2027;000011;Тест;100,20;\n").encode()
        page.locator("#pf-file").set_input_files(dict(name="test.csv",mimeType="text/csv",buffer=csv))
        expect(page.locator('#pf-dialog [name=project0]')).to_have_value(f"{job} · Сервіс Північ 91")
        page.locator('#pf-dialog [name=project1]').fill(str(job))
        page.locator('#pf-dialog button[type=submit]').click()
        expect(page.locator("#pf-message")).to_contain_text("Оновлено · 2")
        page.set_viewport_size({"width":375,"height":812})
        page.locator("#pf-q").fill("Сервіс Північ 91")
        expect(page.locator("#pf-results")).to_contain_text("250,35")
        page.locator('#pf-results [data-pf^="edit:"]').first.click()
        page.locator('#pf-dialog [name=paid]').fill("10")
        page.locator('#pf-dialog button[type=submit]').click()
        expect(page.locator("#pf-message")).to_contain_text("Оновлено · 1")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.locator('[data-pf="view:schedule"]').click()
        page.locator(f'[data-pf="open:{job}"]').click()
        expect(page.locator('#pf-save [name=start]')).to_have_value("2027-01-04")
        expect(page.locator('#pf-job-orders')).to_contain_text("250,35")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))


    def test_director_and_financial_close(self):
        from datetime import date
        from io import BytesIO
        from PIL import Image
        page=self.page
        job=page.request.post("/api/projects",data=dict(name="Поділ · звірка",stage=4)).json()["id"]
        today=date.today().isoformat()
        docs=[dict(job=job,version=0,order=dict(number="BAS95-"+str(i),customer="Магазин",
                amount=amount,paid=amount,day=today)) for i,amount in enumerate(["225.50","135.45"])]
        self.assertTrue(page.request.post("/api/projects/flow/bas/apply",data=dict(lines=docs)).ok)
        pic=BytesIO()
        Image.new("RGB",(20,20)).save(pic,"PNG")
        self.assertTrue(page.request.post(f"/api/projects/flow/{job}/report",multipart={
            "file":dict(name="site.png",mimeType="image/png",buffer=pic.getvalue())}).ok)
        self.assertTrue(page.request.put(f"/api/projects/flow/{job}",data=dict(
            rev=1,version=0,checks=list(range(6)),advance=True,settings=dict(
                contractor="Команда",schedule=dict(start=today,finish=today)))).ok)
        page.goto("/projects?section=director")
        expect(page.locator("#dc-projects")).to_be_visible()
        page.locator("#dc-q").fill("Поділ · звірка")
        page.locator("#dc-list a",has_text="Поділ · звірка").click()
        review=page.locator("#pf-review")
        expect(review).to_contain_text("Продажі в журналі не збігаються")
        for i,(kind,amount) in enumerate([("goods","360.95"),("paid","360.95"),("purchases","170.35")],1):
            review.locator('[data-dc="add"]').click()
            dialog=page.locator("dialog.dc-modal")
            dialog.locator('[name=kind]').select_option(kind)
            dialog.locator('[name=amount]').fill(amount)
            dialog.locator(".primary").click()
            expect(review.locator("summary").first).to_contain_text(f"· операцій {i}")
        expect(review).to_contain_text("Продажі й оплати збігаються")
        for check in page.locator('#pf-save [name=checks]').all():
            check.check()
        page.locator('#pf-save [value=advance]').click()
        dialog=page.locator("dialog.dc-modal")
        dialog.locator('[name=outcome]').fill("Монтаж вчасно")
        dialog.locator('[name=verified]').check()
        dialog.locator(".primary").click()
        expect(review).to_contain_text("Фінанси закрито")
        expect(review).to_contain_text("Монтаж вчасно")
        expect(review.locator('[data-dc=add]')).to_have_count(0)
        page.set_viewport_size({"width":375,"height":812})
        page.goto("/projects?section=director")
        page.locator("#dc-period").select_option(today[:7]+"-01")
        page.locator('[data-risk=verified]').click()
        expect(page.locator("#dc-list")).to_contain_text("Поділ · звірка")
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),375)
        page.locator("#dc-list a",has_text="Поділ · звірка").click()
        review.locator('[data-dc=reopen]').click()
        dialog.locator('[name=reason]').fill("Уточнення витрат")
        dialog.locator(".primary").click()
        expect(review).to_contain_text("Уточнення витрат")
        expect(page.locator('#pf-save [name=checks]:checked')).to_have_count(0)
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),375)


    def test_receivables_and_project_brief(self):
        page = self.page
        page.set_viewport_size({"width": 375, "height": 812})
        created = page.request.post("/api/projects", data=dict(name="Проєкт огляду", priority="urgent"))
        self.assertTrue(created.ok)
        page.goto("/projects?section=finance")
        expect(page.locator("#finReport")).to_contain_text("Вік неоплачених продажів")
        page.locator(".fin details > summary").first.click()
        page.locator("#agingRule select").select_option("31")
        page.locator("#agingRule button").click()
        expect(page.locator("#agingRule")).to_contain_text("Увімкнено від 31")
        page.reload()
        expect(page.locator("#agingRule select")).to_have_value("31")
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 375)
        page.goto("/projects")
        page.locator('[data-fn="tab:assistant"]').click()
        page.locator("#askTopics button").first.click()
        expect(page.locator("#askResult")).to_contain_text("Проєкт огляду")
        expect(page.locator("#askResult")).to_contain_text("Локальний пошук")
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 375)

    def test_help_center(self):
        page = self.page
        page.goto("/search")
        page.locator("[data-cvwork=help]").wait_for()
        page.locator("#q").fill("ST4000VX016")
        page.keyboard.press("F1")
        dialog = page.locator(".cv-help")
        expect(dialog.locator("details[open]")).to_contain_text("ST4000VX016")
        query = dialog.get_by_role("searchbox")
        query.fill("1c роботу")
        expect(dialog.locator("details[open]")).to_contain_text("1 400 грн")
        query.fill("невідомийзапит")
        dialog.get_by_text("Скинути пошук").click()
        expect(query).to_have_value("")
        dialog.get_by_role("button", name="Постачання").click()
        query.fill("ttn")
        expect(dialog.locator("details")).to_have_count(1)
        expect(dialog.locator("details a")).to_have_attribute("href", "/projects?section=orders")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(page.locator("#q")).to_have_value("ST4000VX016")
        page.set_viewport_size({"width": 320, "height": 690})
        page.locator("[data-more]").click()
        page.locator("[data-cvwork=help]").click()
        expect(dialog.locator("summary").first).to_be_visible()
        self.assertTrue(dialog.evaluate("el=>el.scrollWidth<=el.clientWidth && el.getBoundingClientRect().right<=innerWidth"))
        dialog.locator("[data-return]").first.click()
        expect(dialog).to_have_count(0)
        page.goto("/crm/?view=board")
        page.locator("#newTaskBtn:enabled").click()
        title = page.locator("#taskForm [name=title]")
        title.fill("Зберегти чернетку")
        page.keyboard.press("F1")
        expect(dialog.locator("summary").first).to_be_visible()
        page.keyboard.press("Escape")
        expect(title).to_have_value("Зберегти чернетку")

    def test_manager_walkthrough(self):
        from pypdf import PdfReader

        page = self.page
        password = secrets.token_urlsafe()
        created = page.request.post("/crm/api/users", data=dict(
            login="guide-manager", name="Менеджер", password=password, role="member"))
        self.assertTrue(created.ok)
        self.assertTrue(page.request.post("/crm/api/logout").ok)
        page.goto("/crm/")
        page.locator("#loginForm [name=login]").fill("guide-manager")
        page.locator("#loginForm [name=password]").fill(password)
        page.locator("#loginForm [name=password]").press("Enter")
        page.locator(".dash-hero").wait_for()
        page.locator("[data-cvwork=help]").click()
        expect(page.locator(".cv-help summary").first).to_be_visible()
        expect(page.locator(".cv-help")).not_to_contain_text("Керування")
        page.keyboard.press("Escape")
        page.locator('.cvit-sb a[href="/search"]').click()
        page.locator("#q").fill("ST4000VX016")
        page.locator("#q").press("Enter")
        page.get_by_text("Seagate SkyHawk", exact=False).first.wait_for()
        page.locator('.cvit-sb a[href="/projects"]').click()
        page.locator("#create").click()
        page.locator("#newEstimate [name=name]").fill("Камери в офісі")
        page.locator("#newEstimate [type=submit]").click()
        page.wait_for_url("**/proposal?project=*")
        page.locator("#q").fill("ST4000VX016")
        page.locator("#dd .it").first.click()
        page.locator("#saveNow").click()
        expect(page.locator("#projectState")).to_contain_text("Збережено")
        page.reload()
        expect(page.locator(".est-item").first).to_contain_text("Seagate SkyHawk")
        page.locator("#print").click()
        with page.expect_download(timeout=15000) as download:
            page.locator("#docPDF").click()
        pdf = PdfReader(download.value.path())
        text = "".join(p.extract_text() for p in pdf.pages)
        self.assertIn("Seagate", text)

    def test_installer_project_without_prices(self):
        page = self.page
        password = secrets.token_urlsafe()
        worker = page.request.post("/crm/api/users", data=dict(
            login="crew-prices", name="Бригада", password=password, role="member"))
        self.assertTrue(worker.ok)
        uid = worker.json()["id"]
        self.addCleanup(page.request.patch, f"/crm/api/users/{uid}", data={"active": False})
        page.goto("/crm/manage")
        page.locator("#tabs button", has_text="Ролі").click()
        page.locator('#edit [name="menu"]').select_option("installer")
        costs = page.locator('#edit [name="costs"]')
        expect(costs).to_be_disabled()
        expect(costs).not_to_be_checked()
        page.locator('#edit [name="title"]').fill("Виїзна команда")
        page.locator("#edit .save").click()
        expect(page.locator("#status")).to_contain_text("Роль збережено")
        key = page.locator("#role").input_value()
        self.assertTrue(page.request.put(f"/crm/api/manage/users/{uid}", data={"role": key}).ok)
        job = page.request.post("/api/projects", data=dict(name="Об’єкт бригади", team=[uid], items={
            "a": dict(name="Відеокамера", qty=2, price=1234, client_price=5432),
            "b": dict(name="Прокладання кабелю", qty=5, is_work=True, price=321, client_price=789),
        })).json()["id"]
        page = self.browser.new_page(base_url=self.url)
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        page.goto("/crm/")
        page.locator("#loginForm [name=login]").fill("crew-prices")
        page.locator("#loginForm [name=password]").fill(password)
        page.locator("#loginForm [name=password]").press("Enter")
        expect(page.locator(".sb-nav")).to_be_visible()
        page.goto("/projects")
        page.get_by_role("button", name="Таблиця", exact=True).click()
        table = page.get_by_role("table", name="Проєкти")
        expect(table).not_to_contain_text("Сума КП")
        expect(table).not_to_contain_text("прибуток")
        expect(table).not_to_contain_text("₴")
        expect(table.locator(".kb-pencil")).to_have_count(0)
        expect(table.locator(f'[data-fn="open:{job}"]')).to_be_visible()
        page.goto(f"/projects?job={job}")
        screen = page.locator("#screen")
        expect(screen).to_contain_text("Відеокамера")
        expect(screen).to_contain_text("Прокладання кабелю")
        for text in ("₴", "грн", "5432", "789", "1234", "321", "Сума КП"):
            expect(screen).not_to_contain_text(text)
        self.assertEqual(page.request.get(f"/proposal?project={job}").status, 403)
        data = page.request.get(f"/api/projects/{job}").json()
        self.assertEqual(set(data), {"lines", "files"})
        for line in data["lines"]:
            self.assertTrue({"price", "client_price", "retail", "markup"}.isdisjoint(line))

        page.locator('a[href*="flowjob="]').click()
        expect(page.locator("#pf-save")).to_be_visible()
        expect(page.locator("#pf-body")).not_to_contain_text("₴")
        expect(page.locator("#pf-body")).not_to_contain_text("Замовлення BAS")
        self.assertEqual(page.request.post("/api/projects/flow/bas/apply", data={"lines":[]}).status,403)
        self.assertEqual(page.request.get("/api/projects/finance/director").status,403)
        self.assertEqual(page.request.get(f"/api/projects/finance/closing/{job}").status,403)
        expect(page.locator("#pf-review")).to_have_count(0)

    def test_edit_employee_account(self):
        page = self.page
        worker = page.request.post("/crm/api/users", data=dict(
            login="office-test", name="Іван", password=secrets.token_urlsafe(),
            assignment={"role":"job:estimator", "restrict":{"order_create":False}}))
        self.assertTrue(worker.ok)
        uid = worker.json()["id"]
        self.addCleanup(page.request.patch, f"/crm/api/users/{uid}", data={"active": False})
        page.goto(f"/crm/manage#staff-{uid}")
        page.set_viewport_size({"width":375, "height":800})
        page.locator("#editStaff").click()
        dialog = page.locator("#accountDialog")
        submit = dialog.locator(".save")
        dialog.locator("[name=name]").fill("Іван Тест")
        dialog.locator("[name=login]").fill("ADMIN")
        submit.click()
        expect(dialog.locator("[role=alert]")).to_contain_text("Такий логін уже є")
        dialog.locator("[name=login]").fill("office-renamed")
        dialog.locator("[name=tg_username]").fill("@office_renamed")
        submit.click()
        row = page.locator(f'[data-staff="{uid}"]')
        expect(row).to_contain_text("Іван Тест")
        expect(row).to_contain_text("office-renamed")
        expect(page.locator("#person option:checked")).to_have_text("Іван Тест · Кошторисник")
        page.locator("#passwordStaff").click()
        password = secrets.token_urlsafe()
        dialog.locator("[name=password]").fill(password)
        dialog.locator("[name=repeat]").fill("different")
        submit.click()
        expect(dialog.locator("[role=alert]")).to_contain_text("Паролі не збігаються")
        dialog.locator("[name=repeat]").fill(password)
        submit.click()
        expect(dialog).not_to_be_visible()
        page.locator("#toggleStaff").click()
        dialog.locator("[data-cancel]").click()
        expect(page.locator("#toggleStaff")).to_have_text("Деактивувати")
        page.locator("#toggleStaff").click()
        submit.click()
        expect(page.locator("#toggleStaff")).to_have_text("Активувати")
        expect(row).to_contain_text("Деактивований")
        page.reload()
        expect(page.locator("#person option:checked")).to_contain_text("вимкнено")
        page.locator("#toggleStaff").click()
        submit.click()
        expect(page.locator("#toggleStaff")).to_have_text("Деактивувати")
        expect(row).to_contain_text("Активний")
        expect(page.locator("#edit [name=order_create]")).not_to_be_checked()
        page.locator("#editStaff").click()
        expect(dialog.locator("[name=login]")).to_have_value("office-renamed")
        expect(dialog.locator("[name=tg_username]")).to_have_value("office_renamed")
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 375)

    def test_add_employee_with_access(self):
        page = self.page
        page.goto("/crm/manage")
        page.locator("#tabs button", has_text="Працівники").click()
        page.locator("#addStaff").click()
        page.locator("#cancelStaff").click()
        page.locator("#addStaff").click()
        page.set_viewport_size({"width": 375, "height": 800})
        form = page.locator("#edit")
        form.locator('[name=name]').fill("Ірина Тест")
        form.locator('[name=login]').fill("crew-new")
        form.locator('[name=password]').fill(secrets.token_urlsafe())
        form.locator('[name=tg_username]').fill("@test_crew")
        form.locator('[name=task_assign]').uncheck()
        page.locator("#role").select_option("job:installer")
        expect(form.locator('[name=costs]')).to_be_disabled()
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 375)
        with page.expect_response("**/crm/api/users") as result:
            form.locator(".save").click()
        self.assertTrue(result.value.ok)
        created = result.value.json()
        uid = created["id"]
        self.addCleanup(page.request.patch, f"/crm/api/users/{uid}", data={"active": False})
        self.assertEqual(created["role"], "installer")
        self.assertEqual(created["tg_username"], "test_crew")
        expect(page.locator("#person")).to_have_value(str(uid))
        page.reload()
        expect(page.locator("#person option:checked")).to_have_text("Ірина Тест · Монтажник")
        expect(page.locator("#role")).to_have_value("job:installer")
        expect(form.locator('[name=task_assign]')).not_to_be_checked()
        expect(form.locator('[name=costs]')).to_be_disabled()

    def test_assign_position_and_reload(self):
        page = self.page
        response = page.request.post("/crm/api/users", data=dict(
            login="test-job", name="Denis", password=secrets.token_urlsafe(), role="member"))
        self.assertTrue(response.ok)
        uid = response.json()["id"]
        self.addCleanup(page.request.patch, f"/crm/api/users/{uid}", data={"active": False})
        page.goto("/crm/manage")
        page.locator("#tabs button", has_text="Ролі").click()
        page.locator('#edit [name="menu"]').select_option("projects")
        expect(page.locator('#edit [name="title"]')).to_have_value("Проджект-менеджер")
        page.locator('#edit [name="title"]').fill("Власна назва")
        page.locator('#edit [name="menu"]').select_option("service")
        expect(page.locator('#edit [name="title"]')).to_have_value("Власна назва")
        page.locator("#tabs button", has_text="Працівники").click()
        expect(page.locator("#directory")).to_contain_text("Адміністратор")
        expect(page.locator("#directory button", has_text="Адміністратор")).to_have_count(0)
        expect(page.locator("#edit")).to_have_count(0)
        page.reload()
        row = page.locator(f'[data-staff="{uid}"]')
        expect(row).to_contain_text("Менеджер")
        row.click()
        expect(page.locator("#role optgroup").first.locator("option")).to_have_count(6)
        page.locator("#role").select_option("job:projects")
        expect(page.locator("#edit input[type=checkbox]")).to_have_count(14)
        page.locator('[name="order_create"]').uncheck()
        page.locator('[name="task_assign"]').uncheck()
        page.locator('[name="costs"]').uncheck()
        expect(page.locator('[name="order_edit"]')).to_be_disabled()
        expect(page.locator("#effective")).to_contain_text("Режим монтажника")
        expect(page.locator('[name="customers"]')).to_be_disabled()
        page.locator("#edit .save").click()
        expect(page.locator("#person option:checked")).to_have_text("Denis · Проджект-менеджер")
        page.reload()
        expect(page.locator("#person")).to_have_value(str(uid))
        expect(page.locator("#role")).to_have_value("job:projects")
        expect(page.locator('[name="costs"]')).not_to_be_checked()
        page.locator('[name="costs"]').check()
        expect(page.locator('[name="customers"]')).to_be_checked()
        expect(page.locator('[name="order_edit"]')).to_be_checked()
        expect(page.locator('[name="order_create"]')).not_to_be_checked()
        expect(page.locator('[name="task_assign"]')).not_to_be_checked()
        page.locator("#role").select_option("job:purchasing")
        page.locator("#edit .save").click()
        expect(page.locator("#person option:checked")).to_have_text("Denis · Закупівельник")
        expect(row).to_contain_text("Закупівельник")
        page.reload()
        expect(page.locator("#role")).to_have_value("job:purchasing")
        expect(page.locator('[name="costs"]')).to_be_checked()

    def test_admin_reports_from_board(self):
        page = self.page
        page.goto("/crm/?view=board")
        link = page.locator('.sb-nav > a[href="/crm/service-reports"]')
        expect(link).to_be_visible()
        expect(link).to_have_text("Сервісні звіти")
        link.click()
        expect(page.locator("#report")).to_be_visible()
        expect(page.locator("#template option")).to_have_count(4)

    def test_service_profile_to_unsent_dm(self):
        page = self.page
        password = secrets.token_urlsafe()
        def create(login, role):
            response = page.request.post("/crm/api/users", data=dict(
                login=login, name=login, password=password, role=role))
            self.assertTrue(response.ok)
            return response.json()["id"]
        uid = create("service-test", "member")
        tech = create("installer-test", "installer")
        page.goto("/crm/manage")
        page.locator("#tabs button", has_text="Ролі").click()
        page.locator('#edit [name="title"]').fill("Сервіс магазинів")
        page.locator('#edit [name="menu"]').select_option("service")
        page.locator("#edit .save").click()
        expect(page.locator("#status")).to_contain_text("Роль збережено")
        key = page.locator("#role").input_value()
        self.assertTrue(key)
        page.locator("#tabs button", has_text="Працівники").click()
        page.locator(f'[data-staff="{uid}"]').click()
        page.locator("#role").select_option(key)
        with page.expect_response("**/api/manage/users/"+str(uid)) as saved:
            page.locator("#edit .save").click()
        self.assertTrue(saved.value.ok)
        expect(page.locator("#person option:checked")).to_contain_text("Сервіс магазинів")
        page.reload()
        expect(page.locator("#role")).to_have_value(key)
        self.assertTrue(page.request.post("/crm/api/logout").ok)
        page.goto("/crm/")
        page.locator("#loginForm [name=login]").fill("service-test")
        page.locator("#loginForm [name=password]").fill(password)
        page.locator("#loginForm [name=password]").press("Enter")
        expect(page.locator(".sb-nav")).to_contain_text("Сервіс-менеджер")
        expect(page.locator('.sb-nav > a[href*="section=orders"]')).to_be_visible()
        reports = 'a[href="/crm/service-reports"]'
        expect(page.locator(".sb-nav > " + reports)).to_be_visible()
        page.set_viewport_size({"width":320, "height":740})
        expect(page.locator(".cvit-tabbar " + reports)).to_be_visible()
        page.locator(".cvit-tabbar [data-service]").click()
        dlg = page.locator(".cv-service")
        dlg.locator("[name=store]").fill("Магазин №17")
        with page.expect_popup() as opened:
            dlg.locator(reports).click()
        report_page = opened.value
        expect(report_page.locator("#report")).to_be_visible()
        expect(report_page.locator("#template option")).to_have_count(4)
        report_page.close()
        expect(dlg.locator("[name=store]")).to_have_value("Магазин №17")
        dlg.locator("[name=model]").fill("ST4000VX016")
        dlg.locator("[name=symptom]").fill("Не видно диск")
        dlg.locator("button[type=submit]").click()
        expect(dlg.locator("section")).to_contain_text("Seagate")
        self.assertTrue(dlg.evaluate("d=>d.scrollWidth<=d.clientWidth"))
        product = dlg.locator("section a").first.get_attribute("href")
        dlg.locator("select").select_option(str(tech))
        dlg.locator("[data-open-chat]").click()
        page.wait_for_url("**/projects?chat=dm/"+str(tech))
        field = page.locator("#compose textarea")
        expect(field).not_to_have_value("")
        dlg_text = field.input_value()
        self.assertIn("Магазин №17", dlg_text)
        self.assertIn("Не видно диск", dlg_text)
        expect(page.locator("#thread")).not_to_contain_text("Магазин №17")
        page.goto(product)
        expect(page.locator("#q")).to_have_value("ST4000VX016")
        page.get_by_text("Seagate SkyHawk", exact=False).first.wait_for(timeout=6000)

    def test_monitor_panel(self):
        page = self.page
        page.goto("/crm/manage#monitor")
        expect(page.locator(".health-stat")).to_have_count(3)
        from crm.version import VERSION
        expect(page.locator(".health")).to_contain_text("CVIT CRM " + VERSION)
        expect(page.locator(".health")).to_contain_text("Demo")
        page.set_viewport_size({"width": 320, "height": 800})
        page.locator(".health summary").click()
        expect(page.locator(".health details")).to_contain_text("не входить")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.locator("#tabs button", has_text="Компанія").click()
        expect(page.locator(".health")).to_have_count(0)
        expect(page.locator("#panel form").first).to_be_visible()

    def test_license_panel(self):
        from datetime import datetime, timedelta, timezone
        import json

        page = self.page
        page.locator(".cv-license").click()
        expect(page.locator("#panel h2")).to_contain_text("Пробна")
        page.set_viewport_size({"width": 320, "height": 812})
        end = datetime.now(timezone.utc).date() + timedelta(days=90)
        raw = json.dumps(dict(company="cvit", plan="Standard", seats=20, until=str(end),
                              modules=["chat", "supply", "finance", "dashboard"])).encode()
        page.locator("#activateLicense input").fill(raw.hex() + "." + self.issuer.sign(raw).hex())
        page.locator("#activateLicense button").click()
        expect(page.locator("#panel h2")).to_contain_text("Standard")
        expect(page.locator("#panel")).to_contain_text("1 / 20")
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)

    def test_workspace_themes(self):
        page = self.page
        for width in (1280, 375):
            page.set_viewport_size({"width": width, "height": 812})
            if width < 900:
                page.locator(".cvit-tabbar [data-more]").click()
            toolbar = page.locator(".sb-utilities")
            expect(toolbar).to_be_visible()
            toolbar.locator(".sb-palette").click()
            expect(page.locator("html")).to_have_attribute("data-theme", "dark" if width == 1280 else "light")
            self.assertTrue(toolbar.evaluate("el => el.scrollWidth <= el.clientWidth"))

    def test_navigation_and_layout(self):
        page = self.page
        paths = [
            "/crm/", "/crm/?view=board", "/search", "/clients", "/projects", "/projects?chat",
            "/excel", "/proposal", "/bulk", "/templates", "/admin", "/portals", "/crm/manage",
            "/nomenclature",
        ] + ["/projects?section=" + key for key in ("finance", "warehouse", "dashboard", "director", "orders", "manage")]
        for path in paths:
            with self.subTest(path=path):
                self.assertTrue(page.goto(path).ok)
                page.locator("body.cvit-shell").wait_for()
                active = page.locator(".cvit-sb .sb-item.active")
                expect(page.locator('a[href="/excel"], a[href="/bulk"]')).to_have_count(0)
                if path in ("/excel", "/bulk"):  # Direct bookmarks still work.
                    expect(active).to_have_count(0)
                else:
                    expect(active).to_have_count(1)
                    expect(active).to_have_attribute("href", path)
                if path.startswith("/projects"):
                    expect(page.locator("#screen")).not_to_have_text("Завантаження…")
                for width in (1280, 375, 320):
                    page.set_viewport_size({"width": width, "height": 812})
                    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r())))")
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width, path)

    def test_template_shortcut_and_persistence(self):
        page = self.page
        page.goto("/templates")
        page.locator("#save:enabled").wait_for()
        page.set_viewport_size({"width": 320, "height": 812})
        name = page.locator("#name")
        name.press("Control+Enter")
        expect(name).to_be_focused()
        expect(page.locator(".toast").last).to_contain_text("Вкажіть назву")
        name.fill("Шаблон офісу")
        page.locator("#intro").fill("Встановлення камер")
        page.locator("#intro").press("Control+Enter")
        expect(page.locator(".ti.on .nm")).to_have_text("Шаблон офісу")
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)
        name.fill("Шаблон офісу 2")
        page.locator("#save").click()
        expect(page.locator(".ti .nm")).to_have_text("Шаблон офісу 2")
        page.reload()
        page.locator(".ti").click()
        expect(name).to_have_value("Шаблон офісу 2")
        expect(page.locator("#intro")).to_have_value("Встановлення камер")

    def test_task(self):
        page = self.page
        pending = []
        page.route("**/crm/api/users", lambda route: pending.append(route), times=1)
        with page.expect_request("**/crm/api/users"):
            page.locator('.cvit-sb a[href="/crm/?view=board"]').first.click()
        expect(page.locator("#newTaskBtn")).to_be_disabled()
        pending.pop().continue_()
        page.locator("#newTaskBtn").click()
        form = page.locator("#taskForm")
        form.locator("[name=assignee_id]").select_option("1")
        title = form.locator("[name=title]")
        title.fill("Тестова задача")
        title.press("Control+Enter")
        card = page.locator(".card[data-id]").filter(has_text="Тестова задача")
        card.click()
        title.fill("Оновлена задача")
        title.press("Control+Enter")
        page.locator(".card[data-id]").filter(has_text="Оновлена задача").wait_for()
        page.reload()
        page.locator(".card[data-id]").filter(has_text="Оновлена задача").wait_for()

    def test_calendar_and_task_removal(self):
        page = self.page
        page.goto("/crm/?view=board")
        page.locator(".cvit-sb .sb-nav").wait_for()
        page.locator("#boardCalendar").click()
        planner = page.locator(".cv-calendar")
        form = planner.locator(".cal-add")
        form.locator("[name=title]").fill("Ранкова зустріч")
        planner.locator('[data-month="1"]').click()
        planner.locator("[data-today]").click()
        expect(form.locator("[name=title]")).to_have_value("Ранкова зустріч")
        day = planner.locator('[aria-current="date"]')
        expect(day).to_have_attribute("aria-pressed", "true")
        for width in (1280, 375, 320):
            page.set_viewport_size({"width": width, "height": 812})
            self.assertTrue(planner.evaluate("e=>e.scrollWidth<=e.clientWidth && e.getBoundingClientRect().right<=innerWidth"))
        for time, name in [("13:00", "Денна зустріч"), ("09:00", "Ранкова зустріч")]:
            form.locator("[name=time]").fill(time)
            form.locator("[name=title]").fill(name)
            form.locator("button").click()
            planner.locator(".cal-event").filter(has_text=name).wait_for()
        expect(planner.locator(".cal-event").first).to_contain_text("Ранкова зустріч")
        morning = planner.locator(".cal-event").filter(has_text="Ранкова зустріч")
        morning.locator("[data-trash]").click()
        confirm = page.locator(".cv-confirm-task")
        expect(confirm).to_contain_text("Ранкова зустріч")
        page.keyboard.press("Escape")
        expect(confirm).to_have_count(0)
        expect(morning).to_be_visible()
        morning.locator("[data-trash]").click()
        confirm.locator("[data-confirm]").click()
        expect(morning).to_have_count(0)
        page.keyboard.press("Escape")
        expect(planner).to_have_count(0)
        afternoon = page.locator("#board .card").filter(has_text="Денна зустріч")
        afternoon.locator("[data-trash]").click()
        confirm.get_by_text("Скасувати").click()
        afternoon.locator(".task-open").click()
        page.locator("#delBtn").click()
        confirm.locator("[data-confirm]").click()
        expect(afternoon).to_have_count(0)
        expect(page.locator("#taskForm")).to_have_count(0)
        page.reload()
        page.locator("#boardCalendar").click()
        page.locator(".cal-summary").wait_for()
        expect(planner).not_to_contain_text("Ранкова зустріч")
        expect(planner).not_to_contain_text("Денна зустріч")
        form.locator("[name=title]").fill("Монтаж на складі")
        form.locator("[name=type]").select_option(label="Монтаж")
        form.locator("button").click()
        planner.locator(".cal-event").filter(has_text="Монтаж на складі").wait_for()
        page.keyboard.press("Escape")
        card = page.locator("#board .card").filter(has_text="Монтаж на складі")
        card.locator("[data-trash]").click()
        confirm.locator("[data-confirm]").click()
        expect(card).to_have_count(0)

    def test_external_offer_labels(self):
        self.page.goto("/search")
        labels = self.page.evaluate(r"""() => {
          const offers = [{title:"HDD ST4000_VХ016"}, {sku:"ST4000\u200bVX016"},
            {title:"Кабель для ST4000VX016"}, {title:"HDD ST4000VX016-PRO"}, {title:"ST4000VX0160"}];
          const nodes = offers.map(() => document.createElement("div"));
          reviewOffers("ST4000VX016", offers, nodes);
          return nodes.map(node => node.textContent);
        }""")
        self.assertEqual(labels, ["Збіг коду", "Збіг коду", "", "", ""])

    def test_search_documents(self):
        from io import BytesIO
        import openpyxl
        p = self.page
        p.goto("/search")
        book = openpyxl.Workbook()
        book.active.append(["Назва", "Артикул", "Кількість"])
        book.active.append(["Диск", "ST4000VX016", 3])
        book.active.append(["Невідомий", "MISSING999", 1])
        data = BytesIO()
        book.save(data)
        book.close()
        with p.expect_file_chooser() as picker:
            p.locator("#doc-choose").click()
        picker.value.set_files(dict(name="items.xlsx", mimeType="application/octet-stream", buffer=data.getvalue()))
        expect(p.locator("#doc-info")).to_contain_text("1 із 2")
        expect(p.locator("#doc-list")).to_contain_text("Кількість 3")
        expect(p.locator("#doc-list")).to_contain_text("Seagate SkyHawk")
        p.locator("#doc-list button").first.click()
        expect(p.locator("#q")).to_have_value("ST4000VX016")
        expect(p.locator("#status")).to_contain_text("Постачальників на сторінці — 1")
        p.locator("#doc-clear").click()
        expect(p.locator("#doc-panel")).not_to_be_visible()
        p.set_viewport_size({"width":375,"height":812})
        source = self.browser.new_page()
        source.set_content("<p>ST4000VX016 x 2</p><p>MISSING999</p>")
        pdf = source.pdf()
        source.close()
        p.locator("#doc-file").set_input_files(dict(name="items.pdf", mimeType="application/pdf", buffer=pdf))
        expect(p.locator("#doc-info")).to_contain_text("1 із 2")
        expect(p.locator("#doc-list")).to_contain_text("Кількість 2")
        self.assertTrue(p.evaluate("document.documentElement.scrollWidth<=innerWidth"))
        p.locator("#f-pmax").fill("100")
        p.locator("#f-pmax").press("Tab")
        expect(p.locator("#doc-info")).to_contain_text("0 із 2")
        p.locator("#reset-filters").click()
        expect(p.locator("#doc-info")).to_contain_text("1 із 2")

    def test_search(self):
        page = self.page
        page.set_viewport_size({"width": 375, "height": 812})
        page.locator('.cvit-tabbar a[href="/search"]').click()
        page.wait_for_url("**/search", wait_until="load")
        page.locator("#q").fill("ST4000VX016")
        page.locator("#q").press("Enter")
        page.get_by_text("Seagate SkyHawk", exact=False).first.wait_for()
        expect(page.locator("#status")).to_contain_text("Постачальників на сторінці — 1")
        page.locator("#q").fill("MISSING999")
        page.locator("#q").press("Enter")
        page.locator("#status").filter(has_text="Знайдено: 0").wait_for()
        self.assertEqual(page.get_by_text("Seagate SkyHawk", exact=False).count(), 0)

    def test_file_portals(self):
        from io import BytesIO
        import openpyxl
        p = self.page
        requests = []
        portals = [dict(key="cms", name="CMS", available=True),
                   dict(key="other", name="Other", available=True),
                   dict(key="locked", name="Locked", available=True, locked_min=5)]
        p.route("**/api/portals", lambda r: r.fulfill(json=dict(ok=True, portals=portals)))

        def jobs(route):
            if route.request.method == "POST":
                requests.append(route.request.post_data_json)
                route.fulfill(json=dict(ok=True, job=str(len(requests))))
            else:
                item = dict(site="CMS", sku="TEST123", name="Demo disk", price=650, score=100)
                route.fulfill(json=dict(ok=True, done=len(requests) == 1, q=requests[-1]["q"],
                                        results=[dict(key="cms", name="CMS", status="ok", items=[item])]))

        p.route("**/api/portal-search**", jobs)
        p.goto("/search")
        book = openpyxl.Workbook()
        book.active.append(["Назва", "Артикул", "Кількість"])
        book.active.append(["Диск", "ST4000VX016", 3])
        book.active.append(["Кабель", "MISSING999", 1])
        data = BytesIO()
        book.save(data)
        book.close()
        upload = p.locator("#doc-file")
        upload.set_input_files(dict(name="client.xlsx", mimeType="application/octet-stream", buffer=data.getvalue()))
        p.locator("#doc-portals summary").click()
        sites = p.locator("#batch-sites input")
        expect(sites).to_have_count(2)
        sites.last.uncheck()
        sites.first.uncheck()
        expect(p.locator("#batch-start")).to_be_disabled()
        sites.first.check()
        p.locator("#batch-missing").click()
        expect(p.locator("#batch-rows input:checked")).to_have_count(1)
        p.locator("#batch-all").click()
        queries = p.locator("#batch-rows input[type=text]")
        expect(queries.first).to_have_value("ST4000VX016")
        queries.last.fill("ST4000VX016")
        self.assertFalse(requests)
        p.locator("#batch-start").click()
        expect(p.locator("#batch-info")).to_contain_text("Готово")
        self.assertEqual(requests, [dict(q="ST4000VX016", portals=["cms"])])
        p.locator("#batch-rows button").last.click()
        expect(p.locator(".card .name").first).to_contain_text("Demo disk")
        p.set_viewport_size({"width":375,"height":812})
        source = self.browser.new_page()
        source.set_content("<p>ST4000VX016 x 2</p><p>MISSING999</p>")
        pdf = source.pdf()
        source.close()
        upload.set_input_files(dict(name="items.pdf", mimeType="application/pdf", buffer=pdf))
        p.locator("#doc-portals summary").click()
        expect(sites).to_have_count(2)
        expect(p.locator("#batch-rows button").last).to_be_disabled()
        self.assertTrue(p.evaluate("document.documentElement.scrollWidth<=innerWidth"))
        with p.expect_request("**/api/portal-search/2"):
            p.locator("#batch-start").click()
        p.locator("#batch-stop").click()
        expect(p.locator("#batch-info")).to_contain_text("зупинено")
        self.assertEqual(requests[1]["q"], "ST4000VX016")
        p.locator("#doc-clear").click()
        expect(p.locator("#doc-portals")).not_to_be_visible()

    def test_bulk_preview_and_export(self):
        from io import BytesIO
        import openpyxl
        request = self.page.request
        body = {"text": "ST4000VX016 x 2"}
        preview = request.post("/api/bulk-search", data=body).json()
        self.assertEqual(preview["found"], 1)
        self.assertEqual(preview["rows"][0]["supplier_price"], 4100)
        response = request.post("/api/bulk-search-excel", data=body)
        self.assertTrue(response.ok)
        book = openpyxl.load_workbook(BytesIO(response.body()))
        self.assertTrue(any(cell.value == 4100 for row in book.active for cell in row))
        book.close()
        for path in ("/api/bulk-search", "/api/bulk-search-excel"):
            self.assertEqual(request.post(path, data={"text": ""}).status, 400)

    def test_project_table_reopen_and_mobile(self):
        page = self.page
        name = "Вітрина №81 " + "Довга_назва_" * 9
        job = page.request.post("/api/projects", data=dict(name=name)).json()["id"]
        page.goto("/projects")
        expect(page.locator(".kb-board")).to_be_visible()
        page.get_by_role("button", name="Таблиця", exact=True).click()
        page.get_by_label("Пошук проєктів").fill("Вітрина №81")
        row = page.locator(f'tr[data-job="{job}"]')
        expect(row).to_be_visible()
        row.locator('[data-col="stage"]').click()
        expect(page.locator("#screen #name")).to_have_value(name)
        page.locator('#screen [data-fn="tab:list"]').click()
        expect(page.get_by_label("Пошук проєктів")).to_have_value("Вітрина №81")
        expect(row).to_be_visible()
        page.reload()
        expect(page.locator(".kb-table")).to_be_visible()
        expect(page.get_by_label("Пошук проєктів")).to_have_value("")
        for width in (1440, 1024, 375, 320):
            page.set_viewport_size({"width":width, "height":812})
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)
            self.assertTrue(page.locator(".kb-switch").evaluate("e => e.scrollWidth <= e.clientWidth"))
        self.assertTrue(page.locator(".kb-scroll").evaluate("e => e.scrollWidth > e.clientWidth"))
        page.locator(".kb-scroll").evaluate("e => e.scrollLeft=e.scrollWidth")
        expect(row.locator(".kb-project-name")).to_be_in_viewport()
        page.get_by_role("button", name="Список", exact=True).click()
        page.reload()
        expect(page.locator(".kb-list")).to_be_visible()

    def test_direct_project_skips_board(self):
        page = self.page
        job = page.request.post("/api/projects", data=dict(name="Пряме посилання")).json()["id"]
        other = page.request.post("/api/projects", data=dict(name="Другий об’єкт")).json()["id"]
        requests = []
        page.on("request", lambda r: requests.append(r.url))
        page.goto(f"/projects?job={job}")
        expect(page.locator("#screen #name")).to_have_value("Пряме посилання")
        page.locator("#screen #name").fill("Оновлений проєкт")
        page.locator('#screen [data-fn="save"]').click()
        expect(page.locator("#screen")).to_contain_text("Редагувати КП · v2")
        self.assertEqual(requests.count(f"{self.url}/api/projects?focus={job}"), 2)
        self.assertNotIn(self.url + "/api/projects", requests)
        self.assertFalse(any("/kanban." in path for path in requests))
        page.locator('#screen [data-fn="tab:list"]').click()
        expect(page.locator(f'cvit-projects [data-fn="open:{other}"]').first).to_be_visible()
        page.goto("/projects?section=warehouse")
        expect(page.locator("cvit-warehouse")).to_be_visible()
        self.assertIn(self.url + "/api/projects?focus=0", requests)

    def test_workspace_controls_and_mobile_table(self):
        page = self.page
        cases = {
            "/search": "#q, #btn, #btn-portals, #doc-choose, #btn-export, #f-site",
            "/bulk": "#btn-go, #btn-xls",
            "/nomenclature": "#q, #site, #btn",
            "/admin": "#btn-upload, #btn-sync",
            "/crm/service-reports": "#template, #month, #year, #excel",
            "/projects": "#create",
            "/crm/?view=board": "#newTaskBtn, #boardCalendar",
        }
        for path, controls in cases.items():
            with self.subTest(path=path):
                page.goto(path)
                page.locator("body.cvit-shell").wait_for()
                page.locator(controls).first.wait_for()
                for width, theme in ((1280, "light"), (320, "dark")):
                    page.set_viewport_size({"width": width, "height": 812})
                    page.evaluate("t=>cvitTheme.set(t)", theme)
                    sizes = page.locator(controls).evaluate_all("""els => els.map(e => {
                        const style = getComputedStyle(e);
                        return [e.id, e.offsetHeight, style.borderRadius, e.scrollWidth - e.clientWidth];
                    })""")
                    self.assertEqual(len(sizes), len(controls.split(",")))
                    for key, height, radius, overflow in sizes:
                        self.assertGreaterEqual(height, 44 if width == 320 else 42, (width, key))
                        self.assertEqual(radius, "12px", (width, key))
                        self.assertLessEqual(overflow, 1, (width, key))
        page.goto("/bulk")
        page.locator("#bulk-text").fill("ST4000VX016 x 2\nMISSING999")
        page.locator("#btn-go").click()
        rows = page.locator("#preview tbody tr")
        expect(rows).to_have_count(2)
        expect(rows.first.locator("[data-label='Каталог']")).to_contain_text("Seagate")
        expect(rows.first.locator("[data-label='Ціна']")).to_contain_text("грн")
        expect(rows.last).to_contain_text("не знайдено")
        expect(rows.first).to_have_css("display", "grid")
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.set_viewport_size({"width": 1280, "height": 812})
        expect(rows.first).to_have_css("display", "table-row")
