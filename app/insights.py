"""Read-only sorting suggestions for saved PokéBatch scans."""

import math
import sqlite3
from collections import Counter


def _normalize(value):
    return " ".join((value or "").casefold().split())


def _finish(value, edition):
    variant = _normalize(value).replace(" ", "").replace("-", "")
    for prefix in ("1stedition", "unlimited"):
        if variant.startswith(prefix):
            if prefix != edition:
                return None
            variant = variant[len(prefix):]
            if not variant and prefix == "unlimited":
                return "normal"
            break
    return {
        "normal": "normal", "nonholo": "normal",
        "holo": "holofoil", "holofoil": "holofoil", "fullart": "holofoil",
        "reverseholo": "reverseholofoil", "reverseholofoil": "reverseholofoil",
    }.get(variant)


def _printing(row):
    """A price fallback cannot establish an observed finish."""
    status = row["user_auth_status"]
    if status == "confirmed_fake" or (
        status != "verified_real" and row["fake_risk"] not in {"authentic", "assumed_real"}
    ):
        return None
    if not 0.72 <= (row["confidence"] or 0) <= 1:
        return None

    identity = _normalize(row["tcg_id"])
    language = _normalize(row["language"])
    edition = _normalize(row["edition"]).replace(" ", "")
    if edition not in {"modern", "1stedition", "unlimited", "shadowless", "promo"}:
        return None
    if any(v in {"", "?", "unknown", "n/a", "none"} for v in (identity, language)):
        return None

    finish = _finish(row["variant"], edition)
    price_variant = _normalize(row["price_variant"])
    if not finish:
        return None
    if price_variant not in {"", "cardmarket_avg"} and _finish(price_variant, edition) != finish:
        return None
    return identity, language, edition, finish


def session_insights(conn: sqlite3.Connection, batch_ids: list[int], threshold: float = 5) -> dict:
    """Count selected rows once, in saved order, including earlier session copies.

    Quantity weights dollars and prior inventory. Counts and piles describe
    rows, since a single saved slot can only receive one sorting suggestion.
    """
    if len(batch_ids) > 500:
        raise ValueError("At most 500 batch IDs are supported")
    if not math.isfinite(threshold) or threshold < 0:
        raise ValueError("Expected a finite nonnegative threshold")

    cards = []
    result = {
        "card_count": 0,
        "batch_count": 0,
        "total_usd": 0.0,
        "unknown_count": 0,
        "unpriced_count": 0,
        "new_count": 0,
        "duplicate_count": 0,
        "review_count": 0,
        "best_hit": None,
        "cards": cards,
    }
    if not batch_ids:
        return result

    cursor = conn.cursor()
    cursor.row_factory = sqlite3.Row
    marks = ",".join("?" for _ in batch_ids)
    selected = {row["id"] for row in cursor.execute(
        f"SELECT id FROM batches WHERE id IN ({marks}) AND card_count > 0", batch_ids
    )}
    result["batch_count"] = len(selected)
    if not selected:
        return result

    # Restrict history to candidate IDs in SQL. Only fetch scalar fields,
    # skipping the potentially large inspection and candidate JSON payloads.
    rows = cursor.execute(f"""
        WITH session AS (SELECT id FROM batches WHERE id IN ({marks}))
        SELECT id, batch_id, slot_label, name, official_name, tcg_id,
               language, edition, variant, price_variant, confidence,
               fake_risk, user_auth_status, quantity, market_price
        FROM cards
        WHERE batch_id IN session OR (
            batch_id <= (SELECT MAX(id) FROM session)
            AND lower(trim(tcg_id)) IN (
                SELECT lower(trim(tcg_id)) FROM cards
                WHERE batch_id IN session AND trim(tcg_id) != ''
            )
        )
        ORDER BY batch_id, id
    """, batch_ids)
    inventory = Counter()
    for row in rows:
        key = _printing(row)
        prior = inventory[key] if key else 0
        if key:
            inventory[key] += row["quantity"]
        if row["batch_id"] not in selected:
            continue

        price = row["market_price"]
        if price is not None and (not math.isfinite(price) or price < 0):
            price = None
        duplicate = "unknown" if not key else "duplicate" if prior else "new"
        if not key or price is None:
            pile = "review"
            result["review_count"] += 1
        elif price >= threshold:
            pile = "value"
        elif prior and price < 1:
            pile = "bulk"
        elif prior:
            pile = "trade"
        else:
            pile = "binder"

        card = {
            "id": row["id"],
            "batch_id": row["batch_id"],
            "name": row["official_name"] or row["name"],
            "slot_label": row["slot_label"],
            "market_price": price,
            "duplicate": duplicate,
            "prior_count": prior,
            "pile": pile,
        }
        cards.append(card)
        result[f"{duplicate}_count"] += 1
        if price is None:
            result["unpriced_count"] += 1
        else:
            result["total_usd"] += price * row["quantity"]
            if result["best_hit"] is None or price > result["best_hit"]["market_price"]:
                result["best_hit"] = card

    result["card_count"] = len(cards)
    result["total_usd"] = round(result["total_usd"], 2)
    return result
