"""Send a verified one-time SQLite snapshot to a prepared Railway volume."""
import argparse
import json
import os
from pathlib import Path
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
        # Railway 5.91 checks stdout as well as stdin before asking for an
        # encrypted SSH key's passphrase. Never redirect its SFTP commands.
        if args[:2] == ("volume", "files") and (capture or secret is not None):
            raise ValueError("Volume files commands require an interactive terminal")
        result = subprocess.run([command, *args], cwd=folder, input=secret,
                                stdout=subprocess.PIPE if capture or secret is not None else None,
                                stderr=subprocess.PIPE if secret is not None else None)
        if result.returncode:
            raise SystemExit("Railway CLI failed: " + " ".join(args[:3]))
        if capture:
            return result.stdout.decode("utf8")
    return run


def setup_ssh(run, home):
    directory = home / ".ssh"
    directory.mkdir(mode=0o700, exist_ok=True)
    key = directory / "id_ed25519_cvit_railway"
    public = key.with_suffix(".pub")
    if key.is_symlink() or public.is_symlink():
        raise SystemExit("Unexpected SSH key link. Existing files left untouched.")
    if not key.exists() and not public.exists():
        tool = shutil.which("ssh-keygen")
        if not tool and os.name == "nt":
            git = shutil.which("git.exe")
            if git:
                bundled = Path(git).resolve().parent.parent / "usr/bin/ssh-keygen.exe"
                if bundled.is_file():
                    tool = str(bundled)
        if not tool:
            raise SystemExit("Install Windows OpenSSH Client, then retry --setup-ssh.")
        print("Choose a passphrase for the new SSH key. Type it twice (hidden).", flush=True)
        subprocess.run([tool, "-t", "ed25519", "-C", "CVIT-Railway", "-f", str(key)], check=True)
    if not (key.is_file() and public.is_file()):
        raise SystemExit("Incomplete SSH key pair. No files overwritten.")
    print("Registering only the public .pub file on your Railway account.", flush=True)
    run("ssh", "keys", "add", "--key", str(public), "--name", "CVIT-Railway")


def check_target(run, volume, project):
    # Only API requests are captured. Do not log the service variable values.
    metadata = json.loads(run("volume", "list", "--json", capture=True))
    target = next((v for v in metadata["volumes"] if v["id"] == volume), None)
    if (metadata.get("environment") != "production" or not target
            or target.get("serviceName") != "cvit-crm" or target.get("mountPath") != "/vault"
            or target.get("isPendingDeletion") or target.get("deletedAt")):
        raise SystemExit("Expected the production cvit-crm volume at /vault.")
    settings = json.loads(run("variable", "list", "--json", capture=True))
    if (settings.get("CVIT_MODE") != "prepare" or "CVIT_TRANSFER_PASSWORD" in settings
            or settings.get("RAILWAY_PROJECT_ID", project) != project
            or settings.get("RAILWAY_VOLUME_ID", volume) != volume):
        raise SystemExit("Expected prepare mode with no pending transfer. Check Railway.")
    return settings


def send(run, folder, volume, project):
    run("link", "--project", project, "--environment", "production",
        "--service", "cvit-crm", "--json", capture=True)
    check_target(run, volume, project)
    print("Target:", project, "/ production / cvit-crm /", volume)
    print("Checking the volume. Enter your SSH key passphrase if prompted.", flush=True)
    run("volume", "files", "--volume", volume, "list", "/")
    print("\nContinue only if cvit.lock is listed and neither live nor transfer.cvit is present.")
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
        check_target(run, volume, project)
        # Default upload refuses to replace an existing transfer. An SSH error
        # must leave the existing password and service mode untouched.
        print("Uploading /transfer.cvit. Enter your SSH key passphrase again if prompted.", flush=True)
        run("volume", "files", "--volume", volume, "upload", archive.name, "/transfer.cvit")
        run("variable", "set", "CVIT_TRANSFER_PASSWORD", "--stdin", "--skip-deploys",
            secret=password.encode("ascii"))
        run("variable", "set", "CVIT_MODE=import")
        print("IMPORT REQUESTED. Keep the local server stopped. Check Railway logs before cutover.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup-ssh", action="store_true",
                        help="Create or reuse a dedicated local key and register its public half")
    parser.add_argument("project", type=UUID)
    parser.add_argument("volume", type=UUID)
    args = parser.parse_args()
    if not sys.stdin.isatty() or not sys.stdout.isatty() or not (ROOT / MARKER).is_file():
        parser.error("Run on the primary Windows computer in an interactive terminal.")
    with tempfile.TemporaryDirectory(prefix="cvit-transfer-") as temp:
        folder = Path(temp).resolve()
        run = client(folder)
        if args.setup_ssh:
            setup_ssh(run, Path.home())
        send(run, folder, str(args.volume), str(args.project))


if __name__ == "__main__":
    main()
