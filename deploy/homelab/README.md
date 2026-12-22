# Split deployment

The home lab runs the scanner, catalog, images and notes. An always-on machine signed into Codex runs `app.worker:worker`. Neither a Codex login nor an API key belongs in the scanner container. The original local mode remains the default when `POKEBATCH_WORKER_URL` is unset.

## Worker

Run the worker with the project dependencies and Codex on PATH, under the account that owns the ChatGPT login. Use a supervisor with a private environment file. Set `VISION_PROVIDER=codex-cli`, `POKEBATCH_WORKER_PEER` to the home lab's Tailscale IPv4 address and `POKEBATCH_WORKER_TOKEN` to a new random service token. Leave `POKEBATCH_WORKER_URL` unset on this host. Bind only to the worker's tailnet IP.

```sh
.venv/bin/uvicorn app.worker:worker --host "$WORKER_TAILNET_IP" --port 18795 --no-proxy-headers --no-access-log
```

## Home lab

Copy `compose.yaml` to a private stack directory. Put `ingress.py`, `Dockerfile`, the project’s `requirements.txt`, `app/` and `static/` in its `build/` directory. Only these runtime files belong in the image build context. Create sibling `data/` and `notes/` directories writable by UID 1000. During migration, restore a consistent SQLite backup, crops, batch photos and Markdown notes before accepting writes. Use one active catalog at a time.

Use a mode-0600 `.env` in the stack directory with these settings:

- `POKEBATCH_HOST` — HTTPS hostname without scheme or path
- `CADDY_PEER` — Caddy's container IP on the external `caddy_default` network
- `OWNER_IPS` — quoted space-separated list of trusted collector devices’ exact Tailscale IPv4 addresses
- `OWNER_LOGIN` — local owner identifier assigned by the ingress after the device check
- `POKEBATCH_WORKER_URL` — `http://<worker-tailnet-ip>:18795` over the private encrypted tailnet
- `POKEBATCH_WORKER_TOKEN` — same private token as the worker

Run `docker compose up -d --build`. Do not publish the container port. This setup authorizes devices by IP, not interactive login. Anyone using an allowed device has collection access. Remove retired devices promptly. Recheck the proxy IP after Caddy recreation. The ingress requires Caddy to see the actual tailnet client address. Do not place another proxy in front of it.

Verify health and Notes over HTTPS, rejection of non-allowed clients, a scan and a voice call. The worker handles images and voice signaling, and sends collection tool requests back to the home lab during a call. Keep both machines online for AI features. If you roll back, reconcile newer data first. There is no two-way sync.
