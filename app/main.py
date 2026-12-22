import asyncio
import csv
import io
import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel, Field, PositiveInt

from app.db import BASE_DIR, DATA_DIR, get_conn, get_stats, init_db, row_to_card, utc_now
from app.insights import session_insights
from app.notes import router as notes_router
from app.skanit import build_skanit_export
from app.tcg_api import lookup_and_verify_batch, search_cards_manual
from app.vision import analyze_batch_image, deep_inspect_card
from app.voice import router as voice_router

load_dotenv(BASE_DIR / ".env")
init_db()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=30, max_keepalive_connections=15),
        timeout=httpx.Timeout(15.0),
    )
    try:
        yield
    finally:
        await app.state.http_client.aclose()


app = FastAPI(title="PokéBatch", version="2.0.0-alpha.2", lifespan=lifespan)
app.include_router(voice_router)
app.include_router(notes_router)

app.mount("/data", StaticFiles(directory=str(DATA_DIR)), name="data")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


def _normalize_jpeg(raw_bytes: bytes, max_dim: int = 2048, quality: int = 88) -> tuple[bytes, Image.Image]:
    img = Image.open(io.BytesIO(raw_bytes))
    img = ImageOps.exif_transpose(img).convert("RGB")
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), img


def _crop_card(img: Image.Image, bbox: list[int], out_path: Path) -> str:
    w, h = img.size
    if not isinstance(bbox, list) or len(bbox) != 4:
        return ""
    ymin, xmin, ymax, xmax = [max(0, min(1000, int(v))) for v in bbox]
    if ymax <= ymin or xmax <= xmin:
        return ""
    pad_y = int((ymax - ymin) * 0.04)
    pad_x = int((xmax - xmin) * 0.04)
    left = max(0, int((xmin - pad_x) / 1000 * w))
    top = max(0, int((ymin - pad_y) / 1000 * h))
    right = min(w, int((xmax + pad_x) / 1000 * w))
    bottom = min(h, int((ymax + pad_y) / 1000 * h))
    if (right - left) < 20 or (bottom - top) < 20:
        return ""
    crop = img.crop((left, top, right, bottom))
    crop.thumbnail((640, 900), Image.Resampling.LANCZOS)
    crop.save(out_path, format="JPEG", quality=88, optimize=True)
    return f"/data/crops/{out_path.name}"


def _merge_fake_risk(ai_risk: str, db_escalate: str | None) -> str:
    rank = {"authentic": 0, "check_closely": 1, "suspect_fake": 2}
    r1 = rank.get(ai_risk, 1)
    r2 = rank.get(db_escalate or "authentic", 0)
    inv = {0: "authentic", 1: "check_closely", 2: "suspect_fake"}
    return inv[max(r1, r2)]


@app.get("/")
async def index():
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/api/health")
async def health():
    with get_conn() as conn:
        stats = get_stats(conn)
    return {"ok": True, "stats": stats}


