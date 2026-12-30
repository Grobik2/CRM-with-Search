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


@pytest.mark.parametrize("payload", [
    {}, {"value": []}, {"value": [{"Description": "Без ключа"}]},
    {"value": [{"Ref_Key": "p1"}], "@odata.count": 2},
    {"value": [{"Ref_Key": "p1"}], "odata.nextLink": "next"},
])
def test_incomplete_odata_keeps_both_catalogs(onec, monkeypatch, payload):
    assert onec.sync()["ok"]
    monkeypatch.delenv("ONEC_MOCK_FILE")
    monkeypatch.setenv("ONEC_ODATA_URL", "https://h.example/odata")
    calls = []
    def handler(req):
        calls.append(req)
        if len(calls) > 3:
            pytest.fail("Повторна сторінка не зупинила обмін")
        if "Номенклатура" in req.url.path:
            return httpx.Response(200, json={"value":[{"Ref_Key":"new", "Description":"Новий товар"}]})
        return httpx.Response(200, json=payload)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert not onec.sync(client)["ok"]
    status = onec.status()
    assert (status["items"], status["partners"]) == (5, 3)
    assert onec.search_items("00-00000102")[0]["sku"] == "DS3E2326P"
    assert not onec.search_items("Новий товар")


def test_short_odata_page_with_continuation(onec, monkeypatch):
    monkeypatch.delenv("ONEC_MOCK_FILE")
    monkeypatch.setenv("ONEC_ODATA_URL", "https://h.example/odata")
    def handler(req):
        skip = int(req.url.params["$skip"])
        assert skip in (0, 1)
        data = {"value":[{"Ref_Key":str(skip)}], "@odata.count":2}
        if skip == 0:
            data["@odata.nextLink"] = "next"
        return httpx.Response(200, json=data)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert [r["Ref_Key"] for r in onec.fetch_all("items", client)] == ["0", "1"]


def _xlsx(rows):
    from io import BytesIO
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture()
def onec_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ONEC_DB_PATH", str(tmp_path / "onec.db"))
    monkeypatch.delenv("ONEC_MOCK_FILE", raising=False)
    monkeypatch.delenv("ONEC_ODATA_URL", raising=False)
    import onec as m
    return m


def test_import_excel_file_base(onec_file):
    m = onec_file
    assert not m.enabled()
    items = _xlsx([
        ["Найменування", "Код", "Артикул", "Одиниця виміру"],
        ["Камера Hikvision DS-2CD1123G2-LIUF", "00-00000101", "DS-2CD1123G2-LIUF", "шт"],
        ["Комутатор DS-3E2326P", "00-00000102", None, "шт"],
        [None, None, None, None],
    ])
    r = m.import_excel(items, "items")
    assert r["ok"] and r["count"] == 2, r
    partners = _xlsx([
        ["Контрагенти"],
        [],
        ["Найменування", "Код", "Код за ЄДРПОУ", "ІПН"],
        ['ТОВ "Пепко Україна"', "00-0001", "12345678", ""],
        ["ФОП Іваненко", "00-0003", "", "1234567890"],
    ])
    r = m.import_excel(partners, "partners")
    assert r["ok"] and r["count"] == 2, r
    assert m.enabled() and not m.configured()
    res = m.match_items([{"sku": "DS-2CD1123G2-LIUF", "name": "", "site": "Viatec"},
                         {"sku": "", "name": "комутатор ds 3e2326p", "site": "Brain"}])
    assert [x["status"] for x in res] == ["sku", "name"]
    assert res[0]["onec"]["code"] == "00-00000101"
    p = m.search_partners("12345678")[0]
    assert p["code"] == "00-0001" and m.get_partner(p["ref_key"])["edrpou"] == "12345678"
    assert m.search_partners("1234567890")[0]["name"] == "ФОП Іваненко"
    # повторне завантаження без товару → він позначається видаленим
    m.import_excel(_xlsx([["Найменування", "Код"], ["Комутатор DS-3E2326P", "00-00000102"]]), "items")
    assert m.status()["items"] == 1


