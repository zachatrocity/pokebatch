import asyncio
import os
import re
import time
import unicodedata
from typing import Any

import httpx

from app.db import get_tcg_cache, set_tcg_cache

POKEMON_TCG_API = "https://api.pokemontcg.io/v2/cards"
TCGDEX_API_BASE = "https://api.tcgdex.net/v2"

# In-memory L1 cache backed by SQLite L2 cache
_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CACHE_TTL = 21600.0  # 6 hours

_APOSTROPHE_RE = re.compile(r"[\u2018\u2019\u201A\u201B\u02BC\u0060\u00B4]")
_DASH_RE = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2212]")
_STRIP_QUOTES_RE = re.compile(r"[\"“”«»\\]")
_MANUAL_NUM_RE = re.compile(r"^(.+?)\s+#?([A-Za-z]{0,4}\d+[A-Za-z]*)(?:/([A-Za-z]{0,4}\d+))?$")
_CJK_JA_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")

_LANG_TO_TCGDEX = {
    "english": "en",
    "japanese": "ja",
    "french": "fr",
    "german": "de",
    "spanish": "es",
    "italian": "it",
    "portuguese": "pt",
    "korean": "ko",
    "chinese": "zh-tw",
}


def _clean_name(name: str) -> str:
    """Normalize smart punctuation while preserving apostrophes, hyphens, periods, accents, and symbols."""
    n = (name or "").strip()
    n = _APOSTROPHE_RE.sub("'", n)
    n = _DASH_RE.sub("-", n)
    n = _STRIP_QUOTES_RE.sub("", n)
    return re.sub(r"\s+", " ", n).strip()


def _lucene_phrase(value: str) -> str:
    """Safely quote a value for Lucene phrase search on pokemontcg.io."""
    safe = _clean_name(value)
    return f'"{safe}"'


def _norm_compare(name: str, strip_apostrophe: bool = False) -> str:
    """Normalized key for matching returned API records back to detected card names."""
    s = _clean_name(name).lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    if strip_apostrophe:
        s = s.replace("'", "")
    return re.sub(r"\s+", " ", s).strip()


def _detect_tcgdex_lang(name: str, language: str = "") -> str:
    if _CJK_JA_RE.search(name or ""):
        return "ja"
    if _HANGUL_RE.search(name or ""):
        return "ko"
    lang = (language or "").strip().lower()
    return _LANG_TO_TCGDEX.get(lang, "en")


def _fallback_name_variants(clean: str) -> list[str]:
    """Generate fallback spellings when exact lookup misses (e.g. missing possessive apostrophe)."""
    variants: list[str] = []
    # Restore missing possessive apostrophe before another word:
    # "Team Rockets Wobbuffet" -> "Team Rocket's Wobbuffet", "Mistys Lapras" -> "Misty's Lapras"
    poss = re.sub(r"\b([A-Za-z]{2,})s\b(?=\s+\S)", r"\1's", clean)
    if poss != clean:
        variants.append(poss)
    # Toggle hyphen vs space on -EX/-GX (pokemontcg.io uses "-GX"/"-EX"; TCGdex uses " GX"/" EX")
    if re.search(r"-(GX|EX)\b", clean, flags=re.I):
        spaced = re.sub(r"-(GX|EX)\b", r" \1", clean, flags=re.I)
        if spaced not in variants:
            variants.append(spaced)
    elif re.search(r"\s+(GX|EX)\b", clean, flags=re.I):
        hyphened = re.sub(r"\s+(GX|EX)\b", r"-\1", clean, flags=re.I)
        if hyphened not in variants:
            variants.append(hyphened)
    # Strip accents fallback: "Flabébé" -> "Flabebe"
    ascii_norm = "".join(
        ch for ch in unicodedata.normalize("NFKD", clean) if not unicodedata.combining(ch)
    )
    if ascii_norm != clean and ascii_norm not in variants:
        variants.append(ascii_norm)
    return variants


