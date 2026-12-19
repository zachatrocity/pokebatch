import re
import time
from typing import Any

import httpx

POKEMON_TCG_API = "https://api.pokemontcg.io/v2/cards"

# Simple in-memory cache: query -> (timestamp, list_of_cards)
_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CACHE_TTL = 1800.0  # 30 minutes


def _clean_name(name: str) -> str:
    n = re.sub(r"[\"']", "", (name or "").strip())
    return re.sub(r"\s+", " ", n)


def _split_card_number(raw_num: str, raw_total: str = "") -> tuple[str, str]:
    raw = (raw_num or "").strip().upper()
    total = (raw_total or "").strip().upper()
    if "/" in raw:
        parts = raw.split("/", 1)
        num_part = parts[0].strip()
        if not total:
            total = parts[1].strip()
    else:
        num_part = raw
    # Strip leading zeros for numeric-only card numbers (API stores "4" not "004" for many sets, though SV uses "004" sometimes)
    return num_part, total


def _strip_leading_zeros(num: str) -> str:
    if num.isdigit():
        return str(int(num))
    return num


async def _query_api(client: httpx.AsyncClient, q: str, page_size: int = 8) -> list[dict[str, Any]]:
    now = time.time()
    cache_key = f"{q}|{page_size}"
    cached = _CACHE.get(cache_key)
    if cached and (now - cached[0]) < _CACHE_TTL:
        return cached[1]

    import asyncio
    for attempt in range(2):
        try:
            resp = await client.get(
                POKEMON_TCG_API,
                params={"q": q, "pageSize": page_size},
                timeout=12.0,
            )
            if resp.status_code == 200:
                data = resp.json().get("data") or []
                _CACHE[cache_key] = (now, data)
                return data
            if resp.status_code in (500, 502, 503, 504) and attempt == 0:
                await asyncio.sleep(0.6)
                continue
            return []
        except Exception:
            if attempt == 0:
                await asyncio.sleep(0.5)
                continue
            return []
    return []


def extract_price_for_variant(card_data: dict[str, Any], desired_variant: str, edition: str = "") -> dict[str, Any]:
    tcg = card_data.get("tcgplayer") or {}
    prices = tcg.get("prices") or {}
    if not prices:
        # Fallback to cardmarket if tcgplayer absent
        cm = card_data.get("cardmarket") or {}
        cm_prices = cm.get("prices") or {}
        avg = cm_prices.get("averageSellPrice") or cm_prices.get("trendPrice")
        return {
            "price_variant": "cardmarket_avg" if avg else "",
            "market_price": float(avg) if avg is not None else None,
            "low_price": float(cm_prices["lowPrice"]) if cm_prices.get("lowPrice") is not None else None,
            "mid_price": None,
            "high_price": None,
            "tcgplayer_url": tcg.get("url") or cm.get("url") or "",
            "price_updated_at": tcg.get("updatedAt") or cm.get("updatedAt") or "",
            "available_variants": [],
        }

    v = (desired_variant or "normal").lower()
    ed = (edition or "").lower()

    # Build preference order based on detected variant & edition
    prefs: list[str] = []
    if "1st" in ed or "1stedition" in v:
        if "holo" in v:
            prefs.extend(["1stEditionHolofoil", "1stEdition", "holofoil", "unlimitedHolofoil"])
        else:
            prefs.extend(["1stEditionNormal", "1stEdition", "normal", "unlimited"])
    elif "reverse" in v:
        prefs.extend(["reverseHolofoil", "holofoil", "normal"])
    elif "holo" in v or "fullart" in v or "full" in v or "sir" in v or "alt" in v:
        prefs.extend(["holofoil", "unlimitedHolofoil", "1stEditionHolofoil", "reverseHolofoil", "normal"])
    else:
        prefs.extend(["normal", "unlimited", "holofoil", "reverseHolofoil", "unlimitedHolofoil"])

    chosen_key = None
    for key in prefs:
        if key in prices and prices[key]:
            chosen_key = key
            break
    if not chosen_key:
        chosen_key = next(iter(prices.keys()))

    bucket = prices.get(chosen_key) or {}
    market = bucket.get("market")
    if market is None:
        market = bucket.get("mid") or bucket.get("low")

    return {
        "price_variant": chosen_key,
        "market_price": round(float(market), 2) if market is not None else None,
        "low_price": round(float(bucket["low"]), 2) if bucket.get("low") is not None else None,
        "mid_price": round(float(bucket["mid"]), 2) if bucket.get("mid") is not None else None,
        "high_price": round(float(bucket["high"]), 2) if bucket.get("high") is not None else None,
        "tcgplayer_url": tcg.get("url") or "",
        "price_updated_at": tcg.get("updatedAt") or "",
        "available_variants": list(prices.keys()),
    }


def summarize_candidate(c: dict[str, Any], desired_variant: str = "normal", edition: str = "") -> dict[str, Any]:
    p = extract_price_for_variant(c, desired_variant, edition)
    s = c.get("set") or {}
    imgs = c.get("images") or {}
    return {
        "tcg_id": c.get("id", ""),
        "name": c.get("name", ""),
        "set_name": s.get("name", ""),
        "set_id": s.get("id", ""),
        "printed_total": str(s.get("printedTotal") or ""),
        "number": str(c.get("number") or ""),
        "hp": str(c.get("hp") or ""),
        "rarity": c.get("rarity") or "",
        "image_url": imgs.get("small") or imgs.get("large") or "",
        "image_large": imgs.get("large") or imgs.get("small") or "",
        **p,
    }


