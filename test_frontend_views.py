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
