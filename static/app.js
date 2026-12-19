const state = {
  stream: null, facingMode: "environment", torchOn: false, gridMode: 6,
  voiceOn: true, autoScan: false, scanning: false,
  lastFrameData: null, lastScannedRef: null, stableSince: 0,
  hasSwappedSinceScan: true, lastBatchId: null,
  catalogFilter: "all", catalogQuery: "", cardsCache: [], audioCtx: null,
};
const $ = (id) => document.getElementById(id);
function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[m]));
}
document.querySelectorAll("nav.tabs button").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("nav.tabs button").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $("tab-" + btn.dataset.tab).classList.add("active");
    if (btn.dataset.tab === "catalog") loadCatalog();
    if (btn.dataset.tab === "batches") loadBatches();
  });
});
function unlockAudio() {
  if (!state.audioCtx) { const AC = window.AudioContext || window.webkitAudioContext; if (AC) state.audioCtx = new AC(); }
  if (state.audioCtx && state.audioCtx.state === "suspended") state.audioCtx.resume();
}
function playChime(kind) {
  try {
    unlockAudio(); if (!state.audioCtx) return;
    const ctx = state.audioCtx, now = ctx.currentTime;
    const freqs = kind === "warn" ? [440, 330] : kind === "snap" ? [880] : [587.33, 880];
    freqs.forEach((f, i) => {
      const osc = ctx.createOscillator(), gain = ctx.createGain();
      osc.type = kind === "warn" ? "sawtooth" : "sine";
      osc.frequency.setValueAtTime(f, now + i * 0.11);
      gain.gain.setValueAtTime(0.12, now + i * 0.11);
      gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.11 + 0.18);
      osc.connect(gain); gain.connect(ctx.destination);
      osc.start(now + i * 0.11); osc.stop(now + i * 0.11 + 0.2);
    });
  } catch (e) {}
}
function speak(text) {
  if (!state.voiceOn || !("speechSynthesis" in window)) return;
  try { window.speechSynthesis.cancel(); const u = new SpeechSynthesisUtterance(text); u.rate = 1.06; window.speechSynthesis.speak(u); } catch (e) {}
}
function updateHeaderStats(stats) {
  if (!stats) return;
  $("hdr-count").textContent = stats.total_cards + " card" + (stats.total_cards === 1 ? "" : "s");
  $("hdr-value").textContent = "$" + Number(stats.total_value || 0).toFixed(2);
  const f = $("hdr-flagged");
  if (stats.flagged_count > 0) { f.style.display = ""; f.textContent = stats.flagged_count + " flagged"; }
  else { f.style.display = "none"; }
}
function setStatus(phase, text) { $("status-badge").className = "status-badge " + phase; $("status-text").textContent = text; }
async function startCamera() {
  unlockAudio();
  if (state.stream) state.stream.getTracks().forEach((t) => t.stop());
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: state.facingMode }, width: { ideal: 1920 }, height: { ideal: 1080 } }, audio: false });
    state.stream = stream;
    const vid = $("cam"); vid.srcObject = stream; await vid.play();
    $("cam-placeholder").classList.add("hidden");
    $("btn-scan-now").disabled = false; $("btn-auto-toggle").disabled = false;
    setStatus("ready", "Camera live — ready");
    const track = stream.getVideoTracks()[0];
    const caps = track.getCapabilities ? track.getCapabilities() : {};
    $("btn-torch").style.display = caps.torch ? "" : "none";
  } catch (err) { alert("Could not start camera: " + err.message); }
}
$("btn-start-cam").addEventListener("click", startCamera);
$("btn-flip").addEventListener("click", () => { state.facingMode = state.facingMode === "environment" ? "user" : "environment"; if (state.stream) startCamera(); });
$("btn-torch").addEventListener("click", async () => {
  if (!state.stream) return; const track = state.stream.getVideoTracks()[0]; state.torchOn = !state.torchOn;
  try { await track.applyConstraints({ advanced: [{ torch: state.torchOn }] }); $("btn-torch").classList.toggle("on", state.torchOn); } catch (e) {}
});
$("btn-grid").addEventListener("click", () => {
  const ov = $("grid-overlay");
  if (state.gridMode === 6) { state.gridMode = 4; $("btn-grid").textContent = "Grid: 4"; ov.className = "grid-overlay grid-2x2"; ov.innerHTML = "<div class=\"grid-slot\"></div>".repeat(4); }
  else if (state.gridMode === 4) { state.gridMode = 0; $("btn-grid").textContent = "Grid: OFF"; ov.className = "grid-overlay hidden"; }
  else { state.gridMode = 6; $("btn-grid").textContent = "Grid: 6"; ov.className = "grid-overlay grid-2x3"; ov.innerHTML = "<div class=\"grid-slot\"></div>".repeat(6); }
});
$("btn-voice").addEventListener("click", () => {
  unlockAudio(); state.voiceOn = !state.voiceOn;
  $("btn-voice").textContent = state.voiceOn ? "Voice: ON" : "Voice: OFF";
  $("btn-voice").classList.toggle("on", state.voiceOn);
});
function getMotionPixels() {
  const vid = $("cam"); if (!vid || vid.readyState < 2) return null;
  const mc = $("motion-canvas"), ctx = mc.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(vid, 0, 0, mc.width, mc.height);
  return ctx.getImageData(0, 0, mc.width, mc.height).data;
}
function frameDiff(a, b) {
  if (!a || !b || a.length !== b.length) return 999;
  let diff = 0, count = 0;
  for (let i = 0; i < a.length; i += 16) { diff += Math.abs(a[i] - b[i]) + Math.abs(a[i+1] - b[i+1]) + Math.abs(a[i+2] - b[i+2]); count += 3; }
  return diff / count;
}
setInterval(() => {
  if (!state.autoScan || !state.stream || state.scanning) return;
  const cur = getMotionPixels(); if (!cur) return;
  const deltaPrev = state.lastFrameData ? frameDiff(cur, state.lastFrameData) : 0;
  state.lastFrameData = new Uint8ClampedArray(cur);
  const now = Date.now();
  if (!state.hasSwappedSinceScan && state.lastScannedRef) {
    const diffFromLast = frameDiff(cur, state.lastScannedRef);
    if (diffFromLast > 16 || deltaPrev > 12) { state.hasSwappedSinceScan = true; state.stableSince = 0; setStatus("moving", "Swap detected — lay cards & hold still..."); }
    else { setStatus("done", "Done — swap cards for next batch"); }
    return;
  }
  if (deltaPrev > 5.5) { state.stableSince = 0; setStatus("moving", "Moving — waiting for hands to clear..."); }
  else {
    if (!state.stableSince) state.stableSince = now;
    const held = now - state.stableSince, need = 1200;
    if (held >= need) { state.stableSince = 0; captureAndScan(cur); }
    else { setStatus("settling", "Steady — scanning in " + ((need - held) / 1000).toFixed(1) + "s..."); }
  }
}, 180);
$("btn-auto-toggle").addEventListener("click", () => {
  unlockAudio(); state.autoScan = !state.autoScan;
  const btn = $("btn-auto-toggle");
  btn.textContent = state.autoScan ? "Auto-Scan: ON" : "Auto-Scan: OFF";
  btn.classList.toggle("success", state.autoScan);
  if (state.autoScan) { state.hasSwappedSinceScan = true; state.stableSince = 0; setStatus("ready", "Auto-Scan ON — lay 4–6 cards"); speak("Auto scan enabled. Lay down 4 to 6 cards."); }
  else { setStatus("ready", "Manual mode — tap Scan Batch Now"); }
});
async function captureAndScan(refPixels) {
  if (state.scanning || !state.stream) return;
  const vid = $("cam"), cap = $("capture-canvas");
  cap.width = vid.videoWidth || 1920; cap.height = vid.videoHeight || 1080;
  cap.getContext("2d").drawImage(vid, 0, 0, cap.width, cap.height);
  const fl = $("shutter-flash"); fl.classList.add("flash"); setTimeout(() => fl.classList.remove("flash"), 60);
  playChime("snap");
  const snapRef = refPixels ? new Uint8ClampedArray(refPixels) : getMotionPixels();
  const blob = await new Promise((res) => cap.toBlob(res, "image/jpeg", 0.9));
  await uploadBatchBlob(blob, snapRef);
}
$("btn-scan-now").addEventListener("click", () => { unlockAudio(); captureAndScan(null); });
async function handleFileInput(ev) { const f = ev.target.files && ev.target.files[0]; ev.target.value = ""; if (!f) return; unlockAudio(); await uploadBatchBlob(f, null); }
$("file-upload").addEventListener("change", handleFileInput);
$("file-upload-2").addEventListener("change", handleFileInput);
async function uploadBatchBlob(blob, snapRef) {
  state.scanning = true; $("btn-scan-now").disabled = true;
  setStatus("scanning", "Identifying cards, pricing & checking fakes...");
  try {
    const fd = new FormData(); fd.append("image", blob, "batch.jpg");
    const resp = await fetch("/api/scan-batch", { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Scan failed");
    if (data.stats) updateHeaderStats(data.stats);
    const banner = $("spoken-banner"); banner.style.display = "flex"; $("spoken-text").textContent = data.spoken_summary || "Scan complete.";
    if (data.card_count > 0) {
      state.lastBatchId = data.batch_id; state.lastScannedRef = snapRef; state.hasSwappedSinceScan = false;
      $("btn-undo-last").style.display = "";
      banner.className = "spoken-banner " + (data.flagged_count > 0 ? "warn" : "ok");
      playChime(data.flagged_count > 0 ? "warn" : "ok"); speak(data.spoken_summary);
      setStatus("done", "Done! " + data.card_count + " logged — swap next batch");
      renderLastBatch(data);
    } else {
      state.hasSwappedSinceScan = true; $("btn-undo-last").style.display = "none";
      banner.className = "spoken-banner warn"; playChime("warn"); speak(data.spoken_summary || "No cards detected.");
      setStatus("ready", "No cards detected — adjust & retry");
    }
  } catch (err) { setStatus("ready", "Scan error — retry"); alert("Scan failed: " + err.message); }
  finally { state.scanning = false; if (state.stream) $("btn-scan-now").disabled = false; }
}
$("btn-undo-last").addEventListener("click", async () => {
  if (!state.lastBatchId || !confirm("Undo the last scanned batch and delete its cards?")) return;
  const r = await fetch("/api/batches/" + state.lastBatchId, { method: "DELETE" });
  if (r.ok) { const d = await r.json(); updateHeaderStats(d.stats); state.lastBatchId = null; state.hasSwappedSinceScan = true; $("last-batch-section").style.display = "none"; $("spoken-banner").style.display = "none"; setStatus("ready", "Last batch undone — ready"); }
});
function effectiveAuth(c) {
  if (c.user_auth_status === "verified_real") return { code: "authentic", label: "Verified Real" };
  if (c.user_auth_status === "confirmed_fake") return { code: "suspect_fake", label: "Confirmed Fake" };
  if (c.fake_risk === "suspect_fake") return { code: "suspect_fake", label: "Suspect Fake" };
  if (c.fake_risk === "check_closely") return { code: "check_closely", label: "Check Closely" };
  return { code: "authentic", label: "Authentic" };
}
function cardTileHTML(c) {
  const auth = effectiveAuth(c);
  const cls = auth.code === "suspect_fake" ? "suspect" : auth.code === "check_closely" ? "check" : "";
  const img = c.crop_path || c.official_image_url || "";
  const title = c.official_name || c.name;
  const setLabel = c.official_set_name || c.set_name || "Unknown Set";
  const numLabel = c.official_number || c.card_number || "?";
  const priceText = c.market_price != null ? "$" + Number(c.market_price).toFixed(2) : "No price";
  return '<div class="card-tile ' + cls + '" data-card-id="' + c.id + '">' +
    '<div class="card-thumb-wrap">' + (img ? '<img src="' + img + '" loading="lazy" />' : "") +
    '<span class="badge-overlay ' + auth.code + '">' + auth.label + '</span>' +
    '<span class="price-overlay">' + priceText + '</span></div>' +
    '<div class="card-meta"><div class="card-title">' + escapeHtml(title) + '</div>' +
    '<div class="card-sub">' + escapeHtml(setLabel) + ' #' + escapeHtml(numLabel) + '</div>' +
    '<div class="card-tags"><span class="tag">' + escapeHtml(c.price_variant || c.variant || "normal") + '</span>' +
    '<span class="tag">' + escapeHtml(c.condition_estimate || "NM") + '</span>' +
    (c.quantity > 1 ? '<span class="tag">x' + c.quantity + '</span>' : "") +
    (c.worth_grading ? '<span class="tag grade">Grade?</span>' : "") + '</div></div></div>';
}
function renderLastBatch(data) {
  $("last-batch-section").style.display = "";
  $("last-batch-title").textContent = "Batch #" + data.batch_id + " (" + data.card_count + " cards)";
  $("last-batch-total").textContent = "$" + Number(data.total_value || 0).toFixed(2);
  const grid = $("last-batch-grid");
  grid.innerHTML = data.cards.map(cardTileHTML).join("");
  grid.querySelectorAll(".card-tile").forEach((el) => {
    const card = data.cards.find((c) => c.id === Number(el.dataset.cardId));
    el.addEventListener("click", () => openInspector(card));
  });
}
async function loadCatalog() {
  const params = new URLSearchParams({ q: state.catalogQuery, filter: state.catalogFilter });
  const r = await fetch("/api/cards?" + params.toString()); const d = await r.json();
  state.cardsCache = d.cards || []; updateHeaderStats(d.stats);
  const grid = $("catalog-grid");
  if (!state.cardsCache.length) { grid.innerHTML = '<div style="color:var(--muted);padding:24px;text-align:center;grid-column:1/-1;">No cards match this filter yet.</div>'; return; }
  grid.innerHTML = state.cardsCache.map(cardTileHTML).join("");
  grid.querySelectorAll(".card-tile").forEach((el) => {
    const card = state.cardsCache.find((c) => c.id === Number(el.dataset.cardId));
    el.addEventListener("click", () => openInspector(card));
  });
}
$("catalog-search").addEventListener("input", (e) => { state.catalogQuery = e.target.value; loadCatalog(); });
document.querySelectorAll(".filter-pills .pill").forEach((p) => {
  p.addEventListener("click", () => {
    document.querySelectorAll(".filter-pills .pill").forEach((x) => x.classList.remove("active"));
    p.classList.add("active"); state.catalogFilter = p.dataset.filter; loadCatalog();
  });
});
async function loadBatches() {
  const r = await fetch("/api/batches"); const d = await r.json();
  const list = $("batches-list"), batches = d.batches || [];
  if (!batches.length) { list.innerHTML = '<div style="color:var(--muted);padding:24px;text-align:center;">No batches scanned yet.</div>'; return; }
  list.innerHTML = batches.map((b) => '<div class="batch-item"><a href="' + b.image_path + '" target="_blank"><img src="' + b.image_path + '" /></a>' +
    '<div style="flex:1;min-width:0;"><div style="font-weight:700;font-size:14px;">Batch #' + b.id + ' · ' + b.card_count + ' cards · <span style="color:var(--green)">$' + Number(b.total_value || 0).toFixed(2) + '</span></div>' +
    '<div style="font-size:12px;color:var(--muted);margin-top:3px;">' + escapeHtml(b.summary_text || "") + '</div>' +
    '<div style="font-size:11px;color:var(--muted);margin-top:3px;">' + new Date(b.created_at).toLocaleString() + '</div></div>' +
    '<button class="btn danger sm" data-del-batch="' + b.id + '">Undo</button></div>').join("");
  list.querySelectorAll("[data-del-batch]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!confirm("Delete this entire batch and its cards?")) return;
      const resp = await fetch("/api/batches/" + btn.dataset.delBatch, { method: "DELETE" });
      if (resp.ok) { const res = await resp.json(); updateHeaderStats(res.stats); loadBatches(); }
    });
  });
}
function closeModal() { $("modal-backdrop").classList.remove("open"); }
$("modal-backdrop").addEventListener("click", (e) => { if (e.target === $("modal-backdrop")) closeModal(); });
function openInspector(c) {
  if (!c) return;
  const auth = effectiveAuth(c);
  const boxCls = auth.code === "suspect_fake" ? "danger" : auth.code === "check_closely" ? "warn" : "ok";
  const title = c.official_name || c.name;
  const setLabel = c.official_set_name || c.set_name || "Unknown Set";
  const numLabel = c.official_number || c.card_number || "?";
  const deep = c.deep_inspect;
  const reasonsHtml = (c.fake_reasons && c.fake_reasons.length)
    ? '<ul class="reason-list">' + c.fake_reasons.map((r) => "<li>" + escapeHtml(r) + "</li>").join("") + "</ul>"
    : '<div style="font-size:13px;">No visual or database counterfeit tells detected in batch scan.</div>';
  const deepHtml = deep ? '<div style="margin-top:6px;padding-top:8px;border-top:1px solid var(--border);font-size:13px;"><div><b>Deep Verdict:</b> ' + escapeHtml(deep.verdict) + ' · <b>Est. Grade:</b> ' + escapeHtml(deep.estimated_psa_grade || "—") + ' · <b>Centering:</b> ' + escapeHtml(deep.centering_front || "—") + '</div><div style="margin-top:4px;">' + escapeHtml(deep.summary || "") + '</div>' + (deep.red_flags && deep.red_flags.length ? '<div style="color:#fca5a5;margin-top:4px;"><b>Red flags:</b> ' + escapeHtml(deep.red_flags.join("; ")) + '</div>' : "") + (deep.condition_flaws && deep.condition_flaws.length ? '<div style="color:#fcd34d;margin-top:4px;"><b>Condition flaws:</b> ' + escapeHtml(deep.condition_flaws.join("; ")) + '</div>' : "") + '</div>' : "";
  const candsHtml = (c.candidates && c.candidates.length > 1) ? '<div style="font-size:12px;color:var(--muted);margin-top:4px;">Switch matched print:</div><div class="cand-list">' + c.candidates.map((cand) => '<div class="cand-row ' + (cand.tcg_id === c.tcg_id ? "selected" : "") + '" data-cand-id="' + escapeHtml(cand.tcg_id) + '">' + (cand.image_url ? '<img src="' + cand.image_url + '" />' : "") + '<div class="cand-info"><div style="font-weight:700;">' + escapeHtml(cand.name) + ' · ' + escapeHtml(cand.set_name) + ' #' + escapeHtml(cand.number) + '</div><div style="color:var(--muted);">' + escapeHtml(cand.rarity || "") + ' · ' + escapeHtml(cand.price_variant || "") + '</div></div><div class="cand-price">' + (cand.market_price != null ? "$" + Number(cand.market_price).toFixed(2) : "—") + '</div></div>').join("") + '</div>' : "";
  const condOpts = ["NM","LP","MP","HP","DMG"].map((x) => '<option value="' + x + '"' + (c.condition_estimate === x ? " selected" : "") + '>' + x + '</option>').join("");
  $("modal-body").innerHTML =
    '<div class="modal-head"><div><div style="font-size:18px;font-weight:800;">' + escapeHtml(title) + '</div><div style="font-size:12px;color:var(--muted);">' + escapeHtml(setLabel) + ' #' + escapeHtml(numLabel) + ' · ' + escapeHtml(c.edition || "") + ' · Confidence ' + Math.round((c.confidence || 0) * 100) + '%</div></div><button class="btn sm" id="m-close">Close</button></div>' +
    '<div class="compare-grid"><div class="compare-pane"><div class="compare-label">Your Scan (' + escapeHtml(c.slot_label || "crop") + ')</div>' + (c.crop_path ? '<img src="' + c.crop_path + '" />' : '<div style="padding:40px;color:var(--muted);font-size:12px;">No crop</div>') + '</div><div class="compare-pane"><div class="compare-label">Official Pokémon TCG Reference</div>' + (c.official_image_url ? '<img src="' + c.official_image_url + '" />' : '<div style="padding:40px;color:var(--muted);font-size:12px;">No official match</div>') + '</div></div>' +
    '<div class="box ' + boxCls + '"><div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;"><strong>Authenticity: ' + auth.label + '</strong><div style="display:flex;gap:6px;"><button class="btn sm success" id="m-mark-real">Mark Real</button><button class="btn sm danger" id="m-mark-fake">Mark Fake</button></div></div>' + reasonsHtml + '<div style="font-size:12px;color:var(--muted);">Printed HP: <b>' + escapeHtml(c.hp || "—") + '</b> vs Official HP: <b>' + escapeHtml(c.official_hp || "—") + '</b> · Condition: <b>' + escapeHtml(c.condition_estimate) + '</b> ' + (c.condition_notes ? "(" + escapeHtml(c.condition_notes) + ")" : "") + '</div></div>' +
    '<div class="box"><div style="font-weight:700;font-size:13px;">Deep Forensic Fake &amp; Grading Check (Front + Back)</div><div style="font-size:12px;color:var(--muted);">Snap close-up front &amp; back photos for texture, font, blue-back contrast, and centering analysis.</div><div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;"><label class="btn sm" style="cursor:pointer;">Front Photo <input type="file" id="di-front" accept="image/*" capture="environment" style="display:none" /></label><label class="btn sm" style="cursor:pointer;">Back Photo (optional) <input type="file" id="di-back" accept="image/*" capture="environment" style="display:none" /></label><button class="btn sm primary" style="flex:0" id="di-run">Run Deep Inspect</button></div><div id="di-status" style="font-size:12px;color:var(--muted);"></div>' + deepHtml + '</div>' +
    '<div class="box"><div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;"><div><div style="font-size:12px;color:var(--muted);">TCGplayer Market (' + escapeHtml(c.price_variant || "unmatched") + ')</div><div style="font-size:22px;font-weight:800;color:var(--green);">' + (c.market_price != null ? "$" + Number(c.market_price).toFixed(2) : "Unpriced") + '</div><div style="font-size:11px;color:var(--muted);">' + (c.low_price != null ? "Low $" + Number(c.low_price).toFixed(2) : "") + (c.mid_price != null ? " · Mid $" + Number(c.mid_price).toFixed(2) : "") + (c.high_price != null ? " · High $" + Number(c.high_price).toFixed(2) : "") + '</div></div>' + (c.tcgplayer_url ? '<a class="btn sm" href="' + c.tcgplayer_url + '" target="_blank" rel="noopener">Open TCGplayer ↗</a>' : "") + '</div>' + candsHtml + '<div style="display:flex;gap:6px;margin-top:6px;"><input type="text" id="m-rematch-q" class="text-input" style="flex:1" placeholder="Re-search TCG API (e.g. Charizard 4/102)" /><button class="btn sm" id="m-rematch-btn">Search</button></div><div id="m-rematch-results" class="cand-list"></div></div>' +
    '<div class="form-grid"><label class="field">Condition<select id="m-cond" class="select-input">' + condOpts + '</select></label><label class="field">Quantity<input type="number" id="m-qty" min="1" class="text-input" value="' + (c.quantity || 1) + '" /></label><label class="field" style="grid-column:1/-1;">Notes<input type="text" id="m-notes" class="text-input" value="' + escapeHtml(c.notes || "") + '" placeholder="Binder location, grading notes..." /></label></div>' +
    '<div style="display:flex;justify-content:space-between;gap:8px;"><button class="btn danger sm" id="m-delete">Delete Card</button><button class="btn primary" style="flex:0;padding:9px 18px;font-size:13px;" id="m-save">Save Changes</button></div>';
  $("modal-backdrop").classList.add("open");
  $("m-close").addEventListener("click", closeModal);
  async function patchAndRefresh(payload) {
    const r = await fetch("/api/cards/" + c.id, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const d = await r.json(); updateHeaderStats(d.stats); openInspector(d.card); loadCatalog();
  }
  $("m-mark-real").addEventListener("click", () => patchAndRefresh({ user_auth_status: "verified_real" }));
  $("m-mark-fake").addEventListener("click", () => patchAndRefresh({ user_auth_status: "confirmed_fake" }));
  $("m-save").addEventListener("click", () => patchAndRefresh({ condition_estimate: $("m-cond").value, quantity: Number($("m-qty").value || 1), notes: $("m-notes").value }));
  $("m-delete").addEventListener("click", async () => {
    if (!confirm("Delete this card from catalog?")) return;
    const r = await fetch("/api/cards/" + c.id, { method: "DELETE" });
    const d = await r.json(); updateHeaderStats(d.stats); closeModal(); loadCatalog();
  });
  document.querySelectorAll("[data-cand-id]").forEach((row) => { row.addEventListener("click", () => patchAndRefresh({ select_candidate_id: row.dataset.candId })); });
  $("m-rematch-btn").addEventListener("click", async () => {
    const q = $("m-rematch-q").value.trim(); if (q.length < 2) return;
    const resBox = $("m-rematch-results"); resBox.innerHTML = '<div style="font-size:12px;color:var(--muted);">Searching...</div>';
    const r = await fetch("/api/search-tcg?q=" + encodeURIComponent(q)); const d = await r.json(); const items = d.results || [];
    if (!items.length) { resBox.innerHTML = '<div style="font-size:12px;color:var(--muted);">No matches found.</div>'; return; }
    resBox.innerHTML = items.map((cand, i) => '<div class="cand-row" data-search-idx="' + i + '">' + (cand.image_url ? '<img src="' + cand.image_url + '" />' : "") + '<div class="cand-info"><div style="font-weight:700;">' + escapeHtml(cand.name) + ' · ' + escapeHtml(cand.set_name) + ' #' + escapeHtml(cand.number) + '</div><div style="color:var(--muted);">' + escapeHtml(cand.rarity || "") + ' · ' + escapeHtml(cand.price_variant || "") + '</div></div><div class="cand-price">' + (cand.market_price != null ? "$" + Number(cand.market_price).toFixed(2) : "—") + '</div></div>').join("");
    resBox.querySelectorAll("[data-search-idx]").forEach((row) => { row.addEventListener("click", () => patchAndRefresh({ candidate_override: items[Number(row.dataset.searchIdx)] })); });
  });
  let frontFile = null, backFile = null;
  $("di-front").addEventListener("change", (e) => { frontFile = e.target.files[0]; $("di-status").textContent = "Front ready" + (backFile ? " + Back ready" : "") + ". Tap Run Deep Inspect."; });
  $("di-back").addEventListener("change", (e) => { backFile = e.target.files[0]; $("di-status").textContent = (frontFile ? "Front ready + " : "") + "Back ready."; });
  $("di-run").addEventListener("click", async () => {
    if (!frontFile) { alert("Pick or snap a close-up Front photo first."); return; }
    $("di-status").textContent = "Running forensic authenticity & grading check...";
    const fd = new FormData(); fd.append("front", frontFile); if (backFile) fd.append("back", backFile);
    const r = await fetch("/api/cards/" + c.id + "/deep-inspect", { method: "POST", body: fd });
    const d = await r.json();
    if (!r.ok) { $("di-status").textContent = "Error: " + (d.detail || "failed"); return; }
    updateHeaderStats(d.stats); openInspector(d.card); loadCatalog();
  });
}
fetch("/api/health").then((r) => r.json()).then((d) => updateHeaderStats(d.stats)).catch(() => {});

function openSkanitExportModal() {
  let backupFile = null;
  let parsedCols = [];
  $("modal-body").innerHTML =
    '<div class="modal-head"><div><div style="font-size:18px;font-weight:800;">Export to Skanit</div><div style="font-size:12px;color:var(--muted);">Generates a Skanit-compatible JSON using exact TCGdex card IDs.</div></div><button class="btn sm" id="sk-close">Close</button></div>' +
    '<div class="box"><div style="font-weight:700;font-size:13px;">1. Optional: Merge into existing Skanit backup (recommended)</div><div style="font-size:12px;color:var(--muted);">Upload your latest skanit_backup_*.json so your new PokéBatch cards are appended without overwriting existing Skanit collections.</div><label class="btn sm" style="cursor:pointer;align-self:flex-start;">Choose Skanit Backup JSON <input type="file" id="sk-backup" accept=".json,application/json" style="display:none" /></label><div id="sk-backup-info" style="font-size:12px;color:var(--muted);">No backup selected (will export standalone Skanit JSON).</div></div>' +
    '<div class="box"><div style="font-weight:700;font-size:13px;">2. Target Skanit Collection</div><label class="field">Destination Collection<select id="sk-col-select" class="select-input"><option value="">+ Create new collection</option></select></label><label class="field" id="sk-new-col-wrap">New Collection Name<input type="text" id="sk-col-name" class="text-input" value="PokéBatch Import" /></label><label style="display:flex;align-items:center;gap:8px;font-size:13px;margin-top:4px;"><input type="checkbox" id="sk-excl-suspect" checked /> Skip cards flagged as Suspect Fake (Confirmed Fakes are always skipped)</label></div>' +
    '<div id="sk-status" style="font-size:12px;color:var(--muted);"></div>' +
    '<div style="display:flex;justify-content:flex-end;gap:8px;"><button class="btn primary" style="flex:0;padding:10px 18px;font-size:13px;" id="sk-download">Download Skanit JSON</button></div>';
  $("modal-backdrop").classList.add("open");
  $("sk-close").addEventListener("click", closeModal);
  $("sk-col-select").addEventListener("change", () => {
    $("sk-new-col-wrap").style.display = $("sk-col-select").value ? "none" : "flex";
  });
  $("sk-backup").addEventListener("change", async (e) => {
    backupFile = e.target.files && e.target.files[0];
    if (!backupFile) return;
    try {
      const txt = await backupFile.text();
      const data = JSON.parse(txt);
      parsedCols = Array.isArray(data.collections) ? data.collections : [];
      const existingCards = Array.isArray(data.cards) ? data.cards.length : 0;
      $("sk-backup-info").textContent = "Loaded " + backupFile.name + " (" + parsedCols.length + " collections, " + existingCards + " existing cards).";
      const sel = $("sk-col-select");
      sel.innerHTML = parsedCols.map((c) => '<option value="' + c.id + '">Append to: ' + escapeHtml(c.name) + ' (id ' + c.id + ')</option>').join("") + '<option value="">+ Create new collection</option>';
      $("sk-new-col-wrap").style.display = sel.value ? "none" : "flex";
    } catch (err) {
      backupFile = null;
      $("sk-backup-info").textContent = "Could not parse JSON: " + err.message;
    }
  });
  $("sk-download").addEventListener("click", async () => {
    $("sk-download").disabled = true;
    $("sk-status").textContent = "Mapping cards to Skanit / TCGdex IDs...";
    try {
      const fd = new FormData();
      fd.append("collection_id", $("sk-col-select").value || "");
      fd.append("collection_name", $("sk-col-name").value || "PokéBatch Import");
      fd.append("exclude_suspects", $("sk-excl-suspect").checked ? "true" : "false");
      if (backupFile) fd.append("backup_file", backupFile, backupFile.name);
      const r = await fetch("/api/export/skanit", { method: "POST", body: fd });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || "Export failed");
      const blob = new Blob([JSON.stringify(d.payload)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      const dt = new Date();
      const stamp = String(dt.getDate()).padStart(2,"0") + String(dt.getMonth()+1).padStart(2,"0") + dt.getFullYear();
      a.href = url;
      a.download = (backupFile ? "skanit_merged_" : "skanit_pokebatch_") + stamp + ".json";
      document.body.appendChild(a); a.click(); a.remove();
      URL.revokeObjectURL(url);
      const s = d.summary || {};
      let msg = "Downloaded! Added " + s.added_cards + " card(s) (" + s.total_cards_in_export + " total in file).";
      if (s.skipped_fakes) msg += " Skipped " + s.skipped_fakes + " fake/suspect.";
      if (s.unmapped_cards && s.unmapped_cards.length) msg += " Unmapped: " + s.unmapped_cards.join(", ");
      $("sk-status").textContent = msg;
    } catch (err) {
      $("sk-status").textContent = "Error: " + err.message;
    } finally {
      $("sk-download").disabled = false;
    }
  });
}
const skBtn = $("btn-skanit-export");
if (skBtn) skBtn.addEventListener("click", openSkanitExportModal);
