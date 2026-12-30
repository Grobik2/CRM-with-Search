"""Browser checks for the compiled Vue and React screens, without a CRM database."""
import os
from pathlib import Path
import unittest

from playwright.sync_api import sync_playwright

ASSETS = Path(__file__).parent / "crm" / "static"


@unittest.skipUnless(os.getenv("CRM_CHROMIUM_PATH"), "Set CRM_CHROMIUM_PATH for UI checks")
class FrontendViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        engine = sync_playwright().start()
        cls.addClassCleanup(engine.stop)
        cls.browser = engine.chromium.launch(executable_path=os.environ["CRM_CHROMIUM_PATH"])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 375, "height": 812})
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(3000)

    def mount(self, name, markup):
        self.page.set_content("<style>*{box-sizing:border-box}</style>" + markup)
        self.page.add_style_tag(path=ASSETS / (name + ".css"))
        self.page.add_script_tag(path=ASSETS / (name + ".js"))

    def test_catalog_layout_with_shell(self):
        from jinja2 import Template

        page = self.page
        html = Template((ASSETS.parents[1] / "templates/nomenclature.html").read_text(
            encoding="utf-8")).render(product_count=1, sites=[dict(name="Brain", count=1)])
        item = dict(name="Жорсткий диск Seagate SkyHawk 4 ТБ", sku="ST4000VX016",
                    category="Жорсткі диски", price=4521, site="Brain", stock="10+",
                    url="https://example.org/disk")

        def serve(route):
            url = route.request.url
            if url.endswith("/nomenclature"):
                return route.fulfill(content_type="text/html", body=html)
            if "/crm/static/" in url:
                return route.fulfill(path=ASSETS / url.split("/")[-1])
            if "/api/nomenclature?" in url:
                return route.fulfill(json=dict(results=[item], count=1, total_pages=1))
            if url.endswith("/api/1c/status"):
                return route.fulfill(json=dict(enabled=True, configured=True, items=30, partners=10, links=3))
            if url.endswith("/crm/api/me"):
                return route.fulfill(json=dict(id=11, name="Ірина", role="admin", rights={"chat": False}, workspace={}))
            if "notifications" in url:
                return route.fulfill(json=dict(account=11, items=[], chat=0, unread=0, messages=0, options={"sound": False}))
            return route.fulfill(json={})

        page.route("**/*", serve)
        page.goto("https://crm.test/nomenclature")
        page.locator("body.cvit-shell .sku").wait_for()
        self.assertFalse(page.locator("#c1items").is_visible())
        page.locator(".onec summary").click()
        page.locator("#c1sync").wait_for()
        for width, theme in [(320, "light"), (375, "dark"), (1024, "dark"), (1440, "light")]:
            page.set_viewport_size({"width": width, "height": 850})
            page.evaluate("t => cvitTheme.set(t)", theme)
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            self.assertTrue(page.locator(".catalog-table").evaluate("e => e.scrollWidth <= e.clientWidth"))
            self.assertEqual(page.locator("#tbody tr").evaluate("e => getComputedStyle(e).display"),
                             "grid" if width <= 760 else "table-row")
            self.assertEqual(page.locator("#tbody td:visible").count(), 7)
            self.assertIn("Brain", page.locator("#tbody").inner_text())
            self.assertEqual(page.locator("#btn").evaluate("e=>getComputedStyle(e).borderRadius"), "12px")
        page.locator("#q").fill("ST4000VX016")
        with page.expect_request("**/api/nomenclature?*q=ST4000VX016*"):
            page.locator("#q").press("Enter")

    def test_shared_selection_and_density(self):
        page = self.page
        page.set_viewport_size({"width": 1240, "height": 820})
        page.set_content("""<body data-accent="teal">
          <div id="tabs"><button class="active">Проєкти</button></div>
          <div id="clients"><div class="cl-switch"><button aria-pressed="true">Клієнти</button></div></div>
          <div class="doc-tabs"><button aria-pressed="true">Документ</button></div>
          <div class="cat-view"><button aria-pressed="true">Картки</button></div>
          <div class="kb-switch"><button aria-pressed="true">Дошка</button></div></body>""")
        for css in ("shell", "theme", "clients", "document", "offers", "kanban"):
            page.add_style_tag(path=ASSETS / (css + ".css"))
        for theme, color in [("light", "rgb(9, 114, 103)"), ("dark", "rgb(122, 225, 204)")]:
            page.evaluate("t => document.documentElement.dataset.theme = t", theme)
            self.assertEqual(page.locator("button").evaluate_all(
                "buttons => buttons.map(b => getComputedStyle(b).color)"), [color] * 5)
        page.evaluate("document.body.classList.add('cv-dense')")
        self.assertEqual(page.locator("#tabs button").evaluate("e=>getComputedStyle(e).minHeight"), "36px")

    def test_catalog_comparison_and_recent_queries(self):
        page = self.page
        page.route("https://crm.test/search", lambda r: r.fulfill(
            content_type="text/html", body='<div id="catalog-recent"></div><div id="catalog-comparison"></div>'))
        page.route("https://crm.test/crm/api/me", lambda r: r.fulfill(json={"id": 1}))
        page.goto("https://crm.test/search")
        page.add_script_tag(path=ASSETS / "offers.js")
        page.evaluate("""() => {
          localStorage.setItem("cvit.search.recent.2", '["private"]');
          const demo=mountCatalog({search:q=>window.reused=q, cards:rows=>window.cardCount=rows.length,
            chosen:()=>new Set(),key:p=>p.sku, action:()=>{},pick:()=>{}});
          const item={stock_state:"available",available:true,model:"ST4000VX016",site:"A",sku:"A1",
            price:100,price_cents:10000,best:true,delta_cents:0,name:"Disk",url:"",stock:"10+"};
          demo.show([item,{...item,site:"B",best:false,price_cents:12810,delta_cents:2810}],item.model);
        }""")
        self.assertIn("28,10", page.locator(".cat-price").nth(1).inner_text())
        self.assertEqual(page.locator(".cat-best").count(), 1)
        page.locator(".cat-recent button").first.click()
        self.assertEqual(page.evaluate("reused"), "ST4000VX016")
        self.assertNotIn("private", page.locator(".cat-recent").inner_text())
        page.get_by_text("Картки", exact=True).click()
        self.assertEqual(page.evaluate("cardCount"), 2)
        page.locator(".cat-clear").click()
        self.assertIsNone(page.evaluate('localStorage.getItem("cvit.search.recent.1")'))
        self.assertIsNotNone(page.evaluate('localStorage.getItem("cvit.search.recent.2")'))

    def test_vue_week_search_and_user_switch(self):
        self.mount("dashboard", '<div id="overview"></div>')
        page = self.page
        page.evaluate("""() => {
          window.sample={me:{id:1,name:"Менеджер"},today:"2026-12-31",
            tasks:[{id:1,title:"Монтаж",priority:"high",due_date:"2027-01-01"},
                   {id:2,title:"Огляд",priority:"normal",due_date:"2027-01-01"}]};
          updateDashboard(sample);
        }""")
        page.locator(".dash-week button").nth(1).click()
        page.locator(".dash-tools button").first.click()
        page.locator(".dash-tools input").fill("мон")
        page.evaluate("updateDashboard({...sample,tasks:[]},true)")
        self.assertEqual(page.locator(".dash-row").count(), 1)
        page.evaluate('updateDashboard({...sample,me:{id:2,name:"Інший"}})')
        self.assertEqual(page.locator(".dash-tools input").input_value(), "")
        self.assertEqual(page.locator(".dash-row").count(), 2)

    def test_react_filters_and_incomplete_costs(self):
        self.mount("analytics", "<cvit-analytics></cvit-analytics>")
        page = self.page
        page.evaluate("""() => mountAnalytics(document.querySelector("cvit-analytics"), {
           jobs:[{id:1,name:"Проєкт",total:200,profit:50,stage:0,lead:1},
                 {id:2,name:"Об’єкт",total:300,profit:null,stage:1,lead:1}],
           staff:[{id:1,name:"Ірина",tasks:1,late:0}],
           orders:{pending:1,transit:0,late:0},stages:["Чернетка","Розрахунок"]
        })""")
        page.locator(".ins-job").first.wait_for()
        self.assertEqual(page.locator(".ins-kpis strong").last.inner_text(), "25 %")
        page.locator(".ins-stage").nth(1).click()
        self.assertEqual(page.locator(".ins-kpis strong").last.inner_text(), "—")
        self.assertEqual(page.locator(".ins-job").count(), 1)
        page.locator(".ins-tools button").click()
        self.assertEqual(page.locator(".ins-job").count(), 2)
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 375)

    def test_clients_directory_and_detail(self):
        page = self.page
        customer = {"ref_key": "code:2", "name": "Офіс", "code": "002", "edrpou": "12345678"}
        page.route("https://crm.test/clients*", lambda r: r.fulfill(
            content_type="text/html", body='<main id="clients"></main>'))
        page.route("https://crm.test/api/projects/client/directory*", lambda r: r.fulfill(
            json={"rows": [customer], "total": 26}))
        page.route("https://crm.test/api/projects/client/reminders", lambda r: r.fulfill(json=[]))
        page.route("https://crm.test/api/projects/client?ref=*", lambda r: r.fulfill(json={
            "partner": customer, "duplicates": [], "notes": [], "jobs": [], "quotes": [],
            "sales": [], "stats": {"turnover": 0, "profit": None, "covered": 0}}))
        page.goto("https://crm.test/clients?q=Офіс&page=2")
        page.add_script_tag(path=ASSETS / "clients.js")
        page.locator(".cl-row").click()
        page.wait_for_url("**/clients?*ref=code%3A2")
        page.add_script_tag(path=ASSETS / "clients.js")
        page.locator(".cl-profile").wait_for()
        self.assertEqual(page.locator("h1").inner_text(), "Офіс")
        page.locator(".cl-back").click()
        page.wait_for_url("**/clients?*page=2*")
        self.assertNotIn("ref=", page.url)

    def test_quote_editor_calculation_and_search(self):
        page = self.page
        self.mount("estimate", '<div id="estimateSummary"></div><div id="totals"></div><div id="docItems"></div>')
        page.add_style_tag(path=ASSETS / "document.css")
        page.evaluate("""() => {
          window.changes=[];
          window.disposeQuote=mountQuote({
            a:{name:"Камера",sku:"K-31",price:120,qty:3,markup_pct:15},
            b:{name:"Монтаж",section:"Роботи",qty:3,retail:10.25,is_work:true}
          },{tpl_discount:10},(...args)=>changes.push(args));
        }""")
        qty = page.get_by_label("Кількість", exact=True)
        qty.fill("4")
        page.get_by_label("Націнка, %").fill("25")
        total = page.locator(".quote-head strong")
        self.assertIn("627,68", total.inner_text())
        page.get_by_label("Фіксована ціна, ₴").fill("125")
        self.assertIn("527,68", total.inner_text())
        page.get_by_text("Автоціна", exact=True).click()
        self.assertIn("627,68", total.inner_text())
        self.assertEqual(page.evaluate("changes.at(-1)"), ["a", "client_price", None])
        page.get_by_label("Знайти позицію").fill("роботи")
        self.assertEqual(page.locator(".quote-row").count(), 1)
        page.get_by_label("Знижка, %").fill("20")
        self.assertIn("624,60", total.inner_text())
        qty.fill("0")
        qty.blur()
        self.assertEqual(qty.input_value(), "3")
        self.assertEqual(page.evaluate("changes.at(-1)"), ["b", "discount_pct", 20])
        page.evaluate("disposeQuote()")
        self.assertEqual(page.locator(".quote-row").count(), 0)

    def test_project_table_sort_filter_and_edit(self):
        page = self.page
        self.mount("kanban", '<div id="board"></div>')
        page.evaluate("""() => {
          const job = {stage:1, lead:7, owner:7, priority:'normal', rev:1, profit:50};
          window.state = {uid:7, today:'2026-12-20', role:'member',
            people:[{id:7,name:'Ірина',role:'member'}], stages:['КП','Монтаж','Завершено'],
            jobs:[
              {...job,id:1,name:'Львів 10',total:1500,deadline:'2026-12-19'},
              {...job,id:2,name:'Львів 2',total:500,deadline:'2026-12-24'},
              {...job,id:3,name:'Київ',total:null,deadline:null},
              {...job,id:4,name:'Архів',archived:true,total:1},
            ]};
          window.draw = () => mountProjects(document.querySelector('#board'),state,
            async()=>2, x=>x==null?'—':x+' ₴', async(j,c)=>{window.changes=c;return j.rev+1});
          draw();
        }""")
        table = page.get_by_role("table", name="Проєкти")
        def ids():
            return table.locator('tbody tr').evaluate_all("rows=>rows.map(row=>+row.dataset.job)")
        def switch(name):
            button = page.get_by_role("button", name=name, exact=True)
            button.click()
            self.assertEqual(button.get_attribute("aria-pressed"), "true")

        switch("Таблиця")
        self.assertEqual(ids(), [1, 2, 3])
        self.assertEqual(table.locator(".kb-late").count(), 1)
        table.get_by_role("button", name="Сума КП", exact=True).click()
        self.assertEqual(ids(), [2, 1, 3])
        table.get_by_role("button", name="Сума КП", exact=True).click()
        self.assertEqual(ids(), [1, 2, 3])
        self.assertEqual(table.locator("[aria-sort=descending]").get_attribute("data-col"), "total")
        page.get_by_label("Пошук проєктів").fill("Львів")
        table.get_by_role("button", name="Проєкт", exact=True).click()
        self.assertEqual(ids(), [2, 1])
        switch("Список")
        self.assertEqual(page.locator(".kb-list .kb-card").count(), 2)
        switch("Дошка")
        self.assertEqual(page.locator(".kb-board .kb-card").count(), 2)
        switch("Таблиця")
        self.assertEqual(ids(), [2, 1])
        table.get_by_label("Редагувати проєкт №1").click()
        page.locator(".kb-editor [name=name]").fill("Київ 3")
        page.locator(".kb-editor [type=submit]").click()
        self.assertEqual(page.evaluate("changes.name"), "Київ 3")
        self.assertEqual(ids(), [2])
        page.get_by_role("button",name="Скинути",exact=True).click()
        self.assertEqual(ids(), [1, 2, 3])
        page.evaluate("state.uid=8;state.rights={costs:false};draw()")
        self.assertEqual(page.locator(".kb-board").count(), 1)
        switch("Таблиця")
        self.assertNotIn("₴", page.locator(".kb").inner_text())
        self.assertEqual(table.locator('[data-col="profit"],[data-col="total"],.kb-pencil').count(), 0)

    def test_project_board_filters_edit_and_installer(self):
        page = self.page
        self.mount("kanban", '<div id="board"></div>')
        page.evaluate("""() => {
          const a={id:1,name:'Офіс',stage:1,owner:1,lead:2,priority:'urgent',
              rev:1,total:1500,profit:500,deadline:'2026-12-18'};
          window.state={uid:1,role:'member',today:'2026-12-20',
            stages:['Чернетка','Розрахунок','КП','Погоджено','Монтаж','Завершено'],
            people:[{id:1,name:'Олена',role:'admin'},{id:2,name:'Іван',role:'member'}],
            jobs:[a,{...a,id:2,lead:1,priority:'normal',stage:5},{...a,id:3,
              deadline:'2026-12-20',expires:'2026-12-01',name:'Склад'}]};
          window.draw=()=>mountProjects(document.querySelector('#board'),state,
            async()=>2,x=>x+' ₴',async(j,c)=>{window.change=c;return j.rev+1});
          draw();
        }""")
        self.assertEqual(page.locator(".kb-tags .late").count(), 1)
        page.get_by_label("Усі менеджери").select_option("2")
        page.get_by_label("Усі пріоритети").select_option("urgent")
        self.assertEqual(page.locator(".kb-card").count(), 2)
        page.get_by_text("Прострочено", exact=False).first.click()
        self.assertEqual(page.locator(".kb-card").count(), 1)
        page.locator(".kb-edit").click()
        page.locator(".kb-editor [name=name]").fill("Монтаж у Львові")
        page.locator(".kb-editor [name=deadline]").fill("2027-01-05")
        page.locator(".kb-editor [type=submit]").click()
        self.assertEqual(page.evaluate("change.name"), "Монтаж у Львові")
        self.assertEqual(page.locator(".kb-card").count(), 0)
        page.evaluate("state.uid=3;state.role='installer';draw()")
        self.assertEqual(page.locator(".kb-card").count(), 3)
        self.assertEqual(page.locator(".kb-edit,.kb-editor,.kb-finance").count(), 0)
        self.assertNotIn("₴", page.locator(".kb").inner_text())

    def test_shared_feedback_and_reduced_motion(self):
        page = self.page
        page.emulate_media(reduced_motion="reduce")
        page.set_content('<body class="cvit-shell"><dialog></dialog></body>')
        for filename in ("shell.css", "theme.css"):
            page.add_style_tag(path=ASSETS / filename)
        page.add_script_tag(path=ASSETS / "theme.js")
        page.evaluate("""() => {
          cvitTheme.set('dark');
          window.stopA=cvitUI.busy();
          window.stopB=cvitUI.busy();
          stopA(); stopA();
        }""")
        bar = page.get_by_role("progressbar")
        bar.wait_for()
        self.assertEqual(bar.evaluate("el=>getComputedStyle(el,'::after').animationName"), "none")
        page.evaluate("stopB()")
        self.assertEqual(bar.count(), 0)
        page.evaluate("""() => {
          for (let i=0; i<4; i++) cvitUI.notify('Збережено '+i,'success');
          cvitUI.notify('<b>Спробуйте ще раз</b>', 'error');
        }""")
        self.assertEqual(page.locator(".cv-notice").count(), 3)
        self.assertIn("<b>", page.get_by_role("alert").inner_text())
        page.get_by_role("alert").get_by_role("button").click()
        self.assertEqual(page.get_by_role("alert").count(), 0)
        page.evaluate("""() => {
          document.querySelector('dialog').showModal();
          cvitUI.notify('Помилка','error');
        }""")
        self.assertEqual(page.locator("dialog .cv-notice").inner_text().splitlines()[0], "Помилка")

    def test_personal_workspace_keeps_role_boundaries(self):
        page = self.page
        profile = dict(id=11, name="Ірина", role="admin", rights={"chat": False}, workspace={})
        page.route("https://crm.test/crm/", lambda r: r.fulfill(
            content_type="text/html", body='<section id="overview"><div class="dash-hero">Вітаю</div></section>'))
        page.route("https://crm.test/crm/api/company", lambda r: r.fulfill(json={}))
        page.route("https://crm.test/crm/api/me", lambda r: r.fulfill(json=profile))

        def save(route):
            profile["workspace"] = route.request.post_data_json
            route.fulfill(json=profile["workspace"])

        page.route("https://crm.test/crm/api/me/workspace?account=11", save)
        page.goto("https://crm.test/crm/")
        page.add_style_tag(path=ASSETS / "shell.css")
        page.add_style_tag(path=ASSETS / "theme.css")
        page.add_script_tag(path=ASSETS / "theme.js")
        page.add_script_tag(path=ASSETS / "shell.js")
        page.locator("[data-more]").click()
        page.locator(".sb-preferences").click()
        page.locator('.cv-colors [value="teal"]').check()
        page.locator('.cv-options [name="compact"]').check()
        page.locator('.cv-options [name="greeting"]').uncheck()
        page.get_by_label("Додати до обраного · Проєкти", exact=True).click()
        page.get_by_label("Додати до обраного · Фінанси", exact=True).click()
        page.get_by_label("Вище · Фінанси", exact=True).click()
        page.locator(".cv-settings .primary").click()
        page.locator(".cv-settings").wait_for(state="detached")
        self.assertEqual(page.locator(".sb-nav a").first.get_attribute("href"), "/projects?section=finance")
        self.assertFalse(page.locator(".dash-hero").is_visible())
        self.assertTrue(profile["workspace"]["compact"])
        self.assertEqual(profile["workspace"]["accent"], "teal")
        profile["role"] = "installer"
        page.evaluate("cvitShell.refresh()")
        self.assertEqual(page.locator(".sb-nav a").first.get_attribute("href"), "/projects")
        self.assertEqual(page.locator('.sb-nav a[href*="finance"], .sb-nav a[href*="chat"]').count(), 0)
        page.evaluate("cvitShell.hide()")
        self.assertTrue(page.locator(".dash-hero").is_visible())
        self.assertIsNone(page.locator("body").get_attribute("data-accent"))

    def test_job_menus(self):
        page = self.page
        profile = dict(id=11, name="Ірина", role="member", rights={"chat": False}, workspace={})
        page.route("https://crm.test/crm/", lambda r: r.fulfill(content_type="text/html", body="<main></main>"))
        page.route("https://crm.test/crm/api/company", lambda r: r.fulfill(json={}))
        page.route("https://crm.test/crm/api/me", lambda r: r.fulfill(json=profile))
        page.goto("https://crm.test/crm/")
        for name in ("shell.css", "theme.css"):
            page.add_style_tag(path=ASSETS / name)
        for name in ("theme.js", "shell.js"):
            page.add_script_tag(path=ASSETS / name)
        page.locator(".sb-nav").wait_for(state="attached")
        for menu, key in (("projects","/projects?section=orders"), ("purchasing","/projects?section=warehouse"),
                          ("service","/projects?section=orders"), ("accounting","/clients"),
                          ("estimator","/proposal"), ("installer","/projects")):
            profile.update(menu=menu,role="installer" if menu=="installer" else "member")
            page.evaluate("cvitShell.refresh()")
            self.assertEqual(page.locator(f'.sb-nav > a[href="{key}"]').count(), 1)
            self.assertEqual(page.locator('a[href="/excel"], a[href="/bulk"]').count(), 0, menu)
            if menu == "estimator":
                self.assertEqual(page.locator('.cvit-tabbar a[href="/crm/?view=board"]').count(), 1)
                self.assertEqual(page.locator('.cvit-tabbar a[href="/search"]').count(), 1)
            self.assertEqual(page.locator('.sb-nav a[href*="finance"], .sb-nav a[href*="chat"]').count(), 0)
            page.set_viewport_size({"width":320, "height":720})
            self.assertTrue(page.locator(".cvit-tabbar").evaluate("b=>b.scrollWidth<=b.clientWidth"))
        profile.update(menu="service",role="member",license={"modules":[]},rights={"chat":False,"customers":False})
        page.evaluate("cvitShell.refresh()")
        self.assertEqual(page.locator('a[href*="section=orders"],a[href="/clients"]').count(), 0)
        page.set_viewport_size({"width":1280, "height":800})
        page.locator(".sb-extra summary").click()
        self.assertTrue(page.locator('.sb-extra a[href="/nomenclature"]').is_visible())

    def test_mobile_notification_center(self):
        page = self.page
        page.route("https://crm.test/crm/", lambda r: r.fulfill(content_type="text/html", body="<main></main>"))
        page.route("https://crm.test/crm/api/company", lambda r: r.fulfill(json={}))
        page.route("https://crm.test/crm/api/me", lambda r: r.fulfill(
            json=dict(id=11, name="Ірина", role="admin", rights={"chat": False}, workspace={})))
        event = dict(id=15, category="tasks", stamp="2026-12-20 12:22:00", seen=0,
                     msg="<b>Задача</b>", href="/crm/?view=board#task-1")
        receipts = []

        def notifications(route):
            if route.request.method == "POST":
                receipts.append((route.request.url, route.request.post_data_json))
                event["seen"] = 1
                route.fulfill(json={})
                return
            route.fulfill(json=dict(account=11, items=[event], unread=1-event["seen"],
                                    upto=15, chat=0, messages=0, options={"sound": False}))

        page.route("https://crm.test/api/projects/notifications**", notifications)
        page.goto("https://crm.test/crm/")
        for name in ("shell.css", "theme.css"):
            page.add_style_tag(path=ASSETS / name)
        for name in ("theme.js", "shell.js"):
            page.add_script_tag(path=ASSETS / name)
        page.locator("[data-more] [data-bell-count]").click()
        page.locator(".cv-bell").click()
        self.assertIn("<b>Задача</b>", page.locator(".bell-event.is-new").inner_text())
        page.locator(".cv-inbox [data-read]").click()
        page.locator(".bell-event:not(.is-new)").wait_for()
        self.assertEqual(receipts, [("https://crm.test/api/projects/notifications/seen?account=11",
                                     {"upto": 15, "chat": 0})])
        self.assertEqual(page.locator("[data-bell-count]").count(), 0)

    def test_global_search(self):
        page = self.page
        profile = dict(id=11, name="Ірина", role="member", rights={"chat": False}, workspace={})
        page.route("https://crm.test/crm/", lambda r: r.fulfill(content_type="text/html", body="<main></main>"))
        page.route("https://crm.test/crm/api/company", lambda r: r.fulfill(json={}))
        page.route("https://crm.test/crm/api/me", lambda r: r.fulfill(json=profile))
        page.route("https://crm.test/api/projects/notifications", lambda r: r.fulfill(status=503))
        page.route("https://crm.test/api/projects/workspace?*", lambda r: r.fulfill(json={
            "tasks": [{"id": 3, "title": "Перевірити"}], "jobs": [],
            "orders": [{"id": 7, "vendor": "<b>Brain</b>", "tracking": "20450000000001"}]}))
        page.route("https://crm.test/api/projects/client/directory?*", lambda r: r.fulfill(status=503))
        page.route("https://crm.test/api/1c/items?*", lambda r: r.fulfill(
            json={"results": [{"name": "Монтаж", "ref_key": "а&б"}]}))
        page.route("https://crm.test/api/projects/stock?*", lambda r: r.fulfill(json=[]))
        page.route("https://crm.test/projects?*", lambda r: r.fulfill(content_type="text/html", body="OK"))
        page.goto("https://crm.test/crm/")
        for name in ("shell.css", "theme.css"):
            page.add_style_tag(path=ASSETS / name)
        for name in ("theme.js", "shell.js"):
            page.add_script_tag(path=ASSETS / name)
        page.locator("[data-cvwork=search]").wait_for(state="attached")
        page.keyboard.press("Control+k")
        page.locator(".cv-search input").fill("20450000000001")
        row = page.locator("#cvResults .chosen")
        self.assertIn("<b>Brain</b>", row.inner_text())
        self.assertIn("Клієнти", page.locator(".cv-search [role=status]").inner_text())
        self.assertIn("%26", page.locator('#cvResults a[href^="/nomenclature"]').get_attribute("href"))
        page.keyboard.press("ArrowDown")
        self.assertIn("#task-3", row.get_attribute("href"))
        page.keyboard.press("Escape")
        page.locator("[data-more]").click()
        page.locator("[data-cvwork=search]").click()
        page.locator('[data-scope="orders"]').click()
        page.locator(".cv-search input").fill("Brain")
        row.wait_for()
        self.assertEqual(page.locator("#cvResults a").count(), 1)
        page.keyboard.press("Enter")
        page.wait_for_url("https://crm.test/projects?section=orders&order=7")

    def test_mobile_activity(self):
        page = self.page
        profile = dict(id=11, name="Ірина", role="member", rights={"chat": False}, workspace={})
        page.route("https://crm.test/crm/", lambda r: r.fulfill(content_type="text/html", body="<main></main>"))
        page.route("https://crm.test/crm/api/company", lambda r: r.fulfill(json={}))
        page.route("https://crm.test/crm/api/me", lambda r: r.fulfill(json=profile))
        page.route("https://crm.test/api/projects/notifications", lambda r: r.fulfill(status=503))
        event = dict(id=15, job=7, project="Офіс", person="Ірина", actor=11,
                     action="Оновлено проєкт · версія 2", rev=2, stamp="2026-12-20 12:22:00")
        data = dict(events=[event], before=15, people=[dict(id=11, name="Ірина")],
                    jobs=[dict(id=7, name="Офіс")])
        def feed(route):
            if "before=15" in route.request.url:
                route.fulfill(json=dict(events=[dict(event, id=14, rev=1)], before=None))
            elif "job=7" in route.request.url:
                route.fulfill(json=dict(data, events=[], before=None))
            else:
                route.fulfill(json=data)

        page.route("https://crm.test/api/projects/activity?*", feed)
        page.route("https://crm.test/api/projects/activity/15", lambda r: r.fulfill(
            json=[dict(group="<b>Камера</b>", label="Ціна", old="100", new="125")]))
        page.goto("https://crm.test/crm/")
        for name in ("shell.css", "theme.css"):
            page.add_style_tag(path=ASSETS / name)
        for name in ("theme.js", "shell.js"):
            page.add_script_tag(path=ASSETS / name)
        page.locator("[data-more]").click()
        page.locator("[data-cvwork=activity]").click()
        page.locator(".cv-activity summary").click()
        self.assertEqual(page.locator(".activity-change b").inner_text(), "125")
        self.assertEqual(page.locator(".cv-activity h4").inner_text(), "<b>Камера</b>")
        self.assertTrue(page.locator(".cv-activity").evaluate("d=>d.scrollWidth<=d.clientWidth"))
        page.locator("[data-older]").click()
        page.locator(".activity-list article").nth(1).wait_for(state="attached")
        page.locator(".cv-activity select[name=job]").select_option("7")
        page.locator(".activity-filters [type=submit]").click()
        page.get_by_text("За цими умовами подій немає.").wait_for()
        page.locator(".activity-filters [type=reset]").click()
        page.locator(".activity-list article").wait_for()
        profile["role"] = "installer"
        page.evaluate("cvitShell.refresh()")
        self.assertEqual(page.locator("[data-cvwork=activity], .cv-activity[open]").count(), 0)

    def test_kanban_drag_hidden_stage_and_rejected_move(self):
        page = self.page
        page.set_viewport_size({"width": 1220, "height": 900})
        self.mount("kanban", '<div id="board"></div>')
        page.evaluate("""() => {
          const a={id:1,name:'Офіс',stage:1,owner:1,lead:1,priority:'normal',
            rev:1,total:500,profit:100,deadline:'2027-01-01'};
          const state={uid:1,role:'member',today:'2026-12-30',
            stages:['Чернетка','Розрахунок','КП','Погоджено','Монтаж','Завершено'],
            people:[{id:1,name:'Ірина',role:'member'}],
            jobs:[a,{...a,id:2,deadline:'2026-12-30'}, {...a,id:3,deadline:null}]};
          window.calls=[];
          mountProjects(document.querySelector('#board'),state,
            async(j,n)=>{
              calls.push([j.id,j.rev,n]);
              if(j.rev!==1)throw Error('Колега зберіг нову версію');
              return j.rev+1;
            },String,async(j,c)=>{window.saved=c;return j.rev+1});
        }""")
        page.get_by_label("Усі терміни").select_option("soon")
        page.get_by_label("За оновленням").select_option("deadline")
        self.assertEqual(page.locator(".kb-card").count(), 2)
        self.assertEqual(page.locator(".kb-card").first.get_attribute("data-job"), "2")
        page.get_by_label("Фільтр за етапом").select_option("1")
        self.assertEqual(page.locator(".kb-lane").count(), 1)
        card = page.locator('[data-job="1"]')
        box = card.bounding_box()
        page.mouse.move(box["x"] + 20, box["y"] + 22)
        page.mouse.down()
        page.mouse.move(box["x"] + 50, box["y"] + 40, steps=6)
        target = page.locator('.kb-tray [data-stage="4"]')
        target.wait_for()
        target.hover()
        target.hover()
        page.mouse.up()
        page.get_by_text("Приховано фільтрами", exact=False).wait_for()
        self.assertEqual(page.evaluate("calls"), [[1, 1, 4]])
        page.get_by_role("button", name="Скинути", exact=True).click()
        card.locator(".kb-next").click()
        page.get_by_text("Колега зберіг нову версію", exact=True).wait_for()
        self.assertEqual(card.get_attribute("data-stage"), "4")
        self.assertEqual(page.evaluate("calls[1]"), [1, 2, 5])
        page.set_viewport_size({"width": 375, "height": 812})
        page.locator('[data-job="2"] .kb-edit').click()
        page.get_by_role("button", name="+3 дні", exact=True).click()
        page.locator(".kb-editor [type=submit]").click()
        self.assertEqual(page.evaluate("saved.deadline"), "2027-01-02")

    def test_personal_dashboard(self):
        page = self.page
        page.set_viewport_size({"width": 1460, "height": 950})
        profile = dict(id=11, name="Ірина", role="member", rights={"chat": False}, workspace={})
        page.route("https://crm.test/crm/", lambda r: r.fulfill(content_type="text/html",
                   body='<style>*{box-sizing:border-box}</style><section id="overview"></section>'))
        page.route("https://crm.test/crm/api/company", lambda r: r.fulfill(json={}))
        page.route("https://crm.test/crm/api/me", lambda r: r.fulfill(json=profile))
        page.route("https://crm.test/api/projects/notifications", lambda r: r.fulfill(status=503))

        def save(route):
            profile["workspace"] = route.request.post_data_json
            route.fulfill(json=profile["workspace"])

        def mount():
            page.goto("https://crm.test/crm/")
            for name in ("shell.css", "theme.css", "dashboard.css"):
                page.add_style_tag(path=ASSETS / name)
            for name in ("theme.js", "dashboard.js", "shell.js"):
                page.add_script_tag(path=ASSETS / name)
            page.locator(".sb-preferences").wait_for(state="attached")
            page.evaluate("""() => {
              window.sample={me:{id:11,name:'Ірина',role:'member',rights:{chat:false}},today:'2026-12-20',
                tasks:Array.from({length:8},(_,i)=>({id:i+1,title:'Монтаж '+i,priority:'normal'}))};
              updateDashboard(sample);
            }""")

        page.route("https://crm.test/crm/api/me/workspace?account=11", save)
        # Seed the basket before the shell renders so its badge timer won't reload the open settings.
        page.add_init_script('localStorage.setItem("cvit_picked_v2", JSON.stringify({a:{},b:{}}))')
        mount()
        self.assertEqual(page.locator('.dash a[href="/proposal"] b').inner_text(), "2")
        self.assertEqual(page.locator('.dash a[href="/search"]').count(), 1)
        self.assertEqual(page.locator('.dash a[href="/bulk"], .dash a[href="/excel"]').count(), 0)
        widgets = page.locator(".dash-widget")
        self.assertEqual(widgets.first.get_attribute("data-widget"), "greeting")
        page.locator(".dash-toolbar button").click()
        page.locator('[data-block=actions] [draggable]').drag_to(page.locator('[data-block=greeting]'))
        self.assertEqual(widgets.first.get_attribute("data-widget"), "actions")
        page.get_by_label("Ширина · Швидкі дії").select_option("3")
        page.get_by_label("Ширина · Привітання").select_option("3")
        page.locator("[name=task_rows]").select_option("3")
        page.locator("[name=metrics]").uncheck()
        page.locator(".cv-settings .primary").click()
        page.locator(".cv-settings").wait_for(state="detached")
        self.assertEqual(profile["workspace"]["widgets"][0], "actions")
        mount()
        self.assertEqual(widgets.first.get_attribute("data-widget"), "actions")
        # Compare the same layout frame, even during the page entrance animation.
        self.assertTrue(widgets.evaluate_all(
            "nodes=>nodes[0].getBoundingClientRect().top===nodes[1].getBoundingClientRect().top"))
        self.assertEqual(page.locator(".dash-metrics").count(), 0)
        self.assertEqual(page.locator(".dash-row").count(), 3)
        page.locator(".dash-more").click()
        self.assertEqual(page.locator(".dash-row").count(), 6)
        page.evaluate("updateDashboard(sample)")
        self.assertEqual(page.locator(".dash-row").count(), 6)
        page.set_viewport_size({"width": 375, "height": 812})
        self.assertGreater(widgets.nth(1).bounding_box()["y"], widgets.first.bounding_box()["y"])
        page.locator(".dash-toolbar button").click()
        page.get_by_label("Вище · віджет Привітання").click()
        self.assertEqual(widgets.first.get_attribute("data-widget"), "greeting")
        page.locator("[data-reset-layout]").click()
        self.assertEqual(page.locator(".dash-metrics").count(), 1)
        self.assertTrue(page.locator(".cv-options").evaluate("d=>d.scrollWidth<=d.clientWidth"))
        page.get_by_role("button", name="Скасувати", exact=True).click()
        page.locator(".cv-settings").wait_for(state="detached")
        self.assertEqual(widgets.first.get_attribute("data-widget"), "actions")
        self.assertEqual(page.locator(".dash-metrics").count(), 0)
        page.evaluate("updateDashboard({...sample,me:{id:12,role:'installer',name:'Юрій',rights:{chat:false}}})")
        self.assertEqual(widgets.first.get_attribute("data-widget"), "greeting")
        self.assertEqual(page.locator(".dash-metrics").count(), 1)
        self.assertEqual(page.locator('.dash a[href="/search"], .dash a[href*="chat"]').count(), 0)

    def test_mobile_install_and_reconnect(self):
        page = self.page
        page.set_viewport_size({"width": 320, "height": 660})
        profile = dict(id=11, name="Ірина", role="member", rights={"chat": True}, workspace={})
        page.route("https://crm.test/crm/", lambda r: r.fulfill(content_type="text/html", body="<textarea></textarea>"))
        page.route("https://crm.test/crm/api/company", lambda r: r.fulfill(json={}))
        page.route("https://crm.test/crm/api/me", lambda r: r.fulfill(json=profile))
        page.route("https://crm.test/api/projects/notifications", lambda r: r.fulfill(status=503))
        page.goto("https://crm.test/crm/")
        for name in ("shell.css", "theme.css"):
            page.add_style_tag(path=ASSETS / name)
        for name in ("theme.js", "shell.js"):
            page.add_script_tag(path=ASSETS / name)
        page.locator('textarea').fill("Незбережена чернетка")
        bar = page.locator(".cvit-tabbar")
        bar.wait_for()
        self.assertTrue(bar.evaluate("b=>b.scrollWidth<=b.clientWidth"))
        self.assertTrue(bar.evaluate("b=>[...b.children].every(x=>x.clientHeight>=44 && x.clientWidth>=44)"))
        self.assertEqual(bar.locator('[href="/projects"]').count(), 1)
        self.assertEqual(bar.locator('[aria-current="page"]').get_attribute("href"), "/crm/")
        page.evaluate("""() => {
          const e=new Event('beforeinstallprompt',{cancelable:true});
          e.prompt=async()=>window.asked=true;
          e.userChoice=Promise.resolve({outcome:'accepted'});
          window.dispatchEvent(e);
        }""")
        page.locator("[data-more]").click()
        page.locator(".sb-install").click()
        page.locator(".cv-install [data-prompt]").click()
        page.locator(".cv-install").wait_for(state="detached")
        self.assertTrue(page.evaluate("window.asked"))
        page.evaluate("dispatchEvent(new Event('appinstalled'))")
        page.locator("[data-more]").click()
        self.assertFalse(page.locator(".sb-install").is_visible())
        self.assertEqual(page.locator("[data-more]").get_attribute("aria-expanded"), "true")
        page.keyboard.press("Escape")
        page.locator(".cvit-sb.open").wait_for(state="detached")
        page.route("https://crm.test/sw.js", lambda r: r.abort())
        page.evaluate("dispatchEvent(new Event('offline'))")
        page.locator(".cv-connection").wait_for()
        page.route("https://crm.test/sw.js", lambda r: r.fulfill(content_type="application/javascript", body="// OK"))
        page.locator(".cv-connection button").click()
        page.locator(".cv-connection").wait_for(state="detached")
        self.assertEqual(page.locator("textarea").input_value(), "Незбережена чернетка")
        page.evaluate("window.cvitShell.refresh()")
        self.assertEqual(bar.locator("button[data-more]").count(), 1)

    def test_service_worker_offline_navigation(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread

        worker = (ASSETS.parents[1] / "static" / "sw.js").read_bytes()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                script = self.path == "/sw.js"
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript" if script else "text/html")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(worker if script else b"<main>CRM</main>")

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        page = self.page
        page.goto(base + "/crm/")
        page.evaluate("navigator.serviceWorker.register('/sw.js').then(()=>true)")
        page.wait_for_function("!!navigator.serviceWorker.controller")
        page.context.set_offline(True)
        response = page.goto(base + "/projects?job=7")
        self.assertEqual(response.status, 503)
        self.assertEqual(page.locator("h1").inner_text(), "Сервер недоступний")
        self.assertFalse(page.evaluate("fetch('/api/projects').then(()=>true,()=>false)"))
        self.assertFalse(page.evaluate("fetch('/api/projects',{method:'POST'}).then(()=>true,()=>false)"))
        self.assertEqual(page.evaluate("caches.keys()"), [])
        page.context.set_offline(False)
        page.get_by_role("button", name="Спробувати знову").click()
        page.locator("main").get_by_text("CRM", exact=True).wait_for()
        self.assertEqual(page.url, base + "/projects?job=7")

    def _setup_project_chat(self):
        page = self.page
        root = ASSETS.parents[1]
        calls = []
        page.route("https://crm.test/projects?catalog=test", lambda r: r.fulfill(
            content_type="text/html", path=root / "templates/projects.html"))
        page.route("https://crm.test/crm/static/*", lambda r: r.fulfill(path=ASSETS / r.request.url.split("/")[-1]))
        page.route("https://crm.test/static/projects.js", lambda r: r.fulfill(path=root / "static/projects.js"))
        page.route("https://crm.test/crm/api/me", lambda r: r.fulfill(json={
            "id": 5, "role": "member", "name": "Олена", "rights": {"chat": True}}))
        page.route("https://crm.test/crm/api/company", lambda r: r.fulfill(json={}))
        page.route("https://crm.test/api/projects?focus=0", lambda r: r.fulfill(json={
            "uid": 5, "role": "member", "alerts": [], "jobs": [], "people": []}))
        page.route("https://crm.test/api/projects/notifications", lambda r: r.fulfill(json={
            "account": 5, "options": {}, "messages": 3, "items": [], "unread": 0}))
        page.route("https://crm.test/api/projects/stock?*", lambda r: r.fulfill(json=[]))

        def inbox(route):
            calls.append(route.request.url)
            route.fulfill(json={"team/0": {"unread": 2}} if "preview" in route.request.url else {})

        page.route("https://crm.test/api/projects/chat*", inbox)
        page.goto("https://crm.test/projects?catalog=test")
        page.get_by_text("Чати · 3", exact=True).wait_for()
        return calls

    def test_project_chat_counts_reuse_notification_total(self):
        page = self.page
        calls = self._setup_project_chat()
        self.assertIsNone(page.evaluate("cvitShell.chatTotal(77)"))
        calls.clear()
        page.evaluate("async()=>{await refreshCounts();await refreshCounts()}")
        self.assertEqual(calls, [])
        page.evaluate("""async()=>{
          document.querySelector('#screen').innerHTML='<select id="rooms"><option value="team/0" data-label="Команда"></option></select>';
          await refreshCounts()
        }""")
        self.assertEqual(calls, ["https://crm.test/api/projects/chat?preview=true"])
        self.assertEqual(page.locator("#rooms option").text_content(), "Команда (2)")

    def test_one_chat_refresh_loads_all_new_pages(self):
        self._setup_project_chat()
        page = self.page
        page.route("https://crm.test/api/projects", lambda r: r.fulfill(json={
            "uid": 5, "role": "member", "alerts": [], "jobs": [], "people": []}))
        page.route("https://crm.test/api/projects/groups", lambda r: r.fulfill(json=[]))
        team = "https://crm.test/api/projects/chat/team/0"
        page.route(team + "/info?*", lambda r: r.fulfill(json={
            "members": [], "readers": [], "online": [], "reactions": []}))
        page.route(team + "/seen?*", lambda r: r.fulfill(json={}))
        cursors = []

        def messages(route):
            after = int(route.request.url.split("after=")[1])
            cursors.append(after)
            end = 1 if not after else min(54, after + 50)
            route.fulfill(json=[dict(id=i, author=2, body=str(i), stamp="", mentions=[])
                                for i in range(after + 1, end + 1)])

        page.route(team + "?after=*", messages)
        page.evaluate("""async () => {
          history.replaceState({}, "", "/projects?chat=team/0");
          window.WebSocket = class { constructor() { window.socketForTest = this } };
          window.setInterval = () => 0;
          await openChat();
          await window.socketForTest.onmessage();
        }""")
        page.locator('#thread article[data-mid="54"]').wait_for(state="attached", timeout=4000)
        self.assertEqual(cursors, [0, 1, 51])
        self.assertEqual(page.locator("#thread article").count(), 54)
