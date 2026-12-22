"""Keep the four file volumes of a Compose installation together."""
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from contextlib import closing
import sys
import uuid

from .company import COMPANY

ROOT = Path(__file__).resolve().parents[1]
VOLUMES = {"state": "state", "portals": "data", "prices": "prices", "logos": "static/kp_logos"}
MARK = ".cvit-volume"


def project():
    name = os.environ.get("CVIT_INSTANCE", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
        raise RuntimeError("Expected a Compose project name in CVIT_INSTANCE")
    return name


def cookie_name():
    if "CVIT_INSTANCE" not in os.environ:
        return "crm_session"
    return f"crm_session.{project()}.{COMPANY}"


def check_database(state, company):
    path = state / "crm.db"
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("Existing CRM database required for adoption")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT value FROM kv WHERE key='commercial.sales.v1'").fetchone()
    if not row or not row[0].startswith(company + "/"):
        raise RuntimeError("Existing database does not match CRM_COMPANY_ID")


def volumes(root=ROOT, *, initialize=False, adopt=False):
    owner = {"project": project(), "company": COMPANY}
    dirs = {role: root / sub for role, sub in VOLUMES.items()}
    marks = {role: folder / MARK for role, folder in dirs.items()}
    for role, folder in dirs.items():
        if not folder.is_dir() or folder.is_symlink() or marks[role].is_symlink():
            raise RuntimeError(f"Invalid company volume: {role}")
    if any(path.exists() for path in marks.values()):
        # Never silently recreate a missing volume of an existing installation.
        for role, path in marks.items():
            if not path.is_file():
                raise RuntimeError(f"Missing company volume marker: {role}")
        state = json.loads(marks["state"].read_text(encoding="utf8"))
        if state.get("owner") != owner or state.get("role") != "state":
            raise RuntimeError("Company or Compose project mismatch")
        group = str(uuid.UUID(state["group"]))
        for role, path in marks.items():
            if role != "state" and json.loads(path.read_text(encoding="utf8")) != {
                "role": role, "group": group
            }:
                raise RuntimeError(f"Wrong company volume: {role}")
        return
    if adopt:
        check_database(dirs["state"], COMPANY)
    elif not initialize or any(any(folder.iterdir()) for folder in dirs.values()):
        raise RuntimeError("Unmarked volumes. Verify ownership before explicit --adopt.")
    group = str(uuid.uuid4())
    for role, path in marks.items():
        record = {"role": role, "group": group}
        if role == "state":
            record["owner"] = owner
        with path.open("x", encoding="utf8") as out:
            json.dump(record, out)


def restore(folder, root=ROOT):
    """Import a prepared database set into a fresh project, never the original volumes."""
    manifest = json.loads((folder / "ready.json").read_text(encoding="utf8"))
    if manifest.get("company") != COMPANY:
        raise RuntimeError("Wrong company for restoration")
    files = [folder / name for name in ("crm.db", "partner_prices.db", "onec.db", "templates.db")]
    if not files[0].is_file() or any(src.is_symlink() for src in files):
        raise RuntimeError("Invalid restoration files")
    if any(any((root / sub).iterdir()) for sub in VOLUMES.values()):
        raise RuntimeError("Refusing to overwrite existing volumes")
    volumes(root, initialize=True)
    for src in files:
        if src.is_file():
            shutil.copyfile(src, root / "state" / src.name)


if __name__ == "__main__":
    if sys.argv[1:] == ["--adopt"]:
        volumes(adopt=True)
    elif sys.argv[1:] == ["--restore"]:
        restore(Path("/restore"))
    elif sys.argv[1:] == ["--prepare"]:
        volumes(initialize=True)
    elif not sys.argv[1:]:
        volumes(initialize=True)
        import uvicorn
        uvicorn.run("app:app", host="0.0.0.0", port=8000)
    else:
        raise SystemExit("Use python -m crm.instance [--adopt|--prepare|--restore]")
