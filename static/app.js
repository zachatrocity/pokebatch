const MAX_IN_FLIGHT = 3;

const frameRatios = { "4:3": 4 / 3, "16:9": 16 / 9, "1:1": 1, "3:4": 3 / 4, "9:16": 9 / 16, full: null };
const defaultFrame = { rotation: 0, ratio: "4:3", flipX: false, flipY: false };
const frame = { ...defaultFrame };
try {
  const rotation = Number(localStorage.getItem("pokebatch_rotation"));
  if ([0, 90, 180, 270].includes(rotation)) frame.rotation = rotation;
  const ratio = localStorage.getItem("pokebatch_ratio");
  if (Object.hasOwn(frameRatios, ratio)) frame.ratio = ratio;
  frame.flipX = localStorage.getItem("pokebatch_flipX") === "true";
  frame.flipY = localStorage.getItem("pokebatch_flipY") === "true";
} catch {}

const state = {
  stream: null,
  cameras: [],
  startingCamera: false,
  torchOn: false,
  gridMode: 6,
  voiceOn: true,
  autoScan: false,
  capturing: false,
  inFlight: 0,
  captureSeq: 0,
  undoPending: false,
  lastFrameData: null,
  lastScannedRef: null,
  stableSince: 0,
  hasSwappedSinceScan: true,
  lastBatchId: null,
  lastBatch: null,
  catalogFilter: "all",
  catalogQuery: "",
  cardsCache: [],
  audioCtx: null,
  activeTab: "studio",
  toastTimer: null,
  diStreamOwned: false,
  diCleanup: null,
  bulkMode: false,
  selectedCardIds: new Set(),
  lastSelectedIdx: -1,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, (m) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "\"": "&quot;",
    "'": "&#39;",
  }[m]));
}

function showToast(msg, kind = "ok") {
  const el = $("toast");
  if (!el) return;
  el.textContent = msg;
  el.className = "toast show " + kind;
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => {
    el.classList.remove("show");
  }, 2400);
}

document.querySelectorAll("nav.tabs button").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("nav.tabs button").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    state.activeTab = btn.dataset.tab;
    $("tab-" + btn.dataset.tab).classList.add("active");
    if (btn.dataset.tab === "catalog") loadCatalog();
    if (btn.dataset.tab === "batches") loadBatches();
    if (btn.dataset.tab === "notes") notesEditor.refresh();
  });
});

function unlockAudio() {
  if (!state.audioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) state.audioCtx = new AC();
  }
  if (state.audioCtx && state.audioCtx.state === "suspended") state.audioCtx.resume();
}

function playChime(kind) {
  try {
    unlockAudio();
    if (!state.audioCtx) return;
    const ctx = state.audioCtx;
    const now = ctx.currentTime;
    const freqs = kind === "warn" ? [440, 330] : kind === "snap" ? [880] : [587.33, 880];
    freqs.forEach((f, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = kind === "warn" ? "sawtooth" : "sine";
      osc.frequency.setValueAtTime(f, now + i * 0.11);
      gain.gain.setValueAtTime(0.12, now + i * 0.11);
      gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.11 + 0.18);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + i * 0.11);
      osc.stop(now + i * 0.11 + 0.2);
    });
  } catch (e) {}
}

function speak(text) {
  if (liveVoice.active || !state.voiceOn || !("speechSynthesis" in window)) return;
  try {
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.rate = 1.06;
    window.speechSynthesis.speak(u);
  } catch (e) {}
}

function updateHeaderStats(stats) {
  if (!stats) return;
  $("hdr-count").textContent = stats.total_cards + " card" + (stats.total_cards === 1 ? "" : "s");
  $("hdr-value").textContent = "$" + Number(stats.total_value || 0).toFixed(2);
  const f = $("hdr-flagged");
  if (stats.flagged_count > 0) {
    f.style.display = "";
    f.textContent = stats.flagged_count + " flagged";
  } else {
    f.style.display = "none";
  }
}

function updateQueueUI() {
  const pill = $("hdr-queue");
  if (pill) {
    if (state.inFlight > 0) {
      pill.style.display = "";
      pill.textContent = state.inFlight + " scanning";
    } else {
      pill.style.display = "none";
    }
  }
  const scanBtn = $("btn-scan-now");
  if (scanBtn) {
    scanBtn.disabled = !state.stream || state.diStreamOwned || state.startingCamera || state.capturing || state.inFlight >= MAX_IN_FLIGHT;
    scanBtn.textContent = state.inFlight > 0
      ? "Scan Next Batch (" + state.inFlight + " processing)"
      : "Scan Batch Now";
  }
}

function setStatus(phase, text) {
  $("status-badge").className = "status-badge " + phase;
  $("status-text").textContent = text;
}

// Rotate the sensor first. Fixed ratios then crop from the center, never stretch.
function cameraSize(vid) {
  let width = vid.videoWidth;
  let height = vid.videoHeight;
  if (frame.rotation % 180) [width, height] = [height, width];
  const ratio = frameRatios[frame.ratio];
  if (ratio) {
    if (width > height * ratio) width = Math.round(height * ratio);
    else height = Math.round(width / ratio);
  }
  return { width, height };
}

function updatePreview(vid) {
  if (!vid.videoWidth) return;
  const box = vid.parentElement;
  const { width, height } = cameraSize(vid);
  box.style.setProperty("--ratio", width / height);
  box.classList.toggle("portrait", width < height);
  vid.classList.toggle("sideways", frame.rotation % 180 !== 0);
  vid.style.transform = `translate(-50%, -50%) scale(${frame.flipX ? -1 : 1}, ${frame.flipY ? -1 : 1}) rotate(${frame.rotation}deg)`;
  if (vid.id === "cam") {
    state.lastFrameData = null;
    state.stableSince = 0;
    // Reframing an already scanned batch isn't a card swap.
    if (!state.hasSwappedSinceScan && vid.readyState >= 2) state.lastScannedRef = getMotionPixels();
  }
}

function refreshFrame() {
  for (const vid of document.querySelectorAll(".camera-box video")) {
    const tools = vid.parentElement.nextElementSibling;
    const rotate = tools.querySelector(".rotate");
    rotate.textContent = `Rotate ${frame.rotation}°`;
    rotate.classList.toggle("on", frame.rotation !== 0);
    tools.querySelector(".frame-ratio").value = frame.ratio;
    for (const [selector, on] of [[".flip-x", frame.flipX], [".flip-y", frame.flipY]]) {
      const btn = tools.querySelector(selector);
      btn.classList.toggle("on", on);
      btn.setAttribute("aria-pressed", on);
    }
    updatePreview(vid);
  }
}

function changeFrame(changes) {
  Object.assign(frame, changes);
  try {
    for (const [key, value] of Object.entries(changes)) {
      localStorage.setItem("pokebatch_" + key, String(value));
    }
  } catch {}
  refreshFrame();
}

