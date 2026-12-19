import asyncio
import re
from datetime import datetime
from typing import Any

import httpx

TCGDEX_API = "https://api.tcgdex.net/v2/en/cards"

# WOTC sets where Skanit uses normal_unlimited / holo_unlimited
WOTC_UNLIMITED_SETS = {
    "base2", "base3", "base5", "gym1", "gym2",
    "neo1", "neo2", "neo3", "neo4",
}

_TCGDEX_CACHE: dict[str, list[dict[str, Any]]] = {}


def _norm_set_id(tcg_id: str) -> tuple[str, str]:
    """Convert pokemon-tcg-api id like 'sv3pt5-199' or 'swsh10pt5-42' -> ('sv03.5', '199')."""
    if not tcg_id or "-" not in tcg_id:
        return "", ""
    set_part, num_part = tcg_id.rsplit("-", 1)
    s = set_part.lower().replace("pt", ".")
    # sv1..sv9 -> sv01..sv09 (TCGdex zero-pads single-digit sv sets)
    m = re.match(r"^sv(\d)(\.5)?$", s)
    if m:
        s = f"sv0{m.group(1)}{m.group(2) or ''}"
    return s, num_part


def _map_variant_type_id(card: dict[str, Any], skanit_card_id: str) -> str:
    set_prefix = skanit_card_id.split("-", 1)[0].lower() if "-" in skanit_card_id else ""
    pv = (card.get("price_variant") or card.get("variant") or "normal").lower()
    ed = (card.get("edition") or "").lower()

    is_wotc_unlim = set_prefix in WOTC_UNLIMITED_SETS and "1st" not in ed and "1st" not in pv

    if "reverse" in pv:
        return "reverse"
    if "holo" in pv or "fullart" in pv or "full" in pv:
        return "holo_unlimited" if is_wotc_unlim else "holo"
    return "normal_unlimited" if is_wotc_unlim else "normal"


def _format_skanit_ts(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None).isoformat(timespec="microseconds")
    except Exception:
        return datetime.now().isoformat(timespec="microseconds")


async def _tcgdex_search(client: httpx.AsyncClient, name: str, local_id: str) -> list[dict[str, Any]]:
    key = f"{name.lower()}|{local_id}"
    if key in _TCGDEX_CACHE:
        return _TCGDEX_CACHE[key]
    try:
        params = {"name": name}
        if local_id:
            params["localId"] = local_id
        r = await client.get(TCGDEX_API, params=params, timeout=10.0)
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list):
                _TCGDEX_CACHE[key] = data
                return data
    except Exception:
        pass
    return []


async def resolve_skanit_card_id(client: httpx.AsyncClient, card: dict[str, Any]) -> str | None:
    """Resolve a PokéBatch card row to its exact Skanit (TCGdex) card_id."""
    tcg_id = (card.get("tcg_id") or "").strip()
    name = (card.get("official_name") or card.get("name") or "").strip()
    raw_num = (card.get("official_number") or card.get("card_number") or "").strip()
    if "/" in raw_num:
        raw_num = raw_num.split("/", 1)[0].strip()

    norm_set, norm_num = _norm_set_id(tcg_id)
    target_num = norm_num or raw_num

    # Try TCGdex API lookup to get exact zero-padding (e.g. swsh12-003, sv03-077, sv03.5-199)
    candidates: list[dict[str, Any]] = []
    if name and target_num:
        stripped = str(int(target_num)) if target_num.isdigit() else target_num
        padded3 = target_num.zfill(3) if target_num.isdigit() else target_num
        for lid in list(dict.fromkeys([target_num, stripped, padded3])):
            candidates = await _tcgdex_search(client, name, lid)
            if candidates:
                break

    if candidates:
        # 1. Exact normalized set prefix match (e.g. 'sv03.5' matches 'sv03.5-199')
        if norm_set:
            for c in candidates:
                cid = str(c.get("id") or "")
                if cid.lower().startswith(norm_set + "-"):
                    return cid
        # 2. Match original tcg_id set prefix
        if tcg_id and "-" in tcg_id:
            orig_set = tcg_id.rsplit("-", 1)[0].lower()
            for c in candidates:
                cid = str(c.get("id") or "")
                if cid.lower().startswith(orig_set + "-"):
                    return cid
        # 3. Single unambiguous match
        if len(candidates) == 1 and candidates[0].get("id"):
            return str(candidates[0]["id"])

    # Fallback: normalized tcg_id directly if we have one (e.g. base1-4 -> base1-4)
    if norm_set and norm_num:
        return f"{norm_set}-{norm_num}"
    if tcg_id:
        return tcg_id
    return None


async def build_skanit_export(
    cards: list[dict[str, Any]],
    existing_backup: dict[str, Any] | None = None,
    target_collection_id: int | None = None,
    collection_name: str = "PokéBatch Import",
    exclude_suspects: bool = True,
) -> dict[str, Any]:
    """Build a Skanit-compatible backup/import JSON, optionally merging into an existing Skanit backup."""
    collections: list[dict[str, Any]] = []
    skanit_cards: list[dict[str, Any]] = []

    if existing_backup and isinstance(existing_backup, dict):
        collections = [dict(c) for c in (existing_backup.get("collections") or [])]
        skanit_cards = [dict(c) for c in (existing_backup.get("cards") or [])]

    # Determine target collection_id
    col_ids = [int(c["id"]) for c in collections if "id" in c]
    if target_collection_id is not None and target_collection_id in col_ids:
        chosen_col_id = target_collection_id
    else:
        chosen_col_id = (max(col_ids) + 1) if col_ids else 1
        collections.append({
            "id": chosen_col_id,
            "name": (collection_name or "PokéBatch Import").strip(),
            "created_at": datetime.now().isoformat(timespec="microseconds"),
        })

    next_row_id = (max((int(c["id"]) for c in skanit_cards if "id" in c), default=0)) + 1

    eligible: list[dict[str, Any]] = []
    skipped_fakes = 0
    for c in cards:
        auth = c.get("user_auth_status") or ""
        risk = c.get("fake_risk") or "authentic"
        if auth == "confirmed_fake":
            skipped_fakes += 1
            continue
        if exclude_suspects and auth != "verified_real" and risk == "suspect_fake":
            skipped_fakes += 1
            continue
        eligible.append(c)

    async with httpx.AsyncClient() as client:
        resolved_ids = await asyncio.gather(
            *[resolve_skanit_card_id(client, c) for c in eligible]
        )

    added_count = 0
    unmapped: list[str] = []
    for card, sk_id in zip(eligible, resolved_ids):
        if not sk_id:
            unmapped.append(f"{card.get('name', 'Unknown')} #{card.get('card_number', '?')}")
            continue
        variant_type = _map_variant_type_id(card, sk_id)
        added_at = _format_skanit_ts(card.get("created_at") or "")
        qty = max(1, int(card.get("quantity") or 1))
        for _ in range(qty):
            skanit_cards.append({
                "id": next_row_id,
                "card_id": sk_id,
                "collection_id": chosen_col_id,
                "added_at": added_at,
                "variant_type_id": variant_type,
                "condition_id": None,
            })
            next_row_id += 1
            added_count += 1

    return {
        "payload": {
            "collections": collections,
            "cards": skanit_cards,
        },
        "summary": {
            "added_cards": added_count,
            "total_cards_in_export": len(skanit_cards),
            "collection_id": chosen_col_id,
            "skipped_fakes": skipped_fakes,
            "unmapped_cards": unmapped,
        },
    }
