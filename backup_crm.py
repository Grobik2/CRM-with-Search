"""Encrypted, cold, single-company backups for the standard CVIT Compose project."""
from datetime import datetime, timezone
from getpass import getpass
import json
import os
from pathlib import Path
import re
import secrets
import subprocess

import deploy
from update_crm import ROOT, MOUNTS, Update, exclusive

ROLES = tuple(role for mounts in MOUNTS.values() for role in mounts)
MAGIC = b"CVIT-FULL-1\n"
BLOCK = 1024 * 1024
PG = "postgres:16-bookworm"


class Archive:
    """Authenticated frames. Each stream ends with an authenticated empty frame."""
    def __init__(self, file, password, *, create=False):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
        except ImportError:
            raise RuntimeError('Виконайте python -m pip install "cryptography>=41"') from None
        self.file = file
        self.index = 0
        if create:
            salt = secrets.token_bytes(16)
            file.write(MAGIC + salt)
        else:
            if file.read(len(MAGIC)) != MAGIC:
                raise ValueError("Невідомий формат копії.")
            salt = self.read(16)
        key = Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode("utf8"))
        self.cipher = AESGCM(key)

    def read(self, size):
        data = self.file.read(size)
        if len(data) != size:
            raise ValueError("Архів обірвано.")
        return data

    def nonce(self):
        self.index += 1
        return self.index.to_bytes(12, "big")

    def put(self, role, data):
        if len(data) > BLOCK:
            raise ValueError("Перевищено розмір блоку.")
        encrypted = self.cipher.encrypt(self.nonce(), data, MAGIC + role.encode())
        self.file.write(len(encrypted).to_bytes(4, "big") + encrypted)

    def get(self, role):
        from cryptography.exceptions import InvalidTag
        size = int.from_bytes(self.read(4), "big")
        if not 16 <= size <= BLOCK + 16:
            raise ValueError("Пошкоджений блок архіву.")
        try:
            return self.cipher.decrypt(self.nonce(), self.read(size), MAGIC + role.encode())
        except InvalidTag:
            raise ValueError("Неправильний пароль або пошкоджена копія.") from None

    def stream(self, role, output=None):
        count = 0
        while data := self.get(role):
            count += len(data)
            if output is not None:
                output.write(data)
        if not count:
            raise ValueError("Порожній том " + role)

    def end(self):
        if self.file.read(1):
            raise ValueError("Зайві дані після архіву.")


def metadata(archive):
    info = json.loads(archive.get("settings"))
    project = info["project"]
    if not re.fullmatch(r"cvit-[a-z0-9][a-z0-9_-]{0,48}-local", project):
        raise ValueError("Невідомий проєкт.")
    config = info["config"]
    keys = set()
    for line in config.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or key in keys or key not in {
            "CRM_COMPANY_ID", "CRM_COMPANY_NAME", "CRM_PORT", "CRM_ADMIN_LOGIN",
            "CRM_ADMIN_PASSWORD", "POSTGRES_PASSWORD", "CRM_LICENSE_PUBLIC_KEY",
            "CRM_MONITOR_BOT_TOKEN", "CRM_MONITOR_CHAT_ID"
        }:
            raise ValueError("Підтримується стандартна конфігурація майстра CVIT.")
        keys.add(key)
        if key == "CRM_COMPANY_ID" and project != "cvit-" + value + "-local":
            raise ValueError("ID компанії не збігається.")
        if key == "CRM_PORT" and (not value.isdecimal() or not 1024 <= int(value) <= 65535):
            raise ValueError("Некоректний порт.")
    if not keys.issuperset({"CRM_COMPANY_ID", "CRM_COMPANY_NAME", "CRM_PORT", "CRM_ADMIN_PASSWORD", "POSTGRES_PASSWORD"}):
        raise ValueError("Неповна конфігурація.")
    return info


def verify(file, password):
    file.seek(0)
    archive = Archive(file, password)
    info = metadata(archive)
    for role in ROLES:
        archive.stream(role)
    archive.end()
    return info


