import asyncio
import base64
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import httpx

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

_VISION_SEMAPHORE: asyncio.Semaphore | None = None


def _get_vision_semaphore() -> asyncio.Semaphore:
    global _VISION_SEMAPHORE
    if _VISION_SEMAPHORE is None:
        limit = max(1, int(os.environ.get("VISION_CONCURRENCY", "3")))
        _VISION_SEMAPHORE = asyncio.Semaphore(limit)
    return _VISION_SEMAPHORE

PRINTING_CHECK = (
    "After identifying each card, make a second visual pass for special editions, promos, collection "
    "exclusives and reprints, even when the artwork and collector number match a familiar printing. "
    "Inspect the artwork, corners, borders and fine print for small stamps, logos, overprints or edition marks. "
    "Cross-check the set symbol, numbering, copyright line and foil pattern. Describe any unfamiliar mark "
    "and its location even if you cannot identify the release. If glare or blur obscures a distinguishing "
    "detail, flag the uncertainty instead of assuming the standard printing. "
)

_BATCH_IDENTIFICATION = """You are an expert Pokémon TCG grader and cataloger.
You are inspecting a live overhead camera photo showing a batch of Pokémon cards (typically 4 to 6 cards laid out on a surface, though there may be 1 to 8, or 0 if the surface is empty).

Do NOT run any shell commands or tools. Inspect the attached image directly and return ONLY the JSON response matching the schema.

Identify EVERY distinct Pokémon card visible in the image, ordered left-to-right, top-to-bottom.

""" + PRINTING_CHECK + """
Use the matching release's set name when identifiable. Preserve the printed name and number.
Note distinguishing marks by slot in frame_notes. If the exact printing is ambiguous, lower confidence and explain what is unclear.

For EACH card, carefully read and return:
1. slot_label: Position in frame (e.g. "top-left", "top-center", "top-right", "bottom-left", "bottom-center", "bottom-right", or "center").
2. bbox: Tight bounding box [ymin, xmin, ymax, xmax] in 0-1000 normalized coordinates around the card.
3. name: Exact Pokémon / Trainer / Energy card name as printed (include suffixes like "ex", "EX", "GX", "V", "VMAX", "VSTAR", "Radiant", "Dark", "Blaine's", etc.).
4. hp: Exact printed HP digits only (e.g. "120", "330", or "" for Trainer/Energy).
5. card_number: Exact printed collector number at the bottom (e.g. "4/102", "045/198", "SWSH050", "TG05/TG30", "SV049").
6. set_total: Denominator after the slash if present (e.g. "102", "198"), else "".
7. set_name_guess: Best guess of the official set name (e.g. "Base Set", "151", "Evolving Skies", "Surging Sparks").
8. set_code_guess: Printed 3-letter set code at bottom-left if modern (e.g. "SVI", "MEW", "PAL", "OBF"), else "".
9. rarity_guess: Printed rarity (e.g. "Common", "Uncommon", "Rare", "Double Rare", "Illustration Rare", "Special Illustration Rare", "Ultra Rare", "Hyper Rare", "Holo Rare", "Promo").
10. variant: One of: "normal", "holofoil", "reverseHolofoil", "1stEditionHolofoil", "1stEditionNormal", "unlimitedHolofoil", "fullArt", "unknown".
11. edition: One of: "1st Edition", "Shadowless", "Unlimited", "Modern", "Promo".
12. language: e.g. "English", "Japanese", "Korean", etc.
13. condition_estimate: Best visual estimate from this photo: "NM", "LP", "MP", "HP", or "DMG".
14. condition_notes: Brief note on centering, visible edge whitening, creases, scratches, or glare.
15. worth_grading: Boolean — true only if the card appears to be a notable hit/vintage/chase card AND looks clean/well-centered enough to consider grading.
16. grading_notes: Short reason if worth_grading is true (or "").
"""
_BATCH_AUTHENTICATION = """17. fake_risk: Perform a strict counterfeit inspection! One of:
    - "authentic": Fonts, borders, holo pattern, texture, HP, and layout look genuine.
    - "check_closely": Glare/blur prevents full verification, OR there is a minor visual anomaly worth checking in person.
    - "suspect_fake": Clear counterfeit tells (wrong font/kerning, missing accent on "Pokémon", missing fingerprint texture on Full Art/VMAX/VSTAR/SIR/Rainbow/Gold, flat vertical rainbow gloss across entire card, impossible HP, badly saturated/thick borders, malformed energy symbols or copyright footer).
18. fake_reasons: Array of specific observations (empty array [] if authentic with no concerns).
"""
_BATCH_ASSUME_REAL = """17. fake_risk: Skip counterfeit inspection. Return "assumed_real".
18. fake_reasons: Return [].
"""
_BATCH_CONFIDENCE = """19. confidence: 0.0 to 1.0 confidence in your exact identification.

If NO Pokémon cards are visible, return {"frame_notes": "No cards detected", "cards": []}.
"""

