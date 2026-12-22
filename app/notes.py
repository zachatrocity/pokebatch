import hashlib
import tempfile
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.access import owner_allowed
from app.db import BASE_DIR

# /data is served as static files. Keep the notebook outside that tree.
NOTES_FILE = BASE_DIR / "notes" / "collection.md"
_notes_lock = threading.Lock()


def _require_owner(request: Request):
    if not owner_allowed(request):
        raise HTTPException(403, "Open Notes on localhost or with the authorized Tailscale account.")


router = APIRouter(prefix="/api/notes", dependencies=[Depends(_require_owner)])


def _read() -> str:
    try:
        return NOTES_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _version(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _write(text: str):
    NOTES_FILE.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=NOTES_FILE.parent, mode="w", encoding="utf-8", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(text)
            f.close()
            tmp.replace(NOTES_FILE)
        finally:
            tmp.unlink(missing_ok=True)


class NoteSave(BaseModel):
    content: str
    version: str


@router.get("")
def load_notes():
    text = _read()
    return JSONResponse({"content": text, "version": _version(text)}, headers={"Cache-Control": "no-store"})


@router.put("")
def save_notes(note: NoteSave):
    with _notes_lock:
        current = _read()
        if current != note.content:
            revision = _version(current)
            if note.version != revision:
                return JSONResponse({"content": current, "version": revision}, status_code=409)
            _write(note.content)
        return {"version": _version(note.content)}


def read_notes(offset: int = 0) -> dict:
    """Bound the amount of Markdown returned in one voice tool result."""
    if not isinstance(offset, int) or offset < 0:
        raise ValueError("Offset must be a nonnegative integer.")
    text = _read()
    end = offset + 12000
    return {"markdown": text[offset:end], "next_offset": end if end < len(text) else None}


def edit_notes(before: str, after: str) -> dict:
    """Patch a unique literal passage, never a caller-supplied path or pattern."""
    if not isinstance(before, str) or not isinstance(after, str) or before == after:
        raise ValueError("Provide different Markdown text for the edit.")
    with _notes_lock:
        text = _read()
        if before:
            start = text.find(before)
            if start < 0 or start != text.rfind(before):
                raise ValueError("Passage missing or ambiguous. Read the latest notes and choose one unique passage.")
            updated = text[:start] + after + text[start + len(before):]
        else:
            separator = "\n" if text and not text.endswith("\n") else ""
            updated = text + separator + after
        if not updated.strip():
            raise ValueError("Clear the entire notebook manually in Notes.")
        _write(updated)
    return {"saved": True}
