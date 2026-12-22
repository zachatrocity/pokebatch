import os

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse

from app.main import app

origin = os.environ["POKEBATCH_VOICE_ORIGIN"]
owners = os.environ["OWNER_IPS"].split()
proxy = os.environ["CADDY_PEER"]


async def serve(scope, receive, send):
    if scope["type"] in {"http", "websocket"}:
        headers = Headers(scope=scope)
        forwarded = headers.getlist("x-forwarded-for")
        if (not scope.get("client") or scope["client"][0] != proxy or len(forwarded) != 1 or forwarded[0] not in owners
                or headers.get("x-forwarded-proto") != "https" or "https://" + headers.get("host", "") != origin
                or headers.get("origin", origin) != origin or headers.get("sec-fetch-site") in {"cross-site", "same-site"}
                or (scope.get("method") not in {"GET", "HEAD"} and not headers.get("origin"))):
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})
            return await PlainTextResponse("Forbidden", status_code=403)(scope, receive, send)
        scope = dict(scope, headers=list(scope["headers"]), scheme="https" if scope["type"] == "http" else "wss")
        MutableHeaders(scope=scope)["tailscale-user-login"] = os.environ["POKEBATCH_VOICE_USER"]
    await app(scope, receive, send)
