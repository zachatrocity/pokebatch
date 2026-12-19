# PokéBatch

Live multi-card (4–6 cards at a time) Pokémon TCG camera scanner with live TCGplayer market pricing, dual-layer counterfeit spotting, spoken completion cues, and a local SQLite catalog.

## Features

- **Hands-Free Batch Camera Studio:** Live overhead camera with toggleable 2×3 (6-card) / 2×2 (4-card) grid guide, rear camera + torch toggle, and automatic swap-and-settle motion detection.
- **Spoken Completion Cues:** Announces batch totals, any suspect fake alerts, and when to swap for the next batch via Web Speech + audio chimes.
- **Local CLI Harnesses & API Support:** Defaults to local `codex-cli` (`codex exec --image --output-schema`) or `gemini-cli`, with optional `openrouter`, `openai`, or `gemini` API fallbacks.
- **Live TCGplayer Pricing:** Parallel lookups against the official Pokémon TCG API (`api.pokemontcg.io`) matching exact variants (`1stEditionHolofoil`, `holofoil`, `reverseHolofoil`, `normal`, etc.) with Low/Market/High prices and direct TCGplayer links.
- **Dual-Layer Fake Spotting:**
  1. Visual forensic check (typography/kerning, `Pokémon` accent, missing texture on Full Art/VMAX/VSTAR/SIR, flat vertical rainbow holo sheen, borders, energy symbols, copyright footer).
  2. Official database cross-check (flags HP mismatches and unknown collector numbers automatically).
  3. **Card Inspector & Deep Forensic Check:** Side-by-side comparison of your cropped scan against official card artwork, print/set candidate switcher, and close-up Front + Back forensic authenticity & PSA centering/grade check.
- **SQLite Catalog & Export:** Search, filter (`Suspect / Check`, `$10+ Hits`, `Worth Grading`, `Needs Review`), undo batches, edit condition/quantity/notes, and export CSV.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Default uses local Codex CLI (ensure `codex login` is active)
# Or set VISION_PROVIDER=gemini-cli (ensure `gemini` CLI is authenticated)
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8795
```

### HTTPS for Phone Camera (Tailnet Only)

Mobile browsers require HTTPS for `getUserMedia()`. Expose privately on your tailnet with:

```bash
tailscale serve --bg --https=8447 http://127.0.0.1:8795
```
