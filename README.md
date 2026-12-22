<div align="center">

# PokéBatch 2.0 · Alpha

**Scan. Sort. Keep talking.**

Scan 4–6 Pokémon cards at a time. Ask Live Chat to point out the best hit, spot duplicates, and help sort your next stack.

[![PokéBatch highlights the top card and labels the trade, value, and binder piles](docs/screenshots/pokebatch-alpha.gif)](https://github.com/zachatrocity/pokebatch/releases/download/v2.0.0-alpha.3/Pokebatch-launch.mp4)

[**Full demo with sound · 50s**](https://github.com/zachatrocity/pokebatch/releases/download/v2.0.0-alpha.3/Pokebatch-launch.mp4) · [Vertical cut · 27s](https://github.com/zachatrocity/pokebatch/releases/download/v2.0.0-alpha.3/Pokebatch-vertical.mp4) · [Try the alpha](#quick-start) · [Release notes](https://github.com/zachatrocity/pokebatch/releases/tag/v2.0.0-alpha.3)

*Recorded with the alpha UI and a real Live Chat response. Cards and prices are fictional.*

</div>

## Take it for a spin

Start the camera, lay out your cards, and open **Live Chat**. You can keep swapping batches while the scanner works. Chat groups results that arrive close together and waits briefly for a pause before speaking.

| Try saying | What happens |
| --- | --- |
| “Turn on auto-scan.” | The camera captures each new layout once your hands are clear. Say “Pause auto-scan” to stop new captures while pending scans finish. |
| “Highlight the most valuable card.” | The matching tile lights up in the displayed batch. |
| “Which ones do I already own?” | Check earlier copies by catalog ID, language, edition, and finish. Uncertain matches go to review. |
| “Sort these with a five-dollar threshold.” | Colored labels show where each card goes. Change the cutoff or turn sorting off in **Session**. |
| “What am I holding right now?” | Chat takes one snapshot if the scanner camera is on. It stays out of the catalog. |
| “How did we do?” | Get a recap with the session total, top card, new printings, and duplicates. |
| “Undo that batch.” | Confirm the displayed batch number before deletion. Capture numbers show submission order, but results can finish out of order. |

<details>
<summary><strong>How sorting and sessions work</strong></summary>

**Review** comes first for flagged, unpriced, or uncertain cards. **Value** takes cards at or above your threshold. Below it, new printings go to **Binder** and duplicates go to **Trade**, or **Bulk** under $1. Prices are estimates. A matching printing could be a second copy or an accidental rescan.

**Session → Recap** works without a call. This tab remembers up to 500 successful batches across reloads. The next batch starts a fresh tally. **New session** resets the tally and keeps your catalog intact.

</details>

## How the scanner works

Scanning binders one card at a time on a phone app takes forever. **PokéBatch** turns any overhead webcam or phone camera into a hands-free **4–6 card batch station**:

1. Lay 4–6 cards on a dark surface inside the 2×3 or 2×2 guide.
2. Auto-Scan watches for motion, waits for your hand to clear, and captures a full-res frame.
3. Vision AI identifies every card, crops each one individually, and checks for visual counterfeit tells.
4. Parallel REST lookups pull live **TCGplayer** & **Cardmarket** pricing, cross-check official HP/collector numbers, and speak the batch total out loud so you never have to look at the screen before swapping the next 6 cards.

```mermaid
flowchart LR
    A[Overhead Webcam<br/>4–6 Cards] -->|Auto-Scan Motion Detect| B[Vision AI<br/>codex-cli / gemini-cli / API]
    B -->|Per-Card Crops + Visual Checks| C[Parallel REST Pricing<br/>pokemontcg.io + TCGdex]
    C -->|6h SQLite Cache + Official Cross-Check| D[(Local SQLite Catalog)]
    D --> E[Voice Readout + Live UI<br/>CSV & Skanit Export]
```

---

## Features

### Hands-Free Batch Camera Studio
- **Frame the shot.** Start the camera and choose **4:3 landscape** or **16:9 wide** to keep the frame horizontal while rotating in 90° steps. Fixed ratios crop the center without stretching. **Full frame** keeps every edge and turns portrait with the camera. Square and portrait ratios are also available.
- **Adjust the camera.** **Flip H** mirrors left/right and **Flip V** mirrors top/bottom. Use the camera picker to switch devices when more than one is available. The scanner and close-up inspector share your saved framing. **Reset** restores 4:3 with no flips or rotation.
- **Grid guides** for four or six cards, optional torch, and photo upload.
- **Swap-and-settle Auto-Scan** detects when you swap cards, waits for the frame to stabilize, and triggers automatically.
- **Spoken completion cues** announce batch totals, high-value hits, counterfeit warnings, and when to swap the next batch via Web Speech + audio chimes.

### Live Chat with Codex (experimental)

Choose **Live Chat** and allow microphone access. Ask “What was the best hit in that batch?” or “Do I already have a Lapras?” **Mute** pauses microphone input; **End chat** releases the microphone and restores the normal **Readout** setting. Scanning works independently.

- Requires a voice-enabled ChatGPT login (`codex login`) on the host and a Codex CLI with realtime v3 (tested with 0.179.0). Uses Codex plan limits, not an OpenAI API key. One call at a time.
- Ask “Is there glare on the top left card?” or “Look at batch 12 again. Did we miss a card?” Live Chat can inspect the full saved batch photo, not just individual crops. It uses the latest batch unless you specify another.
- Live Chat can search the web through Codex without asking each time. Try “What have graded copies of this card sold for recently?” Chat is instructed to use public card details in searches, keep private notes and holdings out of queries, and name its sources. Web results don’t change saved catalog prices.
- Microphone audio goes to OpenAI via WebRTC. Chat receives scan metadata automatically and can request saved batch photos, catalog lookups, and notes as needed. Live Chat can control scanning and edit your shared notes. When you ask for a live view, it sends one snapshot from the active scanner camera to OpenAI without another prompt. It cannot turn on the camera or stream video. Undo still requires confirmation.
- By default use `http://127.0.0.1:8796` or `http://localhost:8796`. For Tailscale Serve, set `POKEBATCH_VOICE_ORIGIN` to the exact HTTPS origin including the port (no trailing slash) and `POKEBATCH_VOICE_USER` to the allowed Tailscale login in `.env`, then restart. Only use this behind Tailscale Serve with the app bound to loopback. The identity header must come from the trusted proxy.

### Collection notes

**Notes** edits one plain Markdown file, `notes/collection.md`, created on first save. It autosaves as you type. The file is excluded from Git and uses the same localhost or Tailscale owner access as Live Chat.

Start **Live Chat** from Notes or the scanner. Try “Make a checklist for my Team Rocket set,” “Check off Wobbuffet,” or “Which cards are still missing from my list?” Chat reads saved notes on demand and can append or change individual passages. If another edit arrives while you have an unsaved draft, autosave pauses and both versions are shown.

### Fast Parallel Pricing & Multi-Language Matching
- Queries **`api.pokemontcg.io`** and **`api.tcgdex.net`** concurrently over a persistent HTTP/2 client with a **6-hour SQLite price cache**.
- Matches exact print variants (`1stEditionHolofoil`, `holofoil`, `reverseHolofoil`, `normal`, etc.) with Low / Market / High prices and direct TCGplayer links.
- Handles special-character card names (`Team Rocket's Wobbuffet`, `Misty's Lapras`, `Farfetch'd`, `Pikachu & Zekrom-GX`, `Flabébé`, `Nidoran♀`, promo/gallery numbers) and routes non-English cards (e.g. Japanese) to language-specific TCGdex endpoints.

### Dual-Layer Counterfeit Spotting & Webcam Deep Inspect
For trusted cards, toggle **Assume real** above the scanner. New scans and uploads still get matched and priced, but skip counterfeit warnings and show **Assumed Real** instead of **Verified Real**. This browser remembers your choice. You can still run Deep Inspect or mark an individual card real or fake.

- **Pass 1 — Batch Visual Forensics:** Flags typography/kerning errors, missing `é` accents, missing texture on Full Art / VMAX / VSTAR / SIR, vertical rainbow sheen, border issues, and energy symbol anomalies.
- **Pass 2 — Database Cross-Check:** Automatically flags HP mismatches and unmatched collector numbers against official card records.
- **Pass 3 — Inline Webcam Deep Forensic Check:** Open any card in the Inspector to snap close-up **Front & Back** photos straight from your webcam for texture, font, blue-back contrast, and PSA centering/grade analysis (Auto-Scan pauses automatically while inspecting).

### Catalog, Visual Re-Match & Export
- Searchable SQLite catalog with quick filters (**Suspect / Check**, **$10+ Hits**, **Worth Grading**, **Needs Review**), batch history + one-click undo, and **multi-select bulk delete** (with Shift+click range selection).
- **2-column visual TCG search grid** inside the Card Inspector to switch matched prints at a glance.
- **Export to CSV** or **Export to Skanit JSON** (maps cards to exact TCGdex IDs and merges cleanly into an existing `skanit_backup_*.json`).

---

## Screenshots

### Live Scanner
![PokéBatch Live Multi-Card Scanner](docs/screenshots/live-scanner.jpg)

### Catalog & Value Tracking
![PokéBatch Catalog](docs/screenshots/catalog.jpg)

### Card Inspector — Side-by-Side Comparison & Webcam Deep Forensic Check
![PokéBatch Card Inspector](docs/screenshots/inspector.jpg)

---

## Quick Start

> [!IMPORTANT]
> Test **v2.0.0-alpha.3** in a separate checkout with a fresh catalog and notebook. Keep your existing service running. The examples use separate ports for the alpha.

### 1. Install

```bash
git clone --branch v2.0.0-alpha.3 https://github.com/zachatrocity/pokebatch.git pokebatch-alpha
cd pokebatch-alpha
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

### 2. Choose a Vision Backend (`.env`)

PokéBatch works out of the box with local CLI harnesses (no separate API billing needed if you already have a subscription) or standard vision APIs:

| `VISION_PROVIDER` | Requirements | Notes |
|---|---|---|
| `codex-cli` *(default)* | `codex` CLI logged in (`codex login`) | Uses `codex exec --image --output-schema` |
| `gemini-cli` | `gemini` CLI authenticated | Local Gemini CLI harness |
| `openrouter` | `OPENROUTER_API_KEY` | Default model: `google/gemini-2.5-flash` |
| `openai` | `OPENAI_API_KEY` | Default model: `gpt-4o` |
| `gemini` | `GEMINI_API_KEY` | Default model: `gemini-2.5-flash` |

Optional: set `POKEMONTCG_API_KEY` ([free key](https://dev.pokemontcg.io/)) for higher Pokémon TCG API rate limits.

### 3. Run

```bash
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8796
```

Open **http://127.0.0.1:8796** in your browser.

### Mobile Camera over HTTPS (Tailscale)

For a separate scanner host and Codex worker, see the [private home-lab deployment guide](deploy/homelab/README.md).

Mobile browsers require HTTPS for webcam (`getUserMedia`) access. Expose PokéBatch privately on your tailnet with zero port forwarding:

```bash
tailscale serve --bg --https=8448 http://127.0.0.1:8796
```

> **Security note:** PokéBatch has no built-in authentication and is designed to bind to `127.0.0.1` only (or stay behind a private Tailscale tailnet). Do not expose it directly to the public internet.

---

## Project Structure

```text
pokebatch/
├── app/
│   ├── main.py       # FastAPI routes, batch scan pipeline, CSV/Skanit endpoints
│   ├── insights.py   # Printing matches, sorting rules and session totals
│   ├── voice.py      # Codex Live signaling and tools
│   ├── notes.py      # Shared Markdown notebook
│   ├── vision.py     # Multi-provider vision adapter (CLI harnesses + REST APIs)
│   ├── tcg_api.py    # Parallel pokemontcg.io + TCGdex pricing & special-char matching
│   ├── db.py         # SQLite WAL schema, catalog queries, 6h price cache
│   └── skanit.py     # Skanit JSON export & backup merge
├── static/
│   ├── index.html    # Single-page dark-mode studio UI
│   ├── companion.js  # Scanner actions and session UI
│   ├── voice.js      # WebRTC audio and captions
│   ├── notes.js      # Autosaving editor
│   └── app.js        # Camera, auto-scan motion loop, voice cues, inspector & bulk actions
├── docs/screenshots/ # README screenshots
├── .env.example
└── requirements.txt
```

## License

[MIT](LICENSE)