def transfer(archive, role, volume, image, *, restore=False):
    mount = "type=volume,src=" + volume + ",dst=/store,volume-nocopy"
    args = ["docker", "run", "--rm", "--network", "none", "--read-only", "--user", "0:0",
            "--mount", mount if restore else mount + ",readonly", "--entrypoint", "tar"]
    if restore:
        args += ["-i", image, "-C", "/store", "--numeric-owner", "-xzpf", "-"]
    else:
        args += [image, "-C", "/store", "--numeric-owner", "-czf", "-", "."]
    with subprocess.Popen(args, stdin=subprocess.PIPE if restore else None,
                          stdout=None if restore else subprocess.PIPE) as proc:
        if restore:
            with proc.stdin:
                archive.stream(role, proc.stdin)
        else:
            total = 0
            with proc.stdout:
                while data := proc.stdout.read(BLOCK):
                    total += len(data)
                    archive.put(role, data)
            if not total:
                raise RuntimeError("Не вдалося прочитати том " + role)
            archive.put(role, b"")
        if proc.wait():
            raise RuntimeError("Помилка перенесення тому " + role)


def platform(job):
    return job.get("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", PG)


def pg_minor(job):
    version = job.get("run", "--rm", "--network", "none", "--entrypoint", "postgres", PG, "--version")
    match = re.search(r"PostgreSQL\) 16\.(\d+)", version)
    if not match:
        raise RuntimeError("Потрібен PostgreSQL 16.")
    return int(match[1])


def snapshot(job, file, password):
    if job.pending.exists():
        raise RuntimeError("Спочатку завершіть відновлення після оновлення.")
    config, prefix = job.config()
    images = job.live(prefix)
    job.check()
    info = dict(project=job.name, config=config, platform=platform(job), images=images, pg_minor=pg_minor(job),
                created=datetime.now(timezone.utc).isoformat())
    archive = Archive(file, password, create=True)
    archive.put("settings", json.dumps(info).encode())
    file.flush()
    file.seek(0)
    metadata(Archive(file, password))
    file.seek(0, os.SEEK_END)
    print("Зупиняю CRM для узгодженого копіювання.", flush=True)
    try:
        job.stop()
        for service in MOUNTS:
            cid = job.get(*job.compose, "ps", "-aq", service)
            status = job.get("inspect", "--format", "{{.State.Status}}:{{.State.ExitCode}}", cid)
            if status != "exited:0" and not (service == "app" and status == "exited:143"):
                raise RuntimeError("Служба не завершилась штатно: " + service)
        volumes = set(job.get("volume", "ls", "-q", "--filter",
                              "label=com.docker.compose.project=" + job.name).splitlines())
        for role in ROLES:
            print("Копіювання", role, flush=True)
            name = prefix + "_" + role
            if name not in volumes or job.get("ps", "-q", "--filter", "volume=" + name):
                raise RuntimeError("Том відсутній або зайнятий: " + role)
            transfer(archive, role, name, images["app"])
    finally:
        print("Запускаю початкову CRM.", flush=True)
        job.docker(*job.compose, "start", "db")
        job.docker(*job.compose, "start", "app")
        job.ready(prefix, images["app"])


