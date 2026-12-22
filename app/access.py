import os
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection


def owner_allowed(conn: HTTPConnection) -> bool:
    """Allow same-origin loopback and the configured Tailscale Serve owner only."""
    host = conn.headers.get("host", "")
    origin = conn.headers.get("origin")
    # Same-origin GETs normally omit Origin. Writes and WebSockets must include it.
    if origin is None and conn.scope.get("method") == "GET":
        if conn.headers.get("sec-fetch-site", "same-origin") != "same-origin":
            return False
        origin = f"{conn.url.scheme}://{host}"
    if origin == "http://" + host and urlsplit(origin).hostname in ("localhost", "127.0.0.1", "::1"):
        return conn.client is not None and conn.client.host in ("127.0.0.1", "::1") and not conn.headers.get("x-forwarded-for")
    # Tailscale Serve authenticates and overwrites this header. Keep uvicorn on loopback.
    owner = os.getenv("POKEBATCH_VOICE_USER")
    return bool(owner and origin == "https://" + host and origin == os.getenv("POKEBATCH_VOICE_ORIGIN")
                and conn.headers.get("tailscale-user-login") == owner)
