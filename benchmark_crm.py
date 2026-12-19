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


async def run(dsn=None):
    import uvicorn
    import httpx
    from app import app, engine
    from crm import auth, db
    import projects as p
    import catalog_search

    db.init()
    p.init()
    password = secrets.token_urlsafe()
    hashed = auth.hash_password(password)
    with db.connect() as c:
        for i in range(1, 21):
            c.execute(
                "INSERT INTO users(id,login,name,password_hash,role,created_at) VALUES(?,?,?,?,?,?)",
                (i, f"tester{i}", f"Tester {i}", hashed, "member", db.now()),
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
                    team=[1 + (uid + k) % 20 for k in range(4)],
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
                (f"CAM{i:05}", f"Camera CAM{i:05}", f"Vendor{i%5}", 100, "available")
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
        clients = [
            httpx.AsyncClient(base_url=url, trust_env=False, timeout=60)
            for _ in range(20)
        ]
        times = defaultdict(list)

        async def req(i, key):
            client = clients[i]
            start = time.perf_counter()
            if key == "send":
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
            base = {"name": "Shared", "team": list(range(1, 21))}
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
            assert codes.count(200) == 1 and codes.count(409) == 19, codes
            saved = (await clients[0].get(path)).raise_for_status().json()
            assert saved["rev"] == 2 and saved["name"] == f"Edit {codes.index(200)}"
            print("Concurrent edits: 1 saved, 19 conflicts, correct winning revision")
            assert db.q1("PRAGMA quick_check")["quick_check"] == "ok"
        finally:
            await asyncio.gather(*(c.aclose() for c in clients))
            server.should_exit = True
            await task


if __name__ == "__main__":
    if len(sys.argv) == 1 or sys.argv[1:]==["--postgres"]:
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
        raise SystemExit("Run without arguments")
