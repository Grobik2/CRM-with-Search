"""Перевірка модуля 1С без справжньої бази: python -m pytest tests/test_onec.py -q"""
import json
import os
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MOCK = ROOT / "tests" / "onec_mock.json"


@pytest.fixture()
def onec(tmp_path, monkeypatch):
    monkeypatch.setenv("ONEC_DB_PATH", str(tmp_path / "onec.db"))
    monkeypatch.setenv("ONEC_MOCK_FILE", str(MOCK))
    monkeypatch.delenv("ONEC_ODATA_URL", raising=False)
    import onec as m
    return m


def test_sync_and_match(onec):
    res = onec.sync()
    assert res["ok"], res
    st = onec.status()
    assert st["items"] == 5 and st["partners"] == 3  # без папки і без позначеного на видалення
    r = onec.match_items([
        {"sku": "DS-2CD1123G2-LIUF", "name": "щось інше", "site": "Viatec"},      # за артикулом
        {"sku": "ds 3e2326p", "name": "", "site": "Brain"},                        # артикул з пробілом/регістром
        {"sku": "", "name": "Жорсткий диск Seagate SkyHawk 4TB ST4000VX016", "site": "Brain"},  # за назвою
        {"sku": "UTP5E-305", "name": "Кабель", "site": "Brain"},                   # два збіги
        {"sku": "OLD-1", "name": "Старий товар", "site": "Brain"},                 # видалений у 1С → новий
        {"sku": "XYZ", "name": "Невідомий товар", "site": "Brain"},
    ])
    assert [x["status"] for x in r] == ["sku", "sku", "name", "ambiguous", "new", "new"]
    assert r[0]["onec"]["code"] == "00-00000101"
    assert len(r[3]["candidates"]) == 2


def test_link_wins(onec):
    onec.sync()
    ok = onec.link_item("Brain", "UTP5E-305", "11111111-0000-0000-0000-000000000005")
    assert ok["ok"]
    r = onec.match_items([{"sku": "utp5e 305", "name": "", "site": "Brain"},
                          {"sku": "UTP5E-305", "name": "", "site": "Viatec"}])
    assert r[0]["status"] == "linked" and r[0]["onec"]["code"] == "00-00000105"
    assert r[1]["status"] == "ambiguous"  # прив'язка діє лише для свого постачальника


def test_partners(onec):
    onec.sync()
    assert onec.search_partners("12345678")[0]["name"].startswith("ТОВ \"Пепко")
    assert onec.search_partners("віатек")[0]["edrpou"] == "87654321"
    assert onec.search_partners("1234567890")[0]["code"] == "00-0003"
    assert onec.search_items("00-00000102")[0]["sku"] == "DS3E2326P"


def test_resync_marks_removed(onec, tmp_path, monkeypatch):
    onec.sync()
    data = json.loads(MOCK.read_text(encoding="utf-8"))
    data["Catalog_Номенклатура"] = data["Catalog_Номенклатура"][:1]
    f = tmp_path / "m2.json"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("ONEC_MOCK_FILE", str(f))
    onec.sync()
    assert onec.status()["items"] == 1


def test_odata_paging_and_auth(onec, monkeypatch):
    monkeypatch.delenv("ONEC_MOCK_FILE")
    monkeypatch.setenv("ONEC_ODATA_URL", "https://h.example/base/odata/standard.odata")
    monkeypatch.setenv("ONEC_PAGE_SIZE", "50")
    rows = [{"Ref_Key": f"k{i}", "Code": str(i), "Description": f"Товар {i}", "Артикул": f"A{i}"} for i in range(120)]
    seen = []

    def handler(req: httpx.Request):
        seen.append(str(req.url))
        if "Номенклатура" in req.url.path:
            top, skip = int(req.url.params["$top"]), int(req.url.params["$skip"])
            return httpx.Response(200, json={"value": rows[skip:skip + top]})
        if "Контрагенти" in req.url.path:
            return httpx.Response(200, json={"value": []})
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        res = onec.sync(client=c)
    assert res["ok"] and res["items"] == 120
    assert sum("Номенклатура" in u or "%D0%9D" in u for u in seen) == 3  # 50 + 50 + 20

    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401))) as c:
        bad = onec.sync(client=c)
    assert not bad["ok"] and "логін" in bad["message"]
    assert onec.status()["last"]["ok"] is False and onec.status()["items"] == 120  # старі дані лишились
