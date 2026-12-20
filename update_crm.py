"""Offline release switch for one existing CVIT Compose installation."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
import sys
import urllib.request

ROOT = Path(__file__).resolve().parent
MOUNTS = {"app": {"state": "/app/state", "portals": "/app/data", "prices": "/app/prices",
                  "logos": "/app/static/kp_logos"}, "db": {"postgres": "/var/lib/postgresql/data"}}
PREFIX = "CVIT_VOLUME_PREFIX="


def write(path, data):
    temp = path.with_name(path.name + ".tmp-" + secrets.token_hex(6))
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


@contextmanager
def exclusive(path):
    with path.open("a+b") as f:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Update:
    def __init__(self, env):
        self.env = env
        self.name = env.name.removeprefix(".env.")
        if (not re.fullmatch(r"cvit-[a-z0-9][a-z0-9_-]{0,48}-local", self.name)
                or env.is_symlink() or not env.is_file()):
            raise ValueError("Потрібна конфігурація локальної інсталяції CVIT.")
        self.folder = env.parent / ".cvit-updates" / self.name
        self.folder.mkdir(parents=True, exist_ok=True)
        self.pending = self.folder / "pending.json"
        self.previous = self.folder / "previous.json"
        self.compose = ("compose", "-f", str(env.parent / "compose.yaml"),
                        "--env-file", str(env), "-p", self.name)
        self.default = self.name + "-app:latest"

    def docker(self, *args, capture=False):
        result = subprocess.run(["docker", *args], cwd=self.env.parent, check=True,
                                stdout=subprocess.PIPE if capture else None,
                                env={k: v for k, v in os.environ.items() if not k.upper().startswith(
                                    ("CRM_", "COMPOSE_", "POSTGRES_", "CVIT_"))})
        if capture:
            return result.stdout.decode("utf8").strip()

    def get(self, *args):
        return self.docker(*args, capture=True)

    def config(self):
        lines = self.env.read_text(encoding="utf8").splitlines()
        values = [s[len(PREFIX):] for s in lines if s.startswith(PREFIX)]
        base = "\n".join(s for s in lines if not s.startswith(PREFIX)) + "\n"
        prefix = values[0] if values else self.name
        if len(values) > 1 or not self.valid(prefix):
            raise ValueError("Невідомий комплект томів.")
        return base, prefix

    def valid(self, prefix):
        return re.fullmatch(re.escape(self.name) + r"(-r[0-9a-f]{16})?", prefix)

    def image(self, tag):
        return self.get("image", "inspect", "--format", "{{.Id}}", tag)

    def live(self, prefix):
        model = json.loads(self.get(*self.compose, "config", "--format", "json"))
        if (model["name"] != self.name or model["services"]["app"]["environment"]["CVIT_INSTANCE"] != self.name
                or model["services"]["db"]["image"] != "postgres:16-bookworm"
                or "image" in model["services"]["app"]):
            raise RuntimeError("Очікується стандартний проєкт CVIT Compose.")
        images = {}
        for service, mounts in MOUNTS.items():
            cid = self.get(*self.compose, "ps", "-q", service)
            if not re.fullmatch("[a-f0-9]{12,64}", cid):
                raise RuntimeError("Очікується одна запущена служба " + service)
            container, = json.loads(self.get("inspect", cid))
            labels = container["Config"]["Labels"]
            if (labels.get("com.docker.compose.project") != self.name
                    or labels.get("com.docker.compose.service") != service):
                raise RuntimeError("Невідомий контейнер.")
            spec = model["services"][service]
            env = dict(row.split("=", 1) for row in container["Config"]["Env"] if "=" in row)
            if not container["State"]["Running"] or any(
                    env.get(k, "" if k in {"CRM_MONITOR_BOT_TOKEN", "CRM_MONITOR_CHAT_ID"} else None) != v
                    for k, v in spec["environment"].items()):
                raise RuntimeError("Конфігурація не збігається із запущеною CRM.")
            expected = {dest: prefix + "_" + role for role, dest in mounts.items()}
            if ({m["Destination"]: m.get("Name") for m in container["Mounts"]} != expected
                    or any(model["volumes"][r]["name"] != prefix + "_" + r for r in mounts)):
                raise RuntimeError("Томи не відповідають інсталяції.")
            if service == "app":
                bindings = container["NetworkSettings"]["Ports"].get("8000/tcp")
            images[service] = container["Image"]
        if images["db"] != self.image("postgres:16-bookworm"):
            raise RuntimeError("Версія образу PostgreSQL змінилась. Потрібне окреме обслуговування.")
        port, = model["services"]["app"]["ports"]
        if port.get("host_ip") != "127.0.0.1" or port["target"] != 8000:
            raise RuntimeError("Очікується локальний порт CRM.")
        self.url = "http://127.0.0.1:" + str(int(port["published"])) + "/crm/api/company"
        if bindings != [{"HostIp": "127.0.0.1", "HostPort": str(port["published"])}]:
            raise RuntimeError("Порт CRM не збігається з конфігурацією.")
        return images

    def probe(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(self.url, timeout=5) as response:
            if not json.load(response).get("name"):
                raise RuntimeError("Сервер не повернув назву компанії.")

    def check(self):
        self.probe()
        self.docker(*self.compose, "exec", "-T", "app", "python", "-m", "crm.check_install")

    def clone(self, source, target, image):
        existing = set(self.get("volume", "ls", "-q").splitlines())
        for mounts in MOUNTS.values():
            for role in mounts:
                src, dst = (p + "_" + role for p in (source, target))
                if src not in existing or dst in existing or self.get("ps", "-q", "--filter", "volume=" + src):
                    raise RuntimeError("Неможливо безпечно скопіювати том " + role)
                print("Копіювання", role, flush=True)
                self.docker("volume", "create", "--label", "com.docker.compose.project=" + self.name,
                            "--label", "com.docker.compose.volume=" + role, dst)
                self.docker("run", "--rm", "--network", "none", "--user", "0:0",
                            "--mount", "type=volume,src=" + src + ",dst=/source,readonly,volume-nocopy",
                            "--mount", "type=volume,src=" + dst + ",dst=/copy,volume-nocopy",
                            "--entrypoint", "cp", image, "-a", "/source/.", "/copy/")

    def validate(self, record, base):
        if (record["config"] != hashlib.sha256(base.encode()).hexdigest()
                or not self.valid(record["prefix"]) or not self.valid(record["target"])
                or self.image(record["tag"]) != record["app"]
                or self.image("postgres:16-bookworm") != record["db"]):
            raise RuntimeError("Змінилися параметри або образи. Автоматичний відкат заблоковано.")
        volumes = set(self.get("volume", "ls", "-q", "--filter",
                               "label=com.docker.compose.project=" + self.name).splitlines())
        if any(record["prefix"] + "_" + role not in volumes for m in MOUNTS.values() for role in m):
            raise RuntimeError("Неповний комплект томів для відкату.")

    def stop(self):
        for service in ("app", "db"):
            self.docker(*self.compose, "stop", "-t", "120", service)

    def start(self, base, prefix, image):
        self.docker("tag", image, self.default)
        write(self.env, (base + PREFIX + prefix + "\n").encode())
        self.docker(*self.compose, "up", "-d", "--no-build", "--pull", "never", "--force-recreate")
        self.ready(prefix, image)

    def ready(self, prefix, image):
        for attempt in range(30):
            try:
                self.get(*self.compose, "exec", "-T", "app", "python", "-c",
                         "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/crm/api/company', timeout=3)")
                break
            except subprocess.CalledProcessError:
                if attempt == 29:
                    raise
                time.sleep(2)
        if self.live(prefix)["app"] != image:
            raise RuntimeError("Запущено інший образ CRM.")
        self.check()

    def recover(self):
        record = json.loads(self.pending.read_bytes())
        base, active = self.config()
        if active not in (record["prefix"], record["target"]):
            raise RuntimeError("Інсталяція змінилася.")
        self.validate(record, base)
        self.stop()
        self.start(base, record["prefix"], record["app"])
        self.pending.unlink()

    def switch(self, rollback=False, *, recovery=False):
        with exclusive(self.folder / "lock"):
            if self.pending.exists():
                if not recovery:
                    raise RuntimeError("Незавершена операція. Виберіть відновлення.")
                return self.recover()
            if recovery:
                raise RuntimeError("Операцію вже завершено.")
            base, active = self.config()
            old = self.live(active)
            self.check()
            release = self.name + "-r" + secrets.token_hex(8)
            if rollback:
                prior = json.loads(self.previous.read_bytes())
                self.validate(prior, base)
                if prior["target"] != active or prior["next_image"] != old["app"]:
                    raise RuntimeError("Поточна версія не відповідає точці відкату.")
                target, image = prior["prefix"], prior["app"]
            else:
                print("Збірка з локальних файлів релізу. CRM ще працює.", flush=True)
                self.docker("build", "-t", release + ":new", ".")
                target, image = release, self.image(release + ":new")
            if self.live(active) != old or self.config() != (base, active):
                raise RuntimeError("Інсталяція змінилася під час підготовки.")
            tag = release + ":saved"
            self.docker("tag", old["app"], tag)
            record = dict(old, config=hashlib.sha256(base.encode()).hexdigest(),
                          prefix=active, tag=tag, target=target, next_image=image)
            self.validate(record, base)
            write(self.folder / (release + ".json"), json.dumps(record).encode())
            write(self.pending, json.dumps(record).encode())
            try:
                self.stop()
                if not rollback:
                    db = self.get(*self.compose, "ps", "-aq", "db")
                    if self.get("inspect", "--format", "{{.State.Status}}:{{.State.ExitCode}}", db) != "exited:0":
                        raise RuntimeError("PostgreSQL не завершив роботу штатно.")
                    self.clone(active, target, old["app"])
                self.start(base, target, image)
                os.replace(self.pending, self.previous)
            except (Exception, KeyboardInterrupt):
                print("Перемикання не завершено. Відновлюю попередню CRM.", flush=True)
                self.recover()
                print("Попередня CRM пройшла перевірку.", flush=True)
                raise


def choose(files):
    import tkinter as tk
    from tkinter import ttk, messagebox

    root = tk.Tk()
    root.title("CVIT CRM  ·  Керування версіями")
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=24)
    panel.pack()
    ttk.Label(panel, text="Оновлення CRM", font=("Segoe UI", 17, "bold")).pack(anchor="w")
    ttk.Label(panel, text="Інсталяція на цьому ПК").pack(anchor="w", pady=(16, 4))
    box = ttk.Combobox(panel, values=[p.name for p in files], state="readonly", width=54)
    box.current(0)
    box.pack(fill="x")
    status = tk.StringVar()
    ttk.Label(panel, textvariable=status, wraplength=400, justify="left").pack(anchor="w", pady=16)
    result = []

    def select(rollback):
        job = Update(files[box.current()])
        recovery = job.pending.exists()
        if recovery and not rollback:
            return
        if rollback and not messagebox.askyesno("Повернення версії",
                "Повернути дані до стану перед перемиканням? Пізніші записи не з’являться у відновленій CRM."):
            return
        result.append((job, rollback, recovery))
        root.destroy()

    update = ttk.Button(panel, text="Оновити CRM", command=lambda: select(False))
    update.pack(side="left", expand=True, fill="x", padx=(0, 6))
    back = ttk.Button(panel, command=lambda: select(True))
    back.pack(side="right", expand=True, fill="x")

    def refresh(*_):
        job = Update(files[box.current()])
        pending = job.pending.exists()
        status.set("Перервано перемикання. Відновіть попередню CRM." if pending else
                   "Джерело — файли релізу в цій папці. Завершіть роботу всіх користувачів. "
                   "Під час копіювання даних CRM буде недоступна. Залиште консоль відкритою.")
        update.configure(state="disabled" if pending else "normal")
        back.configure(text="Відновити" if pending else "Відкотити версію",
                       state="normal" if pending or job.previous.exists() else "disabled")

    box.bind("<<ComboboxSelected>>", refresh)
    refresh()
    root.mainloop()
    return result


def main():
    files = sorted(ROOT.glob(".env.cvit-*-local"))
    if not files:
        raise ValueError("Не знайдено конфігурацію локального проєкту Compose.")
    if "--window" in sys.argv:
        try:
            selection = choose(files)
        except ImportError:
            print("Tk недоступний. Використайте меню консолі.")
        else:
            for job, rollback, recovery in selection:
                job.switch(rollback, recovery=recovery)
                print("Готово. CRM перевірено.")
            return
    for n, path in enumerate(files, 1):
        print(n, path.name)
    index = int(input("Номер інсталяції > ")) if len(files) > 1 else 1
    if not 1 <= index <= len(files):
        raise ValueError("Невідомий номер.")
    job = Update(files[index - 1])
    print("На час операції припиніть роботу всіх користувачів. Дочекайтеся перевірки.")
    recovery = job.pending.exists()
    if recovery:
        action = input("Перервано перемикання. Введіть RESTORE для повернення до стану перед ним > ")
        if action != "RESTORE":
            return
        rollback = True
    else:
        action = input("1 — оновити з цієї папки, 2 — відкотити, Enter — вийти > ")
        if action not in ("1", "2"):
            return
        rollback = action == "2"
        if rollback and input("Нові записи залишаться лише в окремому комплекті томів. Введіть ROLLBACK > ") != "ROLLBACK":
            return
    job.switch(rollback, recovery=recovery)
    print("Готово. CRM перевірено.")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print("Операцію не завершено.", exc)
        raise SystemExit(1)