def _core_pokemon_token(clean: str) -> str:
    """Extract likely core Pokémon/card word for last-resort number-anchored lookup (e.g. 'Team Rocket's Wobbuffet' -> 'Wobbuffet')."""
    tokens = [t for t in clean.split() if t]
    if len(tokens) < 2:
        return ""
    suffixes = {"ex", "gx", "v", "vmax", "vstar", "v-union", "lv.x", "break", "prism", "star"}
    while len(tokens) > 1 and tokens[-1].lower() in suffixes:
        tokens.pop()
    cand = tokens[-1]
    return cand if len(cand) >= 3 else ""


def _split_card_number(raw_num: str, raw_total: str = "") -> tuple[str, str]:
    raw = (raw_num or "").strip().lstrip("#").upper()
    total = (raw_total or "").strip().upper()
    if "/" in raw:
        parts = raw.split("/", 1)
        num_part = parts[0].strip()
        if not total:
            total = parts[1].strip()
    else:
        num_part = raw
    return num_part, total


def _strip_leading_zeros(num: str) -> str:
    if num.isdigit():
        return str(int(num))
    return num


def _build_num_clause(num_raw: str, num_stripped: str) -> str:
    terms = list(dict.fromkeys([n for n in (num_stripped, num_raw) if n]))
    if not terms:
        return ""
    if len(terms) == 1:
        return f'number:"{terms[0]}"'
    joined = " OR ".join(f'number:"{t}"' for t in terms)
    return f"({joined})"


def _cache_get(cache_key: str) -> list[dict[str, Any]] | None:
    now = time.time()
    cached = _CACHE.get(cache_key)
    if cached and (now - cached[0]) < _CACHE_TTL:
        return cached[1]
    persisted = get_tcg_cache(cache_key, _CACHE_TTL)
    if persisted is not None:
        _CACHE[cache_key] = (now, persisted)
        return persisted
    return None


def _cache_set(cache_key: str, data: list[dict[str, Any]]) -> None:
    _CACHE[cache_key] = (time.time(), data)
    if data:
        set_tcg_cache(cache_key, data)


async def _query_api(client: httpx.AsyncClient, q: str, page_size: int = 8) -> list[dict[str, Any]]:
    cache_key = f"ptcg|{q}|{page_size}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    headers: dict[str, str] = {}
    api_key = os.environ.get("POKEMONTCG_API_KEY", "").strip()
    if api_key:
        headers["X-Api-Key"] = api_key

    for attempt in range(2):
        try:
            resp = await client.get(
                POKEMON_TCG_API,
                params={"q": q, "pageSize": page_size},
                headers=headers or None,
                timeout=8.0,
            )
            if resp.status_code == 200:
                data = resp.json().get("data") or []
                if data:
                    _cache_set(cache_key, data)
                return data
            if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                await asyncio.sleep(0.35)
                continue
            return []
        except Exception:
            if attempt == 0:
                await asyncio.sleep(0.3)
                continue
            return []
    return []


