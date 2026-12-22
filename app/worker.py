"""Private Codex worker. Bind only to the configured tailnet interface."""

import json
import os
import secrets

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, WebSocket
from fastapi.responses import Response
from starlette.requests import HTTPConnection

from app.vision import analyze_batch_image, deep_inspect_card
from app.voice import voice_session

worker = FastAPI(openapi_url=None)

if os.getenv("POKEBATCH_WORKER_URL"):
    raise RuntimeError("Unset POKEBATCH_WORKER_URL on the worker to prevent forwarding loops.")


def authorized(conn: HTTPConnection):
    token = os.getenv("POKEBATCH_WORKER_TOKEN")
    return bool(token and conn.client and conn.client.host == os.getenv("POKEBATCH_WORKER_PEER")
                and secrets.compare_digest(conn.headers.get("authorization", "").encode(), ("Bearer " + token).encode()))


@worker.middleware("http")
async def require_peer(request, call_next):
    if not authorized(request):
        return Response(status_code=403)
    return await call_next(request)


@worker.post("/scan")
@worker.post("/inspect")
async def scan(request: Request, front: bytes = File(), back: bytes | None = File(None),
               options: str = Form()):
    if not front or len(front) + len(back or b"") > 24 << 20:
        raise HTTPException(413)
    try:
        params = json.loads(options)
    except ValueError:
        raise HTTPException(422, "Invalid scan options") from None
    if not isinstance(params, dict) or (request.url.path == "/inspect" and not isinstance(params.get("card"), dict)):
        raise HTTPException(422, "Invalid scan options")
    async with httpx.AsyncClient() as client:
        if request.url.path == "/scan":
            return await analyze_batch_image(client, front, assume_real=params.get("assume_real") is True)
        return await deep_inspect_card(client, front, back, params["card"])


@worker.websocket("/voice")
async def voice(ws: WebSocket):
    if not authorized(ws):
        await ws.close(code=1008)
        return
    await voice_session(ws, remote_collection=True)