function bindCameraControls(vid) {
  const tools = vid.parentElement.nextElementSibling;
  tools.append($("camera-controls").content.cloneNode(true));
  tools.querySelector(".rotate").onclick = () => changeFrame({ rotation: (frame.rotation + 90) % 360 });
  tools.querySelector(".frame-ratio").onchange = (e) => changeFrame({ ratio: e.target.value });
  tools.querySelector(".flip-x").onclick = () => changeFrame({ flipX: !frame.flipX });
  tools.querySelector(".flip-y").onclick = () => changeFrame({ flipY: !frame.flipY });
  tools.querySelector(".reset-frame").onclick = () => changeFrame(defaultFrame);
  tools.querySelector(".camera-source").onchange = (e) => startCamera(state.diStreamOwned, e.target.value);
  vid.onresize = () => updatePreview(vid);
}
bindCameraControls($("cam"));

async function captureRotatedVideoBlob(vid, quality = 0.9) {
  const cap = $("capture-canvas");
  const { width, height } = cameraSize(vid);
  cap.width = width;
  cap.height = height;
  const ctx = cap.getContext("2d");
  ctx.translate(width / 2, height / 2);
  ctx.scale(frame.flipX ? -1 : 1, frame.flipY ? -1 : 1);
  ctx.rotate(frame.rotation * Math.PI / 180);
  ctx.drawImage(vid, -vid.videoWidth / 2, -vid.videoHeight / 2);
  return new Promise((res) => cap.toBlob(res, "image/jpeg", quality));
}

function updateCameraSources() {
  const current = state.stream?.getVideoTracks()[0]?.getSettings().deviceId;
  for (const select of document.querySelectorAll(".camera-source")) {
    select.hidden = state.cameras.length < 2;
    select.replaceChildren(...state.cameras.map((cam, i) =>
      new Option(cam.label || `Camera ${i + 1}`, cam.deviceId, false, cam.deviceId === current)));
  }
}

async function listCameras() {
  if (!state.stream?.active || !navigator.mediaDevices.enumerateDevices) return;
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    state.cameras = devices.filter((d) => d.kind === "videoinput" && d.deviceId);
    updateCameraSources();
  } catch {
    showToast("Camera list unavailable", "err");
  }
}
navigator.mediaDevices?.addEventListener("devicechange", listCameras);

function setCameraLive(vid, live) {
  const box = vid.parentElement;
  box.classList.toggle("live", live);
  box.nextElementSibling.hidden = !live;
  $(vid.id + "-placeholder").classList.toggle("hidden", live);
  if (!live) vid.srcObject = null;
}

async function attachCamera(vid, stream) {
  vid.srcObject = stream;
  try {
    await vid.play();
  } catch (err) {
    if (vid.srcObject !== stream) return false; // Inspector closed during startup.
    throw err;
  }
  setCameraLive(vid, true);
  updateCameraSources();
  refreshFrame();
  return true;
}

async function startCamera(transient = false, deviceId = "") {
  if (state.startingCamera) return;
  unlockAudio();
  state.startingCamera = true;
  const inspector = $("di-cam");
  if (state.stream) {
    state.stream.getTracks().forEach((t) => t.stop());
    state.stream = null;
  }
  updateQueueUI();
  state.torchOn = false;
  $("btn-torch").classList.remove("on");
  $("btn-torch").style.display = "none";
  try {
    const source = deviceId ? { deviceId: { exact: deviceId } } : { facingMode: { ideal: "environment" } };
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { ...source, width: { ideal: 1920 }, height: { ideal: 1080 } },
      audio: false,
    });
    if (transient && (!inspector.isConnected || !state.diCleanup)) {
      stream.getTracks().forEach((t) => t.stop());
      return false;
    }
    state.stream = stream;
    state.diStreamOwned = transient;
    if (!transient) {
      await attachCamera($("cam"), stream);
      $("btn-auto-toggle").disabled = false;
      setStatus("ready", "Camera live — ready");
      const track = stream.getVideoTracks()[0];
      $("btn-torch").style.display = track.getCapabilities?.().torch ? "" : "none";
    }
    if (inspector?.isConnected && state.diCleanup && !await attachCamera(inspector, stream)) return false;
    listCameras();
    return true;
  } catch (err) {
    state.stream?.getTracks().forEach((t) => t.stop());
    state.stream = null;
    setAutoScan(false);
    if (!transient) {
      setCameraLive($("cam"), false);
      $("btn-auto-toggle").disabled = true;
      setStatus("ready", "Camera idle");
    }
    if (inspector) setCameraLive(inspector, false);
    showToast("Could not start camera: " + err.message, "err");
    return false;
  } finally {
    state.startingCamera = false;
    updateQueueUI();
  }
}

$("btn-start-cam").addEventListener("click", () => startCamera());
$("btn-torch").addEventListener("click", async () => {
  if (!state.stream) return;
  const track = state.stream.getVideoTracks()[0];
  state.torchOn = !state.torchOn;
  try {
    await track.applyConstraints({ advanced: [{ torch: state.torchOn }] });
    $("btn-torch").classList.toggle("on", state.torchOn);
  } catch (e) {}
});
$("btn-grid").addEventListener("click", () => {
  const ov = $("grid-overlay");
  if (state.gridMode === 6) {
    state.gridMode = 4;
    $("btn-grid").textContent = "Grid: 4";
    ov.className = "grid-overlay grid-2x2";
    ov.innerHTML = "<div class=\"grid-slot\"></div>".repeat(4);
  } else if (state.gridMode === 4) {
    state.gridMode = 0;
    $("btn-grid").textContent = "Grid: OFF";
    ov.className = "grid-overlay hidden";
  } else {
    state.gridMode = 6;
    $("btn-grid").textContent = "Grid: 6";
    ov.className = "grid-overlay grid-2x3";
    ov.innerHTML = "<div class=\"grid-slot\"></div>".repeat(6);
  }
});
$("btn-voice").addEventListener("click", () => {
  unlockAudio();
  state.voiceOn = !state.voiceOn;
  $("btn-voice").textContent = state.voiceOn ? "Readout: ON" : "Readout: OFF";
  $("btn-voice").classList.toggle("on", state.voiceOn);
});

const assumeRealBtn = $("btn-assume-real");
function setAssumeReal(enabled) {
  assumeRealBtn.setAttribute("aria-pressed", enabled);
  assumeRealBtn.classList.toggle("on", enabled);
  assumeRealBtn.textContent = enabled ? "Assume real: ON" : "Assume real: OFF";
}
try {
  setAssumeReal(localStorage.getItem("pokebatch_assume_real") === "true");
} catch {}
assumeRealBtn.addEventListener("click", () => {
  const enabled = assumeRealBtn.getAttribute("aria-pressed") !== "true";
  setAssumeReal(enabled);
  try {
    localStorage.setItem("pokebatch_assume_real", String(enabled));
  } catch {}
  showToast(enabled ? "New scans will skip counterfeit checks" : "Counterfeit checks enabled");
});