@app.post("/api/scan-batch")
async def scan_batch(image: UploadFile = File(...), assume_real: bool = Form(False)):
    raw = await image.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty image upload")

    try:
        jpeg_bytes, pil_img = await asyncio.to_thread(_normalize_jpeg, raw, 2048, 88)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid image: {e}")

    batch_uid = uuid.uuid4().hex[:12]
    batch_file = DATA_DIR / "batches" / f"batch_{batch_uid}.jpg"
    await asyncio.to_thread(batch_file.write_bytes, jpeg_bytes)
    batch_web_path = f"/data/batches/{batch_file.name}"

    client: httpx.AsyncClient = app.state.http_client
    try:
        ai_result = await analyze_batch_image(client, jpeg_bytes, assume_real=assume_real)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Vision analysis failed: {e}")

    detected = ai_result.get("cards") or []
    if not detected:
        return {
            "batch_id": None,
            "image_path": batch_web_path,
            "cards": [],
            "card_count": 0,
            "total_value": 0.0,
            "flagged_count": 0,
            "spoken_summary": "No cards detected in frame. Adjust lighting or layout and try again.",
            "frame_notes": ai_result.get("frame_notes", ""),
        }

    # Crop cards on a worker thread in parallel with official TCG DB + pricing lookup!
    crop_specs = [
        (idx, c.get("bbox") or [], DATA_DIR / "crops" / f"b_{batch_uid}_{idx}_{uuid.uuid4().hex[:6]}.jpg")
        for idx, c in enumerate(detected)
    ]

    def _crop_all() -> list[str]:
        return [_crop_card(pil_img, bbox, out_path) for _, bbox, out_path in crop_specs]

    verifications, crop_paths = await asyncio.gather(
        lookup_and_verify_batch(client, detected),
        asyncio.to_thread(_crop_all),
    )

    now = utc_now()
    saved_cards: list[dict[str, Any]] = []
    total_value = 0.0
    flagged_count = 0
    suspect_slots: list[str] = []
    low_conf_slots: list[str] = []

    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO batches (created_at, image_path, raw_ai_json) VALUES (?, ?, ?)",
            (now, batch_web_path, json.dumps(ai_result)),
        )
        batch_id = cur.lastrowid

        for idx, (c, ver, crop_web_path) in enumerate(zip(detected, verifications, crop_paths)):

            best = ver.get("best") or {}
            if assume_real:
                merged_risk = "assumed_real"
                all_reasons = []
            else:
                merged_risk = _merge_fake_risk(c.get("fake_risk", "authentic"), ver.get("escalate_risk"))
                all_reasons = (c.get("fake_reasons") or []) + (ver.get("db_fake_flags") or [])

            market_price = best.get("market_price")
            if market_price is not None:
                total_value += float(market_price)

            if merged_risk in ("suspect_fake", "check_closely"):
                flagged_count += 1
            if merged_risk == "suspect_fake":
                suspect_slots.append(f"{c.get('slot_label', 'card')} {c.get('name', '')}".strip())
            if float(c.get("confidence", 0.0)) < 0.72:
                low_conf_slots.append(c.get("slot_label") or c.get("name") or f"card {idx+1}")

            cur_card = conn.execute(
                """
                INSERT INTO cards (
                    batch_id, created_at, slot_label, crop_path, bbox_json,
                    name, hp, card_number, set_total, set_name, set_code, rarity,
                    variant, edition, language, confidence,
                    condition_estimate, condition_notes, worth_grading, grading_notes,
                    fake_risk, fake_reasons_json,
                    tcg_id, official_name, official_set_name, official_number,
                    official_hp, official_rarity, official_image_url, tcgplayer_url,
                    price_variant, market_price, low_price, mid_price, high_price,
                    price_updated_at, candidates_json
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?
                )
                """,
                (
                    batch_id,
                    now,
                    c.get("slot_label", ""),
                    crop_web_path,
                    json.dumps(c.get("bbox") or []),
                    c.get("name", "Unknown Card"),
                    str(c.get("hp") or ""),
                    str(c.get("card_number") or ""),
                    str(c.get("set_total") or ""),
                    c.get("set_name_guess", ""),
                    c.get("set_code_guess", ""),
                    c.get("rarity_guess", ""),
                    c.get("variant", "normal"),
                    c.get("edition", "Modern"),
                    c.get("language", "English"),
                    float(c.get("confidence") or 0.0),
                    c.get("condition_estimate", "NM"),
                    c.get("condition_notes", ""),
                    1 if c.get("worth_grading") else 0,
                    c.get("grading_notes", ""),
                    merged_risk,
                    json.dumps(all_reasons),
                    best.get("tcg_id", ""),
                    best.get("name", ""),
                    best.get("set_name", ""),
                    best.get("number", ""),
                    best.get("hp", ""),
                    best.get("rarity", ""),
                    best.get("image_url", ""),
                    best.get("tcgplayer_url", ""),
                    best.get("price_variant", ""),
                    best.get("market_price"),
                    best.get("low_price"),
                    best.get("mid_price"),
                    best.get("high_price"),
                    best.get("price_updated_at", ""),
                    json.dumps(ver.get("candidates") or []),
                ),
            )
            row = conn.execute("SELECT * FROM cards WHERE id = ?", (cur_card.lastrowid,)).fetchone()
            saved_cards.append(row_to_card(row))

        total_value = round(total_value, 2)
        n = len(saved_cards)
        plural = "card" if n == 1 else "cards"
        spoken_parts = [f"Done! Logged {n} {plural}, ${total_value:.2f} total."]
        if suspect_slots:
            spoken_parts.append(f"Warning: possible fake detected on {', '.join(suspect_slots[:2])}.")
        elif flagged_count > 0:
            spoken_parts.append(f"{flagged_count} flagged for a closer look.")
        if low_conf_slots and not suspect_slots:
            spoken_parts.append(f"Check glare on {', '.join(low_conf_slots[:2])}.")
        spoken_parts.append("Swap for the next batch.")
        spoken_summary = " ".join(spoken_parts)

        conn.execute(
            "UPDATE batches SET card_count=?, total_value=?, flagged_count=?, summary_text=? WHERE id=?",
            (n, total_value, flagged_count, spoken_summary, batch_id),
        )
        stats = get_stats(conn)

    return {
        "batch_id": batch_id,
        "image_path": batch_web_path,
        "cards": saved_cards,
        "card_count": len(saved_cards),
        "total_value": total_value,
        "flagged_count": flagged_count,
        "spoken_summary": spoken_summary,
        "stats": stats,
    }


