"""Single-process Railway host for a CVIT primary SQLite installation."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

VOLUME = Path("/vault")
TRANSFER = "transfer.cvit"


def prepare_mount():
    import pwd

    if (os.getenv("RAILWAY_VOLUME_MOUNT_PATH") != str(VOLUME)
            or VOLUME.is_symlink() or not VOLUME.is_dir()
            or not (VOLUME.is_mount() or any(line.split()[4] == str(VOLUME)
                                              for line in Path("/proc/self/mountinfo").read_text().splitlines()))):
        raise RuntimeError("Attach one persistent Railway volume at /vault")
    os.umask(0o077)
    if os.getuid() == 0:
        account = pwd.getpwnam("cvit")
        for path in (VOLUME, VOLUME / TRANSFER):
            if path.is_symlink():
                raise RuntimeError("Unexpected volume link")
            if path.exists():
                os.chown(path, account.pw_uid, account.pw_gid, follow_symlinks=False)
                os.chmod(path, 0o700 if path == VOLUME else 0o600)
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
        os.environ["HOME"] = account.pw_dir


def import_once(volume, password):
    from backup_primary import MARKER, restore

    live = volume / "live"
    archive = volume / TRANSFER
    if live.exists() or live.is_symlink():
        raise FileExistsError("Existing installation. Refusing to overwrite it.")
    if not password or not archive.is_file() or archive.is_symlink():
        raise ValueError("Upload transfer.cvit and set CVIT_TRANSFER_PASSWORD")
    # CVIT archives are uncompressed. Leave space for filesystem overhead.
    if shutil.disk_usage(volume).free < archive.stat().st_size + 512 * 1024**2:
        raise RuntimeError("Resize /vault before import. Insufficient free space")
    # Validation and extraction happen on the same filesystem as the final rename.
    with tempfile.TemporaryDirectory(dir=volume) as staging:
        target = Path(staging) / "checked"
        report = restore(archive, password, target)
        (target / "app/data").mkdir(exist_ok=True)
        marker = target / "app" / MARKER
        record = json.loads(marker.read_text(encoding="utf-8"))
        record["source"] = str(live / "config")
        marker.write_text(json.dumps(record), encoding="utf-8")
        target.rename(live)
    print("Verified primary backup. Created:", report["created"])


def configure_live(volume):
    from run_primary import DBS, MARKER, configure, inspect_db

    host = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.up\.railway\.app", host):
        raise RuntimeError("Generate the service domain *.up.railway.app")
    if len(os.getenv("ADMIN_PASSWORD", "").strip()) < 16:
        raise RuntimeError("Set a separate random ADMIN_PASSWORD for price administration")
    if os.getenv("CVIT_TRANSFER_PASSWORD"):
        raise RuntimeError("Remove CVIT_TRANSFER_PASSWORD before live mode")
    if (volume / TRANSFER).exists():
        raise RuntimeError("Remove transfer.cvit from the volume before live mode")
    data = volume / "live/app"
    config = volume / "live/config"
    marker = json.loads((data / MARKER).read_text(encoding="utf-8"))
    required = set(marker["databases"]) | {"CRM_DB_PATH", "CATALOG_DB_PATH"}
    for key in required:
        inspect_db(data / DBS[key], key)
    for folder in ("prices", "static/kp_logos", "data", "crm/data/avatars"):
        if not (data / folder).is_dir():
            raise RuntimeError("Missing persistent folder: " + folder)
    # Never execute code from a Windows backup. Only the image supplies Python/JS.
    enable_integrations = os.getenv("CVIT_ENABLE_INTEGRATIONS") == "1"
    configure(config, data, restored=True)
    os.environ.update(CRM_PUBLIC_URL="https://" + host + "/crm", CRM_COOKIE_SECURE="1",
                      CRM_PROTECT_SITE="1", PYTHON_DOTENV_DISABLED="1")
    if not enable_integrations:
        os.environ.update(CRM_BOT_TOKEN="", CRM_MONITOR_BOT_TOKEN="",
                          ONEC_SYNC_HOURS="0", SYNC_INTERVAL_HOURS="0")
    return host


def serve(mode):
    import uvicorn
    from update_crm import exclusive
    from railway_web import Edge

    port = int(os.getenv("PORT", "8000"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid PORT")
    with exclusive(VOLUME / "cvit.lock"):
        site = None
        host = None
        inbox = None
        ticket = os.environ.pop("CVIT_HTTPS_UPLOAD", "")
        if mode == "prepare":
            from railway_inbox import Inbox
            inbox = Inbox(VOLUME, os.getenv("RAILWAY_PUBLIC_DOMAIN", ""), ticket)
        del ticket
        if mode == "import":
            import_once(VOLUME, os.environ.pop("CVIT_TRANSFER_PASSWORD", ""))
        elif mode == "live":
            host = configure_live(VOLUME)
            from app import app
            import projects
            projects.small_volume = shutil.disk_usage(VOLUME).total <= 5 * 1024**3
            from starlette.routing import Mount
            from starlette.staticfiles import StaticFiles

            # A dedicated root keeps StaticFiles' usual symlink boundary intact.
            logos = StaticFiles(directory=str(VOLUME / "live/app/static/kp_logos"))
            app.router.routes.insert(0, Mount("/static/kp_logos", app=logos))
            site = app
        elif mode != "prepare":
            raise ValueError("CVIT_MODE must be prepare, import or live")
        print("CVIT mode:", mode)
        uvicorn.run(Edge(site, host, inbox), host="0.0.0.0", port=port,
                    proxy_headers=False, access_log=False, workers=1)


if __name__ == "__main__":
    prepare_mount()
    serve(os.getenv("CVIT_MODE", "prepare"))