def _tcgdex_card_to_ptcg_shape(detail: dict[str, Any]) -> dict[str, Any]:
    """Normalize a TCGdex v2 card detail record to the pokemontcg.io schema."""
    pricing = detail.get("pricing") or {}
    tcgp = pricing.get("tcgplayer") or {}
    cm = pricing.get("cardmarket") or {}

    key_map = {
        "normal": "normal",
        "holofoil": "holofoil",
        "reverse-holofoil": "reverseHolofoil",
        "1st-edition-holofoil": "1stEditionHolofoil",
        "1st-edition-normal": "1stEditionNormal",
        "1st-edition": "1stEdition",
        "unlimited-holofoil": "unlimitedHolofoil",
        "unlimited": "unlimited",
    }
    tcg_prices: dict[str, dict[str, Any]] = {}
    tcgp_product_id = None
    for raw_k, bucket in tcgp.items():
        if not isinstance(bucket, dict):
            continue
        if tcgp_product_id is None and bucket.get("productId"):
            tcgp_product_id = bucket.get("productId")
        mapped_k = key_map.get(raw_k, raw_k)
        tcg_prices[mapped_k] = {
            "market": bucket.get("marketPrice"),
            "low": bucket.get("lowPrice"),
            "mid": bucket.get("midPrice"),
            "high": bucket.get("highPrice"),
        }

    cm_prices: dict[str, Any] = {}
    if isinstance(cm, dict) and cm:
        cm_prices = {
            "averageSellPrice": cm.get("avg"),
            "trendPrice": cm.get("trend"),
            "lowPrice": cm.get("low"),
        }

    s = detail.get("set") or {}
    card_count = s.get("cardCount") or {}
    img_base = detail.get("image") or ""
    img_small = f"{img_base}/low.webp" if img_base else ""
    img_large = f"{img_base}/high.webp" if img_base else ""
    tcgp_url = f"https://www.tcgplayer.com/product/{tcgp_product_id}" if tcgp_product_id else ""

    return {
        "id": detail.get("id") or "",
        "name": detail.get("name") or "",
        "number": str(detail.get("localId") or ""),
        "hp": str(detail.get("hp") or ""),
        "rarity": detail.get("rarity") or "",
        "set": {
            "id": s.get("id") or "",
            "name": s.get("name") or "",
            "printedTotal": card_count.get("official") or card_count.get("total") or "",
        },
        "images": {"small": img_small, "large": img_large},
        "tcgplayer": {
            "url": tcgp_url,
            "updatedAt": tcgp.get("updated") or "",
            "prices": tcg_prices,
        },
        "cardmarket": {
            "url": "",
            "updatedAt": cm.get("updated") or "",
            "prices": cm_prices,
        },
    }


def _is_pocket_id(cid: str) -> bool:
    return bool(re.match(r"^(?:[AB]\d+[a-z]?|P-A)-", cid))


async def _query_tcgdex_fallback(
    client: httpx.AsyncClient,
    clean: str,
    num_raw: str = "",
    num_stripped: str = "",
    total_raw: str = "",
    lang: str = "en",
    max_details: int = 6,
) -> list[dict[str, Any]]:
    """Fast TCGdex v2 lookup (includes live USD TCGplayer pricing & newer sets)."""
    if not clean:
        return []
    cache_key = f"tcgdex|{lang}|{clean.lower()}|{num_stripped}|{total_raw}|{max_details}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    base_url = f"{TCGDEX_API_BASE}/{lang}/cards"
    try:
        r = await client.get(base_url, params={"name": clean}, timeout=6.0)
        if r.status_code != 200:
            return []
        rows = r.json()
        if not isinstance(rows, list) or not rows:
            return []
    except Exception:
        return []

    filtered = [x for x in rows if isinstance(x, dict) and x.get("id") and not _is_pocket_id(str(x["id"]))]
    if not filtered:
        filtered = [x for x in rows if isinstance(x, dict) and x.get("id")]

    if num_stripped:
        num_matches = [
            x for x in filtered
            if _strip_leading_zeros(str(x.get("localId") or "").upper()) == num_stripped
            or str(x.get("localId") or "").upper() == num_raw
        ]
        if num_matches:
            filtered = num_matches
        else:
            # Caller explicitly asked for a specific card number; don't confuse with unrelated prints
            return []

    # Prefer exact name matches first so we fetch the right detail cards
    target_norm = _norm_compare(clean)
    filtered.sort(key=lambda x: (0 if _norm_compare(str(x.get("name") or "")) == target_norm else 1))
    top_ids = [str(x["id"]) for x in filtered[:max_details]]

    async def _fetch_one(cid: str) -> dict[str, Any] | None:
        try:
            res = await client.get(f"{base_url}/{cid}", timeout=6.0)
            if res.status_code == 200:
                return _tcgdex_card_to_ptcg_shape(res.json())
        except Exception:
            return None
        return None

    details = [d for d in await asyncio.gather(*[_fetch_one(cid) for cid in top_ids]) if d]
    if details:
        _cache_set(cache_key, details)
    return details


