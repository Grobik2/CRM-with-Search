"""Read-only pilot diagnostics for an existing run_primary.py installation."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import sqlite3
import sys
from zipfile import BadZipFile

import infotech_price
from run_primary import ROOT, DBS, MARKER, configure


def snapshot(path):
    # mode=ro never creates an absent database. Keep the WAL visible.
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    conn.execute("BEGIN")
    return closing(conn)


def age(value):
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return (date.today() - datetime.strptime(value[:10], fmt).date()).days
        except ValueError:
            pass
    return None


def infotech(root):
    files = sorted((root / "prices").glob("*.json"))
    source = infotech_price.newest([p for p in files if infotech_price.is_infotech(p)])
    if not source:
        return {"стан": "Немає JSON Infotech"}
    parsed = infotech_price.parse(source)
    expected = Counter(row[:5] for row in parsed["rows"])
    with snapshot(root / DBS["CATALOG_DB_PATH"]) as db:
        actual = Counter(db.execute(
            "SELECT sku,name,site_name,price,in_stock FROM products WHERE site_name=?",
            (infotech_price.SITE,)))
    missing = sum((expected - actual).values())
    extra = sum((actual - expected).values())
    return {
        "стан": "Збіг" if expected and expected == actual else "Перевірити",
        "дата прайсу": parsed["date"], "вік у днях": age(parsed["date"]),
        "дільник цін": parsed["divisor"], "рядків прайсу": sum(expected.values()),
        "рядків CRM": sum(actual.values()), "немає точного збігу в CRM": missing,
        "немає точного збігу в прайсі": extra,
        "без ціни": sum(r[3] <= 0 for r in parsed["rows"]),
    }


def bas_sample(path, rates):
    """Compare an independent sample by unique BAS code, without importing it."""
    import openpyxl
    with closing(openpyxl.load_workbook(path, read_only=True, data_only=False)) as book:
        rows = book.worksheets[0].iter_rows(values_only=True)
        columns = ("код", "од. вим.", "тариф")
        header = [str(v).strip().casefold() for v in next(rows, ())]
        if any(header.count(c) != 1 for c in columns):
            raise ValueError("columns")
        indices = [header.index(c) for c in columns]
        sample = {}
        for number, row in enumerate(rows, start=2):
            if all(v in (None, "") for v in row):
                continue
            code, unit, raw = (str(row[i] if row[i] is not None else "").strip() for i in indices)
            rate = Decimal("".join(raw.split()).replace(",", "."))
            if not code or not unit or code in sample or not rate.is_finite() or rate <= 0:
                raise ValueError("sample")
            sample[code] = (number, (unit, rate))
    if not sample:
        raise ValueError("empty")
    different = [number for code, (number, expected) in sample.items() if rates.get(code) != [expected]]
    return {"рядків": len(sample), "розбіжностей": len(different),
            "перші рядки XLSX для перевірки": different[:20],
            "стан": "Перевірити" if different else "Збіг"}


def bas(root, sample=None):
    with snapshot(root / DBS["ONEC_DB_PATH"]) as db:
        last = db.execute("SELECT value FROM onec_meta WHERE key='last_sync'").fetchone()
        sync_ok = bool(last and json.loads(last[0]).get("ok") is True)
        report = {"останній обмін успішний": sync_ok}
        for label, table in [("номенклатура", "onec_items"), ("контрагенти", "onec_partners")]:
            count, stamp = db.execute(
                f"SELECT COUNT(*),MAX(seen_at) FROM {table} WHERE deleted=0 AND is_folder=0"
            ).fetchone()
            report[label] = {"записів": count, "остання поява": stamp,
                             "днів тому": age(stamp or "")}
        rates = defaultdict(list)
        for code, unit, rate in db.execute(
            """SELECT i.code,r.unit,r.rate FROM onec_items i
               LEFT JOIN onec_item_rates r USING(ref_key)
               WHERE i.deleted=0 AND i.is_folder=0 AND i.code<>''"""
        ):
            rates[code].append(((unit or "").strip(), Decimal(str(rate)) if rate is not None else None))
    report["контроль тарифів"] = {"стан": "Немає контрольного XLSX"}
    if sample:
        from openpyxl.utils.exceptions import InvalidFileException
        try:
            report["контроль тарифів"] = bas_sample(sample, rates)
        except (ValueError, InvalidOperation, OSError, KeyError, IndexError, BadZipFile, InvalidFileException):
            report["контроль тарифів"] = {"стан": "Перевірте XLSX, коди, одиниці й тарифи"}
    return report


def accounts(root):
    with snapshot(root / DBS["CRM_DB_PATH"]) as db:
        if db.execute("SELECT 1 FROM kv WHERE key='commercial.sales.v1'").fetchone():
            raise ValueError("PostgreSQL")
        return {"активних працівників": db.execute(
                    "SELECT COUNT(*) FROM users WHERE active=1 AND role IN ('member','installer')"
                ).fetchone()[0],
                "активний адміністратор": bool(db.execute(
                    "SELECT 1 FROM users WHERE active=1 AND role='admin'").fetchone())}


def inspect(root, sample=None):
    result = {}
    for name, check in [("Облікові записи", accounts), ("Infotech", infotech),
                        ("BAS", lambda folder: bas(folder, sample))]:
        try:
            result[name] = check(root)
        except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, InvalidOperation, OverflowError):
            result[name] = {"стан": "Перевірте доступність і формат локальних даних"}
    return result


def pending(result, max_days=None):
    users = result["Облікові записи"]
    price = result["Infotech"]
    data = result["BAS"]
    if not (users.get("активний адміністратор") and users["активних працівників"] >= 3):
        yield "Перевірте адміністратора й облікові записи учасників."
    if price.get("стан") != "Збіг" or price.get("без ціни"):
        yield "Звірте JSON Infotech з каталогом і перевірте відсутні ціни."
    if not data.get("останній обмін успішний"):
        yield "Перевірте стан останнього обміну BAS."
    if data.get("контроль тарифів", {}).get("стан") != "Збіг":
        yield "Звірте тарифи за контрольним файлом BAS через --bas-xlsx."
    ages = {"Infotech": price.get("вік у днях")}
    for key in ("номенклатура", "контрагенти"):
        ages[key] = data.get(key, {}).get("днів тому")
    for label, days in ages.items():
        if days is None or days < 0 or (max_days is not None and days > max_days):
            yield f"Перевірте дату оновлення — {label}."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bas-xlsx", type=Path, help="Контрольна вибірка тарифів BAS")
    parser.add_argument("--max-age-days", type=int, help="Погоджений вік даних у днях")
    args = parser.parse_args()
    if args.max_age_days is not None and args.max_age_days < 0:
        parser.error("--max-age-days >= 0")
    try:
        marker = json.loads((ROOT / MARKER).read_text(encoding="utf8"))
        configure(Path(marker["source"]), ROOT, restored=marker.get("restored", False))
    except (ValueError, TypeError, KeyError, OSError, SystemExit):
        sys.exit("Перевірте конфігурацію наявної інсталяції run_primary.py (SQLite).")
    result = inspect(ROOT, args.bas_xlsx)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    print("Це локальна звірка. Актуальність даних у постачальника й допуск підтверджує відповідальний.")
    if args.max_age_days is None:
        print("Граничний вік не задано. Перевірте дати вручну.")
    issues = list(pending(result, args.max_age_days))
    for issue in issues:
        print("-", issue)
    if issues:
        sys.exit(2)


if __name__ == "__main__":
    main()
