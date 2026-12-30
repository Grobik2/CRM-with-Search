"""Run with python benchmark_crm.py. Only uses a temporary local CRM with synthetic data."""

import asyncio
import os
from pathlib import Path
import secrets
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict


def isolated():
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        for part in ("crm", "crm/static", "static", "templates"):
            (tmp / part).mkdir()
        for pattern in ("*.py", "crm/*.py"):
            for src in root.glob(pattern):
                shutil.copyfile(src, tmp / src.relative_to(root))
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in (
                "PATH",
                "SYSTEMROOT",
                "USERPROFILE",
                "HOME",
                "LOCALAPPDATA",
                "TEMP",
                "TMP",
                "LANG",
                "PYTHONPATH",
            )
        }
        env.update(
            BENCH_TEMP_POSTGRES="1" if "--postgres" in sys.argv else "0",
            BENCH_MATRIX="1" if "--matrix" in sys.argv else "0",
            BENCH_LOAD="1" if "--load" in sys.argv else "0",
            ADMIN_PASSWORD=secrets.token_urlsafe(),
            PYTHON_DOTENV_DISABLED="1",
            CVIT_PRIMARY_ENV="isolated",
            PYTHONUNBUFFERED="1",
            SYNC_INTERVAL_HOURS="0",
            CRM_DB_PATH=str(tmp / "crm.db"),
            ONEC_DB_PATH=str(tmp / "onec.db"),
            CRM_ADMIN_PASSWORD=secrets.token_urlsafe(),
            CVIT_BACKUPS=str(tmp / "backup"),
            PYTHONUTF8="1",
        )
        subprocess.run(
            [sys.executable, "benchmark_crm.py", "--fixture", folder],
            cwd=tmp,
            env=env,
            check=True,
        )


