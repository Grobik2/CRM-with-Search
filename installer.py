"""Local setup wizard for a new CVIT installation. Requires only the standard library."""
import json
import re
import secrets
import shutil
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import deploy


def install(data, progress):
    name, company, port, login, password, public, code = (
        data.get(k, "") for k in ("name", "company", "port", "login", "password", "public", "code"))
    if not all(isinstance(v, str) for v in (name, company, port, login, password, public, code)):
        raise ValueError("Перевірте формат полів.")
    name, company, login, public, code = (v.strip() for v in (name, company, login, public, code))
    if not 1 <= len(name) <= 64 or not name.isprintable() or any(ch in name for ch in "'\\"):
        raise ValueError("Перевірте назву. Використайте типографічний апостроф ’.")
    if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,48}", company):
        raise ValueError("ID має починатися з малої латинської літери або цифри.")
    if not re.fullmatch("[0-9]{4,5}", port) or not 1024 <= int(port) <= 65535:
        raise ValueError("Порт має бути в межах 1024–65535.")
    if not re.fullmatch("[a-zA-Z0-9._-]{2,48}", login):
        raise ValueError("Логін має містити 2–48 символів латиниці, цифр, крапок, дефісів чи підкреслень.")
    if not 12 <= len(password) <= 128 or not password.isascii() or not password.isprintable() or any(
            c in password for c in "'\\ "):
        raise ValueError("Перевірте пароль. Використайте від 12 до 128 символів без пробілів, апострофа чи зворотної скісної риски.")
    if public and not re.fullmatch("[0-9a-fA-F]{64}", public):
        raise ValueError("Відкритий ключ має містити 64 шістнадцяткові символи.")
    if code and (not public or len(code) > 4096 or not re.fullmatch(r"[0-9a-fA-F]+\.[0-9a-fA-F]{128}", code)):
        raise ValueError("Для активації введіть відкритий ключ та повний код ліцензії.")
    if not shutil.which("docker"):
        raise ValueError("Установіть і запустіть Docker Desktop, потім повторіть спробу.")
    args = ["--id=" + company, "--name=" + name, "--port=" + port, "--admin-login=" + login]
    if public:
        args.append("--license-public-key=" + public)
    return deploy.main(args, new_only=True, password=password, code=code, progress=progress)


class Wizard(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.path = "/" + secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.state = {"phase": "idle"}
        self.last = time.monotonic()

    def update(self, message):
        self.state = dict(phase="busy", message=message)

    def run_install(self, data):
        try:
            result = install(data, self.update)
        except ValueError as exc:
            self.state = dict(phase="error", message=str(exc))
        except (OSError, SystemExit, RuntimeError, subprocess.SubprocessError):
            step = self.state.get("message", "")
            self.state = dict(phase="error", message=(
                f"Етап «{step}» не завершено. Перевірте Docker Desktop і журнал у вікні запуску. "
                "Якщо конфігурацію вже створено, скористайтеся інструкцією відновлення в COMMERCIAL.md."))
        else:
            self.state = dict(phase="done", **result)
        finally:
            data.clear()
            self.last = time.monotonic()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, data):
        html = isinstance(data, bytes)
        body = data if html else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; "
                         "script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def valid(self, suffix=""):
        return (self.headers.get("Host") == self.server.origin[7:]
                and self.path == self.server.path + suffix)

    def do_GET(self):
        if self.valid():
            self.server.last = time.monotonic()
            return self.reply(200, (deploy.ROOT / "installer/index.html").read_bytes())
        if self.valid("/status"):
            self.server.last = time.monotonic()
            return self.reply(200, self.server.state)
        self.reply(404, {})

    def do_POST(self):
        if (not self.valid("/install") or self.headers.get("Origin") != self.server.origin
                or self.headers.get_content_type() != "application/json"):
            return self.reply(403, {})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self.reply(400, {})
        with self.server.lock:
            if self.server.state["phase"] in ("busy", "done"):
                return self.reply(409, self.server.state)
            self.server.update("Перевірка параметрів")
            threading.Thread(target=self.server.run_install, args=(data,), daemon=False).start()
        self.reply(202, self.server.state)


def main():
    with Wizard() as server:
        url = server.origin + server.path
        print("Відкрийте майстер на цьому ПК", url, flush=True)
        print("Не закривайте це вікно до завершення встановлення.", flush=True)
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        server.timeout = 1
        while server.state["phase"] == "busy" or time.monotonic() - server.last < (
                90 if server.state["phase"] == "done" else 1200):
            server.handle_request()


if __name__ == "__main__":
    main()