async def lookup_and_verify_card(
    client: httpx.AsyncClient,
    name: str,
    card_number: str = "",
    set_total: str = "",
    set_name_guess: str = "",
    hp: str = "",
    variant: str = "normal",
    edition: str = "",
) -> dict[str, Any]:
    """Lookup card in official Pokemon TCG API and perform Layer-2 DB fact-checking."""
    clean = _clean_name(name)
    num_raw, total_raw = _split_card_number(card_number, set_total)
    num_stripped = _strip_leading_zeros(num_raw) if num_raw else ""

    candidates: list[dict[str, Any]] = []
    match_quality = "none"

    if clean:
        # 1. Exact name + number (+ printedTotal if available)
        if num_raw:
            num_terms = list(dict.fromkeys([n for n in [num_raw, num_stripped] if n]))
            for n_term in num_terms:
                if total_raw and total_raw.isdigit():
                    q = f'name:"{clean}" number:"{n_term}" set.printedTotal:{int(total_raw)}'
                    candidates = await _query_api(client, q)
                    if candidates:
                        match_quality = "exact_name_num_total"
                        break
                q = f'name:"{clean}" number:"{n_term}"'
                candidates = await _query_api(client, q)
                if candidates:
                    match_quality = "exact_name_num"
                    break

        # 2. Fallback: exact name + HP
        if not candidates and hp and hp.isdigit():
            q = f'name:"{clean}" hp:{hp}'
            candidates = await _query_api(client, q)
            if candidates:
                match_quality = "name_hp"

        # 3. Fallback: name only (broad)
        if not candidates:
            # Take primary word(s) if full name has suffix like "VMAX" or "ex"
            q = f'name:"{clean}"'
            candidates = await _query_api(client, q, page_size=10)
            if candidates:
                match_quality = "name_only"

    if not candidates:
        return {
            "matched": False,
            "match_quality": "none",
            "best": None,
            "candidates": [],
            "db_fake_flags": [
                f"No official Pokémon TCG record matched '{clean}' #{card_number or '?'} — verify spelling/set or check for counterfeit."
            ],
            "escalate_risk": "check_closely",
        }

    # Score candidates by set_name_guess, printedTotal, HP, and number match
    def score(c: dict[str, Any]) -> int:
        sc = 0
        s = c.get("set") or {}
        if num_stripped and _strip_leading_zeros(str(c.get("number", ""))) == num_stripped:
            sc += 50
        if total_raw and str(s.get("printedTotal", "")) == _strip_leading_zeros(total_raw):
            sc += 35
        if hp and hp.isdigit() and str(c.get("hp", "")) == hp:
            sc += 30
        if set_name_guess:
            g = set_name_guess.lower()
            sn = (s.get("name") or "").lower()
            if g in sn or sn in g:
                sc += 25
        # Prefer cards that have TCGplayer pricing
        if (c.get("tcgplayer") or {}).get("prices"):
            sc += 5
        return sc

    candidates.sort(key=score, reverse=True)
    summaries = [summarize_candidate(c, variant, edition) for c in candidates[:6]]
    best = summaries[0]

    # Layer-2 Fact Check against Official Database
    db_flags: list[str] = []
    escalate = None

    # Check HP mismatch (classic counterfeit tell: fake HP like 10000 or wrong HP)
    if hp and hp.isdigit():
        hp_int = int(hp)
        if hp_int > 400 or (hp_int % 10 != 0):
            db_flags.append(f"Impossible/non-standard printed HP ({hp}) — classic counterfeit indicator.")
            escalate = "suspect_fake"
        elif best["hp"] and best["hp"].isdigit() and best["hp"] != hp and match_quality in ("exact_name_num_total", "exact_name_num"):
            db_flags.append(
                f"Printed HP ({hp}) does not match official {best['set_name']} #{best['number']} HP ({best['hp']})."
            )
            escalate = "suspect_fake"

    # Check card number mismatch when we had a number printed
    if num_raw and match_quality == "name_only":
        db_flags.append(
            f"Printed number '{card_number}' did not match any official '{clean}' print in the Pokémon TCG database."
        )
        if escalate != "suspect_fake":
            escalate = "check_closely"

    return {
        "matched": True,
        "match_quality": match_quality,
        "best": best,
        "candidates": summaries,
        "db_fake_flags": db_flags,
        "escalate_risk": escalate,
    }


async def search_cards_manual(client: httpx.AsyncClient, query: str) -> list[dict[str, Any]]:
    raw = query.strip()
    if not raw:
        return []
    # Allow "Charizard 4/102" or "Pikachu"
    m = re.match(r"^(.+?)\s+(\d+[A-Za-z]*)(?:/(\d+))?$", raw)
    if m:
        name_part, num_part, total_part = m.group(1), m.group(2), m.group(3)
        q = f'name:"{_clean_name(name_part)}" number:"{_strip_leading_zeros(num_part)}"'
        if total_part:
            q += f" set.printedTotal:{int(total_part)}"
        res = await _query_api(client, q, page_size=10)
        if res:
            return [summarize_candidate(c) for c in res]
    res = await _query_api(client, f'name:"{_clean_name(raw)}"', page_size=12)
    return [summarize_candidate(c) for c in res]
