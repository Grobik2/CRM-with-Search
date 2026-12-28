"""Report SQLite storage or detach an offline CVIT primary from its legacy .env."""
import argparse
from contextlib import closing
from getpass import getpass
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import sys
import tempfile

from dotenv import dotenv_values

import backup_primary as backup
from run_primary import DBS, MARKER, ROOT, configure
from update_crm import exclusive, write

MIB = 1024 ** 2


def report(root):
    marker = json.loads((root / MARKER).read_bytes())
    print("Config:", "separate" if marker.get("restored") else "legacy")
    total = 0
    for key, name in DBS.items():
        path = root / name
        if key not in marker["databases"] and not path.exists():
            continue
        size = backup.safe(path).stat().st_size
        wal = Path(str(path) + "-wal")
        extra = wal.stat().st_size if wal.is_file() else 0
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
            page = db.execute("PRAGMA page_size").fetchone()[0]
        total += size + extra
        print(f"{name}: {size/MIB:.2f} MiB, WAL {extra/MIB:.2f}, free pages {free*page/MIB:.2f} MiB")
    print(f"Live DBs + WAL: {total/MIB:.2f} MiB")
    prices = root / "prices"
    if prices.is_dir():
        size = sum(f.stat().st_size for f in backup.files(prices))
        print(f"prices/: {size/MIB:.2f} MiB")
    copies = []
    for folder in (root / "crm/data/backups").glob("????-??-??"):
        done = folder / "complete"
        catalog = folder / "catalog.db"
        if (backup.safe(folder).is_dir() and done.is_file() and catalog.is_file()
                and backup.safe(done).read_bytes() == b"CVIT daily backup"):
            copies.append(backup.safe(catalog).stat().st_size)
    print(f"Daily catalog copies: {len(copies)}, {sum(copies)/MIB:.2f} MiB")


def check_config(source, root, restored):
    # Exercise the same dotenv and path rules as a fresh launcher process.
    original = os.environ.copy()
    try:
        configure(source, root, restored=restored)
        return os.environ.copy()
    finally:
        os.environ.clear()
        os.environ.update(original)


def compare(old, config, root, before):
    after = check_config(config, root, True)
    old_path = re.compile(re.escape(old.as_posix().casefold()) + r"(?=/|$|[;\s])")
    values = dotenv_values(config / ".env", encoding="utf-8-sig")
    for key in set(before) | set(after):
        if key == "CVIT_PRIMARY_ENV":
            continue
        value = after.get(key, "")
        if re.fullmatch(r"SUP_[A-Z0-9_]+_CERT", key) and value.strip():
            cert = Path(value)
            if (cert.parent != config or key not in before or
                    backup.safe(cert).read_bytes() != Path(before[key]).read_bytes()):
                raise ValueError(f"Check certificate {key}")
        elif before.get(key) != after.get(key):
            raise ValueError(f"Setting changed: {key}")
    for settings in (after, values):
        for key, value in settings.items():
            if key not in DBS and value and old_path.search(value.replace("\\", "/").casefold()):
                raise ValueError(f"Legacy path in {key}. Check external dependencies.")


def switch(root, private, *, directory=None, password=None, undo=False):
    marker = backup.safe(root / MARKER)
    raw = marker.read_bytes()
    record = json.loads(raw)
    source = Path(record["source"]).resolve(strict=True)
    private = private.resolve()
    with socket.socket() as guard, exclusive(root / "crm/data/primary-switch.lock"):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            guard.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            guard.bind(("0.0.0.0", record["port"]))
        except OSError:
            raise ValueError("Stop the CRM first. Port unavailable.") from None
        if undo:
            if not record.get("detached") or source.parent.parent != private:
                raise ValueError("No local switch to undo")
            updated = backup.safe(source.parent / "previous.json").read_bytes()
            previous = json.loads(updated)
            if dict(previous, source=str(source), restored=True, detached=True) != record:
                raise ValueError("Installation has changed")
            check_config(Path(previous["source"]).resolve(strict=True), root, False)
        else:
            if record.get("restored"):
                raise ValueError("Already using a separate configuration")
            directory = directory.resolve()
            for path in (private, directory):
                if path.is_relative_to(source) or path.is_relative_to(root):
                    raise ValueError("Choose storage outside both installations")
            before = check_config(source, root, False)
            private.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            home = Path(tempfile.mkdtemp(prefix="primary-", dir=private))
            config = home / "config"
            try:
                archive = backup.backup(root, directory, password, config_copy=config)
                print("Verified backup:", archive)
                compare(source, config, root, before)
                write(home / "previous.json", raw)
            except BaseException:
                # This directory was created exclusively for the failed attempt.
                shutil.rmtree(home)
                raise
            updated = json.dumps(dict(record, source=str(config), restored=True, detached=True)).encode()
        with exclusive(root / "crm/data/primary-backup.lock"):
            if marker.read_bytes() != raw:
                raise ValueError("Installation changed during switch")
            write(marker, updated)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", type=Path, metavar="BACKUP_DIRECTORY")
    action.add_argument("--undo", action="store_true")
    args = parser.parse_args()
    os.chdir(ROOT)
    private = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "CVIT"
    if args.apply:
        if not sys.stdin.isatty():
            parser.error("Use an interactive terminal")
        password = getpass("New backup password (12+ characters): ")
        if len(password) < 12 or password != getpass("Repeat password: "):
            parser.error("Password too short or mismatch")
        switch(ROOT, private, directory=args.apply, password=password)
    elif args.undo:
        switch(ROOT, private, undo=True)
    else:
        report(ROOT)
        return
    print("Configuration switched. Run python run_primary.py --check")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
        raise SystemExit(f"Stopped: {exc}") from None
