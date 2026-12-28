"""Send a verified one-time SQLite snapshot to a prepared Railway volume."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from uuid import UUID

import backup_primary
from run_primary import MARKER, ROOT


def client(folder):
    # npm on Windows supplies a .cmd shim. All arguments are literals, UUIDs
    # or our own generated filename. Only stdin carries the one-time password.
    command = shutil.which("railway.exe") or shutil.which("railway.cmd") or shutil.which("railway")
    if not command:
        raise SystemExit("Install Railway CLI first: npm.cmd install -g @railway/cli")
    for name in ("RAILWAY_TOKEN", "RAILWAY_API_TOKEN"):
        if os.getenv(name):
            raise SystemExit("Please use a clean terminal and interactive Railway login.")
    if subprocess.run([command, "whoami"], cwd=folder).returncode:
        subprocess.run([command, "login"], cwd=folder, check=True)

    def run(*args, secret=None, capture=False):
        result = subprocess.run([command, *args], cwd=folder, input=secret,
                                capture_output=capture or secret is not None)
        if result.returncode:
            if capture and secret is None:
                print(result.stderr.decode("utf8", "replace")[:500], file=sys.stderr)
            raise SystemExit("Railway CLI failed: " + " ".join(args[:3]))
        if capture:
            return result.stdout.decode("utf8")
    return run


def remote_ready(run, volume):
    info = run("volume", "files", "--volume", volume, "list", "/", "--json", capture=True)
    json.loads(info)
    if "cvit.lock" not in info or re.search(r'(?<![\w.-])(live|transfer\.cvit)(?![\w.-])', info):
        raise SystemExit("Expected a prepared volume without /live or /transfer.cvit. Nothing overwritten.")


def send(run, folder, volume, project):
    run("link", "--project", project, "--environment", "production",
        "--service", "cvit-crm", "--json", capture=True)
    remote_ready(run, volume)
    print("Target:", project, "/ production / cvit-crm /", volume)
    print("Stop local CRM and all writers. This sends company data, .env and supplier certificates.")
    if input("Type SEND to upload the encrypted snapshot and start private import: ").strip() != "SEND":
        raise SystemExit("Cancelled before upload.")
    marker = json.loads((ROOT / MARKER).read_bytes())
    with socket.socket() as guard:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            guard.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            guard.bind(("0.0.0.0", marker["port"]))
        except OSError:
            raise SystemExit("Local port is busy. Stop the CRM with Ctrl+C and retry.") from None
        password = secrets.token_urlsafe(32)
        print("Creating and verifying a temporary encrypted snapshot...", flush=True)
        archive = backup_primary.backup(ROOT, folder, password)
        print(f"Verified: {archive.stat().st_size / 1024**2:.1f} MiB", flush=True)
        remote_ready(run, volume)
        # No re-deployment until the upload finishes. Never overwrite any remote file.
        run("variable", "set", "CVIT_TRANSFER_PASSWORD", "--stdin", "--skip-deploys",
            secret=password.encode("ascii"))
        print("Uploading /transfer.cvit ...", flush=True)
        run("volume", "files", "--volume", volume, "upload", archive.name, "/transfer.cvit")
        run("variable", "set", "CVIT_MODE=import")
        print("IMPORT REQUESTED. Keep the local server stopped. Check Railway logs before cutover.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=UUID)
    parser.add_argument("volume", type=UUID)
    args = parser.parse_args()
    if not sys.stdin.isatty() or not (ROOT / MARKER).is_file():
        parser.error("Run on the primary Windows computer in an interactive terminal.")
    with tempfile.TemporaryDirectory(prefix="cvit-transfer-") as temp:
        folder = Path(temp).resolve()
        run = client(folder)
        send(run, folder, str(args.volume), str(args.project))


if __name__ == "__main__":
    main()