class SessionQuery(BaseModel):
    batch_ids: list[PositiveInt] = Field(max_length=500)
    threshold: float = Field(default=5, ge=0, le=1000000)
    detail_batch: PositiveInt | None = None


@app.post("/api/session/insights")
def get_session_insights(query: SessionQuery):
    if any(batch_id >= 2**63 for batch_id in query.batch_ids):
        raise HTTPException(status_code=422, detail="Invalid batch ID")
    with get_conn() as conn:
        result = session_insights(conn, list(dict.fromkeys(query.batch_ids)), query.threshold)
    result["cards"] = [card for card in result["cards"] if card["batch_id"] == query.detail_batch]
    return result


@app.get("/api/cards")
async def list_cards(
    q: str = Query(default=""),
    filter: str = Query(default="all"),
    limit: int = Query(default=200, le=1000),
):
    where = []
    params: list[Any] = []
    if q.strip():
        q_norm = q.strip().replace("\u2019", "'").replace("\u2018", "'")
        like = f"%{q_norm}%"
        like_no_apos = f"%{q_norm.replace(chr(39), '')}%"
        where.append(
            "(name LIKE ? OR official_name LIKE ? OR set_name LIKE ? OR official_set_name LIKE ? OR card_number LIKE ? "
            "OR REPLACE(name, '''', '') LIKE ? OR REPLACE(official_name, '''', '') LIKE ?)"
        )
        params.extend([like, like, like, like, like, like_no_apos, like_no_apos])
    if filter == "flagged":
        where.append("(user_auth_status = 'confirmed_fake' OR (user_auth_status = '' AND fake_risk IN ('suspect_fake', 'check_closely')))")
    elif filter == "high_value":
        where.append("COALESCE(market_price, 0) >= 10.0")
    elif filter == "grading":
        where.append("worth_grading = 1")
    elif filter == "review":
        where.append("(market_price IS NULL OR confidence < 0.72)")

    sql = "SELECT * FROM cards"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        stats = get_stats(conn)
    return {"cards": [row_to_card(r) for r in rows], "stats": stats}


class CardPatch(BaseModel):
    name: str | None = None
    set_name: str | None = None
    card_number: str | None = None
    condition_estimate: str | None = None
    variant: str | None = None
    quantity: int | None = None
    notes: str | None = None
    user_auth_status: str | None = None
    worth_grading: bool | None = None
    select_candidate_id: str | None = None
    candidate_override: dict[str, Any] | None = None


def _refresh_batch_totals(conn, batch_id: int | None) -> None:
    if not batch_id:
        return
    row = conn.execute(
        """
        SELECT
            COUNT(*) AS cnt,
            COALESCE(SUM(COALESCE(market_price, 0) * quantity), 0.0) AS val,
            SUM(CASE WHEN (user_auth_status = 'confirmed_fake' OR (user_auth_status = '' AND fake_risk IN ('suspect_fake', 'check_closely'))) THEN 1 ELSE 0 END) AS flagged
        FROM cards WHERE batch_id = ?
        """,
        (batch_id,),
    ).fetchone()
    conn.execute(
        "UPDATE batches SET card_count=?, total_value=?, flagged_count=? WHERE id=?",
        (int(row["cnt"] or 0), round(float(row["val"] or 0.0), 2), int(row["flagged"] or 0), batch_id),
    )