def backup(job, directory, password):
    directory = Path(directory).resolve(strict=True)
    if directory.is_relative_to(job.env.parent.resolve()):
        raise ValueError("Виберіть папку поза каталогом CRM.")
    if len(password) < 12:
        raise ValueError("Потрібно щонайменше 12 символів.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"{job.name}-{stamp}-{secrets.token_hex(5)}.cvit"
    partial = path.with_suffix(".cvit.partial")
    with exclusive(job.folder / "lock"):
        with os.fdopen(os.open(partial, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600), "w+b") as f:
            snapshot(job, f, password)
            f.flush()
            os.fsync(f.fileno())
        print("Перевіряю записану копію.", flush=True)
        with partial.open("rb") as f:
            verify(f, password)
        partial.rename(path)
    return path


def restore(file, password, *, confirm):
    info = verify(file, password)
    name = info["project"]
    config = info["config"]
    port = int(next(line[9:] for line in config.splitlines() if line.startswith("CRM_PORT=")))
    env = ROOT / (".env." + name)
    if (ROOT / ".cvit-updates" / name).exists():
        raise ValueError("Є журнал іншої інсталяції. Виберіть чисту папку.")
    deploy.preflight(name, port, env)
    if not confirm(name, info["created"], port):
        return
    # Refuse to replace an existing environment even after a slow confirmation.
    deploy.preflight(name, port, env)
    with os.fdopen(os.open(env, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf8") as out:
        out.write(config)
    job = Update(env)
    with exclusive(job.folder / "lock"):
        job.docker(*job.compose, "config", "--quiet")
        if not job.get("image", "ls", "-q", PG):
            job.docker("pull", PG)
        if platform(job) != info["platform"]:
            raise RuntimeError("Архітектура PostgreSQL відрізняється від вихідної.")
        if pg_minor(job) < info["pg_minor"]:
            raise RuntimeError("Потрібне оновлення образу PostgreSQL 16 на цільовому ПК.")
        job.docker(*job.compose, "build", "app")
        image = job.image(job.default)
        file.seek(0)
        archive = Archive(file, password)
        if metadata(archive) != info:
            raise ValueError("Архів змінився.")
        for role in ROLES:
            print("Відновлення", role, flush=True)
            volume = name + "_" + role
            if volume in job.get("volume", "ls", "-q").splitlines():
                raise RuntimeError("Том уже існує: " + role)
            job.docker("volume", "create", "--label", "com.docker.compose.project=" + name,
                       "--label", "com.docker.compose.volume=" + role, volume)
            transfer(archive, role, volume, image, restore=True)
        archive.end()
        job.docker(*job.compose, "run", "--rm", "--no-deps", "app", "python", "-c",
                   "from crm.instance import volumes; volumes()")
        job.docker(*job.compose, "up", "-d", "--no-build", "--pull", "never", "--no-recreate")
        job.ready(name, image)
        print(f"Відновлення перевірено. http://127.0.0.1:{port}/crm/")


def choose(directory):
    try:
        from tkinter import Tk, filedialog
    except ImportError:
        return input("Шлях > ").strip().strip('"')
    root = Tk()
    root.withdraw()
    try:
        if directory:
            return filedialog.askdirectory(title="Папка для копії на іншому диску", mustexist=True)
        return filedialog.askopenfilename(title="Виберіть резервну копію", filetypes=[("CVIT", "*.cvit")])
    finally:
        root.destroy()


def confirmation(name, date, port):
    print("Проєкт", name, "Копія UTC", date, "Порт", port)
    return input("Відновлюйте лише власну копію на чистому сервері. Введіть RESTORE > ") == "RESTORE"


def main():
    action = input("1 — створити копію, 2 — перевірити, 3 — відновити, Enter — вийти > ")
    if action not in ("1", "2", "3"):
        return
    if action == "1":
        files = sorted(ROOT.glob(".env.cvit-*-local"))
        if not files:
            raise ValueError("Не знайдено локальної інсталяції Compose.")
        for i, env in enumerate(files, 1):
            print(i, env.name)
        number = int(input("Номер інсталяції > ")) if len(files) > 1 else 1
        if not 1 <= number <= len(files):
            raise ValueError("Невідомий номер.")
        job = Update(files[number - 1])
        print("Завершіть роботу працівників. На час копіювання CRM зупиниться.")
        folder = choose(True)
        if not folder:
            return
        password = getpass("Новий пароль копії (12+ символів, збережіть окремо) > ")
        if password != getpass("Повторіть пароль > "):
            raise ValueError("Паролі не збігаються.")
        print("Перевірена копія", backup(job, folder, password))
    else:
        path = choose(False)
        if not path:
            return
        with open(path, "rb") as f:
            password = getpass("Пароль копії > ")
            if action == "2":
                info = verify(f, password)
                print("Цілісність підтверджено", info["project"], info["created"], info["platform"])
            else:
                restore(f, password, confirm=confirmation)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print("Операцію не завершено.", exc)
        print("Перевірте стан CRM. Не видаляйте томи. Див. етап 6.6 у COMMERCIAL.md.")
        raise SystemExit(1)