function getMotionPixels() {
  const vid = $("cam");
  if (!vid || vid.readyState < 2) return null;
  const mc = $("motion-canvas");
  const ctx = mc.getContext("2d", { willReadFrequently: true });
  // Motion is orientation-independent. Sample only the visible sensor rectangle.
  const { width, height } = cameraSize(vid);
  const w = frame.rotation % 180 ? height : width;
  const h = frame.rotation % 180 ? width : height;
  ctx.drawImage(vid, (vid.videoWidth - w) / 2, (vid.videoHeight - h) / 2, w, h, 0, 0, mc.width, mc.height);
  return ctx.getImageData(0, 0, mc.width, mc.height).data;
}

function frameDiff(a, b) {
  if (!a || !b || a.length !== b.length) return 999;
  let diff = 0;
  let count = 0;
  for (let i = 0; i < a.length; i += 16) {
    diff += Math.abs(a[i] - b[i]) + Math.abs(a[i + 1] - b[i + 1]) + Math.abs(a[i + 2] - b[i + 2]);
    count += 3;
  }
  return diff / count;
}

setInterval(() => {
  if (!state.autoScan || !state.stream || state.startingCamera || state.diStreamOwned || state.capturing) return;
  if ($("modal-backdrop").classList.contains("open")) return;
  if (state.inFlight >= MAX_IN_FLIGHT) {
    setStatus("scanning", "Processing " + state.inFlight + " batches — pause briefly...");
    return;
  }
  const cur = getMotionPixels();
  if (!cur) return;
  const deltaPrev = state.lastFrameData ? frameDiff(cur, state.lastFrameData) : 0;
  state.lastFrameData = new Uint8ClampedArray(cur);
  const now = Date.now();
  const suffix = state.inFlight > 0 ? " (" + state.inFlight + " processing)" : "";

  if (!state.hasSwappedSinceScan && state.lastScannedRef) {
    const diffFromLast = frameDiff(cur, state.lastScannedRef);
    if (diffFromLast > 16 || deltaPrev > 12) {
      state.hasSwappedSinceScan = true;
      state.stableSince = 0;
      setStatus("moving", "Swap detected — lay cards & hold still..." + suffix);
    } else {
      setStatus(state.inFlight > 0 ? "scanning" : "done", "Swap cards for next batch" + suffix);
    }
    return;
  }

  if (deltaPrev > 5.5) {
    state.stableSince = 0;
    setStatus("moving", "Moving — waiting for hands to clear..." + suffix);
  } else {
    if (!state.stableSince) state.stableSince = now;
    const held = now - state.stableSince;
    const need = 1200;
    if (held >= need) {
      state.stableSince = 0;
      captureAndScan(cur);
    } else {
      setStatus("settling", "Steady — snapping in " + ((need - held) / 1000).toFixed(1) + "s..." + suffix);
    }
  }
}, 180);

$("btn-auto-toggle").addEventListener("click", () => {
  unlockAudio();
  if (!state.autoScan) state.hasSwappedSinceScan = true;
  setAutoScan(!state.autoScan);
});

function setAutoScan(enabled) {
  if (state.autoScan === enabled) return;
  state.autoScan = enabled;
  const btn = $("btn-auto-toggle");
  btn.textContent = state.autoScan ? "Auto-Scan: ON" : "Auto-Scan: OFF";
  btn.classList.toggle("success", state.autoScan);
  if (state.autoScan) {
    state.stableSince = 0;
    setStatus("ready", "Auto-Scan ON — lay 4–6 cards");
    speak("Auto scan enabled. Lay down 4 to 6 cards.");
  } else {
    setStatus("ready", "Manual mode — tap Scan Batch Now");
  }
}

async function captureAndScan(refPixels) {
  if (state.capturing || !state.stream || state.inFlight >= MAX_IN_FLIGHT) return;
  state.capturing = true;
  updateQueueUI();
  try {
    const vid = $("cam");
    const fl = $("shutter-flash");
    fl.classList.add("flash");
    setTimeout(() => fl.classList.remove("flash"), 60);
    playChime("snap");

    const snapRef = refPixels ? new Uint8ClampedArray(refPixels) : getMotionPixels();
    // Unlock swap detection immediately so the user can swap cards while this batch processes in parallel!
    if (snapRef) {
      state.lastScannedRef = snapRef;
      state.hasSwappedSinceScan = false;
    }

    const assumeReal = assumeRealBtn.getAttribute("aria-pressed");
    const blob = await captureRotatedVideoBlob(vid, 0.9);
    if (!blob) return;

    // Fire-and-forget into the parallel background pipeline
    uploadBatchBlob(blob, assumeReal);
    return true;
  } finally {
    state.capturing = false;
    updateQueueUI();
  }
}

$("btn-scan-now").addEventListener("click", () => {
  unlockAudio();
  captureAndScan(null);
});

async function handleFileInput(ev) {
  const f = ev.target.files && ev.target.files[0];
  ev.target.value = "";
  if (!f) return;
  unlockAudio();
  uploadBatchBlob(f, assumeRealBtn.getAttribute("aria-pressed"));
}
$("file-upload").addEventListener("change", handleFileInput);
$("file-upload-2").addEventListener("change", handleFileInput);

