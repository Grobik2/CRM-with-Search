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


def _xlsx(sheets):
    from io import BytesIO
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_our_kp_prefers_detailed_sheet(kt):
    data = _xlsx({
        "КП": [["шапка"], [], ["Комерційна пропозиція"], ["Замовник: ТОВ Пепко"], [],
               ["№", "Назва", "К-сть", "Од. вим.", "Ціна, грн.", "Сума, грн."],
               [1, "Камера Hikvision", 12, "шт", 1980, 23760],
               [2, "Реєстратор", 1, "шт", 8100, 8100],
               ["Разом:", None, None, None, None, 31860], ["В тому числі ПДВ:", None, None, None, None, 5310]],
        "Деталі (внутрішнє)": [["№", "Назва", "Артикул", "Код 1С", "К-сть", "Закупка", "Роздріб", "Знижка %", "Ціна клієнту", "Сума"],
                               [1, "Камера Hikvision", "DS-2CD1123G2", "00-101", 12, 1500, 2200, 10, 1980, 23760],
                               [2, "Реєстратор", "DS-7608NI", "", 1, 0, 9000, 10, 8100, 8100]],
    })
    r = kt.parse_excel(data)
    assert r["ok"] and r["sheet"] == "Деталі (внутрішнє)", r
    assert r["customer"] == "ТОВ Пепко"
    a, b = r["items"]
    assert a["code"] == "00-101" and a["purchase"] == 1500 and a["retail"] == 2200 and a["discount_pct"] == 10
    assert a["price"] == 1980 and a["qty"] == 12
    assert b["sku"] == "DS-7608NI" and b["discount_pct"] == 10


def test_parse_customer_spec(kt):
    data = _xlsx({"Специфікація": [
        ["Погоджено замовником"], [],
        ["№ п/п", "Найменування товару", "Модель", "Кількість", "Ціна, грн з ПДВ", "Сума, грн з ПДВ", "Роздрібна ціна", "Знижка"],
        [None, "Відеонагляд", None, None, None, None, None, None],                 # розділ
        [1, "IP камера купольна 4MP", "DS-2CD1143G2-I", 5, 2000, 10000, 2500, None],  # знижка з роздрібу → 20
        [2, "Кабель UTP 305м", "", 2, None, 14000, None, 0.15],                    # ціна з суми, знижка 15%
        [3, "Монтаж", "", 1, 5000, 5000, None, None],
        ["", "Всього:", "", "", "", 29000, "", ""],
    ]})
    r = kt.parse_excel(data)
    assert r["ok"], r
    names = [i["name"] for i in r["items"]]
    assert names == ["IP камера купольна 4MP", "Кабель UTP 305м", "Монтаж"]
    cam, cab, _ = r["items"]
    assert cam["sku"] == "DS-2CD1143G2-I" and cam["discount_pct"] == 20 and cam["price"] == 2000
    assert cab["price"] == 7000 and cab["discount_pct"] == 15


def test_parse_bad(kt):
    assert not kt.parse_excel(b"nope")["ok"]
    assert not kt.parse_excel(_xlsx({"A": [["x", "y"], [1, 2]]}))["ok"]


def test_parse_1c_order_sections_and_discount_amount(kt):
    """Вивантаження з 1С: рядки розділів із сумою — не товари; «Знижка» в гривнях → % від роздробу."""
    data = _xlsx({"Замовлення": [
        ["Замовлення покупця № 446 від 7 грудня 2026 р."],
        ["Замовник:", 'ТОВ "АЛЕКС-БУД", ІПН 327697526521'],
        [],
        ["№", "Дата", "Товари (роботи, послуги)", "Код", "Кіл-ть", "Од.", "Ціна", "Знижка", "Сума"],
        [None, None, "Мережеве обладнання", None, None, None, None, None, 9222.58],     # розділ
        [1, "25.12.26", "Шафа настінна 12U", "00000017581", 1, "шт", 10334.10, 1550.12, 8783.98],
        [2, "25.12.26", "Шнур живлення 3 м", "00000015275", 1, "шт", 516.00, 77.40, 438.60],
        [None, None, "Роботи", None, None, None, None, None, 152844.44],               # розділ
        [1, "25.12.26", "Влаштування мережі", "00000016291", 1, "шт", 155963.71, 3119.27, 152844.44],
        ["Разом:", None, None, None, None, None, None, None, 162067.02],
    ]})
    r = kt.parse_excel(data)
    assert r["ok"], r
    assert [i["name"] for i in r["items"]] == ["Шафа настінна 12U", "Шнур живлення 3 м", "Влаштування мережі"]
    shafa = r["items"][0]
    assert shafa["retail"] == 10334.10 and shafa["price"] == 8783.98 and round(shafa["discount_pct"], 2) == 15.0
    total = sum(round(i["retail"] * i["qty"] * (1 - i["discount_pct"] / 100), 2) for i in r["items"])
    assert round(total, 2) == 162067.02


def test_parse_explains_unknown_layout(kt):
    r = kt.parse_excel(_xlsx({"A": [["Артикул", "Щось", "Ще щось"], ["x1", "y", "z"]]}))
    assert not r["ok"] and "Ось що видно" in r["message"]
