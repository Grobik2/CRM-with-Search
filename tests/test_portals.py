import os
import supplier_portals as sp


def test_relevance():
    assert sp.relevance("ДБЖ APC", "ДБЖ APC Back-UPS 650VA") == 1
    assert sp.relevance("камера hikvision", "Камера Hikvision DS-2CD1043G0-I") == 1
    assert sp.relevance("ДБЖ APC", "Комутатор TP-Link") == 0


def test_normalize_usd_and_filter(monkeypatch):
    monkeypatch.setenv("SUP_USD_RATE", "40")
    monkeypatch.setenv("SUP_EUR_RATE", "45")
    p = {"key": "x", "name": "X"}
    rows = sp.normalize(p, "apc 650", [
        {"name": "ДБЖ APC Back-UPS 650VA", "price": 100, "currency": "USD", "prices": [{"label": "РРЦ", "value": 4800, "currency": "UAH"}]},
        {"name": "Кабель живлення", "price": 5, "currency": "USD"},
    ])
    assert len(rows) == 1
    assert rows[0]["price"] == 4000 and rows[0]["price_orig"] == 100
    assert "100 USD" in rows[0]["chars"] and "РРЦ" in rows[0]["chars"]


def test_available_needs_creds(monkeypatch):
    p = {"key": "zz", "name": "Z", "needs_login": True}
    monkeypatch.delenv("SUP_ZZ_LOGIN", raising=False)
    assert not sp.available(p)
    monkeypatch.setenv("SUP_ZZ_LOGIN", "a")
    monkeypatch.setenv("SUP_ZZ_PASSWORD", "b")
    assert sp.available(p)
    monkeypatch.setenv("SUP_ZZ_ENABLED", "0")
    assert not sp.available(p)
    assert sp.available({"key": "yy", "name": "Y", "needs_login": False})


def test_neo_price_sample(tmp_path):
    import pytest
    xlwt = pytest.importorskip("xlwt")
    import neo_price
    wb = xlwt.Workbook()
    wb.add_sheet("news")
    sh = wb.add_sheet("TDSheet")
    sh.write(0, 3, "Neo-Service")
    sh.write(2, 3, "20.11.2026 11:01:35")
    sh.write(3, 4, 45.15)
    for i, h in enumerate(["Група", "Виробник", "P/N", "Номенклатура", "Од.", "Гурт", "Розд гр.", "Гар.", "Скл", "", "Код"]):
        sh.write(4, i, h)
    sh.write(5, 0, "ББЖ"); sh.write(5, 8, "+")
    for c, v in enumerate(["ББЖ", "APC", "BX1000MI", "ДБЖ APC Back-UPS 1000VA", "шт", 100.0, 5500.5, 24.0, "+", "/\\", 1234.0]):
        sh.write(6, c, v)
    f = tmp_path / "neo.xls"
    wb.save(str(f))
    assert neo_price.is_neo(f)
    d = neo_price.parse(f)
    assert d["rate"] == 45.15 and d["date"] == "20.11.2026" and len(d["rows"]) == 1
    sku, name, site, price, stock, url, chars, cat = d["rows"][0]
    assert (sku, site, price, cat) == ("BX1000MI", "Neoservice", 5500.5, "ББЖ")
    assert "менше 5" in stock and "100 USD" in chars and "ціна зросла" in chars and "1234" in chars


def test_infotech_price(tmp_path, monkeypatch):
    import json
    import infotech_price
    monkeypatch.delenv("INFOTECH_PRICE_DIVISOR", raising=False)
    prods = [{"name": f"Товар {i}", "partNumber": str(100 + i), "price": 40.5 * (1000 + i), "currency": "грн",
              "category": "Відеоспостереження", "subcategory": "IP", "description": "", "manufacture": "Hikvision",
              "productUrl": f"https://infotech.ua/goods/{i}", "QNT": q, "QNTNBD": n}
             for i, (q, n) in enumerate([("В наявності", ""), (2, ""), ("Немає в наявності", "В наявності")])]
    f = tmp_path / "all_goods_data.json"
    f.write_text(json.dumps({"date_generation": "28.09.2026 13:01:05", "products": prods}, ensure_ascii=False), encoding="utf-8")
    assert infotech_price.is_infotech(f)
    d = infotech_price.parse(f)
    assert d["divisor"] == 40.5 and d["date"] == "28.09.2026"
    assert [r[3] for r in d["rows"]] == [1000, 1001, 1002]
    assert [r[4] for r in d["rows"]] == ["В наявності", "Закінчується (2 шт)", "В наявності (інший склад)"]
    monkeypatch.setenv("INFOTECH_PRICE_DIVISOR", "1")
    assert infotech_price.parse(f)["rows"][0][3] == 40500


def test_cms_public_purchase_price(monkeypatch):
    p = sp.BY_KEY["cms"]
    assert not sp.effective_needs_login(p)
    monkeypatch.setattr(sp, "rates", lambda: 1 / 0)
    for raw, expected in [(1000, 650), (39.10, 25.42), (10334.10, 6717.17)]:
        item = {"name": "Патч-корд", "price": raw, "currency": "UAH"}
        row, = sp.normalize(p, "Патч-корд", [item])
        assert row["price"] == expected and row["price_orig"] == raw
        assert sp.normalize(p, "Патч-корд", [row])[0]["price"] == expected
    assert not sp.normalize(p, "Кабель", [{"name": "Кабель", "price": x}
                                          for x in (None, 0, -1, "договірна")])
    assert not sp.normalize(p, "Кабель", [{"name": "Кабель", "price": 100, "currency": "USD"}])
