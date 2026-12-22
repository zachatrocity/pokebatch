"""Home-lab client for the private PokéBatch worker."""

import asyncio
import json
import os
import sqlite3

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from app.voice import TOOLS, VoiceError, _latest_batch


def _headers():
    token = os.getenv("POKEBATCH_WORKER_TOKEN")
    if not token:
        raise RuntimeError("Missing PokéBatch worker token")
    return {"Authorization": "Bearer " + token}


async def analyze(operation, front, back=None, **options):
    files = {"front": ("front.jpg", front, "image/jpeg")}
    if back:
        files["back"] = ("back.jpg", back, "image/jpeg")
    url = os.environ["POKEBATCH_WORKER_URL"].rstrip("/") + "/" + operation
    async with httpx.AsyncClient(timeout=135, trust_env=False) as client:
        response = await client.post(url, headers=_headers(), files=files, data={"options": json.dumps(options)})
        if response.status_code != 200:
            raise RuntimeError("Scan worker failed. Check the worker and its Codex login.")
        return response.json()


async def _from_worker(worker, browser):
    async for message in worker:
        request = json.loads(message)
        if request["type"] != "collection":
            await browser.send_text(message)
            continue
        name = request["name"]
        reply = {"type": "scanner_result", "id": request["id"]}
        try:
            tool = _latest_batch if name == "latest" else TOOLS[name]
            result = await asyncio.to_thread(tool, **request["arguments"])
            reply.update(ok=True, result=result)
        except (KeyError, TypeError, ValueError, OverflowError, OSError, sqlite3.Error):
            reply.update(ok=False, result="Collection request failed. Check the catalog or notes.")
        await worker.send(json.dumps(reply))


async def _from_browser(browser, worker):
    while True:
        await worker.send(await browser.receive_text())


async def relay(browser, offer):
    url = os.environ["POKEBATCH_WORKER_URL"].rstrip("/").replace("http", "ws", 1)
    try:
        async with connect(url + "/voice", additional_headers=_headers(), max_size=16 << 20) as worker:
            await worker.send(offer)
            tasks = [asyncio.create_task(_from_worker(worker, browser)),
                     asyncio.create_task(_from_browser(browser, worker))]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    await task
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except (WebSocketException, OSError) as exc:
        raise VoiceError("Could not reach the Live Chat worker.") from exc
