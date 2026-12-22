"""Verify daily database backups and build isolated, re-importable copies."""

import shutil
import sqlite3
import tempfile
import json
from contextlib import closing
from pathlib import Path
from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from . import auth, db, sales_store, project_store, partner_index
from .company import COMPANY
from . import template_store

router = APIRouter(
    prefix="/api/manage/backups", dependencies=[Depends(auth.admin_user)]
)
NAMES = {
    "crm": "crm.db",
    "onec": "onec.db",
    "catalog": "partner_prices.db",
    "templates": "templates.db",
}
MARKER = "CVIT daily backup"


def intact(folder, record):
    names = record.get("files", [])
    if not isinstance(names, list) or "crm" not in names or not isinstance(record.get("sizes", {}), dict):
        return False
    for name in names:
        if not isinstance(name, str) or name not in NAMES:
            return False
        path = folder / (name + ".db")
        if path.is_symlink() or not path.is_file():
            return False
        if "sizes" in record and record["sizes"].get(name) != path.stat().st_size:
            return False
    return True


def ready(folder):
    marker = folder / "complete"
    return (
        folder.is_dir()
        and not folder.is_symlink()
        and marker.is_file()
        and marker.read_text(encoding="utf8") == MARKER
        and (folder / "crm.db").is_file()
    )


@router.get("")
def backups():
    import projects

    rows = []
    for folder in sorted(projects.BACKUPS.glob("????-??-??"), reverse=True):
        if ready(folder):
            rows.append(
                dict(
                    day=folder.name,
                    size=sum(p.stat().st_size for p in folder.glob("*.db")),
                    restorable=(folder / "work-v1").is_file(),
                )
            )
    return rows


def build(folder):
    if not ready(folder) or not (folder / "work-v1").is_file():
        raise HTTPException(404, "Потрібна завершена копія поточної версії")
    manifest = json.loads((folder / "work-v1").read_text(encoding="utf8"))
    if manifest["company"] != COMPANY:
        raise HTTPException(409, "Інша компанія")
    if not intact(folder, manifest):
        raise sqlite3.DatabaseError("Incomplete backup")
    output = Path(tempfile.mkdtemp(prefix="recovered-", dir=folder.parent))
    counts = {}
    try:
        for name in manifest["files"]:
            source = folder / (name + ".db")
            target = output / NAMES[name]
            if not source.is_file() or source.is_symlink():
                raise ValueError("Missing file")
            shutil.copyfile(source, target)
            with closing(sqlite3.connect(target)) as c:
                if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Database integrity failure")
                if name == "crm":
                    if c.execute("PRAGMA foreign_key_check").fetchone():
                        raise ValueError("Broken references")
                    if c.execute(
                        """SELECT 1 FROM jobs j LEFT JOIN job_summary s ON s.job=j.id AND s.rev=j.rev
                             WHERE s.job IS NULL LIMIT 1"""
                    ).fetchone():
                        raise ValueError("Missing summary")
                    for table in (
                        "jobs",
                        "revisions",
                        "assets",
                        "messages",
                        "client_sales",
                    ):
                        counts[table] = c.execute(
                            f"SELECT count(*) FROM {table}"
                        ).fetchone()[0]
                    c.execute("DELETE FROM sessions")
                    c.execute(
                        "DELETE FROM kv WHERE key IN (?,?,?,?,?)",
                        (
                            sales_store.KEY,
                            project_store.KEY,
                            project_store.TASK_KEY,
                            project_store.profile_schema.KEY,
                            template_store.KEY,
                        ),
                    )
                if name == "catalog":
                    c.execute("DROP TABLE IF EXISTS catalog_cache")
                if name == "onec":
                    c.execute(
                        "DELETE FROM onec_meta WHERE key=?", (partner_index.BINDING,)
                    )
                c.commit()
        if not counts:
            raise ValueError("No CRM database")
        (output / "ready.json").write_text(
            json.dumps(dict(company=COMPANY, counts=counts)), encoding="utf8"
        )
        return dict(folder=output.name, counts=counts)
    except Exception:
        shutil.rmtree(output)
        raise


@router.post("/{day}/restore")
def restore(day: date, u=Depends(auth.admin_user)):
    import projects

    try:
        with projects.backup_lock:
            result = build(projects.BACKUPS / day.isoformat())
    except (sqlite3.Error, OSError, ValueError, KeyError):
        raise HTTPException(
            409, "Не вдалося перевірити копію. Перевірте файли та вільне місце."
        )
    with project_store.connect() as c:
        from .administration import audit

        audit(c, u["id"], "Відновлено окрему копію за " + day.isoformat())
    return result