def p95(samples):
    """Nearest rank, also for small samples."""
    return sorted(samples)[(95 * len(samples) - 1) // 100]


def price_file(price):
    folder = Path("prices")
    folder.mkdir(exist_ok=True)
    with (folder / "catalog.xml").open("w", encoding="utf-8") as xml:
        xml.write("<catalog>")
        for i in range(30000):
            xml.write(f"<product><code>CAM{i:05}</code><name>Camera CAM{i:05}</name>"
                      f"<stock>yes</stock><price>{price}</price></product>\n")
        xml.write("</catalog>")


async def matrix(clients, engine, req, times, store, sync):
    from contextlib import closing
    import json

    keys = ("search", "projects", "stock", "inbox", "orders", "warehouse", "preview", "send")
    for key in keys:
        await req(0, key)
    price = 100
    for n in (10, 20, 50):
        for updating in (False, True):
            if updating:
                price += 1
                price_file(price)
            times.clear()
            sent_before = store.q1("SELECT COUNT(*) n FROM messages")["n"]
            probes = []
            failures = []

            async def user(i):
                for step in range(3 * len(keys)):
                    key = keys[(step + i) % len(keys)]
                    try:
                        await req(i, key)
                    except Exception as exc:
                        failures.append((key, type(exc).__name__, str(exc)[:120]))

            def refresh():
                started = time.perf_counter()
                result = sync("benchmark")
                if not result["ok"] or result["products"] != 30000:
                    raise RuntimeError(result)
                return round(time.perf_counter() - started, 2)

            async def probe():
                start = time.perf_counter()
                r = await clients[n - 1].get("/api/search?q=CAM29999")
                rows = r.raise_for_status().json()["results"]
                values = [row["price"] for row in rows if row["sku"] == "CAM29999"]
                if len(values) != 1 or values[0] not in (price - 1, price):
                    raise RuntimeError("Invalid catalog during import")
                probes.append(round((time.perf_counter() - start) * 1000, 1))
                return values[0]

            start = time.perf_counter()
            worker = asyncio.create_task(asyncio.to_thread(refresh)) if updating else None
            try:
                tasks = asyncio.gather(*(user(i) for i in range(n)))
                while worker and not worker.done():
                    await probe()
                    await asyncio.sleep(0.1)
                await tasks
            finally:
                duration = await worker if worker else None
            elapsed = time.perf_counter() - start
            peak = max(probes, default=None)
            if await probe() != price:
                raise RuntimeError("New price not visible")
            with closing(engine._connect()) as db:
                if db.execute("SELECT count(*),min(price),max(price) FROM products").fetchone() != (30000, price, price):
                    raise RuntimeError("Unexpected catalog content")
            sent = store.q1("SELECT COUNT(*) n FROM messages")["n"] - sent_before
            samples = [t for key in keys for t in times[key]]
            print("BENCH", json.dumps(dict(users=n, sync=updating, seconds=round(elapsed,2),
                import_s=duration, probe_max_ms=peak, requests=len(samples), errors=len(failures),
                median=round(statistics.median(samples),1), p95=round(p95(samples),1),
                maximum=round(max(samples),1), per_route={k:round(p95(times[k]),1) for k in keys if times[k]})), flush=True)
            if failures or len(samples) != 3 * n * len(keys) or sent != 3 * n:
                raise RuntimeError((failures[:3], sent))


async def run(dsn=None):
    import uvicorn
    import httpx
    from app import app, engine, run_sync
    from crm import auth, db
    import projects as p
    import catalog_search

    load = os.environ["BENCH_LOAD"] == "1"
    stress = load or os.environ["BENCH_MATRIX"] == "1"
    size = 50 if stress else 20
    db.init()
    p.init()
    password = secrets.token_urlsafe()
    hashed = auth.hash_password(password)
    with db.connect() as c:
        for i in range(1, size + 1):
            c.execute(
                "INSERT INTO users(id,login,name,password_hash,role,created_at) VALUES(?,?,?,?,?,?)",
                (i, f"tester{i}", f"Tester {i}", hashed, "member", db.now()),
            )
        if load:
            c.execute(
                "INSERT INTO users(id,login,name,password_hash,role,created_at) VALUES(?,?,?,?,?,?)",
                (size + 1, "admin", "Import", hashed, "admin", db.now()),
            )
        for j in range(1, 161):
            uid = 1 + (j - 1) % 20
            items = {
                str(k): dict(
                    name=f"Camera {k}",
                    sku=f"CAM{k}",
                    site="Vendor",
                    qty=2,
                    price=100,
                    markup=20,
                    unit="шт",
                )
                for k in range(20)
            }
            p.write(
                c,
                dict(id=uid, role="member"),
                p.Estimate(
                    name=f"Project {j}",
                    team=([i for i in range(1, size + 1) if i != uid and i % 4 == uid % 4]
                          if stress else [1 + (uid + k) % 20 for k in range(4)]),
                    items=items,
                ),
            )
        c.executemany(
            "INSERT INTO messages(room,author,body,stamp) VALUES(?,?,?,?)",
            (
                ("team" if i % 2 else f"p:{i%160+1}", i % 20 + 1, "Example", db.now())
                for i in range(10000)
            ),
        )
    if dsn:
        from crm import sales_store
        sales_store.DSN=dsn
        p.init()
    for j in range(1, 101):
        user = dict(id=1 + (j - 1) % 20, role="member")
        oid = p.purchase(
            j, p.Purchase(vendor="Vendor", keys=list(items)[:5], rev=1), user
        )["id"]
        p.delivery(oid, p.Delivery(status=3, version=1), user)
        p.receive(oid, 2, user)
    with engine._connect() as c:
        c.executemany(
            "INSERT INTO products(sku,name,site_name,price,in_stock) VALUES(?,?,?,?,?)",
            (
                (f"CAM{i:05}", f"Camera CAM{i:05}", "Viatec" if stress else f"Vendor{i%5}", 100, "available")
                for i in range(30000)
            ),
        )
        c.commit()
        catalog_search.rebuild_index(c)
    c.close()
    engine._init_db()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="error", access_log=False)
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if task.done():
                raise RuntimeError("startup failed")
            await asyncio.sleep(0.05)
        if load:
            from benchmark_load import exercise
            try:
                await asyncio.to_thread(exercise, url, password, size)
                assert db.q1("PRAGMA quick_check")["quick_check"] == "ok"
            finally:
                server.should_exit = True
                await task
            return
        clients = [
            httpx.AsyncClient(base_url=url, trust_env=False, timeout=60)
            for _ in range(size)
        ]
        times = defaultdict(list)

        async def req(i, key):
            client = clients[i]
            start = time.perf_counter()
            if key == "search":
                r = await client.get(f"/api/search?q=CAM{i:05}")
            elif key == "send":
                r = await client.post(
                    "/api/projects/chat/team/0", json={"body": f"message {i}"}
                )
            else:
                path = {
                    "projects": "",
                    "stock": f"/stock?q=CAM{i:05}",
                    "inbox": "/chat",
                    "orders": "/orders",
                    "warehouse": "/warehouse",
                    "preview": "/chat?preview=true",
                }[key]
                r = await client.get("/api/projects" + path)
            r.raise_for_status()
            result = r.json()
            if key == "search":
                assert any(x["sku"] == f"CAM{i:05}" for x in result["results"])
            if key == "stock":
                assert any(x["sku"] == f"CAM{i:05}" for x in result)
            if key == "projects":
                assert len(result["jobs"]) == 40
            if key == "warehouse":
                assert len(result) == 125
            if key == "orders":
                assert len(result["orders"]) == 25
            times[key].append((time.perf_counter() - start) * 1000)

        try:
            for i, client in enumerate(clients):
                (
                    await client.post(
                        "/crm/api/login",
                        json={"login": f"tester{i+1}", "password": password},
                    )
                ).raise_for_status()
            if stress:
                await matrix(clients, engine, req, times, p.db, run_sync)
            else:
                keys = [
                    "projects",
                    "stock",
                    "inbox",
                    "orders",
                    "warehouse",
                    "preview",
                    "send",
                ]
                for key in keys:
                    await req(0, key)
                times.clear()
                start = time.perf_counter()
                for _ in range(3):
                    for key in keys:
                        await asyncio.gather(*(req(i, key) for i in range(20)))
                print("Elapsed", round(time.perf_counter() - start, 2))
                assert p.db.q1("SELECT COUNT(*) n FROM messages")["n"] == 10061
                for key, t in times.items():
                    print(
                        key,
                        len(t),
                        "median/p95 ms",
                        round(statistics.median(t), 1),
                        round(sorted(t)[56], 1),
                    )
            # All users attempt to save the same revision; only one should win.
            base = {"name": "Shared", "team": list(range(1, size + 1))}
            created = (
                (await clients[0].post("/api/projects", json=base))
                .raise_for_status()
                .json()
            )
            path = "/api/projects/" + str(created["id"])
            results = await asyncio.gather(
                *(
                    client.put(path, json=dict(base, rev=1, name=f"Edit {i}"))
                    for i, client in enumerate(clients)
                )
            )
            codes = [r.status_code for r in results]
            assert codes.count(200) == 1 and codes.count(409) == size - 1, codes
            saved = (await clients[0].get(path)).raise_for_status().json()
            assert saved["rev"] == 2 and saved["name"] == f"Edit {codes.index(200)}"
            print(f"Concurrent edits: 1 saved, {size-1} conflicts, correct winning revision")
            assert db.q1("PRAGMA quick_check")["quick_check"] == "ok"
        finally:
            await asyncio.gather(*(c.aclose() for c in clients))
            server.should_exit = True
            await task


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to enable data checks")
    if "--load" in sys.argv and "--matrix" in sys.argv:
        raise SystemExit("Use --load or --matrix separately")
    if set(sys.argv[1:]) <= {"--postgres", "--matrix", "--load"}:
        isolated()
    elif (
        len(sys.argv) == 3
        and sys.argv[1] == "--fixture"
        and Path.cwd() == Path(sys.argv[2]).resolve() == Path(__file__).resolve().parent
        and not list(Path.cwd().glob("*.db"))
        and os.environ.get("CRM_DB_PATH") == str(Path.cwd() / "crm.db")
    ):
        if os.getenv("BENCH_TEMP_POSTGRES") == "1":
            from test_commercial import postgres_server
            with postgres_server() as dsn:
                asyncio.run(run(dsn))
        else:
            asyncio.run(run())
    else:
        raise SystemExit("Use [--matrix | --load] [--postgres]")
