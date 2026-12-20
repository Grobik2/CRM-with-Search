"""Stage an existing Windows SQLite CRM in a separate commercial-v1 checkout."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import tempfile

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
MARKER = ".cvit-primary.json"
DBS = {
    "CRM_DB_PATH": "crm/data/crm.db",
    "CATALOG_DB_PATH": "partner_prices.db",
    "ONEC_DB_PATH": "onec.db",
    "KP_TEMPLATES_DB": "templates.db",
}


def configure(source, target, *, restored=False):
    if source == target or source in target.parents or target in source.parents:
        raise SystemExit("Use separate, non-nested CRM directories")
    env = source / ".env"
    if not env.is_file() or (not restored and not (source / "app.py").is_file()):
        raise SystemExit("Expected the old CRM directory with app.py and .env")
    if (target / ".env").exists():
        raise SystemExit("Use a clean destination without .env")
    load_dotenv(env, encoding="utf-8-sig")
    if os.getenv("CRM_POSTGRES_DSN", "").strip():
        raise SystemExit("PostgreSQL detected. This launcher is for SQLite only.")
    paths = {key: (source / (os.getenv(key) or name)).resolve()
             for key, name in DBS.items()}
    # The legacy sync engine always used partner_prices.db.
    if paths["CATALOG_DB_PATH"] != source / "partner_prices.db":
        raise SystemExit("Check custom CATALOG_DB_PATH before migrating")
    for key, name in DBS.items():
        os.environ[key] = str(target / name)
    os.environ["CVIT_BACKUPS"] = str(target / "crm/data/backups")
    os.environ["CRM_PROTECT_SITE"] = "1"
    # Prevent a second dotenv search in a parent directory during app imports.
    os.environ["CVIT_PRIMARY_ENV"] = str(env)
    for key, value in list(os.environ.items()):
        if key.startswith("SUP_") and key.endswith("_CERT") and value.strip():
            os.environ[key] = str((source / value.strip()).resolve())
    return paths


def inspect_db(path, key):
    if not path.is_file():
        raise SystemExit(f"Missing {key}")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise SystemExit(f"SQLite check failed for {key}")
        if key == "CRM_DB_PATH":
            if conn.execute("SELECT 1 FROM kv WHERE key='commercial.sales.v1'").fetchone():
                raise SystemExit("Source CRM is paired with PostgreSQL")
            if not conn.execute("SELECT 1 FROM users WHERE active=1 AND role='admin'").fetchone():
                raise SystemExit("No active administrator")
            return conn.execute("SELECT count(*) FROM users").fetchone()[0]
        if key == "CATALOG_DB_PATH":
            count = conn.execute("SELECT count(*) FROM products").fetchone()[0]
            if not count:
                raise SystemExit("Empty product catalog")
            return count


def inspect_source(paths):
    for key, path in paths.items():
        if key in ("CRM_DB_PATH", "CATALOG_DB_PATH") or path.exists():
            count = inspect_db(path, key)
            print(key, "OK", count if count is not None else "")
        else:
            print(key, "not present in source")


def installation_plan(source, target, paths):
    folders = {
        "prices": source / "prices",
        "static/kp_logos": source / "static/kp_logos",
        "crm/data/avatars": paths["CRM_DB_PATH"].parent / "avatars",
    }
    for name in [MARKER, *DBS.values(), *folders]:
        dest = target / name
        if dest.is_symlink() or dest.resolve() != dest:
            raise SystemExit(f"Unexpected link in destination: {name}")
        if name not in folders:
            if dest.exists() or any(Path(str(dest) + ext).exists()
                                    for ext in ("-wal", "-shm", "-journal")):
                raise SystemExit(f"Destination already initialized: {name}. No files overwritten.")
            continue
        if dest.exists():
            if not dest.is_dir():
                raise SystemExit(f"Expected a directory: {name}")
            if any(dest.iterdir()):
                print(f"{name}: existing directory will be saved separately")
        if folders[name].exists() and not folders[name].is_dir():
            raise SystemExit(f"Invalid source directory for {name}")
    return folders


def stage_installation(stage, source, paths, folders, port):
    databases = []
    for key, src in paths.items():
        if not src.exists() and key not in ("CRM_DB_PATH", "CATALOG_DB_PATH"):
            continue
        dest = stage / DBS[key]
        dest.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as old, \
                closing(sqlite3.connect(dest)) as new:
            old.backup(new)
        inspect_db(dest, key)
        databases.append(key)
    for name, src in folders.items():
        if src.is_dir():
            shutil.copytree(src, stage / name)
        else:
            (stage / name).mkdir(parents=True)
    with (stage / MARKER).open("x", encoding="utf8") as handle:
        json.dump(dict(source=str(source), port=port, databases=databases), handle)
    return [*folders, *(DBS[key] for key in databases), MARKER]


def publish_installation(stage, target, names, folders):
    saved = None
    moves = []
    try:
        for name in names:
            dest = target / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                if name not in folders:
                    raise SystemExit(f"Destination changed: {name}")
                if saved is None:
                    saved = Path(tempfile.mkdtemp(prefix=".cvit-preserved-", dir=target))
                    print("Previous destination folders saved in", saved)
                previous = saved / name
                previous.parent.mkdir(parents=True, exist_ok=True)
                dest.rename(previous)
                moves.append((previous, dest))
            (stage / name).rename(dest)
            moves.append((dest, stage / name))
    except BaseException:
        for current, original in reversed(moves):
            current.rename(original)
        raise


def copy_installation(source, target, paths, port):
    folders = installation_plan(source, target, paths)
    with socket.socket() as guard:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            guard.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            guard.bind(("0.0.0.0", port))
        except OSError:
            raise SystemExit("Port unavailable. Stop the previous CRM first.")
        inspect_source(paths)
        with tempfile.TemporaryDirectory(prefix=".cvit-staging-", dir=target) as tmp:
            stage = Path(tmp)
            names = stage_installation(stage, source, paths, folders, port)
            publish_installation(stage, target, names, folders)


def supplier_report(prices):
    import supplier_portals as portals
    import brain_api
    brain_api.report()
    from playwright.sync_api import sync_playwright

    from playwright.sync_api import Error
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            browser.close()
    except Error:
        raise SystemExit("Check Chromium. Run python -m playwright install chromium") from None
    if not portals.WORKER.is_file():
        raise SystemExit("Missing portal_worker.py")
    print("Supplier configuration only. No login attempts.")
    for p in portals.PORTALS:
        key = p["key"]
        if not portals.enabled(key):
            status = "disabled"
        elif key == "kvazar" and not Path(portals._env(key, "CERT")).is_file():
            status = "check SUP_KVAZAR_CERT"
        elif portals.has_creds(key):
            status = "configured"
        elif p["needs_login"] is True:
            status = "missing SUP_" + key.upper() + "_LOGIN / _PASSWORD"
        else:
            status = "public"
        print(p["name"], "-", status)
    print("Megatech API:", "configured" if os.getenv("MEGATECH_API_KEY", "").strip() else "missing")
    print("Price files:", sum(1 for p in prices.glob("*") if p.is_file()
                              and p.suffix.lower() in {".xls", ".xlsx", ".xml", ".json"}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-dir", type=Path, help="Existing SQLite CRM folder")
    parser.add_argument("--check", action="store_true", help="Inspect only")
    parser.add_argument("--port", type=int)
    parser.add_argument("--brain-test", metavar="SKU", help="Check one Brain item without starting CRM")
    args = parser.parse_args()
    if args.brain_test is not None and (args.from_dir or args.check or args.port is not None):
        parser.error("Use --brain-test SKU alone on an existing installation")
    if args.from_dir:
        args.from_dir = args.from_dir.resolve(strict=True)
    os.chdir(ROOT)
    marker = ROOT / MARKER
    if args.from_dir:
        source = args.from_dir.resolve(strict=True)
        port = args.port or 8000
        if not 1024 <= port <= 65535:
            parser.error("Invalid port")
        paths = configure(source, ROOT)
        supplier_report(source / "prices")
        if args.check:
            installation_plan(source, ROOT, paths)
            inspect_source(paths)
            return
        copy_installation(source, ROOT, paths, port)
    else:
        if not marker.is_file() or args.port is not None:
            parser.error("Use --from-dir and optionally --port on the first run only")
        config = json.loads(marker.read_text(encoding="utf8"))
        port = config["port"]
        configure(Path(config["source"]), ROOT, restored=config.get("restored", False))
        if args.brain_test is not None:
            import brain_api
            brain_api.report()
            try:
                item = brain_api.lookup(args.brain_test, report=print)
            except brain_api.BrainError as exc:
                raise SystemExit(str(exc)) from None
            print("Brain API OK:", item["sku"], item["name"], item["stock"])
            print("UAH price:", "received" if item["price"] else "missing")
            return
        for key in config["databases"]:
            if not (ROOT / DBS[key]).is_file():
                raise SystemExit(f"Missing live database {key}")
        supplier_report(ROOT / "prices")
        if args.check:
            inspect_source({k: ROOT / name for k, name in DBS.items()})
            return
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
