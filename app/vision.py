import base64
import json
import os
from typing import Any

import httpx

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

BATCH_PROMPT = """You are an expert Pokémon TCG grader, authenticator, and cataloger.
You are inspecting a live overhead camera photo showing a batch of Pokémon cards (typically 4 to 6 cards laid out on a surface, though there may be 1 to 8, or 0 if the surface is empty).

Identify EVERY distinct Pokémon card visible in the image, ordered left-to-right, top-to-bottom.

For EACH card, carefully read and return:
1. slot_label: Human-friendly position in the frame (e.g. "top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right", or "center" if single).
2. bbox: Tight bounding box [ymin, xmin, ymax, xmax] in 0-1000 normalized coordinates around the card.
3. name: Exact Pokémon / Trainer / Energy card name as printed (include suffixes like "ex", "EX", "GX", "V", "VMAX", "VSTAR", "δ", "Radiant", "Dark", "Blaine's", etc.).
4. hp: Exact printed HP digits only (e.g. "120", "330", or "" for Trainer/Energy).
5. card_number: Exact printed collector number at the bottom (e.g. "4/102", "045/198", "SWSH050", "TG05/TG30", "SV049"). Read carefully!
6. set_total: The denominator after the slash if present (e.g. "102", "198"), else "".
7. set_name_guess: Best guess of the official English/Japanese set name (e.g. "Base Set", "151", "Evolving Skies", "Surging Sparks", "Crown Zenith").
8. set_code_guess: Printed 3-letter set code at bottom-left if modern (e.g. "SVI", "MEW", "PAL", "OBF", "SSP"), else "".
9. rarity_guess: Printed rarity (e.g. "Common", "Uncommon", "Rare", "Double Rare", "Illustration Rare", "Special Illustration Rare", "Ultra Rare", "Hyper Rare", "Holo Rare", "Promo").
10. variant: One of: "normal", "holofoil", "reverseHolofoil", "1stEditionHolofoil", "1stEditionNormal", "unlimitedHolofoil", "fullArt", "unknown".
11. edition: One of: "1st Edition", "Shadowless", "Unlimited", "Modern", "Promo".
12. language: e.g. "English", "Japanese", "Korean", etc.
13. condition_estimate: Best visual estimate from this photo: "NM", "LP", "MP", "HP", or "DMG".
14. condition_notes: Brief note on centering, visible edge whitening, creases, scratches, or glare.
15. worth_grading: Boolean — true only if the card appears to be a notable hit/vintage/chase card AND looks clean/well-centered enough to consider grading.
16. grading_notes: Short reason if worth_grading is true (or why not).
17. fake_risk: Strict counterfeit inspection! One of:
    - "authentic": Fonts, borders, holo pattern, texture, HP, and layout look genuine.
    - "check_closely": Glare/blur prevents full verification, OR there is a minor visual anomaly worth checking in person.
    - "suspect_fake": Clear counterfeit tells (wrong font/kerning, missing accent on "Pokémon", missing fingerprint texture on Full Art/VMAX/VSTAR/SIR/Rainbow/Gold, flat vertical rainbow gloss across entire card, impossible HP, badly saturated/thick borders, malformed energy symbols or copyright footer).
18. fake_reasons: Array of specific observations (empty array [] if authentic with no concerns).
19. confidence: 0.0 to 1.0 confidence in your exact identification.

Return strict JSON: {"frame_notes": "...", "cards": [...]}. If NO Pokémon cards are visible, return {"cards": [], "frame_notes": "No cards detected"}.
"""

BATCH_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "frame_notes": {"type": "STRING"},
        "cards": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "slot_label": {"type": "STRING"},
                    "bbox": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                    "name": {"type": "STRING"},
                    "hp": {"type": "STRING"},
                    "card_number": {"type": "STRING"},
                    "set_total": {"type": "STRING"},
                    "set_name_guess": {"type": "STRING"},
                    "set_code_guess": {"type": "STRING"},
                    "rarity_guess": {"type": "STRING"},
                    "variant": {"type": "STRING"},
                    "edition": {"type": "STRING"},
                    "language": {"type": "STRING"},
                    "condition_estimate": {"type": "STRING"},
                    "condition_notes": {"type": "STRING"},
                    "worth_grading": {"type": "BOOLEAN"},
                    "grading_notes": {"type": "STRING"},
                    "fake_risk": {"type": "STRING"},
                    "fake_reasons": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "confidence": {"type": "NUMBER"},
                },
                "required": [
                    "slot_label", "bbox", "name", "card_number", "variant",
                    "condition_estimate", "fake_risk", "fake_reasons", "confidence",
                ],
            },
        },
    },
    "required": ["cards"],
}