async function uploadBatchBlob(blob, assumeReal) {
  const captureSeq = ++state.captureSeq;
  state.inFlight += 1;
  updateQueueUI();
  setStatus(
    "scanning",
    state.autoScan
      ? "Captured! Swap next batch (" + state.inFlight + " processing...)"
      : "Identifying cards & pricing (" + state.inFlight + " processing...)"
  );

  try {
    const fd = new FormData();
    fd.append("image", blob, "batch.jpg");
    fd.append("assume_real", assumeReal);
    const resp = await fetch("/api/scan-batch", { method: "POST", body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Scan failed");

    if (data.stats) updateHeaderStats(data.stats);
    const banner = $("spoken-banner");
    banner.style.display = "flex";
    $("spoken-text").textContent = data.spoken_summary || "Scan complete.";

    if (data.card_count > 0) {
      data.capture_seq = captureSeq;
      state.lastBatchId = data.batch_id;
      state.lastBatch = data;
      $("btn-undo-last").style.display = "";
      banner.className = "spoken-banner " + (data.flagged_count > 0 ? "warn" : "ok");
      playChime(data.flagged_count > 0 ? "warn" : "ok");
      speak(data.spoken_summary);
      renderLastBatch(data);
      scanCompanion.saved(data);
      if (state.activeTab === "catalog") loadCatalog();
      if (state.activeTab === "batches") loadBatches();
    } else {
      if (state.inFlight <= 1) state.hasSwappedSinceScan = true;
      $("btn-undo-last").style.display = "none";
      banner.className = "spoken-banner warn";
      playChime("warn");
      speak(data.spoken_summary || "No cards detected.");
      liveVoice.context("Capture " + captureSeq + ": no cards detected.");
    }
  } catch (err) {
    showToast("Scan failed: " + err.message, "err");
    liveVoice.context("Capture " + captureSeq + " failed. Check the scanner.");
  } finally {
    state.inFlight = Math.max(0, state.inFlight - 1);
    updateQueueUI();
    if (state.inFlight === 0) {
      if (state.lastBatch && state.lastBatch.card_count > 0) {
        setStatus("done", "Done! " + state.lastBatch.card_count + " logged — swap next batch");
      } else {
        setStatus("ready", state.stream ? "Camera live — ready" : "Camera idle");
      }
    } else {
      setStatus("scanning", "Processing " + state.inFlight + " remaining batch" + (state.inFlight === 1 ? "" : "es") + "...");
    }
  }
}

$("btn-undo-last").addEventListener("click", () => undoLast().catch(error => showToast(error.message, "err")));

async function undoLast() {
  const target = state.lastBatchId;
  if (!target || state.undoPending) throw new Error("No batch available to undo.");
  if (!confirm("Undo displayed batch #" + target + " and delete its cards?")) return "Cancelled. Nothing deleted.";
  state.undoPending = true;
  try {
    const response = await fetch("/api/batches/" + target, { method: "DELETE" });
    if (!response.ok) throw new Error("Could not undo batch #" + target);
    updateHeaderStats((await response.json()).stats);
    clearBatch(target);
    showToast("Batch #" + target + " undone");
    return "Deleted batch #" + target;
  } finally {
    state.undoPending = false;
  }
}

function clearBatch(target) {
  if (state.lastBatchId === target) {
    state.lastBatchId = null;
    state.lastBatch = null;
    setAutoScan(false);
    $("last-batch-section").style.display = "none";
    $("spoken-banner").style.display = "none";
    setStatus("ready", "Batch undone — auto-scan off");
  }
  scanCompanion.removed(target);
  if (state.activeTab === "catalog") loadCatalog();
  if (state.activeTab === "batches") loadBatches();
}

function effectiveAuth(c) {
  if (c.user_auth_status === "verified_real") return { code: "authentic", label: "Verified Real" };
  if (c.user_auth_status === "confirmed_fake") return { code: "suspect_fake", label: "Confirmed Fake" };
  if (c.fake_risk === "assumed_real") return { code: "assumed_real", label: "Assumed Real" };
  if (c.fake_risk === "suspect_fake") return { code: "suspect_fake", label: "Suspect Fake" };
  if (c.fake_risk === "check_closely") return { code: "check_closely", label: "Check Closely" };
  return { code: "authentic", label: "Authentic" };
}

function cardTileHTML(c, opts = {}) {
  const auth = effectiveAuth(c);
  const clsParts = [];
  if (auth.code === "suspect_fake") clsParts.push("suspect");
  else if (auth.code === "check_closely") clsParts.push("check");
  if (opts.selected) clsParts.push("selected");
  const img = c.crop_path || c.official_image_url || "";
  const title = c.official_name || c.name;
  const setLabel = c.official_set_name || c.set_name || "Unknown Set";
  const numLabel = c.official_number || c.card_number || "?";
  const priceText = c.market_price != null ? "$" + Number(c.market_price).toFixed(2) : "No price";
  const checkHtml = opts.selectable ? '<span class="select-check">' + (opts.selected ? "✓" : "") + '</span>' : "";
  return '<div class="card-tile ' + clsParts.join(" ") + '" data-card-id="' + c.id + '">' +
    '<div class="card-thumb-wrap">' + (img ? '<img src="' + img + '" loading="lazy" />' : "") +
    '<span class="badge-overlay ' + auth.code + '">' + auth.label + '</span>' +
    checkHtml +
    '<span class="price-overlay">' + priceText + '</span></div>' +
    '<div class="card-meta"><div class="card-title">' + escapeHtml(title) + '</div>' +
    '<div class="card-sub">' + escapeHtml(setLabel) + ' #' + escapeHtml(numLabel) + '</div>' +
    '<div class="card-tags"><span class="tag">' + escapeHtml(c.price_variant || c.variant || "normal") + '</span>' +
    '<span class="tag">' + escapeHtml(c.condition_estimate || "NM") + '</span>' +
    (c.quantity > 1 ? '<span class="tag">x' + c.quantity + '</span>' : "") +
    (c.worth_grading ? '<span class="tag grade">Grade?</span>' : "") + '</div></div></div>';
}

function renderLastBatch(data) {
  if (!data || !data.cards || !data.cards.length) {
    $("last-batch-section").style.display = "none";
    return;
  }
  state.lastBatch = data;
  const totalVal = data.cards.reduce((sum, c) => sum + (Number(c.market_price || 0) * Math.max(1, Number(c.quantity || 1))), 0);
  data.total_value = Math.round(totalVal * 100) / 100;
  data.card_count = data.cards.length;

  $("last-batch-section").style.display = "";
  $("last-batch-title").textContent = "Capture " + data.capture_seq + " · Batch #" + data.batch_id + " (" + data.card_count + " cards)";
  $("last-batch-total").textContent = "$" + Number(data.total_value || 0).toFixed(2);
  const grid = $("last-batch-grid");
  grid.innerHTML = data.cards.map((c) => cardTileHTML(c)).join("");
  grid.querySelectorAll(".card-tile").forEach((el) => {
    const card = data.cards.find((c) => c.id === Number(el.dataset.cardId));
    el.addEventListener("click", () => openInspector(card));
  });
}

function syncCardAcrossViews(updatedCard, deletedId = null) {
  scanCompanion.refresh();
  if (deletedId != null) {
    state.selectedCardIds.delete(deletedId);
  }
  if (state.lastBatch && Array.isArray(state.lastBatch.cards)) {
    if (deletedId != null) {
      state.lastBatch.cards = state.lastBatch.cards.filter((x) => x.id !== deletedId);
    } else if (updatedCard) {
      const idx = state.lastBatch.cards.findIndex((x) => x.id === updatedCard.id);
      if (idx >= 0) state.lastBatch.cards[idx] = updatedCard;
    }
    renderLastBatch(state.lastBatch);
  }
  loadCatalog();
}

function updateBulkUI() {
  const bar = $("bulk-bar");
  const modeBtn = $("btn-bulk-mode");
  const delBtn = $("btn-bulk-delete");
  const allBtn = $("btn-bulk-all");
  const countEl = $("bulk-count");
  const n = state.selectedCardIds.size;

  if (bar) bar.classList.toggle("open", state.bulkMode);
  if (modeBtn) {
    modeBtn.textContent = state.bulkMode ? "Cancel Select" : "Select";
    modeBtn.classList.toggle("success", state.bulkMode);
  }
  if (countEl) countEl.textContent = n + " selected";
  if (delBtn) {
    delBtn.disabled = n === 0;
    delBtn.textContent = n > 0 ? "Delete Selected (" + n + ")" : "Delete Selected";
  }
  if (allBtn) {
    const visibleIds = state.cardsCache.map((c) => c.id);
    const allVisibleSelected = visibleIds.length > 0 && visibleIds.every((id) => state.selectedCardIds.has(id));
    allBtn.textContent = allVisibleSelected ? "Deselect Visible" : "Select All";
  }
}

function renderCatalogGrid() {
  const grid = $("catalog-grid");
  updateBulkUI();
  if (!state.cardsCache.length) {
    grid.innerHTML = '<div style="color:var(--muted);padding:24px;text-align:center;grid-column:1/-1;">No cards match this filter yet.</div>';
    return;
  }
  grid.innerHTML = state.cardsCache
    .map((c) => cardTileHTML(c, { selectable: state.bulkMode, selected: state.selectedCardIds.has(c.id) }))
    .join("");
  grid.querySelectorAll(".card-tile").forEach((el, idx) => {
    const id = Number(el.dataset.cardId);
    const card = state.cardsCache[idx];
    el.addEventListener("click", (ev) => {
      if (state.bulkMode) {
        if (ev.shiftKey && state.lastSelectedIdx >= 0 && state.lastSelectedIdx < state.cardsCache.length) {
          const [lo, hi] = idx >= state.lastSelectedIdx ? [state.lastSelectedIdx, idx] : [idx, state.lastSelectedIdx];
          const shouldSelect = !state.selectedCardIds.has(id);
          for (let i = lo; i <= hi; i++) {
            const cid = state.cardsCache[i].id;
            if (shouldSelect) state.selectedCardIds.add(cid);
            else state.selectedCardIds.delete(cid);
          }
        } else {
          if (state.selectedCardIds.has(id)) state.selectedCardIds.delete(id);
          else state.selectedCardIds.add(id);
        }
        state.lastSelectedIdx = idx;
        renderCatalogGrid();
        return;
      }
      openInspector(card);
    });
  });
}

function setBulkMode(on) {
  state.bulkMode = on;
  if (!on) {
    state.selectedCardIds.clear();
    state.lastSelectedIdx = -1;
  }
  renderCatalogGrid();
}

$("btn-bulk-mode").addEventListener("click", () => setBulkMode(!state.bulkMode));
$("btn-bulk-done").addEventListener("click", () => setBulkMode(false));
$("btn-bulk-clear").addEventListener("click", () => {
  state.selectedCardIds.clear();
  state.lastSelectedIdx = -1;
  renderCatalogGrid();
});
$("btn-bulk-all").addEventListener("click", () => {
  const visibleIds = state.cardsCache.map((c) => c.id);
  const allVisibleSelected = visibleIds.length > 0 && visibleIds.every((id) => state.selectedCardIds.has(id));
  if (allVisibleSelected) {
    visibleIds.forEach((id) => state.selectedCardIds.delete(id));
  } else {
    visibleIds.forEach((id) => state.selectedCardIds.add(id));
  }
  renderCatalogGrid();
});
$("btn-bulk-delete").addEventListener("click", async () => {
  const ids = Array.from(state.selectedCardIds);
  if (!ids.length) return;
  if (!confirm("Delete " + ids.length + " selected card" + (ids.length === 1 ? "" : "s") + " from catalog?")) return;
  const delBtn = $("btn-bulk-delete");
  delBtn.disabled = true;
  delBtn.textContent = "Deleting...";
  try {
    const r = await fetch("/api/cards/bulk-delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || "Bulk delete failed");
    updateHeaderStats(d.stats);
    const idSet = new Set(ids);
    scanCompanion.refresh();
    if (state.lastBatch && Array.isArray(state.lastBatch.cards)) {
      state.lastBatch.cards = state.lastBatch.cards.filter((x) => !idSet.has(x.id));
      renderLastBatch(state.lastBatch);
    }
    state.selectedCardIds.clear();
    state.lastSelectedIdx = -1;
    state.bulkMode = false;
    await loadCatalog();
    showToast("Deleted " + (d.deleted || ids.length) + " card" + ((d.deleted || ids.length) === 1 ? "" : "s"));
  } catch (err) {
    showToast("Error: " + err.message, "err");
    updateBulkUI();
  }
});

async function loadCatalog() {
  const params = new URLSearchParams({ q: state.catalogQuery, filter: state.catalogFilter });
  const r = await fetch("/api/cards?" + params.toString());
  const d = await r.json();
  state.cardsCache = d.cards || [];
  updateHeaderStats(d.stats);
  renderCatalogGrid();
}

$("catalog-search").addEventListener("input", (e) => {
  state.catalogQuery = e.target.value;
  loadCatalog();
});

document.querySelectorAll(".filter-pills .pill").forEach((p) => {
  p.addEventListener("click", () => {
    document.querySelectorAll(".filter-pills .pill").forEach((x) => x.classList.remove("active"));
    p.classList.add("active");
    state.catalogFilter = p.dataset.filter;
    loadCatalog();
  });
});

async function loadBatches() {
  const r = await fetch("/api/batches");
  const d = await r.json();
  const list = $("batches-list");
  const batches = d.batches || [];
  if (!batches.length) {
    list.innerHTML = '<div style="color:var(--muted);padding:24px;text-align:center;">No batches scanned yet.</div>';
    return;
  }
  list.innerHTML = batches.map((b) =>
    '<div class="batch-item"><a href="' + b.image_path + '" target="_blank"><img src="' + b.image_path + '" /></a>' +
    '<div style="flex:1;min-width:0;"><div style="font-weight:700;font-size:14px;">Batch #' + b.id + ' · ' + b.card_count + ' cards · <span style="color:var(--green)">$' + Number(b.total_value || 0).toFixed(2) + '</span></div>' +
    '<div style="font-size:12px;color:var(--muted);margin-top:3px;">' + escapeHtml(b.summary_text || "") + '</div>' +
    '<div style="font-size:11px;color:var(--muted);margin-top:3px;">' + new Date(b.created_at).toLocaleString() + '</div></div>' +
    '<button class="btn danger sm" data-del-batch="' + b.id + '">Undo</button></div>'
  ).join("");
  list.querySelectorAll("[data-del-batch]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!confirm("Delete this entire batch and its cards?")) return;
      const resp = await fetch("/api/batches/" + btn.dataset.delBatch, { method: "DELETE" });
      if (resp.ok) {
        const res = await resp.json();
        updateHeaderStats(res.stats);
        clearBatch(Number(btn.dataset.delBatch));
        showToast("Batch deleted");
      }
    });
  });
}

