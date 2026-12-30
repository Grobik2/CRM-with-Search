"""Extra scenarios for benchmark_crm.py --load. No production URL or credentials."""
import asyncio
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import AsyncExitStack
import json
import multiprocessing
import os
from time import perf_counter

import httpx
import psutil

from benchmark_crm import p95, price_file

PROJECTS = "/api/projects"
TEAM = PROJECTS + "/chat/team/0"


def exercise(url, password, size):
    # Spawn even on Linux: the driver must not inherit SQLite handles or the event loop.
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        pool.submit(_driver, url, password, size, os.getpid()).result()


def _driver(url, password, size, server_pid):
    asyncio.run(_run(url, password, size, psutil.Process(server_pid)))


async def _run(url, password, size, server):
    async with AsyncExitStack() as stack:
        async def login(name):
            client = await stack.enter_async_context(httpx.AsyncClient(
                base_url=url, trust_env=False, timeout=60))
            r = await client.post("/crm/api/login", json=dict(login=name, password=password))
            r.raise_for_status()
            return client

        admin = await login("admin")
        clients = [await login(f"tester{i+1}") for i in range(size)]
        price = 100
        for n in (10, 20, 50):
            for updating in (False, True):
                if updating:
                    price += 1
                    price_file(price)
                result = await _scenario(clients[:n], admin, price, updating, server)
                print("LOAD", json.dumps(result), flush=True)


async def _scenario(clients, admin, price, updating, server):
    from websockets.asyncio.client import connect

    n = len(clients)
    times = defaultdict(list)
    items = {str(i): dict(name=f"Camera {i}", site="Viatec", sku=f"CAM{i:05}", qty=2, price=100)
             for i in range(20)}

    async def timed(key, client, method, path, **kwargs):
        start = perf_counter()
        response = await client.request(method, path, **kwargs)
        data = response.raise_for_status().json()
        times[key].append((perf_counter() - start) * 1000)
        return data

    async def search(i, offset):
        sku = f"CAM{offset + i:05}"
        data = await timed("search", clients[i], "GET", "/api/search", params={"q": sku})
        values = [row["price"] for row in data["results"] if row["sku"] == sku]
        assert len(values) == 1 and values[0] in (price - int(updating), price), (sku, values)
        return values[0]

    async def update(i, rev):
        path = f"{PROJECTS}/{jobs[i]}"
        name = f"Estimate {i} v{rev+1}"
        saved = await timed("save", clients[i], "PUT", path, json=dict(name=name, rev=rev, items=items))
        assert saved["rev"] == rev + 1
        view = await timed("open", clients[i], "GET", path)
        assert (view["name"], view["rev"], view["items"]) == (name, rev+1, items)

    async def chat(i, wave):
        body = f"{n}/{price}/{wave}/{i}"
        msg = await timed("send", clients[i], "POST", TEAM, json={"body": body})
        return msg["id"], i+1, body

    async def history(client, after, expected):
        rows = await timed("read", client, "GET", TEAM, params={"after": after})
        assert [(m["id"], m["author"], m["body"]) for m in rows] == expected

    async def refresh():
        res = await timed("sync", admin, "POST", "/admin/sync", auth=("admin", os.environ["ADMIN_PASSWORD"]))
        assert res["ok"] and res["products"] == 30000

    async def watch(ws, event):
        async for message in ws:
            assert message == "refresh"
            event.set()
        raise RuntimeError("Unexpected chat disconnect")

    async def together(fn, *args):
        return await asyncio.gather(*(fn(i, *args) for i in range(n)))

    async def create(i):
        r = await clients[i].post(PROJECTS, json=dict(name=f"Estimate {i}", items=items))
        return r.raise_for_status().json()["id"]

    jobs = await together(create)
    last = (await clients[0].get(TEAM)).raise_for_status().json()[-1]["id"]
    origin = str(clients[0].base_url).rstrip("/")
    uri = origin.replace("http://", "ws://") + TEAM + "/live"
    events = [asyncio.Event() for _ in clients]
    memory = []

    async def sample():
        while True:
            memory.append(server.memory_info().rss)
            await asyncio.sleep(.1)

    async with AsyncExitStack() as stack:
        async def subscribe(i):
            cookie = clients[i].build_request("GET", TEAM).headers["cookie"]
            ws = await stack.enter_async_context(connect(uri, origin=origin, additional_headers={"Cookie": cookie}))
            return asyncio.create_task(watch(ws, events[i]))

        listeners = await together(subscribe)
        monitor = asyncio.create_task(sample())
        server.cpu_percent()
        start = perf_counter()
        worker = asyncio.create_task(refresh()) if updating else None
        try:
            for wave in range(1, 4):
                await together(search, wave * 1000)
                await together(update, wave)
                for event in events:
                    event.clear()
                messages = sorted(await together(chat, wave))
                await asyncio.wait_for(asyncio.gather(*(e.wait() for e in events)), timeout=12)
                await asyncio.gather(*(history(c, last, messages) for c in clients))
                last = messages[-1][0]
            probes = 0
            while worker and not worker.done():
                await search(0, 29999)
                probes += 1
                await asyncio.sleep(.1)
            if worker:
                await worker
            elapsed = perf_counter() - start
            cpu = server.cpu_percent()
            for listener in listeners:
                if listener.done():
                    listener.result()
        finally:
            tasks = [monitor, *listeners] + ([worker] if worker else [])
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    check = (await clients[0].get("/api/search?q=CAM29999")).raise_for_status().json()
    assert [row["price"] for row in check["results"] if row["sku"] == "CAM29999"] == [price]
    shared = dict(name="Concurrent edits", team=list(range(2, n+1)))
    job = (await clients[0].post(PROJECTS, json=shared)).raise_for_status().json()["id"]
    path = f"{PROJECTS}/{job}"
    results = await asyncio.gather(*(c.put(path, json=dict(shared, name=f"User {i}", rev=1))
                                     for i, c in enumerate(clients)))
    codes = [r.status_code for r in results]
    assert codes.count(200) == 1 and codes.count(409) == n-1, codes
    winner = (await clients[0].get(path)).raise_for_status().json()
    assert winner["name"] == f"User {codes.index(200)}" and winner["rev"] == 2
    return dict(users=n, sync=updating, seconds=round(elapsed, 2), cpu=cpu,
                rss_mib=round(max(memory)/2**20, 1), probes=probes, ws=n,
                messages=3*n, deliveries=3*n*n, conflicts=n-1,
                counts={k:len(v) for k,v in times.items()},
                p95_ms={k:round(p95(v), 1) for k,v in times.items()})