def extract_price_for_variant(card_data: dict[str, Any], desired_variant: str, edition: str = "") -> dict[str, Any]:
    tcg = card_data.get("tcgplayer") or {}
    prices = tcg.get("prices") or {}
    if not prices:
        cm = card_data.get("cardmarket") or {}
        cm_prices = cm.get("prices") or {}
        avg = cm_prices.get("averageSellPrice") or cm_prices.get("trendPrice")
        return {
            "price_variant": "cardmarket_avg" if avg else "",
            "market_price": round(float(avg), 2) if avg is not None else None,
            "low_price": round(float(cm_prices["lowPrice"]), 2) if cm_prices.get("lowPrice") is not None else None,
            "mid_price": None,
            "high_price": None,
            "tcgplayer_url": tcg.get("url") or cm.get("url") or "",
            "price_updated_at": tcg.get("updatedAt") or cm.get("updatedAt") or "",
            "available_variants": [],
        }

    v = (desired_variant or "normal").lower()
    ed = (edition or "").lower()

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


def _finalize_verification(
    candidates: list[dict[str, Any]],
    match_quality: str,
    clean: str,
    card_number: str,
    num_raw: str,
    num_stripped: str,
    total_raw: str,
    set_name_guess: str,
    hp: str,
    variant: str,
    edition: str,
) -> dict[str, Any]:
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

    total_stripped = _strip_leading_zeros(total_raw) if total_raw else ""
    clean_cmp = _norm_compare(clean, strip_apostrophe=True)

    def score(c: dict[str, Any]) -> int:
        sc = 0
        s = c.get("set") or {}
        rec_cmp = _norm_compare(str(c.get("name") or ""), strip_apostrophe=True)
        if rec_cmp == clean_cmp:
            sc += 40
        elif clean_cmp and (clean_cmp in rec_cmp or rec_cmp in clean_cmp):
            sc += 15
        if num_stripped and _strip_leading_zeros(str(c.get("number", "")).upper()) == num_stripped:
            sc += 50
        if total_stripped and _strip_leading_zeros(str(s.get("printedTotal", ""))) == total_stripped:
            sc += 35
        if hp and hp.isdigit() and str(c.get("hp", "")) == hp:
            sc += 30
        if set_name_guess:
            g = _norm_compare(set_name_guess, strip_apostrophe=True)
            sn = _norm_compare(s.get("name") or "", strip_apostrophe=True)
            if g and sn and (g in sn or sn in g):
                sc += 25
        if (c.get("tcgplayer") or {}).get("prices"):
            sc += 5
        return sc

    ranked = sorted(candidates, key=score, reverse=True)
    summaries = [summarize_candidate(c, variant, edition) for c in ranked[:6]]
    best = summaries[0]

    db_flags: list[str] = []
    escalate = None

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


