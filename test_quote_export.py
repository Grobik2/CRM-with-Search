import asyncio
import io
import os
import unittest
from unittest.mock import patch

import kp_export


class QuoteExportTests(unittest.TestCase):
    def quote(self, count=1, **design):
        line = dict(name="Монтаж", qty=2, purchase=87.23, client_price=120,
                    site="InternalVendor", sku="InternalSku")
        model = kp_export.build_model(dict(customer="ТОВ Тест", items=[line] * count))
        profile = dict(name="CRM", legal="ТОВ Приклад", phone="123456")
        with patch.dict(os.environ, KP_COMPANY_NAME="", KP_COMPANY_DETAILS=""):
            kp_export.personalize(model, profile, "data:image/png;base64,AA==", design)
        return kp_export.to_html(model)

    def test_client_preview(self):
        html = self.quote(layout="modern", intro="<b>Тест</b>", color="invalid")
        for value in ('class="modern"', "ТОВ Приклад", "123456", "&lt;b&gt;Тест",
                      "240,00", "#3853A9", "data:image/png"):
            self.assertIn(value, html)
        for value in ("InternalVendor", "InternalSku", "87,23", "onclick="):
            self.assertNotIn(value, html)

    def test_classic_without_logo(self):
        html = self.quote(logo="none")
        self.assertIn('class="classic"', html)
        self.assertNotIn("<img", html)

    def test_template_logo_and_environment_overrides(self):
        with patch.dict(os.environ, KP_COMPANY_NAME="Company", KP_COMPANY_DETAILS="Office"):
            for mode, expected in (("auto", "template.png"), ("company", None)):
                model = kp_export.build_model({})
                model["logo"] = "template.png"
                kp_export.personalize(model, {}, "data:image/png;base64,AA==", {"logo": mode})
                self.assertEqual(model["logo"], expected)
                self.assertEqual(bool(model.get("company_logo")), mode == "company")
                self.assertEqual((model["company"], model["details"]), ("Company", "Office"))

    @unittest.skipUnless(os.getenv("CRM_CHROMIUM_PATH"), "Requires Chromium")
    def test_multipage_pdf(self):
        from pypdf import PdfReader
        html = self.quote(90, layout="modern", logo="none", terms="Умови оплати")
        pdf = PdfReader(io.BytesIO(asyncio.run(kp_export.to_pdf(html))))
        self.assertGreater(len(pdf.pages), 1)
        text = "".join(page.extract_text() for page in pdf.pages)
        self.assertEqual(text.count("Монтаж"), 90)
        self.assertIn("Умови оплати", text)
        self.assertIn("21600,00", "".join(text.split()))
        self.assertNotIn("InternalVendor", text)
