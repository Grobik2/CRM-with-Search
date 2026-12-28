"""Interactive Windows to Railway transfer over HTTPS. No SSH key is used."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile
import time
from uuid import UUID

import httpx

from backup_primary import backup
from railway_inbox import PATH, CHUNK, MAX_ARCHIVE
from railway_transfer import client, check_target
from run_primary import MARKER, ROOT

VAR = "CVIT_HTTPS_UPLOAD"


def report(message):
    print(message, flush=True)


def prepare(settings):
    host = settings.get("RAILWAY_PUBLIC_DOMAIN", "")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}\.up\.railway\.app", host):
        raise SystemExit("Missing Railway HTTPS domain. No data sent.")
    if settings.get("CVIT_ENABLE_INTEGRATIONS") == "1":
        raise SystemExit("Disable integrations for the initial migration.")
    if "ADMIN_PASSWORD" in settings and len((settings["ADMIN_PASSWORD"] or "").strip()) < 16:
        raise SystemExit("Review the price administrator password in Railway.")
    return "https://" + host


def upload(http, archive, token, digest):
    size = archive.stat().st_size
    headers = {"Authorization": "Bearer " + token}
    failures = 0
    progress = -1
    wait_until = time.monotonic() + 600
    checking_until = None
    with archive.open("rb") as source:
        state = None
        while True:
            try:
                if state is None:
                    r = http.get(PATH, headers=headers)
                    if r.status_code in (403, 404, 502, 503, 504) and time.monotonic() < wait_until:
                        time.sleep(4)
                        continue
                    r.raise_for_status()
                    state = r.json()
                if state.get("digest") != digest:
                    raise SystemExit("Unexpected deployment response. No activation.")
                if state["state"] == "verified" and state["offset"] == size:
                    return
                if state["state"] == "checking":
                    if checking_until is None:
                        report("Railway is checking the encrypted archive and SQLite databases...")
                        checking_until = time.monotonic() + 900
                    if time.monotonic() > checking_until:
                        raise SystemExit("Server verification pending. Check Railway before retrying.")
                    time.sleep(3)
                    state = None
                    continue
                offset = state["offset"]
                if state["state"] != "receiving" or not 0 <= offset < size:
                    raise SystemExit("Verification failed or volume locked. No activation.")
                percent = int(100 * offset / size)
                if percent // 5 != progress:
                    report(f"Uploading: {percent}%")
                    progress = percent // 5
                source.seek(offset)
                block = source.read(CHUNK)
                r = http.put(PATH, content=block, headers={**headers, "X-CVIT-Offset": str(offset)})
                r.raise_for_status()
                state = r.json()
                failures = 0
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in (
                        408, 409, 429, 500, 502, 503, 504):
                    raise
                failures += 1
                if failures > 8:
                    raise
                # An interrupted response may mean the chunk already landed.
                state = None
                time.sleep(min(failures * 2, 12))


def preflight(http):
    r = http.get(PATH)
    if r.status_code != 200 or r.json() != {"protocol": 1, "state": "ready"}:
        raise SystemExit("Destination is not empty or not ready. Nothing sent.")
    return int(r.headers["x-cvit-time"])


def publish(run, folder, project, volume):
    run("link", "--project", project, "--environment", "production",
        "--service", "cvit-crm", "--json", capture=True)
    origin = prepare(check_target(run, volume, project))
    with httpx.Client(base_url=origin, timeout=90, follow_redirects=False, trust_env=False) as http:
        preflight(http)
        report("Ready: " + origin + "/crm/")
        report("Stop the Windows server (Ctrl+C in its own terminal) and all writers.")
        report("START uploads company data, .env and certificates, then enables HTTPS login.")
        report("Verify staff passwords and authorization to move company data before continuing.")
        if input("Type START to continue: ").strip() != "START":
            raise SystemExit("Cancelled. No data sent.")
        port = json.loads((ROOT / MARKER).read_bytes())["port"]
        with socket.socket() as guard:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                guard.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                guard.bind(("0.0.0.0", port))
            except OSError:
                raise SystemExit("Local server is still running. Nothing sent.") from None
            report("Creating and verifying a fresh encrypted snapshot...")
            password, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            archive = backup(ROOT, folder, password)
            size = archive.stat().st_size
            if not 0 < size <= MAX_ARCHIVE:
                raise SystemExit("Archive size outside the 2 GiB transfer limit.")
            with archive.open("rb") as stream:
                checksum = hashlib.sha256()
                for block in iter(lambda: stream.read(1024**2), b""):
                    checksum.update(block)
            digest = checksum.hexdigest()
            if prepare(check_target(run, volume, project)) != origin:
                raise SystemExit("Railway destination changed. Nothing sent.")
            ticket = f"{digest}.{size}.{preflight(http)+7200}.{token}.{password}"
            report(f"Verified {size/1024**2:.1f} MiB. Waiting for a dedicated upload session...")
            run("variable", "set", VAR, "--stdin", secret=ticket.encode("ascii"))
            upload(http, archive, token, digest)
            report("VERIFIED ON RAILWAY. Keep the Windows server stopped.")
            settings = check_target(run, volume, project)
            if prepare(settings) != origin or settings.get(VAR) != ticket:
                raise SystemExit("Railway settings changed. Review before activation.")
            if "ADMIN_PASSWORD" not in settings:
                # Separate from the existing CRM staff accounts.
                run("variable", "set", "ADMIN_PASSWORD", "--stdin", "--skip-deploys",
                    secret=secrets.token_urlsafe(32).encode("ascii"))
            report("Starting CRM on Railway...")
            run("variable", "set", VAR + "=disabled", "CVIT_MODE=live", "CVIT_ENABLE_INTEGRATIONS=0")
            for _ in range(120):
                try:
                    r = http.get("/_health", timeout=10)
                    if r.status_code == 200 and r.headers.get("x-cvit-mode") == "live":
                        page = http.get("/crm/", timeout=15)
                        if page.status_code in (200, 302, 303, 307, 308):
                            report("LIVE " + origin + "/crm/")
                            return
                except httpx.TransportError:
                    pass
                time.sleep(4)
            raise SystemExit("Activation pending. Do not upload again. Check Railway deployment.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=UUID)
    parser.add_argument("volume", type=UUID)
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty() or not (ROOT / MARKER).is_file():
        parser.error("Use PowerShell on the primary Windows computer.")
    with tempfile.TemporaryDirectory(prefix="cvit-publish-") as tmp:
        folder = Path(tmp).resolve()
        publish(client(folder), folder, str(args.project), str(args.volume))


if __name__ == "__main__":
    try:
        main()
    except httpx.HTTPStatusError as exc:
        raise SystemExit(f"Railway HTTP {exc.response.status_code}. Check service status.") from None
    except (httpx.TransportError, ValueError, OSError) as exc:
        raise SystemExit("Stopped: " + type(exc).__name__ + ". Check before restarting Windows.") from None
