"""Administrator-only snapshots. Monitoring never signs in to a supplier."""
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from . import auth, sales_store, recovery
from .company import COMPANY
from .monitor_alerts import Alerts, ISSUES
from .version import VERSION
from .config import settings

router = APIRouter()
INTERVAL = 60
GIB = 1024**3


def metrics():
    values = dict(cpu=None, ram=None, memory=None, disk=None, free=None)
    try:
        import psutil
        memory = psutil.virtual_memory()
        values.update(cpu=psutil.cpu_percent(interval=0.25), ram=memory.percent,
                      memory=round(memory.total / GIB, 1))
    except (ImportError, OSError, RuntimeError):
        pass
    try:
        disk = shutil.disk_usage(Path(settings.DB_PATH).resolve().parent)
        values.update(disk=round(100 * disk.used / disk.total, 1), free=round(disk.free / GIB, 2))
    except (OSError, ZeroDivisionError):
        pass
    return values


def databases():
    import kp_templates
    import onec
    import sync_engine

    rows, prices = [], []
    targets = [("CRM", settings.DB_PATH, "kv", True),
               ("Каталог", sync_engine.DB_PATH, "products", True),
               ("1С", onec.settings()["db_path"], "onec_items", False)]
    if not sales_store.DSN:
        targets.append(("Шаблони КП", kp_templates.DB_PATH, "kp_templates", False))
    for label, filename, table, required in targets:
        path = Path(filename)
        try:
            if not required and not path.exists():
                rows.append(dict(name=label, state="unused"))
                continue
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                if table == "products":
                    prices = [dict(name=name or "Інші", count=n) for name, n in db.execute(
                        "SELECT site_name,count(*) FROM products GROUP BY site_name ORDER BY count(*) DESC")]
            state = "ok"
        except (OSError, sqlite3.Error):
            state = "error"
        rows.append(dict(name=label, state=state))
    if sales_store.DSN:
        try:
            with sales_store.connect() as pg:
                pg.execute("SET LOCAL statement_timeout = '3s'")
                pg.execute("SELECT 1 FROM crm_work_v1.users LIMIT 1").fetchone()
            state = "ok"
        except Exception:
            state = "error"
        rows.append(dict(name="PostgreSQL", state=state))
    return rows, prices


def daily(folder, now):
    try:
        for path in sorted(folder.glob("????-??-??"), reverse=True):
            if not recovery.ready(path):
                continue
            manifest = path / "work-v1"
            if not manifest.is_file() or manifest.is_symlink():
                continue
            record = json.loads(manifest.read_text(encoding="utf8"))
            if record.get("company") != COMPANY or not recovery.intact(path, record):
                continue
            age = now - (path / "complete").stat().st_mtime
            return dict(day=path.name, state="ok" if 0 <= age <= 30 * 3600 else "late")
        return dict(day=None, state="missing")
    except (OSError, ValueError, AttributeError, TypeError):
        return dict(day=None, state="error")


def portals():
    import supplier_portals
    result = []
    for item in supplier_portals.portals_view():
        last = item["last"] or {}
        state = last.get("status")
        if not item["enabled"]:
            state = "disabled"
        elif item["locked_min"]:
            state = "locked"
        elif not item["available"]:
            state = "unconfigured"
        elif not state or state in ("forgot", "manual"):
            state = "unknown"
        elif state not in ("ok", "login_failed"):
            state = "error"
        result.append(dict(name=item["name"], state=state, at=last.get("at")))
    return result


def external_status(folder, now):
    """Read the scheduler result without touching a potentially disconnected drive."""
    try:
        record = json.loads((folder / "external-backup.json").read_text(encoding="utf8"))
        if record["ok"] is True and 0 <= now - record["completed"] <= 30 * 3600:
            return "ok"
    except FileNotFoundError:
        return "off"
    except (KeyError, TypeError, OSError, ValueError):
        pass
    return "error"


def collect(sync, uptime):
    import projects
    resources = metrics()
    rows, prices = databases()
    backup = daily(projects.BACKUPS, time.time())
    last, busy = sync()
    try:
        suppliers = portals()
    except Exception:
        suppliers = None
    issues = set()
    if resources["free"] is not None and (resources["free"] < 2 or
            (resources["free"] < 10 and resources["disk"] >= 95)):
        issues.add("disk")
    for key in ("cpu", "ram"):
        if (resources[key] or 0) >= 95:
            issues.add(key)
    if any(r["state"] == "error" for r in rows):
        issues.add("db")
    if os.getenv("CVIT_PRIMARY_ENV"):
        backup["external"] = external_status(Path(settings.DB_PATH).parent, time.time())
        if backup["external"] == "error":
            issues.add("external")
    if backup["state"] != "ok" and (backup["state"] != "missing" or uptime >= 900):
        issues.add("backup")
    if last.get("ok") is False:
        issues.add("sync")
    return dict(at=datetime.now(timezone.utc).isoformat(), uptime=uptime,
                scope="docker" if os.getenv("CVIT_INSTANCE") else "host",
                resources=resources, databases=rows, backup=backup, prices=prices,
                portals=suppliers, sync=dict(ok=last.get("ok"), busy=busy, at=last.get("at"),
                                            failed=last.get("failed", [])),
                maintenance_error=bool(projects.health.get("error"))), issues


class Monitor:
    def __init__(self, sync):
        self.sync = sync
        self.start = time.monotonic()
        self.alerts = Alerts()
        self.report = None

    async def sample(self):
        try:
            data, issues = await asyncio.to_thread(collect, self.sync, int(time.monotonic() - self.start))
        except Exception:
            data, issues = {}, {"monitor"}
        self.report = dict(data, issues=[ISSUES[k] for k in sorted(issues)])
        await self.alerts.tick(issues)

    async def run(self):
        while True:
            await self.sample()
            await asyncio.sleep(INTERVAL)


@router.get("/api/manage/monitor", dependencies=[Depends(auth.admin_user)])
def status(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    monitor = getattr(request.app.state, "monitor", None)
    if not monitor:
        raise HTTPException(503, "Моніторинг потребує запуску основного сервера CRM.")
    return dict(monitor.report or {}, telegram=monitor.alerts.state, version=VERSION)