@app.patch("/api/cards/{card_id}")
async def patch_card(card_id: int, body: CardPatch):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Card not found")
        card = row_to_card(row)

        updates: dict[str, Any] = {}
        if body.name is not None and body.name.strip():
            updates["name"] = body.name.strip()
        if body.set_name is not None:
            updates["set_name"] = body.set_name.strip()
        if body.card_number is not None:
            updates["card_number"] = body.card_number.strip()
        if body.condition_estimate is not None:
            updates["condition_estimate"] = body.condition_estimate
        if body.variant is not None:
            updates["variant"] = body.variant
            if not body.candidate_override and not body.select_candidate_id:
                updates["price_variant"] = body.variant
        if body.quantity is not None:
            updates["quantity"] = max(1, int(body.quantity))
        if body.notes is not None:
            updates["notes"] = body.notes
        if body.user_auth_status is not None:
            updates["user_auth_status"] = body.user_auth_status
        if body.worth_grading is not None:
            updates["worth_grading"] = 1 if body.worth_grading else 0

        chosen = None
        if body.candidate_override:
            chosen = body.candidate_override
        elif body.select_candidate_id:
            for cand in card.get("candidates") or []:
                if cand.get("tcg_id") == body.select_candidate_id:
                    chosen = cand
                    break

        if chosen:
            updates.update(
                {
                    "tcg_id": chosen.get("tcg_id", ""),
                    "official_name": chosen.get("name", ""),
                    "official_set_name": chosen.get("set_name", ""),
                    "official_number": chosen.get("number", ""),
                    "official_hp": chosen.get("hp", ""),
                    "official_rarity": chosen.get("rarity", ""),
                    "official_image_url": chosen.get("image_url", ""),
                    "tcgplayer_url": chosen.get("tcgplayer_url", ""),
                    "price_variant": chosen.get("price_variant", ""),
                    "market_price": chosen.get("market_price"),
                    "low_price": chosen.get("low_price"),
                    "mid_price": chosen.get("mid_price"),
                    "high_price": chosen.get("high_price"),
                    "price_updated_at": chosen.get("price_updated_at", ""),
                }
            )

        if updates:
            cols = ", ".join(f"{k} = ?" for k in updates.keys())
            conn.execute(f"UPDATE cards SET {cols} WHERE id = ?", [*updates.values(), card_id])
            _refresh_batch_totals(conn, card.get("batch_id"))

        new_row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        stats = get_stats(conn)
    return {"card": row_to_card(new_row), "stats": stats}


@app.post("/api/cards/{card_id}/deep-inspect")
async def card_deep_inspect(
    card_id: int,
    front: UploadFile = File(...),
    back: UploadFile | None = File(default=None),
):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Card not found")
        card = row_to_card(row)

    front_raw = await front.read()
    front_jpg, _ = await asyncio.to_thread(_normalize_jpeg, front_raw, 1800, 92)
    back_jpg = None
    if back is not None:
        back_raw = await back.read()
        if back_raw:
            back_jpg, _ = await asyncio.to_thread(_normalize_jpeg, back_raw, 1800, 92)

    client: httpx.AsyncClient = app.state.http_client
    try:
        report = await deep_inspect_card(client, front_jpg, back_jpg, card)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Deep inspection failed: {e}")

    verdict = report.get("verdict", "check_closely")
    with get_conn() as conn:
        conn.execute(
            "UPDATE cards SET deep_inspect_json = ?, fake_risk = ? WHERE id = ?",
            (json.dumps(report), verdict, card_id),
        )
        _refresh_batch_totals(conn, card.get("batch_id"))
        new_row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        stats = get_stats(conn)
    return {"card": row_to_card(new_row), "report": report, "stats": stats}


