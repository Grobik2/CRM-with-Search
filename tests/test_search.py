"""Пошук по каталогу (FTS-індекс) і пошук в інтернеті (джерела підмінені — без мережі)."""
import sqlite3

import pytest

import catalog_search as cs
import web_sources as ws

PRODUCTS = [
    ("DS-2CD1043G2-LIUF", "Камера відеоспостереження Hikvision DS-2CD1043G2-LIUF (2.8)", "Brain", 4882, "В наявності", "Камери"),
    ("BAT-1", "Батарея до ДБЖ CSB 12V 7Ah", "Brain", 900, "В наявності", "Акумулятори"),
    ("RTM1000", "ДБЖ Ritar Proxima-L RTM1000 600Вт AVR", "Viatec Energy", 4715, "В наявності", "ДБЖ"),
    ("UPS2000", "Пристрій безперебійного живлення Vinga LCD 2000VA", "Brain", 6899, "В наявності", "ДБЖ"),
    ("NVR-4", "4-канальний відеореєстратор Dahua", "Viatec Video", 4275, "В наявності", "Реєстратори"),
    ("NVR-8", "8-канальний відеореєстратор Dahua", "Viatec Video", 6930, "Під замовлення", "Реєстратори"),
    ("INV-15", "Сонячний інвертор Deye 15кВт", "Viatec Energy", 90000, "В наявності", "Інвертори"),
    ("INV-5", "Сонячний інвертор Solarverse 5kW", "Viatec Energy", 19515, "В наявності", "Інвертори"),
    ("CAM-OUT", "4 Мп вулична Wi-Fi відеокамера", "Viatec Video", 4185, "В наявності", "Камери"),
    ("BRK", "Кронштейн для камери Hikvision", "Brain", 300, "В наявності", "Аксесуари"),
    ("LEN", "Ноутбук Lenovo IdeaPad Slim 3", "Brain", 32999, "В наявності", "Ноутбуки"),
]


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE products (id INTEGER PRIMARY KEY, sku TEXT, name TEXT, site_name TEXT, price REAL, "
              "in_stock TEXT, url TEXT, characteristics TEXT, category TEXT)")
    c.executemany("INSERT INTO products (sku,name,site_name,price,in_stock,url,characteristics,category) VALUES (?,?,?,?,?,'','',?)",
                  PRODUCTS)
    c.commit()
    assert cs.rebuild_index(c) == len(PRODUCTS)
    return c


def names(rows):
    return [r[1] for r in rows]


def test_synonyms_and_numbers(conn):
    assert names(cs.search(conn, "ups 1000", 3))[0].startswith("ДБЖ Ritar")
    assert "2000VA" in names(cs.search(conn, "дбж 2000", 3))[0]


def test_accessories_go_down(conn):
    top = names(cs.search(conn, "дбж", 5))
    assert not top[0].startswith("Батарея до")
    cams = names(cs.search(conn, "камера hikvision", 5))
    assert cams[0].startswith("Камера")
    assert cams.index("Кронштейн для камери Hikvision") > cams.index(cams[0])  # аксесуар нижче за саму камеру


def test_channels_and_units(conn):
    assert names(cs.search(conn, "реєстратор dahua 8 каналів", 2))[0].startswith("8-канальний")
    assert "5kW" in names(cs.search(conn, "інвертор 5 квт", 2))[0]  # не 15 кВт


def test_model_with_other_suffix(conn):
    assert "DS-2CD1043G2-LIUF" in names(cs.search(conn, "DS-2CD1043G2-I", 3))[0]


def test_soft_match_when_word_missing(conn):
    assert names(cs.search(conn, "камера на вулицю 4мп", 3))[0] == "4 Мп вулична Wi-Fi відеокамера"
    assert names(cs.search(conn, "ноутбук lenovo", 3))[0].startswith("Ноутбук Lenovo")


def test_filters(conn):
    assert all(r[2] == "Brain" for r in cs.search(conn, "дбж", 10, site="brain"))
    assert all(r[3] <= 5000 for r in cs.search(conn, "дбж", 10, price_max=5000))
    assert "8-канальний відеореєстратор Dahua" not in names(cs.search(conn, "реєстратор", 10, in_stock_only=True))


def test_exact_sku(conn):
    assert cs.search(conn, "RTM1000", 3)[0][0] == "RTM1000"


# ---------------- пошук в інтернеті ----------------

def test_price_from_text():
    assert ws.price_from_text("Ціна: 12 499 ₴ у наявності") == 12499
    assert ws.price_from_text("від 3 299 грн") == 3299
    assert ws.price_from_text("1999.50 грн") == 1999.5
    assert ws.price_from_text("без ціни 2024 року") is None


def test_page_price_jsonld(monkeypatch):
    html = '''<html><script type="application/ld+json">{"@type":"Product","name":"X",
      "offers":{"@type":"Offer","price":"4599.00","priceCurrency":"UAH","availability":"https://schema.org/InStock"}}</script></html>'''

    class R:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
        text = html
    monkeypatch.setattr(ws.httpx, "get", lambda *a, **k: R())
    assert ws.page_price("https://shop.ua/x") == {"price": 4599.0, "availability": "в наявності"}


def test_web_search_merges_sources(monkeypatch):
    monkeypatch.setenv("SERPER_API_KEY", "test")

    def fake_serper(endpoint, payload, key):
        if endpoint == "shopping":
            return {"shopping": [
                {"title": "Камера Hikvision DS-2CD1043G2", "link": "https://rozetka.com.ua/cam/p1/", "price": "4 699 ₴", "source": "Rozetka"},
                {"title": "Камера Hikvision DS-2CD1043G2", "link": "https://allo.ua/cam", "price": "4 499 ₴", "source": "Allo"},
            ]}
        return {"organic": [
            {"title": "Hikvision DS-2CD1043G2 — Hotline", "link": "https://hotline.ua/cam/", "snippet": "від 4 350 грн"},
            {"title": "Огляд камери", "link": "https://www.youtube.com/watch?v=1", "snippet": ""},
            {"title": "Камера на Prom", "link": "https://prom.ua/p123", "snippet": "Купити камеру"},
        ]}
    monkeypatch.setattr(ws, "_serper", fake_serper)
    monkeypatch.setattr(ws, "src_ddg", lambda q, n=8: [{"title": "Rozetka дубль", "url": "https://rozetka.com.ua/cam/p1",
                                                         "snippet": "", "price": None, "source": "DuckDuckGo"}])
    monkeypatch.setattr(ws, "page_price", lambda url: {"price": 4800.0, "availability": None} if "prom.ua" in url else None)
    res = ws.web_search("DS-2CD1043G2")
    prices = [(x["shop"], x["price"]) for x in res["priced"]]
    assert prices[0] == ("Hotline", 4350)                       # найдешевше — першим
    assert ("Prom", 4800.0) in prices                           # ціна зі сторінки («парсинг»)
    assert not any("youtube" in x["url"] for x in res["priced"] + res["others"])
    assert sum(1 for x in res["priced"] + res["others"] if "rozetka" in x["url"]) == 1   # дубль прибрано
    assert res["stats"]["min"] == 4350 and res["stats"]["count"] == 4
