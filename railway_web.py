"""HTTPS edge checks used only by the Railway launcher."""
from collections import OrderedDict
from ipaddress import ip_address
from time import monotonic

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse


class Edge:
    def __init__(self, site, host, inbox=None):
        self.inbox = inbox
        self.site = site
        self.host = host
        self.buckets = OrderedDict()

    def limited(self, address):
        now = monotonic()
        start, count = self.buckets.pop(address, (now, 0))
        if now - start >= 60:
            start, count = now, 0
        self.buckets[address] = (start, count + 1)
        if len(self.buckets) > 4096:
            self.buckets.popitem(last=False)
        return count >= 12

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            if self.site is not None:
                return await self.site(scope, receive, send)
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
            await send({"type": "lifespan.shutdown.complete"})
            return
        ws = scope["type"] == "websocket"
        method = scope.get("method")
        path = scope["path"]
        if method == "GET" and path == "/_health":
            mode = "live" if self.site is not None else "closed"
            return await PlainTextResponse("ok", headers={"X-CVIT-Mode": mode, "Cache-Control": "no-store"})(scope, receive, send)
        if self.inbox is not None and self.site is None and not ws:
            from railway_inbox import PATH
            if path == PATH:
                return await self.inbox(scope, receive, send)
        headers = Headers(scope=scope)
        valid = (self.site is not None and headers.getlist("host") == [self.host]
                 and headers.getlist("x-forwarded-proto") == ["https"])
        if valid and (ws or method not in {"GET", "HEAD", "OPTIONS"}):
            valid = headers.getlist("origin") == ["https://" + self.host]
        if not valid:
            if ws:
                return await send({"type": "websocket.close", "code": 1008})
            code = 503 if self.site is None else 403
            return await PlainTextResponse("Unavailable", code)(scope, receive, send)
        if method == "POST" and path.rstrip("/") == "/crm/api/login":
            try:
                address = str(ip_address(headers.get("x-real-ip", "")))
            except ValueError:
                address = "unknown"
            if self.limited(address):
                return await PlainTextResponse("Too many attempts", 429,
                                               headers={"Retry-After": "60"})(scope, receive, send)

        async def secure_send(message):
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                out["Strict-Transport-Security"] = "max-age=31536000"
                out["X-Content-Type-Options"] = "nosniff"
                out["Referrer-Policy"] = "same-origin"
                out["X-Frame-Options"] = "SAMEORIGIN"
                if not path.startswith(("/static/", "/crm/static/")):
                    out["Cache-Control"] = "no-store"
            await send(message)

        await self.site(dict(scope, scheme="wss" if ws else "https"), receive, secure_send)