def test_import_excel_errors(onec_file):
    m = onec_file
    assert not m.import_excel(b"not an xlsx", "items")["ok"]
    assert not m.import_excel(_xlsx([["a", "b"], [1, 2]]), "items")["ok"]


def test_file_then_odata_no_duplicates(onec_file, monkeypatch):
    m = onec_file
    m.import_excel(_xlsx([["Найменування", "Код", "Артикул"],
                          ["Кабель UTP cat.5e 305м (сірий)", "00-00000105", "UTP5E-305"]]), "items")
    file_ref = m.search_items("00-00000105")[0]["ref_key"]
    assert file_ref == "code:00-00000105"
    assert m.link_item("Brain", "ABC-1", file_ref)["ok"]
    monkeypatch.setenv("ONEC_MOCK_FILE", str(MOCK))   # «підключили OData»
    assert m.sync()["ok"]
    found = m.search_items("00-00000105")
    assert len(found) == 1 and found[0]["ref_key"] == "11111111-0000-0000-0000-000000000005"
    r = m.match_items([{"sku": "ABC-1", "name": "", "site": "Brain"}])[0]
    assert r["status"] == "linked" and r["onec"]["code"] == "00-00000105"
    # і навпаки: файл після OData оновлює ті самі записи
    m.import_excel(_xlsx([["Найменування", "Код"], ["Нова назва", "00-00000105"]]), "items")
    found = m.search_items("00-00000105")
    assert len(found) == 1 and found[0]["ref_key"].startswith("1111")


def test_import_without_code_column(onec_file):
    m = onec_file
    r = m.import_excel(_xlsx([["Найменування", "Артикул", "Одиниця"],
                              ["Камера Hikvision DS-2CD1123G2-LIUF", "DS-2CD1123G2-LIUF", "шт"],
                              ["Кабель без артикулу", None, "м"]]), "items")
    assert r["ok"] and r["count"] == 2 and "Код" in r["message"]
    res = m.match_items([{"sku": "ds-2cd1123g2-liuf", "name": "", "site": "X"},
                         {"sku": "", "name": "кабель без артикулу", "site": "X"}])
    assert [x["status"] for x in res] == ["sku", "name"]
    # повторне завантаження того самого файлу не дублює
    m.import_excel(_xlsx([["Найменування", "Артикул"], ["Камера Hikvision DS-2CD1123G2-LIUF", "DS-2CD1123G2-LIUF"],
                          ["Кабель без артикулу", None]]), "items")
    assert m.status()["items"] == 2
    # «Код номенклатури» розпізнається як код, «Код УКТЗЕД» — ні
    r = m.import_excel(_xlsx([["Найменування", "Код УКТЗЕД", "Код номенклатури"], ["Товар", "8517", "00-123"]]), "items")
    assert r["ok"] and m.search_items("00-123")[0]["name"] == "Товар"
    r = m.import_excel(_xlsx([["Найменування", "Код за ЄДРПОУ"], ["ТОВ Ромашка", "11112222"]]), "partners")
    assert r["ok"] and m.search_partners("11112222")[0]["name"] == "ТОВ Ромашка"


def test_same_sku_different_items_kept(onec_file):
    m = onec_file
    r = m.import_excel(_xlsx([["Найменування", "Артикул"],
                              ["Кабель UTP cat.5e 305м", "UTP5E-305"],
                              ["Кабель UTP cat.5e 305м (сірий)", "UTP5E-305"],
                              ["Кабель UTP cat.5e 305м", "UTP5E-305"]]), "items")
    assert r["ok"] and "об'єднано" in r["message"]
    assert m.status()["items"] == 2
    assert m.match_items([{"sku": "UTP5E-305", "name": "", "site": "X"}])[0]["status"] == "ambiguous"