BATCH_PROMPT = _BATCH_IDENTIFICATION + _BATCH_AUTHENTICATION + _BATCH_CONFIDENCE
ASSUME_REAL_PROMPT = _BATCH_IDENTIFICATION + _BATCH_ASSUME_REAL + _BATCH_CONFIDENCE

# Standard JSON Schema (compatible with codex --output-schema)
BATCH_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["frame_notes", "cards"],
    "properties": {
        "frame_notes": {"type": "string"},
        "cards": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "slot_label", "bbox", "name", "hp", "card_number", "set_total",
                    "set_name_guess", "set_code_guess", "rarity_guess", "variant",
                    "edition", "language", "condition_estimate", "condition_notes",
                    "worth_grading", "grading_notes", "fake_risk", "fake_reasons", "confidence",
                ],
                "properties": {
                    "slot_label": {"type": "string"},
                    "bbox": {"type": "array", "items": {"type": "integer"}},
                    "name": {"type": "string"},
                    "hp": {"type": "string"},
                    "card_number": {"type": "string"},
                    "set_total": {"type": "string"},
                    "set_name_guess": {"type": "string"},
                    "set_code_guess": {"type": "string"},
                    "rarity_guess": {"type": "string"},
                    "variant": {"type": "string"},
                    "edition": {"type": "string"},
                    "language": {"type": "string"},
                    "condition_estimate": {"type": "string"},
                    "condition_notes": {"type": "string"},
                    "worth_grading": {"type": "boolean"},
                    "grading_notes": {"type": "string"},
                    "fake_risk": {"type": "string"},
                    "fake_reasons": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number"},
                },
            },
        },
    },
}

DEEP_INSPECT_PROMPT = """You are a forensic Pokémon TCG authenticator and PSA/BGS pre-grader.
""" + PRINTING_CHECK + """
Mention relevant printing differences or uncertainty in the summary. A difference from the cataloged printing alone is not evidence of a counterfeit.
Use exactly "authentic", "check_closely", or "suspect_fake" for verdict.
Do NOT run any shell commands or tools. Inspect the attached close-up FRONT photo (and BACK photo if attached) directly and return ONLY JSON matching the schema.
Inspect typography/font weight/kerning, "Pokémon" accent, holo foil pattern, surface texture (required on Full Art/VMAX/VSTAR/SIR/Rainbow/Gold), energy symbols, centering ratio, and back blue border contrast + Pokéball detail if provided.
"""

DEEP_INSPECT_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "verdict", "confidence", "estimated_psa_grade", "centering_front",
        "summary", "red_flags", "green_flags", "condition_flaws",
    ],
    "properties": {
        "verdict": {"type": "string", "enum": ["authentic", "check_closely", "suspect_fake"]},
        "confidence": {"type": "number"},
        "estimated_psa_grade": {"type": "string"},
        "centering_front": {"type": "string"},
        "summary": {"type": "string"},
        "red_flags": {"type": "array", "items": {"type": "string"}},
        "green_flags": {"type": "array", "items": {"type": "string"}},
        "condition_flaws": {"type": "array", "items": {"type": "string"}},
    },
}


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return json.loads(text[start : end + 1])
    return json.loads(text)


def _find_bin(name: str) -> str:
    env_override = os.environ.get(f"{name.upper()}_BIN", "").strip()
    if env_override and Path(env_override).exists():
        return env_override
    found = shutil.which(name)
    if found:
        return found
    for candidate in [
        Path.home() / ".local" / "bin" / name,
        Path.home() / ".local" / "share" / "mise" / "shims" / name,
        Path("/usr/local/bin") / name,
    ]:
        if candidate.exists():
            return str(candidate)
    raise RuntimeError(f"Local harness binary '{name}' not found on PATH or ~/.local/bin.")


