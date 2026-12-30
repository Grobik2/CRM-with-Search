"""Full encrypted snapshots for Windows installations launched by run_primary."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from getpass import getpass
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile

from dotenv import dotenv_values, set_key

from backup_crm import Archive, BLOCK
from run_primary import DBS, MARKER, ROOT, inspect_db
from update_crm import exclusive, write

FORMAT = "CVIT-primary-1"
FOLDERS = ("prices", "static/kp_logos", "crm/data/avatars")
REQUIRED = ("app.py", "run_primary.py", "requirements.txt", "crm/version.py",
            "portal_extract.js", "backup_primary.py", "backup_crm.py", "deploy.py", "update_crm.py")


def safe(path):
    if path.is_symlink() or getattr(path.stat(), "st_file_attributes", 0) & 0x400:
        raise ValueError(f"Unexpected link: {path.name}")
    return path


def files(folder):
    for path in sorted(safe(folder).iterdir()):
        if safe(path).is_dir():
            if path.name != "__pycache__":
                yield from files(path)
        elif path.is_file():
            yield path
        else:
            raise ValueError("Expected regular file")


def sources(root, source):
    for name in REQUIRED:
        if not (root / name).is_file():
            raise ValueError(f"Missing {name}")
    for pattern in ("*.py", "*.js", "requirements*.txt", "*.cmd", "*.ps1", "*.md"):
        for path in sorted(root.glob(pattern)):
            yield "app/" + path.name, safe(path)
    for name in ("crm", "static", "templates", "prices"):
        folder = root / name
        if not folder.exists():
            continue
        for item in sorted(safe(folder).iterdir()):
            if name == "crm" and item.name in {"data", "__pycache__"}:
                continue
            for path in files(item) if safe(item).is_dir() else [item]:
                yield "app/" + path.relative_to(root).as_posix(), path
    avatars = root / "crm/data/avatars"
    if avatars.exists():
        safe(root / "crm/data")
        for path in files(avatars):
            yield "app/" + path.relative_to(root).as_posix(), path
    state = root / "data/portals/state.json"
    if state.exists():
        safe(root / "data")
        safe(state.parent)
        yield "app/data/portals/state.json", safe(state)
    env = safe(source / ".env")
    values = dotenv_values(env, encoding="utf-8-sig")
    if values.get("CRM_POSTGRES_DSN") or os.getenv("CRM_POSTGRES_DSN"):
        raise ValueError("Use backup_crm.py for PostgreSQL")
    yield "config/.env", env
    for key, value in values.items():
        if re.fullmatch(r"SUP_[A-Z0-9_]+_CERT", key) and value and value.strip():
            cert = safe(source / value.strip())
            if cert.suffix.lower() not in (".pfx", ".p12"):
                raise ValueError("Expected PFX/P12 for " + key)
            yield "config/" + key + cert.suffix.lower(), cert


def counts(path, key):
    try:
        inspect_db(path, key)
    except SystemExit as exc:
        raise ValueError(str(exc)) from exc
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed: " + key)
        return {name: db.execute('SELECT count(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
                for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def write_file(archive, name, path):
    before = path.stat()
    archive.put("path", name.encode())
    with path.open("rb") as stream:
        while data := stream.read(BLOCK):
            archive.put("file", data)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("File changed during backup: " + name)
    archive.put("file", b"")


def snapshot(root, archive, marker, source, tmp):
    tables = {}
    safe(root / "crm")
    safe(root / "crm/data")
    for key, name in DBS.items():
        path = root / name
        if key not in marker["databases"] and key not in ("CRM_DB_PATH", "CATALOG_DB_PATH") and not path.exists():
            continue
        copy = tmp / path.name
        with closing(sqlite3.connect(safe(path).as_uri() + "?mode=ro", uri=True)) as db, \
                closing(sqlite3.connect(copy)) as target:
            db.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
            if key == "CRM_DB_PATH" and target.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                with target:
                    target.execute("DELETE FROM sessions")
        tables[key] = counts(copy, key)
        write_file(archive, "app/" + name, copy)
        copy.unlink()
    for name, path in sources(root, source):
        write_file(archive, name, path)
    archive.put("path", b"")
    archive.put("summary", json.dumps(dict(port=marker["port"], tables=tables,
                created=datetime.now(timezone.utc).isoformat())).encode())


def extract(stream, password, target):
    archive = Archive(stream, password)
    if archive.get("format") != FORMAT.encode():
        raise ValueError("Expected Windows SQLite backup")
    while raw := archive.get("path"):
        name = raw.decode()
        parts = name.split("/")
        if parts[0] not in ("app", "config") or any(
                not p or p.endswith((" ", ".")) or re.search(r'[\\:\x00-\x1f<>|"?*]', p)
                or PureWindowsPath(p).is_reserved() for p in parts):
            raise ValueError("Invalid archive path")
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            while data := archive.get("file"):
                out.write(data)
    info = json.loads(archive.get("summary"))
    archive.end()
    app = target / "app"
    config = target / "config"
    if not (config / ".env").is_file() or not all((app / n).is_file() for n in REQUIRED):
        raise ValueError("Incomplete installation")
    tables = info["tables"]
    if not {"CRM_DB_PATH", "CATALOG_DB_PATH"} <= tables.keys():
        raise ValueError("Missing databases")
    for key, expected in tables.items():
        if counts(app / DBS[key], key) != expected:
            raise ValueError("Row counts differ: " + key)
    for name in FOLDERS:
        (app / name).mkdir(parents=True, exist_ok=True)
    # The primary launcher always uses the restored app's own catalog.
    if dotenv_values(config / ".env", encoding="utf-8-sig").get("CATALOG_DB_PATH"):
        set_key(config / ".env", "CATALOG_DB_PATH", DBS["CATALOG_DB_PATH"])
    for cert in config.glob("SUP_*_CERT.*"):
        set_key(config / ".env", cert.stem, cert.name)
    with (app / MARKER).open("x", encoding="utf8") as out:
        json.dump(dict(source=str(config), port=info["port"], databases=list(tables),
                       restored=True), out)
    return info


def verify(path, password, *, config_copy=None):
    with tempfile.TemporaryDirectory() as folder, path.open("rb") as stream:
        info = extract(stream, password, Path(folder))
        if config_copy is not None:
            shutil.copytree(Path(folder) / "config", config_copy)
        return info


def restore(path, password, target):
    target = target.absolute()
    target.mkdir(mode=0o700)
    try:
        with path.open("rb") as stream:
            return extract(stream, password, target)
    except BaseException:
        shutil.rmtree(target)
        raise


def backup(root, directory, password, *, config_copy=None):
    directory = directory.resolve(strict=True)
    marker = json.loads((root / MARKER).read_text(encoding="utf8"))
    source = Path(marker["source"]).resolve(strict=True)
    if directory.is_relative_to(root) or directory.is_relative_to(source):
        raise ValueError("Select a directory outside both installations")
    if len(password) < 12:
        raise ValueError("Use at least 12 characters")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"primary-{stamp}-{secrets.token_hex(6)}.cvit"
    partial = path.with_suffix(".cvit.partial")
    with exclusive(root / "crm/data/primary-backup.lock"):
        with partial.open("xb") as out:
            try:
                archive = Archive(out, password, create=True)
                archive.put("format", FORMAT.encode())
                with tempfile.TemporaryDirectory() as tmp:
                    snapshot(root, archive, marker, source, Path(tmp))
                out.flush()
                os.fsync(out.fileno())
            except BaseException:
                out.close()
                partial.unlink(missing_ok=True)
                raise
        try:
            verify(partial, password, config_copy=config_copy)
            partial.rename(path)
        finally:
            partial.unlink(missing_ok=True)
    return path


def scheduled(root, directory, password):
    status = root / "crm/data/external-backup.json"
    try:
        archive = backup(root, directory, password)
    except Exception:
        write(status, b'{"ok":false}')
        raise
    record = dict(ok=True, completed=datetime.now(timezone.utc).timestamp())
    write(status, json.dumps(record).encode())
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("backup", "verify", "restore"):
        cmd = sub.add_parser(action)
        cmd.add_argument("path", type=Path)
        if action == "restore":
            cmd.add_argument("destination", type=Path)
        if action == "backup":
            cmd.add_argument("--stdin", action="store_true", help="Read password from scheduler")
    args = parser.parse_args()
    if args.action == "backup" and args.stdin:
        password = sys.stdin.buffer.readline().decode("utf8").rstrip("\r\n")
    else:
        password = getpass("Backup password: ")
    if args.action == "backup":
        if not args.stdin and password != getpass("Repeat password: "):
            parser.error("Passwords differ")
        create = scheduled if args.stdin else backup
        print("Verified:", create(ROOT, args.path, password))
    elif args.action == "verify":
        print(json.dumps(verify(args.path, password), indent=2))
    else:
        print(json.dumps(restore(args.path, password, args.destination), indent=2))


if __name__ == "__main__":
    main()