DEEP_INSPECT_PROMPT = """You are a forensic Pokémon TCG authenticator and PSA/BGS pre-grader.
You are given a close-up FRONT photo (and optionally a BACK photo) of a single Pokémon card.
Inspect typography/font weight/kerning, "Pokémon" accent, holo foil pattern, surface texture (required on Full Art/VMAX/VSTAR/SIR/Rainbow/Gold), energy symbols, centering ratio, and back blue border contrast + Pokéball detail if provided.
Return strict JSON with keys: verdict ("authentic"|"check_closely"|"suspect_fake"), confidence (0-1), estimated_psa_grade, centering_front, summary, red_flags (list), green_flags (list), condition_flaws (list).
"""

DEEP_INSPECT_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "verdict": {"type": "STRING"},
        "confidence": {"type": "NUMBER"},
        "estimated_psa_grade": {"type": "STRING"},
        "centering_front": {"type": "STRING"},
        "summary": {"type": "STRING"},
        "red_flags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "green_flags": {"type": "ARRAY", "items": {"type": "STRING"}},
        "condition_flaws": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["verdict", "confidence", "summary", "red_flags", "green_flags", "condition_flaws"],
}


async def _call_openai_compat(
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    images: list[tuple[str, bytes]],
) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for label, img_bytes in images:
        if label:
            content.append({"type": "text", "text": label})
        b64 = base64.b64encode(img_bytes).decode("ascii")
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})

    resp = await client.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": content}],
        },
        timeout=50.0,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Vision API error ({resp.status_code}): {resp.text[:300]}")
    text = resp.json()["choices"][0]["message"]["content"]
    return json.loads(text)


async def _call_gemini(
    client: httpx.AsyncClient,
    api_key: str,
    model: str,
    prompt: str,
    images: list[tuple[str, bytes]],
    schema: dict[str, Any],
) -> dict[str, Any]:
    parts: list[dict[str, Any]] = [{"text": prompt}]
    for label, img_bytes in images:
        if label:
            parts.append({"text": label})
        parts.append({
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(img_bytes).decode("ascii"),
            }
        })
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": schema,
        },
    }
    url = f"{GEMINI_BASE}/{model}:generateContent?key={api_key}"
    resp = await client.post(url, json=payload, timeout=45.0)
    if resp.status_code != 200:
        raise RuntimeError(f"Gemini API error ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    text = (
        data.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [{}])[0]
        .get("text", "{}")
    )
    return json.loads(text)


async def _dispatch_vision(
    client: httpx.AsyncClient,
    prompt: str,
    images: list[tuple[str, bytes]],
    schema: dict[str, Any],
) -> dict[str, Any]:
    # Priority: explicit VISION_PROVIDER, else OpenAI -> OpenRouter -> Gemini
    provider = os.environ.get("VISION_PROVIDER", "").strip().lower()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()

    if provider == "openai" or (not provider and openai_key):
        model = os.environ.get("OPENAI_VISION_MODEL", "gpt-4o").strip()
        return await _call_openai_compat(client, "https://api.openai.com/v1", openai_key, model, prompt, images)
    if provider == "openrouter" or (not provider and openrouter_key):
        model = os.environ.get("OPENROUTER_VISION_MODEL", "google/gemini-2.5-flash").strip()
        return await _call_openai_compat(client, "https://openrouter.ai/api/v1", openrouter_key, model, prompt, images)
    if gemini_key:
        model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
        return await _call_gemini(client, gemini_key, model, prompt, images, schema)
    raise RuntimeError("No vision API key configured (set GEMINI_API_KEY, OPENAI_API_KEY, or OPENROUTER_API_KEY in .env).")


async def analyze_batch_image(
    client: httpx.AsyncClient,
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
) -> dict[str, Any]:
    return await _dispatch_vision(client, BATCH_PROMPT, [("", image_bytes)], BATCH_SCHEMA)


async def deep_inspect_card(
    client: httpx.AsyncClient,
    front_bytes: bytes,
    back_bytes: bytes | None,
    card_context: dict[str, Any],
) -> dict[str, Any]:
    ctx_str = (
        f"Cataloged card context: {card_context.get('official_name') or card_context.get('name')} | "
        f"Set: {card_context.get('official_set_name') or card_context.get('set_name')} | "
        f"Number: {card_context.get('official_number') or card_context.get('card_number')} | "
        f"Variant: {card_context.get('variant')} | "
        f"Official HP: {card_context.get('official_hp') or card_context.get('hp')}"
    )
    imgs: list[tuple[str, bytes]] = [("FRONT OF CARD:", front_bytes)]
    if back_bytes:
        imgs.append(("BACK OF CARD:", back_bytes))
    return await _dispatch_vision(client, DEEP_INSPECT_PROMPT + "\n\n" + ctx_str, imgs, DEEP_INSPECT_SCHEMA)