async def _call_codex_cli(
    prompt: str,
    images: list[tuple[str, bytes]],
    schema: dict[str, Any],
    reasoning_effort: str = "low",
) -> dict[str, Any]:
    codex_bin = _find_bin("codex")
    model = os.environ.get("CODEX_MODEL", "").strip()
    effort = (reasoning_effort or os.environ.get("CODEX_REASONING_EFFORT", "low")).strip()

    with tempfile.TemporaryDirectory(prefix="pokebatch_codex_") as tmp:
        tmp_path = Path(tmp)
        schema_file = tmp_path / "schema.json"
        out_file = tmp_path / "out.json"
        schema_file.write_text(json.dumps(schema))

        cmd = [
            codex_bin, "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--ignore-user-config",
            "--ignore-rules",
            "--no-subagents",
            "--sandbox", "read-only",
            "--output-schema", str(schema_file),
            "--output-last-message", str(out_file),
            "--color", "never",
            "-C", str(tmp_path),
        ]
        if model:
            cmd.extend(["-m", model])
        if effort:
            cmd.extend(["-c", f'model_reasoning_effort="{effort}"'])

        image_notes: list[str] = []
        for idx, (label, img_bytes) in enumerate(images):
            img_path = tmp_path / f"img_{idx}.jpg"
            img_path.write_bytes(img_bytes)
            cmd.extend(["--image", str(img_path)])
            if label:
                image_notes.append(f"Image {idx + 1}: {label}")

        full_prompt = prompt
        if image_notes:
            full_prompt += "\n\nAttached image order:\n" + "\n".join(image_notes)
        cmd.append("-")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            env={key: value for key, value in os.environ.items() if key != "POKEBATCH_WORKER_TOKEN"},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(full_prompt.encode("utf-8")),
                timeout=120.0,
            )
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError("Codex CLI timed out after 120s.")

        if out_file.exists():
            raw = out_file.read_text(encoding="utf-8").strip()
            if raw:
                return _extract_json_object(raw)

        err_msg = (stderr.decode("utf-8", errors="ignore") or stdout.decode("utf-8", errors="ignore"))[-400:]
        raise RuntimeError(f"Codex CLI failed (rc={proc.returncode}): {err_msg}")


