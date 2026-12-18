"""Шаблони КП: python -m pytest tests/test_kp_templates.py -q"""
import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def kt(tmp_path, monkeypatch):
    monkeypatch.setenv("KP_TEMPLATES_DB", str(tmp_path / "t.db"))
    import kp_templates
    return importlib.reload(kp_templates)


def test_client_price_rules(kt):
    tpl = {"discount_pct": 10, "markup_pct": 25}
    assert kt.client_price({"client_price": 777, "retail": 1000}, tpl) == 777          # фіксована
    assert kt.client_price({"retail": 1000}, tpl) == 900                               # роздріб − знижка шаблону
    assert kt.client_price({"retail": 1000, "discount_pct": 5}, tpl) == 950             # власна знижка
    assert kt.client_price({"purchase": 100}, tpl) == 125                              # закупка + націнка шаблону
    assert kt.client_price({"price": 100, "markup": 20}) == 120                        # стара модель КП
    assert kt.client_price({"purchase": 100, "markup_pct": 0}, tpl) == 100             # 0 — це теж значення


def test_save_get_update_delete(kt):
    r = kt.save_template({"name": "Pepco — стандарт", "customer_name": "ТОВ Пепко", "discount_pct": "7,5", "accent": "#ff0000",
                          "items": [{"name": "Камера", "qty": 12, "purchase": 1500, "retail": 2200, "onec_ref": "code:1"},
                                    {"name": ""}, {"name": "Комутатор", "qty": 0, "discount_pct": ""}]}, "admin")
    assert r["ok"] and r["items"] == 2
    t = kt.get_template(r["id"])
    assert t["discount_pct"] == 7.5 and t["accent"] == "FF0000" and t["updated_by"] == "admin"
    assert [i["name"] for i in t["items"]] == ["Камера", "Комутатор"]
    assert t["items"][1]["qty"] == 1 and t["items"][1]["discount_pct"] is None
    t["items"] = t["items"][:1]
    t["name"] = "Pepco"
    assert kt.save_template(t)["ok"]
    assert kt.get_template(r["id"])["name"] == "Pepco" and len(kt.get_template(r["id"])["items"]) == 1
    assert kt.list_templates()[0]["n_items"] == 1
    assert not kt.save_template({"name": " "})["ok"]
    kt.delete_template(r["id"])
    assert kt.get_template(r["id"]) is None
