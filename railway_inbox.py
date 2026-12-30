"""One encrypted, owner-authorized import, only on an empty prepare-mode volume."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import time

from starlette.requests import Request, ClientDisconnect
from starlette.responses import JSONResponse, Response

PATH = "/_cvit_transfer"
CHUNK = 4 * 1024**2
RESERVE = 512 * 1024**2
MAX_ARCHIVE = 2 * 1024**3
NO_CACHE = {"Cache-Control": "no-store"}


def receipt(volume):
    from run_primary import MARKER
    try:
        return json.loads((volume / "live/app" / MARKER).read_bytes()).get("transfer_sha256")
    except (OSError, ValueError, AttributeError):
        return None


def available(volume):
    return not any(os.path.lexists(volume / name) for name in ("live", "transfer.cvit"))


def install(volume, stream, password, digest):
    # The stream is an anonymous file owned by this worker. No HTTP path,
    # filename or request body is ever interpreted as a command.
    from backup_primary import extract, MARKER
    with tempfile.TemporaryDirectory(dir=volume) as tmp:
        target = Path(tmp) / "checked"
        stream.seek(0)
        report = extract(stream, password, target)
        (target / "app/data").mkdir(exist_ok=True)
        marker = target / "app" / MARKER
        record = json.loads(marker.read_bytes())
        record.update(source=str(volume / "live/config"), transfer_sha256=digest)
        marker.write_text(json.dumps(record), encoding="utf8")
        if not available(volume):
            raise FileExistsError("Already initialized")
        target.rename(volume / "live")
    print("Verified primary backup. Created:", report["created"], flush=True)


class Inbox:
    def __init__(self, volume, host, ticket):
        self.volume = volume
        self.host = host
        self.token = ""
        self.offset = 0
        self.stream = None
        self.hash = hashlib.sha256()
        self.lock = asyncio.Lock()
        self.job = None
        self.last_write = time.monotonic()
        self.state = "ready" if available(volume) else "locked"
        if not ticket:
            return
        parts = ticket.split(".")
        if (len(parts) != 5 or not re.fullmatch(r"[a-f0-9]{64}", parts[0])
                or not all(re.fullmatch(r"[0-9]{1,10}", p) for p in parts[1:3])
                or not all(re.fullmatch(r"[A-Za-z0-9_-]{43}", p) for p in parts[3:])):
            return
        self.digest, size, until, token, self.password = parts
        self.size, self.until = int(size), int(until)
        if not (0 < self.size <= MAX_ARCHIVE and time.time() < self.until <= time.time() + 10800):
            return
        self.token = "Bearer " + token
        if self.state == "ready":
            self.state = "receiving"
        elif receipt(volume) == self.digest:
            self.state, self.offset = "verified", self.size

    async def finish(self):
        try:
            if not secrets.compare_digest(self.hash.hexdigest(), self.digest):
                raise ValueError("Checksum mismatch")
            await asyncio.to_thread(install, self.volume, self.stream, self.password, self.digest)
            self.state = "verified"
        except Exception as error:
            self.state = "failed"
            print("Transfer verification failed:", type(error).__name__, flush=True)
        finally:
            self.password = ""
            self.stream.close()

    def status(self):
        return JSONResponse(dict(state=self.state, offset=self.offset, digest=self.digest), headers=NO_CACHE)

    async def handle(self, request):
        headers = request.headers
        if (not self.host or headers.getlist("host") != [self.host]
                or headers.getlist("x-forwarded-proto") != ["https"]
                or "origin" in headers or request.scope.get("query_string")):
            return Response(status_code=403)
        if request.method == "GET" and "authorization" not in headers:
            active = self.state == "receiving" and time.monotonic() - self.last_write < 120
            ready = available(self.volume) and not (active or self.state == "checking")
            return JSONResponse({"protocol": 1, "state": "ready" if ready else "locked"},
                                headers={**NO_CACHE, "X-CVIT-Time": str(int(time.time()))})
        auth = headers.getlist("authorization")
        if (not self.token or time.time() >= self.until or len(auth) != 1
                or not secrets.compare_digest(auth[0].encode(), self.token.encode())):
            return Response(status_code=403)
        if request.method == "GET":
            return self.status()
        if request.method != "PUT":
            return Response(status_code=405)
        async with self.lock:
            if (self.state != "receiving" or not available(self.volume)
                    or headers.getlist("x-cvit-offset") != [str(self.offset)]):
                return Response(status_code=409)
            count = min(CHUNK, self.size - self.offset)
            if headers.getlist("content-length") != [str(count)] or "transfer-encoding" in headers:
                return Response(status_code=413)
            if self.stream is None:
                if shutil.disk_usage(self.volume).free < 2 * self.size + RESERVE:
                    return Response(status_code=507)
                self.stream = tempfile.TemporaryFile(dir=self.volume)
            data = bytearray()
            try:
                async with asyncio.timeout(90):
                    async for part in request.stream():
                        if len(data) + len(part) > count:
                            return Response(status_code=413)
                        data.extend(part)
            except (TimeoutError, ClientDisconnect):
                return Response(status_code=408)
            if len(data) != count:
                return Response(status_code=400)
            self.stream.seek(self.offset)
            self.stream.write(data)
            self.hash.update(data)
            self.offset += count
            self.last_write = time.monotonic()
            if self.offset == self.size:
                self.state = "checking"
                self.job = asyncio.create_task(self.finish())
            return self.status()

    async def __call__(self, scope, receive, send):
        response = await self.handle(Request(scope, receive))
        await response(scope, receive, send)
