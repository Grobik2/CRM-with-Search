"""Create an isolated local Docker Compose installation from a clean checkout."""

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", default="demo")
    parser.add_argument("--name", default="CVIT")
    parser.add_argument("--license-public-key", help="Issuer public key, 64 hex characters")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument(
        "--restore", type=Path, help="Local folder prepared in the CRM recovery tab"
    )
    args = parser.parse_args()
    if (
        not re.fullmatch("[a-z0-9][a-z0-9_-]{0,48}", args.id)
        or not 1024 <= args.port <= 65535
    ):
        parser.error("Invalid company ID or port")
    if not 1 <= len(args.name.strip()) <= 64 or any(
        ch in args.name for ch in "'\r\n\\"
    ):
        parser.error("Invalid company name")
    if args.license_public_key and not re.fullmatch("[a-fA-F0-9]{64}", args.license_public_key):
        parser.error("Invalid license public key")
    if not shutil.which("docker"):
        parser.error("Install Docker with Compose first")
    root = Path(__file__).resolve().parent
    suffix = secrets.token_hex(4) if args.restore else "local"
    name = f"cvit-{args.id}-{suffix}"
    env = root / (".env." + name)
    cmd = ["docker", "compose", "-f", str(root / "compose.yaml"), "--env-file", str(env), "-p", name]

    def run(*parts):
        subprocess.run(
            [*cmd, *parts],
            cwd=root,
            check=True,
            env={
                k: v
                for k, v in os.environ.items()
                if not k.upper().startswith(("CRM_", "COMPOSE_", "POSTGRES_", "CVIT_"))
            },
        )

    if args.restore:
        folder = args.restore.resolve(strict=True)
        manifest = json.loads((folder / "ready.json").read_text(encoding="utf8"))
        if manifest["company"] != args.id or not (folder / "crm.db").is_file():
            parser.error("Wrong company or incomplete restoration")
    if not env.exists():
        with os.fdopen(
            os.open(env, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
            "w",
            encoding="utf8",
        ) as f:
            if args.license_public_key:
                f.write(f"CRM_LICENSE_PUBLIC_KEY={args.license_public_key}\n")
            f.write(
                f"CRM_COMPANY_ID={args.id}\nCRM_COMPANY_NAME='{args.name.strip()}'\nCRM_PORT={args.port}\nCRM_ADMIN_PASSWORD={secrets.token_urlsafe(24)}\nPOSTGRES_PASSWORD={secrets.token_urlsafe(32)}\n"
            )
    else:
        options = dict(
            line.split("=", 1)
            for line in env.read_text(encoding="utf8").splitlines()
            if "=" in line
        )
        if (
            options.get("CRM_PORT") != str(args.port)
            or options.get("CRM_COMPANY_ID") != args.id
            or (args.license_public_key and options.get("CRM_LICENSE_PUBLIC_KEY") != args.license_public_key)
            or args.restore
        ):
            parser.error("Deployment settings already exist. Check " + env.name)
    print("Compose project:", name, "Configuration:", env.name, flush=True)
    run("config", "--quiet")
    run("build", "app")
    if args.restore:
        run(
            "run",
            "--rm",
            "--no-deps",
            "-v",
            str(folder) + ":/restore:ro",
            "app",
            "python",
            "-m",
            "crm.instance",
            "--restore",
        )
    else:
        # Check before replacing a running application with a new image.
        run("run", "--rm", "--no-deps", "app", "python", "-m", "crm.instance", "--prepare")
    run("up", "-d")
    url = f"http://127.0.0.1:{args.port}/crm/"
    for _ in range(60):
        try:
            with urllib.request.urlopen(url + "api/company", timeout=2) as r:
                if json.load(r).get("name"):
                    run("exec","-T","app","python","-m","crm.check_install")
                    print(
                        url,
                        (
                            "Use restored accounts."
                            if args.restore
                            else "Login admin, password in " + env.name
                        ),
                    )
                    return
        except (OSError, ValueError):
            time.sleep(1)
    run("ps")
    sys.exit("Startup not confirmed. Inspect Compose logs for " + name)


if __name__ == "__main__":
    main()