def test_partner_headers_variants(onec_file):
    m = onec_file
    r = m.import_excel(_xlsx([["Контрагент", "Код за ЄДРПОУ", "ІПН"], ['ТОВ "Альфа"', "11111111", ""]]), "partners")
    assert r["ok"] and m.search_partners("альфа")[0]["edrpou"] == "11111111"
    r = m.import_excel(_xlsx([["Робоче найменування", "Код"], ['ТОВ "Бета"', "00-0002"]]), "partners")
    assert r["ok"] and m.search_partners("бета")[0]["code"] == "00-0002"
    # зовсім незвичний заголовок — назва вгадується за вмістом
    r = m.import_excel(_xlsx([["№", "Що це", "ЄДРПОУ"], [1, 'ТОВ "Гамма Плюс"', "22223333"],
                              [2, "ФОП Петренко Петро", ""]]), "partners")
    assert r["ok"] and "Що це" in r["message"], r
    assert m.search_partners("22223333")[0]["name"] == 'ТОВ "Гамма Плюс"'
    bad = m.import_excel(_xlsx([["a", "b"], [1, 2], [3, 4]]), "partners")
    assert not bad["ok"] and "«a»" in bad["message"]


def test_bas_partner_list_layout(onec_file):
    """Заголовки як у списку контрагентів BAS: Представлення / Основний контакт / Борг / Основні відомості."""
    m = onec_file
    r = m.import_excel(_xlsx([
        ["Представлення", "Основний контакт", "Борг (+ нам, - ми)", "Основні відомості"],
        ['ТОВ "Пепко Україна"', "Іван, 0671234567", 1500, "Юр. особа, ЄДРПОУ 12345678, м. Київ"],
        ["ФОП Іваненко Іван", "0509876543", -200, "ФОП, ІПН 3123456789"],
        ["Покупець без реквізитів", "", 0, ""],
    ]), "partners")
    assert r["ok"] and r["count"] == 3 and "2 з 3" in r["message"], r
    assert m.search_partners("12345678")[0]["name"] == 'ТОВ "Пепко Україна"'
    assert m.search_partners("3123456789")[0]["name"] == "ФОП Іваненко Іван"
    assert m.search_partners("0671234567") == []  # телефон не плутається з ІПН
    assert m.search_partners("реквізитів")[0]["edrpou"] == ""
    # повторне завантаження не дублює
    m.import_excel(_xlsx([["Представлення", "Основні відомості"], ['ТОВ "Пепко Україна"', "ЄДРПОУ 12345678"]]), "partners")
    assert m.status()["partners"] == 1
    # борг ніде не зберігається
    conn = m.connect()
    cols = [c[1] for c in conn.execute("PRAGMA table_info(onec_partners)")]
    conn.close()
    assert not any("борг" in c.lower() for c in cols)


def test_partner_full_details_from_excel(onec_file):
    m = onec_file
    data = _xlsx([
        ["Найменування", "Код", "Повне найменування", "Основні відомості", "Телефон", "Адреса"],
        ['ТОВ "Пепко Україна"', "00-0001", 'ТОВАРИСТВО З ОБМЕЖЕНОЮ ВІДПОВІДАЛЬНІСТЮ "ПЕПКО УКРАЇНА"',
         "Код за ЄДРПОУ 12345678", "+380 44 000 00 00", "м. Київ, вул. Хрещатик, 1"],
    ])
    assert m.import_excel(data, "partners")["ok"]
    p = m.search_partners("пепко")[0]
    full = m.get_partner(p["ref_key"])
    assert full["edrpou"] == "12345678"
    assert full["details"]["Телефон"] == "+380 44 000 00 00"
    assert full["details"]["Повне найменування"].startswith("ТОВАРИСТВО")


def test_partner_details_from_odata(onec):
    onec.sync()
    p = onec.search_partners("12345678")[0]
    full = onec.get_partner(p["ref_key"])
    assert isinstance(full["details"], dict) and full["details"].get("Description", "").startswith("ТОВ")
    assert not any(k.endswith("_Key") for k in full["details"])
