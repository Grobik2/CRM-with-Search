"""Create an isolated local Docker Compose installation from a clean checkout."""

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
import time
import urllib.request


ROOT = Path(__file__).resolve().parent


def preflight(name, port, env):
    if (ROOT / ".cvit-primary.json").exists() or (ROOT / ".env").exists():
        raise ValueError("Виберіть чисту копію CRM без робочої конфігурації.")
    if env.exists() or env.is_symlink():
        raise ValueError("Ця інсталяція вже має конфігурацію. Виберіть інший ID.")
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            raise ValueError("Порт недоступний. Вкажіть інший порт.") from None

    def docker(*args):
        return subprocess.check_output(["docker", *args], timeout=25, text=True,
                                       stderr=subprocess.DEVNULL).strip()

    docker("compose", "version")
    if docker("info", "--format", "{{.OSType}}") != "linux":
        raise ValueError("У Docker Desktop виберіть режим Linux containers.")
    label = "label=com.docker.compose.project=" + name
    if (docker("ps", "-aq", "--filter", label)
            or docker("volume", "ls", "-q", "--filter", label)
            or set(docker("volume", "ls", "-q").splitlines()).intersection(
                f"{name}_{v}" for v in ("state", "prices", "logos", "portals", "postgres"))):
        raise ValueError("Проєкт або його томи вже існують у Docker. Виберіть інший ID.")


def main(argv=None, *, new_only=False, password=None, code="", progress=print):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--id", default="demo")
    parser.add_argument("--name", default="CVIT")
    parser.add_argument("--admin-login")
    parser.add_argument("--license-public-key", help="Issuer public key, 64 hex characters")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument(
        "--restore", type=Path, help="Local folder prepared in the CRM recovery tab"
    )
    args = parser.parse_args(argv)
    login = args.admin_login or "admin"
    if not re.fullmatch("[a-zA-Z0-9._-]{2,48}", login):
        parser.error("Invalid administrator login")
    if password is not None and (not 12 <= len(password) <= 128 or not password.isascii()
                                 or not password.isprintable() or any(c in password for c in "'\\ ")):
        parser.error("Invalid password")
    if new_only and (args.restore or (code and not args.license_public_key)):
        parser.error("Invalid setup options")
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
    root = ROOT
    suffix = secrets.token_hex(4) if args.restore else "local"
    name = f"cvit-{args.id}-{suffix}"
    env = root / (".env." + name)
    cmd = ["docker", "compose", "-f", str(root / "compose.yaml"), "--env-file", str(env), "-p", name]

    if new_only:
        progress("Перевірка Docker Desktop, порту й томів")
        preflight(name, args.port, env)

    def run(*parts, payload=None):
        return subprocess.run(
            [*cmd, *parts],
            cwd=root,
            input=payload,
            timeout=(1800 if parts[0] == "build" else 300) if new_only else None,
            stdout=subprocess.PIPE if payload is not None else None,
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
    if new_only or not env.exists():
        with os.fdopen(
            os.open(env, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
            "w",
            encoding="utf8",
        ) as f:
            if args.license_public_key:
                f.write(f"CRM_LICENSE_PUBLIC_KEY={args.license_public_key}\n")
            f.write(
                f"CRM_COMPANY_ID={args.id}\nCRM_COMPANY_NAME='{args.name.strip()}'\nCRM_PORT={args.port}\nCRM_ADMIN_LOGIN={login}\nCRM_ADMIN_PASSWORD='{password or secrets.token_urlsafe(24)}'\nPOSTGRES_PASSWORD={secrets.token_urlsafe(32)}\n"
            )
    else:
        options = dict(
            line.split("=", 1)
            for line in env.read_text(encoding="utf8").splitlines()
            if "=" in line
        )
        login = options.get("CRM_ADMIN_LOGIN", "admin")
        if (
            (args.admin_login and args.admin_login != login)
            or options.get("CRM_PORT") != str(args.port)
            or options.get("CRM_COMPANY_ID") != args.id
            or (args.license_public_key and options.get("CRM_LICENSE_PUBLIC_KEY") != args.license_public_key)
            or args.restore
        ):
            parser.error("Deployment settings already exist. Check " + env.name)
    print("Compose project:", name, "Configuration:", env.name, flush=True)
    progress("Перевірка конфігурації")
    run("config", "--quiet")
    progress("Збірка образу CRM")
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
    progress("Запуск PostgreSQL та CRM")
    run("up", "-d")
    progress("Перевірка баз і сервера")
    url = f"http://127.0.0.1:{args.port}/crm/"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(60):
        try:
            with opener.open(url + "api/company", timeout=2) as response:
                company = json.load(response).get("name")
        except (OSError, ValueError):
            company = None
        if company:
            break
        time.sleep(1)
    else:
        run("ps")
        sys.exit("Startup not confirmed. Inspect Compose logs for " + name)
    run("exec", "-T", "app", "python", "-m", "crm.check_install")
    if new_only:
        if company != args.name.strip():
            raise RuntimeError("Назва компанії не збігається. Перевірте інсталяцію.")
        progress("Перевірка адміністратора й ліцензії")
        result = run("exec", "-T", "app", "python", "-m", "crm.first_run",
                     payload=code.encode("utf8"))
        report = json.loads(result.stdout)
        return dict(report, url=url, config=env.name, login=login, project=name)
    print(url, "Use restored accounts." if args.restore else f"Login {login}, password in {env.name}")


if __name__ == "__main__":
    main()
