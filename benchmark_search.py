"""Measure local search on a temporary synthetic catalog without importing real prices."""
import statistics
import tempfile
import time
import tracemalloc
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import sync_engine

INSERT = """INSERT INTO products(sku,name,site_name,price,in_stock,url,characteristics,category)
            VALUES(?,?,?,?,?,?,?,?)"""


def products():
    states = ("В наявності", "10+", "Немає", "Закінчується")
    for i in range(30000):
        name = "Камера IP вулична" if i % 3 else "Відеореєстратор"
        yield (f"CCTV{i:06d}", f"{name} HIK {i} 4MP", f"Vendor{i%11}", 100+i%3500,
               states[i%4], f"https://example.org/{i}", "Характеристики моделі. "*48, "Відео")
    for sku, name, site, specs in [
        ("ST4000VX016", "Seagate", "Brain", ""),
        ("X1", "Seagate ST-4000 VX016", "B", ""),
        ("X2", "Seagate", "C", "Модель виробника: ST4000VX016"),
        ("X3", "Seagate ST4000VX0160", "D", ""),
        ("123-456-78", "numeric", "E", ""),
    ]:
        yield (sku, name, site, 1000, "10+", "url", specs, "HDD")


def measure(label, fn):
    expected = fn()
    durations = []
    for _ in range(9):
        start = time.perf_counter()
        actual = fn()
        durations.append((time.perf_counter() - start) * 1000)
        if actual != expected:
            raise RuntimeError(f"Unstable result for {label}")
    tracemalloc.start()
    try:
        fn()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    print(f"{label:<25} {statistics.median(durations):8.2f} ms    {peak/1024:9.1f} KiB")
    return expected


def run():
    engine = sync_engine.PartnerSyncEngine()
    if not engine.fts:
        raise RuntimeError("SQLite FTS5 trigram is required")
    with closing(engine._connect()) as conn, conn:
        conn.executemany(INSERT, products())
        engine._reindex(conn)
    print("30,005 test products. Median of 9 warm runs. Peak Python allocations measured separately.")
    offers = measure("ST4000VX016", lambda: engine.search_product("ST4000VX016", limit=100))
    if [row[2] for row in offers] != ["Brain", "B", "C"]:
        raise RuntimeError("Unexpected model matches")
    for term in ("камера", "12345678", "HIK", "99999999", "Відеореєстратор"):
        measure(term, lambda q=term: engine.search_product(q, limit=100))
    measure("камера 4MP / Vendor2", lambda: engine.search_product(
        "камера 4MP", limit=100, site="Vendor2", stock_filter="low"))
    measure("Suppliers", engine.list_sites)
    measure("Catalog / Vendor1", lambda: engine.list_nomenclature("Камера", site="Vendor1"))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder, patch.object(
        sync_engine, "DB_PATH", str(Path(folder) / "synthetic.db")
    ):
        run()