async def lookup_and_verify_card(
    client: httpx.AsyncClient,
    name: str,
    card_number: str = "",
    set_total: str = "",
    set_name_guess: str = "",
    hp: str = "",
    variant: str = "normal",
    edition: str = "",
    language: str = "",
) -> dict[str, Any]:
    """Lookup card in official Pokemon TCG API (with TCGdex fallback) and perform Layer-2 DB fact-checking."""
    clean = _clean_name(name)
    num_raw, total_raw = _split_card_number(card_number, set_total)
    num_stripped = _strip_leading_zeros(num_raw) if num_raw else ""
    dex_lang = _detect_tcgdex_lang(clean, language)

    candidates: list[dict[str, Any]] = []
    match_quality = "none"

    if clean:
        name_tries = [clean, *_fallback_name_variants(clean)]

        if dex_lang != "en":
            # Non-English cards (e.g. Japanese) are indexed by TCGdex language endpoints
            if num_raw:
                candidates = await _query_tcgdex_fallback(client, clean, num_raw, num_stripped, total_raw, lang=dex_lang)
                if candidates:
                    match_quality = "exact_name_num"
            if not candidates:
                candidates = await _query_tcgdex_fallback(client, clean, lang=dex_lang)
                if candidates:
                    match_quality = "name_only"
        else:
            if num_raw:
                num_clause = _build_num_clause(num_raw, num_stripped)
                for n_try in name_tries:
                    phrase = _lucene_phrase(n_try)
                    if total_raw and total_raw.isdigit():
                        q = f"name:{phrase} {num_clause} set.printedTotal:{int(total_raw)}"
                        candidates = await _query_api(client, q)
                        if candidates:
                            match_quality = "exact_name_num_total"
                            break
                    q = f"name:{phrase} {num_clause}"
                    candidates = await _query_api(client, q)
                    if candidates:
                        match_quality = "exact_name_num"
                        break

                # Fast TCGdex fallback when pokemontcg.io misses or 500s on exact name+num
                if not candidates:
                    for n_try in name_tries:
                        candidates = await _query_tcgdex_fallback(client, n_try, num_raw, num_stripped, total_raw, lang="en")
                        if candidates:
                            match_quality = "exact_name_num"
                            break

                # Last-resort number-anchored lookup using core Pokémon token (handles Trainer's Pokémon typos / missing apostrophes)
                if not candidates:
                    core = _core_pokemon_token(clean)
                    if core:
                        candidates = await _query_tcgdex_fallback(client, core, num_raw, num_stripped, total_raw, lang="en")
                        if candidates:
                            match_quality = "exact_name_num"

            # Fallback: exact name + HP
            if not candidates and hp and hp.isdigit():
                q = f"name:{_lucene_phrase(clean)} hp:{hp}"
                candidates = await _query_api(client, q)
                if candidates:
                    match_quality = "name_hp"

            # Fallback: name only (broad)
            if not candidates:
                for n_try in name_tries:
                    q = f"name:{_lucene_phrase(n_try)}"
                    candidates = await _query_api(client, q, page_size=10)
                    if candidates:
                        match_quality = "name_only"
                        break

            if not candidates:
                for n_try in name_tries:
                    candidates = await _query_tcgdex_fallback(client, n_try, lang="en")
                    if candidates:
                        match_quality = "name_only"
                        break

    return _finalize_verification(
        candidates=candidates,
        match_quality=match_quality,
        clean=clean,
        card_number=card_number,
        num_raw=num_raw,
        num_stripped=num_stripped,
        total_raw=total_raw,
        set_name_guess=set_name_guess,
        hp=hp,
        variant=variant,
        edition=edition,
    )


