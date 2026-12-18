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