@app.get("/api/search-tcg")
async def search_tcg(q: str = Query(min_length=2)):
    results = await search_cards_manual(app.state.http_client, q)
    return {"results": results}


class BulkDeleteRequest(BaseModel):
    ids: list[int]


@app.post("/api/cards/bulk-delete")
async def bulk_delete_cards(body: BulkDeleteRequest):
    ids = list(dict.fromkeys(int(i) for i in body.ids if int(i) > 0))
    if not ids:
        raise HTTPException(status_code=400, detail="No card IDs provided")
    placeholders = ",".join("?" for _ in ids)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT DISTINCT batch_id FROM cards WHERE id IN ({placeholders}) AND batch_id IS NOT NULL",
            ids,
        ).fetchall()
        batch_ids = [r["batch_id"] for r in rows]
        cur = conn.execute(f"DELETE FROM cards WHERE id IN ({placeholders})", ids)
        deleted = cur.rowcount
        for bid in batch_ids:
            _refresh_batch_totals(conn, bid)
        stats = get_stats(conn)
    return {"ok": True, "deleted": deleted, "stats": stats}


@app.delete("/api/cards/{card_id}")
async def delete_card(card_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT batch_id FROM cards WHERE id = ?", (card_id,)).fetchone()
        batch_id = row["batch_id"] if row else None
        conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))
        _refresh_batch_totals(conn, batch_id)
        stats = get_stats(conn)
    return {"ok": True, "stats": stats}


@app.get("/api/batches")
async def list_batches(limit: int = Query(default=30, le=100)):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, created_at, image_path, card_count, total_value, flagged_count, summary_text FROM batches ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return {"batches": [dict(r) for r in rows]}


@app.delete("/api/batches/{batch_id}")
async def undo_batch(batch_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Batch not found")
        conn.execute("DELETE FROM batches WHERE id = ?", (batch_id,))
        stats = get_stats(conn)
    return {"ok": True, "stats": stats}


@app.get("/api/export.csv")
async def export_csv():
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM cards ORDER BY id DESC").fetchall()

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([
        "id", "created_at", "name", "official_name", "set_name", "card_number",
        "variant", "edition", "condition", "quantity",
        "price_variant", "market_price", "low_price", "mid_price", "high_price",
        "fake_risk", "user_auth_status", "fake_reasons", "worth_grading", "notes", "tcgplayer_url"
    ])
    for r in rows:
        c = row_to_card(r)
        writer.writerow([
            c["id"], c["created_at"], c["name"], c["official_name"],
            c["official_set_name"] or c["set_name"],
            c["official_number"] or c["card_number"],
            c["variant"], c["edition"], c["condition_estimate"], c["quantity"],
            c["price_variant"], c["market_price"] if c["market_price"] is not None else "",
            c["low_price"] if c["low_price"] is not None else "",
            c["mid_price"] if c["mid_price"] is not None else "",
            c["high_price"] if c["high_price"] is not None else "",
            c["fake_risk"], c["user_auth_status"], "; ".join(c["fake_reasons"]),
            "Yes" if c["worth_grading"] else "No", c["notes"], c["tcgplayer_url"],
        ])

    out.seek(0)
    return StreamingResponse(
        iter([out.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=pokebatch-catalog.csv"},
    )


@app.post("/api/export/skanit")
async def export_skanit(
    collection_name: str = Form(default="PokéBatch Import"),
    collection_id: str = Form(default=""),
    exclude_suspects: bool = Form(default=True),
    backup_file: UploadFile | None = File(default=None),
):
    existing_backup = None
    if backup_file is not None:
        raw = await backup_file.read()
        if raw:
            try:
                existing_backup = json.loads(raw.decode("utf-8"))
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Invalid Skanit backup JSON: {e}")

    target_col_id = int(collection_id) if collection_id.strip().isdigit() else None
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM cards ORDER BY id ASC").fetchall()
    cards = [row_to_card(r) for r in rows]
    res = await build_skanit_export(
        cards,
        existing_backup=existing_backup,
        target_collection_id=target_col_id,
        collection_name=collection_name,
        exclude_suspects=exclude_suspects,
    )
    return res