async def lookup_and_verify_batch(
    client: httpx.AsyncClient,
    detected_cards: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Resolve an entire batch of cards using one combined OR query when possible, with parallel fallbacks."""
    if not detected_cards:
        return []

    parsed: list[dict[str, Any]] = []
    results: list[dict[str, Any] | None] = [None] * len(detected_cards)
    batch_clauses: list[tuple[int, str]] = []

    for idx, c in enumerate(detected_cards):
        clean = _clean_name(c.get("name", ""))
        card_number = str(c.get("card_number") or "")
        set_total = str(c.get("set_total") or "")
        language = str(c.get("language") or "")
        num_raw, total_raw = _split_card_number(card_number, set_total)
        num_stripped = _strip_leading_zeros(num_raw) if num_raw else ""
        dex_lang = _detect_tcgdex_lang(clean, language)
        info = {
            "clean": clean,
            "card_number": card_number,
            "num_raw": num_raw,
            "num_stripped": num_stripped,
            "total_raw": total_raw,
            "set_name_guess": c.get("set_name_guess", ""),
            "hp": str(c.get("hp") or ""),
            "variant": c.get("variant", "normal"),
            "edition": c.get("edition", ""),
        }
        parsed.append(info)

        if clean and num_raw and dex_lang == "en":
            num_clause = _build_num_clause(num_raw, num_stripped)
            phrase = _lucene_phrase(clean)
            cached_cands = None
            match_q = "exact_name_num"
            if total_raw and total_raw.isdigit():
                q_tot = f"name:{phrase} {num_clause} set.printedTotal:{int(total_raw)}"
                cached_cands = _cache_get(f"ptcg|{q_tot}|8")
                if cached_cands:
                    match_q = "exact_name_num_total"
            if not cached_cands:
                q_num = f"name:{phrase} {num_clause}"
                cached_cands = _cache_get(f"ptcg|{q_num}|8")
            if cached_cands:
                results[idx] = _finalize_verification(
                    candidates=cached_cands,
                    match_quality=match_q,
                    **info,
                )
            else:
                batch_clauses.append((idx, f"(name:{phrase} {num_clause})"))

    # Run ONE combined OR query for all uncached English name+number cards (chunks of up to 8)
    if len(batch_clauses) >= 2:
        for start in range(0, len(batch_clauses), 8):
            chunk = batch_clauses[start : start + 8]
            combined_q = " OR ".join(clause for _, clause in chunk)
            pool = await _query_api(client, combined_q, page_size=min(60, len(chunk) * 8))
            if not pool:
                continue
            for idx, _ in chunk:
                info = parsed[idx]
                cname_cmp = _norm_compare(info["clean"], strip_apostrophe=True)
                n_raw = info["num_raw"]
                n_str = info["num_stripped"]
                matched = [
                    rec for rec in pool
                    if _norm_compare(rec.get("name") or "", strip_apostrophe=True) == cname_cmp
                    and (
                        _strip_leading_zeros(str(rec.get("number") or "").upper()) == n_str
                        or str(rec.get("number") or "").upper() == n_raw
                    )
                ]
                if not matched:
                    matched = [
                        rec for rec in pool
                        if cname_cmp in _norm_compare(rec.get("name") or "", strip_apostrophe=True)
                        and (
                            _strip_leading_zeros(str(rec.get("number") or "").upper()) == n_str
                            or str(rec.get("number") or "").upper() == n_raw
                        )
                    ]
                if matched:
                    num_clause = _build_num_clause(n_raw, n_str)
                    _cache_set(f"ptcg|name:{_lucene_phrase(info['clean'])} {num_clause}|8", matched)
                    total_str = _strip_leading_zeros(info["total_raw"]) if info["total_raw"] else ""
                    has_tot = any(
                        _strip_leading_zeros(str((rec.get("set") or {}).get("printedTotal", ""))) == total_str
                        for rec in matched
                    ) if total_str else False
                    results[idx] = _finalize_verification(
                        candidates=matched,
                        match_quality="exact_name_num_total" if has_tot else "exact_name_num",
                        **info,
                    )

    # Resolve any remaining unresolved cards in parallel (including single-card batches, Japanese cards, or fallbacks)
    pending_indices = [i for i, r in enumerate(results) if r is None]
    if pending_indices:
        fallback_tasks = [
            lookup_and_verify_card(
                client,
                name=detected_cards[i].get("name", ""),
                card_number=str(detected_cards[i].get("card_number") or ""),
                set_total=str(detected_cards[i].get("set_total") or ""),
                set_name_guess=detected_cards[i].get("set_name_guess", ""),
                hp=str(detected_cards[i].get("hp") or ""),
                variant=detected_cards[i].get("variant", "normal"),
                edition=detected_cards[i].get("edition", ""),
                language=str(detected_cards[i].get("language") or ""),
            )
            for i in pending_indices
        ]
        fallback_results = await asyncio.gather(*fallback_tasks)
        for i, ver in zip(pending_indices, fallback_results):
            results[i] = ver

    return [r for r in results if r is not None]


def _dedupe_candidates(items: list[dict[str, Any]], limit: int = 16) -> list[dict[str, Any]]:
    seen: set[tuple[str, str, str]] = set()
    out: list[dict[str, Any]] = []
    for c in items:
        s = c.get("set") or {}
        key = (
            _norm_compare(c.get("name") or "", strip_apostrophe=True),
            _norm_compare(s.get("name") or "", strip_apostrophe=True),
            _strip_leading_zeros(str(c.get("number") or "").upper()),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
        if len(out) >= limit:
            break
    return out


async def search_cards_manual(client: httpx.AsyncClient, query: str) -> list[dict[str, Any]]:
    raw = query.strip()
    if not raw:
        return []

    m = _MANUAL_NUM_RE.match(raw)
    if m:
        name_part, num_part, total_part = m.group(1), m.group(2), m.group(3)
        clean = _clean_name(name_part)
        num_raw = num_part.upper()
        num_str = _strip_leading_zeros(num_raw)
        dex_lang = _detect_tcgdex_lang(clean)
        num_clause = _build_num_clause(num_raw, num_str)

        name_tries = [clean, *_fallback_name_variants(clean)]
        ptcg_res: list[dict[str, Any]] = []
        dex_res: list[dict[str, Any]] = []

        if dex_lang == "en":
            q = f"name:{_lucene_phrase(clean)} {num_clause}"
            if total_part and total_part.isdigit():
                q += f" set.printedTotal:{int(total_part)}"
            ptcg_res, dex_res = await asyncio.gather(
                _query_api(client, q, page_size=10),
                _query_tcgdex_fallback(client, clean, num_raw, num_str, total_part or "", lang="en", max_details=8),
            )
            if not ptcg_res and not dex_res:
                for alt in name_tries[1:]:
                    alt_q = f"name:{_lucene_phrase(alt)} {num_clause}"
                    ptcg_res, dex_res = await asyncio.gather(
                        _query_api(client, alt_q, page_size=10),
                        _query_tcgdex_fallback(client, alt, num_raw, num_str, total_part or "", lang="en", max_details=8),
                    )
                    if ptcg_res or dex_res:
                        break
            if not ptcg_res and not dex_res:
                core = _core_pokemon_token(clean)
                if core:
                    dex_res = await _query_tcgdex_fallback(client, core, num_raw, num_str, total_part or "", lang="en", max_details=8)
        else:
            dex_res = await _query_tcgdex_fallback(client, clean, num_raw, num_str, total_part or "", lang=dex_lang, max_details=8)

        merged = _dedupe_candidates(ptcg_res + dex_res, limit=16)
        if merged:
            return [summarize_candidate(c) for c in merged]

    clean = _clean_name(raw)
    dex_lang = _detect_tcgdex_lang(clean)
    name_tries = [clean, *_fallback_name_variants(clean)]

    if dex_lang != "en":
        dex_res = await _query_tcgdex_fallback(client, clean, lang=dex_lang, max_details=12)
        return [summarize_candidate(c) for c in _dedupe_candidates(dex_res, limit=16)]

    ptcg_res, dex_res = await asyncio.gather(
        _query_api(client, f"name:{_lucene_phrase(clean)}", page_size=12),
        _query_tcgdex_fallback(client, clean, lang="en", max_details=10),
    )
    if not ptcg_res and not dex_res:
        for alt in name_tries[1:]:
            ptcg_res, dex_res = await asyncio.gather(
                _query_api(client, f"name:{_lucene_phrase(alt)}", page_size=12),
                _query_tcgdex_fallback(client, alt, lang="en", max_details=10),
            )
            if ptcg_res or dex_res:
                break

    merged = _dedupe_candidates(ptcg_res + dex_res, limit=16)
    return [summarize_candidate(c) for c in merged]
