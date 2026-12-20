import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "pokebatch.db"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "batches").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "crops").mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;

            CREATE TABLE IF NOT EXISTS batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                image_path TEXT NOT NULL,
                card_count INTEGER NOT NULL DEFAULT 0,
                total_value REAL NOT NULL DEFAULT 0.0,
                flagged_count INTEGER NOT NULL DEFAULT 0,
                summary_text TEXT NOT NULL DEFAULT '',
                raw_ai_json TEXT
            );

            CREATE TABLE IF NOT EXISTS cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER REFERENCES batches(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                slot_label TEXT DEFAULT '',
                crop_path TEXT DEFAULT '',
                bbox_json TEXT DEFAULT '[]',

                -- Vision extracted
                name TEXT NOT NULL,
                hp TEXT DEFAULT '',
                card_number TEXT DEFAULT '',
                set_total TEXT DEFAULT '',
                set_name TEXT DEFAULT '',
                set_code TEXT DEFAULT '',
                rarity TEXT DEFAULT '',
                variant TEXT DEFAULT 'normal',
                edition TEXT DEFAULT 'Modern',
                language TEXT DEFAULT 'English',
                confidence REAL DEFAULT 0.0,

                -- Condition & grading
                condition_estimate TEXT DEFAULT 'NM',
                condition_notes TEXT DEFAULT '',
                worth_grading INTEGER DEFAULT 0,
                grading_notes TEXT DEFAULT '',

                -- Fake spotting (combined visual + DB cross-check)
                fake_risk TEXT DEFAULT 'authentic',
                fake_reasons_json TEXT DEFAULT '[]',
                user_auth_status TEXT DEFAULT '',
                deep_inspect_json TEXT DEFAULT '',

                -- Official Pokemon TCG API match & pricing
                tcg_id TEXT DEFAULT '',
                official_name TEXT DEFAULT '',
                official_set_name TEXT DEFAULT '',
                official_number TEXT DEFAULT '',
                official_hp TEXT DEFAULT '',
                official_rarity TEXT DEFAULT '',
                official_image_url TEXT DEFAULT '',
                tcgplayer_url TEXT DEFAULT '',
                price_variant TEXT DEFAULT '',
                market_price REAL,
                low_price REAL,
                mid_price REAL,
                high_price REAL,
                price_updated_at TEXT DEFAULT '',
                candidates_json TEXT DEFAULT '[]',

                -- User fields
                quantity INTEGER NOT NULL DEFAULT 1,
                notes TEXT DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_cards_batch ON cards(batch_id);
            CREATE INDEX IF NOT EXISTS idx_cards_name ON cards(name);
            CREATE INDEX IF NOT EXISTS idx_cards_fake ON cards(fake_risk);

            CREATE TABLE IF NOT EXISTS tcg_cache (
                cache_key TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                fetched_at REAL NOT NULL
            );
            """
        )


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def row_to_card(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for key, out_key in [
        ("bbox_json", "bbox"),
        ("fake_reasons_json", "fake_reasons"),
        ("candidates_json", "candidates"),
    ]:
        try:
            d[out_key] = json.loads(d.pop(key) or "[]")
        except Exception:
            d[out_key] = []
    raw_deep = d.pop("deep_inspect_json", "")
    try:
        d["deep_inspect"] = json.loads(raw_deep) if raw_deep else None
    except Exception:
        d["deep_inspect"] = None
    d["worth_grading"] = bool(d.get("worth_grading"))
    return d


def get_tcg_cache(cache_key: str, ttl: float) -> list[dict[str, Any]] | None:
    import time
    now = time.time()
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT payload_json, fetched_at FROM tcg_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if row and (now - float(row["fetched_at"])) < ttl:
                return json.loads(row["payload_json"])
    except Exception:
        pass
    return None


def set_tcg_cache(cache_key: str, payload: list[dict[str, Any]]) -> None:
    import time
    try:
        with get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO tcg_cache (cache_key, payload_json, fetched_at) VALUES (?, ?, ?)",
                (cache_key, json.dumps(payload), time.time()),
            )
    except Exception:
        pass


def get_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT
            COALESCE(SUM(quantity), 0) AS total_cards,
            COUNT(*) AS unique_entries,
            COALESCE(SUM(COALESCE(market_price, 0) * quantity), 0.0) AS total_value,
            SUM(CASE WHEN (user_auth_status = 'confirmed_fake' OR (user_auth_status = '' AND fake_risk IN ('suspect_fake', 'check_closely'))) THEN 1 ELSE 0 END) AS flagged_count,
            SUM(CASE WHEN worth_grading = 1 THEN 1 ELSE 0 END) AS grading_count,
            SUM(CASE WHEN market_price IS NULL OR confidence < 0.72 THEN 1 ELSE 0 END) AS review_count
        FROM cards
        """
    ).fetchone()
    batches = conn.execute("SELECT COUNT(*) AS c FROM batches").fetchone()["c"]
    return {
        "total_cards": int(row["total_cards"] or 0),
        "unique_entries": int(row["unique_entries"] or 0),
        "total_value": round(float(row["total_value"] or 0.0), 2),
        "flagged_count": int(row["flagged_count"] or 0),
        "grading_count": int(row["grading_count"] or 0),
        "review_count": int(row["review_count"] or 0),
        "batch_count": int(batches or 0),
    }