async def _call_gemini_cli(
    prompt: str,
    images: list[tuple[str, bytes]],
    schema: dict[str, Any],
) -> dict[str, Any]:
    gemini_bin = _find_bin("gemini")
    model = os.environ.get("GEMINI_CLI_MODEL", "").strip()

    with tempfile.TemporaryDirectory(prefix="pokebatch_gemini_") as tmp:
        tmp_path = Path(tmp)
        refs: list[str] = []
        for idx, (label, img_bytes) in enumerate(images):
            img_path = tmp_path / f"img_{idx}.jpg"
            img_path.write_bytes(img_bytes)
            refs.append(f"{label} @{img_path.name}".strip())

        full_prompt = (
            f"{prompt}\n\nInspect these image file(s): {' , '.join(refs)}\n"
            f"Return ONLY valid JSON matching this schema:\n{json.dumps(schema)}"
        )
        cmd = [gemini_bin, "-p", full_prompt, "-o", "json", "--approval-mode", "plan"]
        if model:
            cmd.extend(["-m", model])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(tmp_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError("Gemini CLI timed out after 120s.")

        out_text = stdout.decode("utf-8", errors="ignore").strip()
        if proc.returncode != 0:
            err_msg = (stderr.decode("utf-8", errors="ignore") or out_text)[-400:]
            raise RuntimeError(f"Gemini CLI failed (rc={proc.returncode}): {err_msg}")

        # gemini -o json wraps response in {"response": "..."}
        try:
            envelope = _extract_json_object(out_text)
            if isinstance(envelope.get("response"), str):
                return _extract_json_object(envelope["response"])
            return envelope
        except Exception as e:
            raise RuntimeError(f"Could not parse Gemini CLI JSON output: {e} | {out_text[:250]}")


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
    return _extract_json_object(resp.json()["choices"][0]["message"]["content"])


async def _call_gemini_api(
    client: httpx.AsyncClient,
    api_key: str,
    model: str,
    prompt: str,
    images: list[tuple[str, bytes]],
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
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }
    url = f"{GEMINI_BASE}/{model}:generateContent?key={api_key}"
    resp = await client.post(url, json=payload, timeout=45.0)
    if resp.status_code != 200:
        raise RuntimeError(f"Gemini API error ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    text = data.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "{}")
    return _extract_json_object(text)


async def _dispatch_vision(
    client: httpx.AsyncClient,
    prompt: str,
    images: list[tuple[str, bytes]],
    schema: dict[str, Any],
    reasoning_effort: str = "low",
) -> dict[str, Any]:
    provider = os.environ.get("VISION_PROVIDER", "codex-cli").strip().lower()

    async with _get_vision_semaphore():
        if provider in ("codex", "codex-cli"):
            return await _call_codex_cli(prompt, images, schema, reasoning_effort=reasoning_effort)
        if provider in ("gemini-cli", "gemini_cli"):
            return await _call_gemini_cli(prompt, images, schema)
        if provider == "openai":
            key = os.environ.get("OPENAI_API_KEY", "").strip()
            model = os.environ.get("OPENAI_VISION_MODEL", "gpt-4o").strip()
            return await _call_openai_compat(client, "https://api.openai.com/v1", key, model, prompt, images)
        if provider == "openrouter":
            key = os.environ.get("OPENROUTER_API_KEY", "").strip()
            model = os.environ.get("OPENROUTER_VISION_MODEL", "google/gemini-2.5-flash").strip()
            return await _call_openai_compat(client, "https://openrouter.ai/api/v1", key, model, prompt, images)
        if provider == "gemini":
            key = os.environ.get("GEMINI_API_KEY", "").strip()
            model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
            return await _call_gemini_api(client, key, model, prompt, images)

    raise RuntimeError(f"Unknown VISION_PROVIDER '{provider}'. Use codex-cli, gemini-cli, openrouter, openai, or gemini.")


async def analyze_batch_image(
    client: httpx.AsyncClient,
    image_bytes: bytes,
    *,
    assume_real: bool = False,
) -> dict[str, Any]:
    if os.getenv("POKEBATCH_WORKER_URL"):
        from app.bridge import analyze
        return await analyze("scan", image_bytes, assume_real=assume_real)
    effort = os.environ.get("CODEX_REASONING_EFFORT", "low").strip()
    prompt = ASSUME_REAL_PROMPT if assume_real else BATCH_PROMPT
    return await _dispatch_vision(client, prompt, [("", image_bytes)], BATCH_JSON_SCHEMA, reasoning_effort=effort)


async def deep_inspect_card(
    client: httpx.AsyncClient,
    front_bytes: bytes,
    back_bytes: bytes | None,
    card_context: dict[str, Any],
) -> dict[str, Any]:
    if os.getenv("POKEBATCH_WORKER_URL"):
        from app.bridge import analyze
        fields = ("name", "official_name", "set_name", "official_set_name", "card_number",
                  "official_number", "variant", "official_hp", "hp")
        return await analyze("inspect", front_bytes, back_bytes, card={key: card_context.get(key) for key in fields})
    ctx_str = (
        f"Cataloged card context: {card_context.get('official_name') or card_context.get('name')} | "
        f"Set: {card_context.get('official_set_name') or card_context.get('set_name')} | "
        f"Number: {card_context.get('official_number') or card_context.get('card_number')} | "
        f"Variant: {card_context.get('variant')} | "
        f"Official HP: {card_context.get('official_hp') or card_context.get('hp')}"
    )
    imgs: list[tuple[str, bytes]] = [("FRONT OF CARD", front_bytes)]
    if back_bytes:
        imgs.append(("BACK OF CARD", back_bytes))
    effort = os.environ.get("CODEX_DEEP_REASONING_EFFORT", "medium").strip()
    return await _dispatch_vision(
        client,
        DEEP_INSPECT_PROMPT + "\n\n" + ctx_str,
        imgs,
        DEEP_INSPECT_JSON_SCHEMA,
        reasoning_effort=effort,
    )