function cleanupDiModal({ stopOwnedStream = false } = {}) {
  if (state.diCleanup) {
    state.diCleanup();
    state.diCleanup = null;
  }
  if (stopOwnedStream && state.diStreamOwned && state.stream) {
    state.stream.getTracks().forEach((t) => t.stop());
    state.stream = null;
    state.diStreamOwned = false;
  }
}

function closeModal() {
  cleanupDiModal({ stopOwnedStream: true });
  $("modal-backdrop").classList.remove("open");
}
$("modal-backdrop").addEventListener("click", (e) => {
  if (e.target === $("modal-backdrop")) closeModal();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("modal-backdrop").classList.contains("open")) closeModal();
});

const VARIANT_OPTIONS = [
  ["normal", "Normal"],
  ["holofoil", "Holofoil"],
  ["reverseHolofoil", "Reverse Holo"],
  ["1stEditionHolofoil", "1st Ed. Holo"],
  ["1stEditionNormal", "1st Ed. Normal"],
  ["unlimitedHolofoil", "Unlimited Holo"],
  ["fullArt", "Full Art"],
  ["unknown", "Unknown"],
];

function openInspector(c, preserveScrollTop = 0) {
  if (!c) return;
  cleanupDiModal({ stopOwnedStream: false });
  const auth = effectiveAuth(c);
  const boxCls = auth.code === "suspect_fake" ? "danger" : auth.code === "check_closely" ? "warn" : "ok";
  const title = c.official_name || c.name;
  const setLabel = c.official_set_name || c.set_name || "Unknown Set";
  const numLabel = c.official_number || c.card_number || "?";
  const deep = c.deep_inspect;
  const reasonsHtml = (c.fake_reasons && c.fake_reasons.length)
    ? '<ul class="reason-list">' + c.fake_reasons.map((r) => "<li>" + escapeHtml(r) + "</li>").join("") + "</ul>"
    : c.fake_risk === "assumed_real"
      ? '<div style="font-size:13px;">Batch counterfeit checks were skipped. Run Deep Inspect to check this card.</div>'
      : deep ? "" : '<div style="font-size:13px;">No visual or database counterfeit tells detected in batch scan.</div>';
  const deepHtml = deep
    ? '<div style="margin-top:6px;padding-top:8px;border-top:1px solid var(--border);font-size:13px;"><div><b>Deep Verdict:</b> ' + escapeHtml(deep.verdict) + ' · <b>Est. Grade:</b> ' + escapeHtml(deep.estimated_psa_grade || "—") + ' · <b>Centering:</b> ' + escapeHtml(deep.centering_front || "—") + '</div><div style="margin-top:4px;">' + escapeHtml(deep.summary || "") + '</div>' + (deep.red_flags && deep.red_flags.length ? '<div style="color:#fca5a5;margin-top:4px;"><b>Red flags:</b> ' + escapeHtml(deep.red_flags.join("; ")) + '</div>' : "") + (deep.condition_flaws && deep.condition_flaws.length ? '<div style="color:#fcd34d;margin-top:4px;"><b>Condition flaws:</b> ' + escapeHtml(deep.condition_flaws.join("; ")) + '</div>' : "") + '</div>'
    : "";
  function candCardHTML(cand, dataAttr, isSelected = false) {
    const imgUrl = cand.image_large || cand.image_url || "";
    const priceText = cand.market_price != null ? "$" + Number(cand.market_price).toFixed(2) : "—";
    const metaLine = [cand.rarity, cand.price_variant].filter(Boolean).join(" · ");
    return '<div class="cand-card' + (isSelected ? " selected" : "") + '" ' + dataAttr + '>' +
      '<div class="cand-card-img">' +
      (imgUrl ? '<img src="' + escapeHtml(imgUrl) + '" loading="lazy" />' : '<span style="font-size:11px;color:var(--muted);">No image</span>') +
      '<span class="price-overlay">' + priceText + '</span></div>' +
      '<div class="cand-card-body">' +
      '<div class="cand-card-title">' + escapeHtml(cand.name) + '</div>' +
      '<div class="cand-card-sub">' + escapeHtml(cand.set_name || "Unknown Set") + ' #' + escapeHtml(cand.number || "?") + '</div>' +
      (metaLine ? '<div class="cand-card-sub">' + escapeHtml(metaLine) + '</div>' : "") +
      '</div></div>';
  }
  const candsHtml = (c.candidates && c.candidates.length > 1)
    ? '<div style="font-size:12px;color:var(--muted);margin-top:4px;">Switch matched print:</div><div class="cand-grid">' + c.candidates.map((cand) => candCardHTML(cand, 'data-cand-id="' + escapeHtml(cand.tcg_id) + '"', cand.tcg_id === c.tcg_id)).join("") + '</div>'
    : "";
  const condOpts = ["NM", "LP", "MP", "HP", "DMG"]
    .map((x) => '<option value="' + x + '"' + (c.condition_estimate === x ? " selected" : "") + '>' + x + '</option>')
    .join("");
  const currentVariant = c.variant || c.price_variant || "normal";
  const varValues = VARIANT_OPTIONS.map(([v]) => v);
  const varList = varValues.includes(currentVariant)
    ? VARIANT_OPTIONS
    : [[currentVariant, currentVariant], ...VARIANT_OPTIONS];
  const varOpts = varList
    .map(([val, lbl]) => '<option value="' + escapeHtml(val) + '"' + (currentVariant === val ? " selected" : "") + '>' + escapeHtml(lbl) + '</option>')
    .join("");

  const modalEl = $("modal-body");
  modalEl.innerHTML =
    '<div class="modal-head"><div><div style="font-size:18px;font-weight:800;">' + escapeHtml(title) + '</div><div style="font-size:12px;color:var(--muted);">' + escapeHtml(setLabel) + ' #' + escapeHtml(numLabel) + ' · ' + escapeHtml(c.edition || "") + ' · Confidence ' + Math.round((c.confidence || 0) * 100) + '%</div></div><button class="btn sm" id="m-close">Close</button></div>' +
    '<div class="compare-grid"><div class="compare-pane"><div class="compare-label">Your Scan (' + escapeHtml(c.slot_label || "crop") + ')</div>' + (c.crop_path ? '<img src="' + c.crop_path + '" />' : '<div style="padding:40px;color:var(--muted);font-size:12px;">No crop</div>') + '</div><div class="compare-pane"><div class="compare-label">Official Pokémon TCG Reference</div>' + (c.official_image_url ? '<img src="' + c.official_image_url + '" />' : '<div style="padding:40px;color:var(--muted);font-size:12px;">No official match</div>') + '</div></div>' +
    '<div class="box ' + boxCls + '"><div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;"><strong>Authenticity: ' + auth.label + '</strong><div style="display:flex;gap:6px;"><button class="btn sm success" id="m-mark-real">Mark Real</button><button class="btn sm danger" id="m-mark-fake">Mark Fake</button></div></div>' + reasonsHtml + '<div style="font-size:12px;color:var(--muted);">Printed HP: <b>' + escapeHtml(c.hp || "—") + '</b> vs Official HP: <b>' + escapeHtml(c.official_hp || "—") + '</b> · Condition: <b>' + escapeHtml(c.condition_estimate) + '</b> ' + (c.condition_notes ? "(" + escapeHtml(c.condition_notes) + ")" : "") + '</div></div>' +
    '<div class="box"><div style="font-weight:700;font-size:13px;">Deep Forensic Fake &amp; Grading Check (Front + Back)</div><div style="font-size:12px;color:var(--muted);">Hold the card close to your webcam to snap sharp Front &amp; Back close-ups for texture, font, blue-back contrast, and centering analysis.</div>' +
    '<div class="camera-box di-cam-box"><video id="di-cam" autoplay playsinline muted></video><div id="di-flash" class="shutter-flash"></div>' +
    '<div id="di-cam-placeholder" class="di-cam-placeholder"><div style="font-size:12px;color:var(--muted);">Start webcam to snap close-up Front &amp; Back photos</div><button class="btn sm primary" style="flex:0" id="di-start-cam">Start Camera</button></div></div>' +
    '<div class="camera-tools" hidden></div>' +
    '<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;"><button class="btn sm" id="di-snap-front">Snap Front</button><button class="btn sm" id="di-snap-back">Snap Back (optional)</button><button class="btn sm primary" style="flex:0" id="di-run" disabled>Run Deep Inspect</button></div>' +
    '<div id="di-snaps" class="di-snaps" style="display:none"><div id="di-front-slot" class="di-snap-slot"><div class="di-snap-head"><span>Front</span></div><span style="font-size:11px;color:var(--muted);">Not snapped</span></div><div id="di-back-slot" class="di-snap-slot"><div class="di-snap-head"><span>Back (optional)</span></div><span style="font-size:11px;color:var(--muted);">Not snapped</span></div></div>' +
    '<div id="di-status" style="font-size:12px;color:var(--muted);"></div>' + deepHtml + '</div>' +
    '<div class="box"><div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;"><div><div style="font-size:12px;color:var(--muted);">TCGplayer Market (' + escapeHtml(c.price_variant || "unmatched") + ')</div><div style="font-size:22px;font-weight:800;color:var(--green);">' + (c.market_price != null ? "$" + Number(c.market_price).toFixed(2) : "Unpriced") + '</div><div style="font-size:11px;color:var(--muted);">' + (c.low_price != null ? "Low $" + Number(c.low_price).toFixed(2) : "") + (c.mid_price != null ? " · Mid $" + Number(c.mid_price).toFixed(2) : "") + (c.high_price != null ? " · High $" + Number(c.high_price).toFixed(2) : "") + '</div></div>' + (c.tcgplayer_url ? '<a class="btn sm" href="' + c.tcgplayer_url + '" target="_blank" rel="noopener">Open TCGplayer ↗</a>' : "") + '</div>' + candsHtml + '<div style="display:flex;gap:6px;margin-top:6px;"><input type="text" id="m-rematch-q" class="text-input" style="flex:1" placeholder="Re-search TCG API (e.g. Charizard 4/102)" /><button class="btn sm" id="m-rematch-btn">Search</button></div><div id="m-rematch-results" class="cand-grid"></div></div>' +
    '<div class="form-grid"><label class="field">Condition<select id="m-cond" class="select-input">' + condOpts + '</select></label><label class="field">Variant<select id="m-variant" class="select-input">' + varOpts + '</select></label><label class="field">Quantity<input type="number" id="m-qty" min="1" class="text-input" value="' + (c.quantity || 1) + '" /></label><label class="field" style="grid-column:1/-1;">Notes<input type="text" id="m-notes" class="text-input" value="' + escapeHtml(c.notes || "") + '" placeholder="Binder location, grading notes..." /></label><label style="grid-column:1/-1;display:flex;align-items:center;gap:8px;font-size:13px;color:var(--text);cursor:pointer;"><input type="checkbox" id="m-grade"' + (c.worth_grading ? " checked" : "") + ' /> Worth Grading</label></div>' +
    '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;"><button class="btn danger sm" id="m-delete">Delete Card</button><button class="btn primary" style="flex:0;padding:9px 18px;font-size:13px;" id="m-save">Save Changes</button></div>';

  $("modal-backdrop").classList.add("open");
  if (preserveScrollTop > 0) modalEl.scrollTop = preserveScrollTop;

  $("m-close").addEventListener("click", closeModal);

  async function patchAndRefresh(payload, { closeAfter = false, toastMsg = "Saved" } = {}) {
    const scrollBefore = modalEl.scrollTop;
    const saveBtn = $("m-save");
    if (closeAfter && saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = "Saving...";
    }
    try {
      const r = await fetch("/api/cards/" + c.id, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || "Save failed");
      updateHeaderStats(d.stats);
      syncCardAcrossViews(d.card);
      if (closeAfter) {
        closeModal();
      } else {
        openInspector(d.card, scrollBefore);
      }
      showToast(toastMsg, "ok");
    } catch (err) {
      showToast("Error: " + err.message, "err");
      if (closeAfter && saveBtn) {
        saveBtn.disabled = false;
        saveBtn.textContent = "Save Changes";
      }
    }
  }

  $("m-mark-real").addEventListener("click", () =>
    patchAndRefresh({ user_auth_status: "verified_real" }, { toastMsg: "Marked Verified Real" })
  );
  $("m-mark-fake").addEventListener("click", () =>
    patchAndRefresh({ user_auth_status: "confirmed_fake" }, { toastMsg: "Marked Confirmed Fake" })
  );
  $("m-save").addEventListener("click", () =>
    patchAndRefresh(
      {
        condition_estimate: $("m-cond").value,
        variant: $("m-variant").value,
        quantity: Math.max(1, Number($("m-qty").value || 1)),
        notes: $("m-notes").value,
        worth_grading: $("m-grade").checked,
      },
      { closeAfter: true, toastMsg: "Card changes saved" }
    )
  );
  $("m-delete").addEventListener("click", async () => {
    if (!confirm("Delete this card from catalog?")) return;
    const r = await fetch("/api/cards/" + c.id, { method: "DELETE" });
    const d = await r.json();
    if (!r.ok) {
      showToast("Delete failed", "err");
      return;
    }
    updateHeaderStats(d.stats);
    closeModal();
    syncCardAcrossViews(null, c.id);
    showToast("Card deleted");
  });

  document.querySelectorAll("[data-cand-id]").forEach((row) => {
    row.addEventListener("click", () =>
      patchAndRefresh({ select_candidate_id: row.dataset.candId }, { toastMsg: "Matched print updated" })
    );
  });

  async function runRematchSearch() {
    const q = $("m-rematch-q").value.trim();
    if (q.length < 2) return;
    const resBox = $("m-rematch-results");
    resBox.innerHTML = '<div style="font-size:12px;color:var(--muted);grid-column:1/-1;">Searching...</div>';
    try {
      const r = await fetch("/api/search-tcg?q=" + encodeURIComponent(q));
      const d = await r.json();
      const items = d.results || [];
      if (!items.length) {
        resBox.innerHTML = '<div style="font-size:12px;color:var(--muted);grid-column:1/-1;">No matches found.</div>';
        return;
      }
      resBox.innerHTML = items.map((cand, i) =>
        candCardHTML(cand, 'data-search-idx="' + i + '"', cand.tcg_id === c.tcg_id)
      ).join("");
      resBox.querySelectorAll("[data-search-idx]").forEach((row) => {
        row.addEventListener("click", () =>
          patchAndRefresh(
            { candidate_override: items[Number(row.dataset.searchIdx)] },
            { toastMsg: "Matched print updated" }
          )
        );
      });
    } catch (err) {
      resBox.innerHTML = '<div style="font-size:12px;color:#fca5a5;">Search failed: ' + escapeHtml(err.message) + '</div>';
    }
  }

  $("m-rematch-btn").addEventListener("click", runRematchSearch);
  $("m-rematch-q").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runRematchSearch();
    }
  });

  let frontBlob = null;
  let backBlob = null;
  let frontUrl = null;
  let backUrl = null;
  const diVid = $("di-cam");
  bindCameraControls(diVid);

  async function ensureDiCamera() {
    if (!state.stream?.active) return startCamera(true);
    return attachCamera(diVid, state.stream);
  }

  if (state.stream?.active) ensureDiCamera();

  state.diCleanup = () => {
    diVid.srcObject = null;
    if (frontUrl) URL.revokeObjectURL(frontUrl);
    if (backUrl) URL.revokeObjectURL(backUrl);
  };

  function renderDiSnaps() {
    const wraps = $("di-snaps");
    const runBtn = $("di-run");
    const frontSlot = $("di-front-slot");
    const backSlot = $("di-back-slot");
    const hasAny = Boolean(frontBlob || backBlob);
    wraps.style.display = hasAny ? "grid" : "none";
    runBtn.disabled = !frontBlob;

    if (frontBlob && frontUrl) {
      frontSlot.className = "di-snap-slot filled";
      frontSlot.innerHTML =
        '<div class="di-snap-head"><span>Front</span><button type="button" class="di-clear-btn" id="di-clear-front" title="Clear front">×</button></div>' +
        '<img src="' + frontUrl + '" />';
      $("di-clear-front").addEventListener("click", () => {
        if (frontUrl) URL.revokeObjectURL(frontUrl);
        frontBlob = null;
        frontUrl = null;
        $("di-snap-front").textContent = "Snap Front";
        renderDiSnaps();
      });
    } else {
      frontSlot.className = "di-snap-slot";
      frontSlot.innerHTML = '<div class="di-snap-head"><span>Front</span></div><span style="font-size:11px;color:var(--muted);">Not snapped</span>';
    }

    if (backBlob && backUrl) {
      backSlot.className = "di-snap-slot filled";
      backSlot.innerHTML =
        '<div class="di-snap-head"><span>Back</span><button type="button" class="di-clear-btn" id="di-clear-back" title="Clear back">×</button></div>' +
        '<img src="' + backUrl + '" />';
      $("di-clear-back").addEventListener("click", () => {
        if (backUrl) URL.revokeObjectURL(backUrl);
        backBlob = null;
        backUrl = null;
        $("di-snap-back").textContent = "Snap Back (optional)";
        renderDiSnaps();
      });
    } else {
      backSlot.className = "di-snap-slot";
      backSlot.innerHTML = '<div class="di-snap-head"><span>Back (optional)</span></div><span style="font-size:11px;color:var(--muted);">Not snapped</span>';
    }

    if (frontBlob && backBlob) {
      $("di-status").textContent = "Front + Back ready. Tap Run Deep Inspect.";
    } else if (frontBlob) {
      $("di-status").textContent = "Front ready. Optionally flip card & snap Back, or tap Run Deep Inspect.";
    } else if (backBlob) {
      $("di-status").textContent = "Back ready. Now snap the Front of the card.";
    } else {
      $("di-status").textContent = "";
    }
  }

  async function snapDiSide(side) {
    unlockAudio();
    if (!state.stream || !state.stream.active || diVid.readyState < 2) {
      const ok = await ensureDiCamera();
      if (ok) {
        $("di-status").textContent = "Camera live — hold the card close and tap Snap " + (side === "front" ? "Front" : "Back") + ".";
      }
      return;
    }
    const fl = $("di-flash");
    fl.classList.add("flash");
    setTimeout(() => fl.classList.remove("flash"), 60);
    playChime("snap");

    const blob = await captureRotatedVideoBlob(diVid, 0.92);
    if (!blob) return;

    if (side === "front") {
      if (frontUrl) URL.revokeObjectURL(frontUrl);
      frontBlob = blob;
      frontUrl = URL.createObjectURL(blob);
      $("di-snap-front").textContent = "Retake Front";
    } else {
      if (backUrl) URL.revokeObjectURL(backUrl);
      backBlob = blob;
      backUrl = URL.createObjectURL(blob);
      $("di-snap-back").textContent = "Retake Back";
    }
    renderDiSnaps();
  }

  $("di-start-cam").addEventListener("click", ensureDiCamera);
  $("di-snap-front").addEventListener("click", () => snapDiSide("front"));
  $("di-snap-back").addEventListener("click", () => snapDiSide("back"));

  $("di-run").addEventListener("click", async () => {
    if (!frontBlob) {
      showToast("Snap a close-up Front photo first", "err");
      return;
    }
    const runBtn = $("di-run");
    runBtn.disabled = true;
    runBtn.textContent = "Inspecting...";
    $("di-status").textContent = "Running forensic authenticity & grading check...";
    try {
      const fd = new FormData();
      fd.append("front", frontBlob, "front.jpg");
      if (backBlob) fd.append("back", backBlob, "back.jpg");
      const r = await fetch("/api/cards/" + c.id + "/deep-inspect", { method: "POST", body: fd });
      const d = await r.json();
      if (!r.ok) {
        $("di-status").textContent = "Error: " + (d.detail || "failed");
        runBtn.disabled = false;
        runBtn.textContent = "Run Deep Inspect";
        return;
      }
      updateHeaderStats(d.stats);
      syncCardAcrossViews(d.card);
      openInspector(d.card, modalEl.scrollTop);
      showToast("Deep inspection complete");
    } catch (err) {
      $("di-status").textContent = "Error: " + err.message;
      runBtn.disabled = false;
      runBtn.textContent = "Run Deep Inspect";
    }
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
      const stamp = String(dt.getDate()).padStart(2, "0") + String(dt.getMonth() + 1).padStart(2, "0") + dt.getFullYear();
      a.href = url;
      a.download = (backupFile ? "skanit_merged_" : "skanit_pokebatch_") + stamp + ".json";
      document.body.appendChild(a);
      a.click();
      a.remove();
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
