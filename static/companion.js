window.scanCompanion = (() => {
  const storageKey = "pokebatch.session.v2";
  const panel = $("scan-session");
  const detail = $("session-detail");
  const sort = $("sort-active");
  const price = $("sort-price");
  let batches = [];
  let revision = 0;
  let currentCards = [];
  try {
    const stored = JSON.parse(sessionStorage.getItem(storageKey));
    if (Array.isArray(stored)) batches = stored.filter(Number.isSafeInteger).slice(-500);
  } catch {}

  function persist() {
    try { sessionStorage.setItem(storageKey, JSON.stringify(batches)); } catch {}
  }

  function decorate() {
    for (const tile of $("last-batch-grid").querySelectorAll(".card-tile")) {
      const card = currentCards.find(item => item.id === Number(tile.dataset.cardId));
      delete tile.dataset.pile;
      tile.querySelector(".pile-label")?.remove();
      if (!card) continue;
      const label = document.createElement("div");
      label.className = "pile-label";
      const match = card.duplicate === "duplicate" ? card.prior_count + " already owned" :
        card.duplicate === "new" ? "New printing" : "Printing uncertain";
      if (sort.checked) tile.dataset.pile = card.pile;
      label.textContent = (sort.checked ? card.pile.toUpperCase() + " · " : "") + match;
      tile.querySelector(".card-meta").append(label);
    }
  }

  function sortThreshold() {
    const amount = price.valueAsNumber;
    return Number.isFinite(amount) && price.validity.valid ? amount : 5;
  }

  async function refresh(threshold = sortThreshold()) {
    const request = ++revision;
    const batchId = state.lastBatchId;
    const response = await fetch("/api/session/insights", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ batch_ids: batches, threshold, detail_batch: batchId }),
      signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) throw new Error("Session details unavailable");
    const summary = await response.json();
    if (revision === request) {
      currentCards = summary.cards;
      decorate();
      $("session-summary").textContent = summary.batch_count ?
        summary.batch_count + " batches · " + summary.card_count + " cards · $" + summary.total_usd.toFixed(2) + " estimated" :
        "Ready for your first batch";
      detail.textContent = summary.new_count + " new · " + summary.duplicate_count + " duplicates · " +
        summary.review_count + " to review · " + summary.unpriced_count + " unpriced" +
        (summary.best_hit ? " · Top card: " + summary.best_hit.name + " ($" + summary.best_hit.market_price.toFixed(2) + ")" : "");
    }
    return summary;
  }

  function update() {
    return refresh().catch(() => {
      detail.textContent = "Session details unavailable. Select Recap to retry.";
      return null;
    });
  }

  async function saved(data) {
    if (batches.length >= 500) {
      batches = [];
      showToast("500 batches reached. Started a new session.");
    }
    batches.push(data.batch_id);
    persist();
    const activeCall = liveVoice.session;
    const insights = await update();
    if (activeCall && activeCall === liveVoice.session && batches.includes(data.batch_id)) {
      liveVoice.batch(data, insights || undefined);
    }
  }

  function removed(batchId) {
    liveVoice.forgetBatch(batchId);
    batches = batches.filter(id => id !== batchId);
    persist();
    update();
    liveVoice.context("Batch #" + batchId + " deleted. Ignore its earlier results.");
  }

  function requireCamera() {
    if (!state.stream?.active || state.startingCamera || state.diStreamOwned || $("cam").readyState < 2 ||
        $("modal-backdrop").classList.contains("open")) throw new Error("Open the scanner and start the camera first.");
  }

  async function snapshot() {
    requireCamera();
    if (!confirm("Share one fresh camera photo with Live Chat? This will not save a scan.")) {
      throw new Error("Photo sharing declined.");
    }
    requireCamera();
    const blob = await captureRotatedVideoBlob($("cam"), 0.78);
    if (!blob || blob.size > 2500000) throw new Error("Snapshot unavailable or too large.");
    const reader = new FileReader();
    return new Promise((resolve, reject) => {
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error("Could not read snapshot."));
      reader.readAsDataURL(blob);
    });
  }

  function highlight(id) {
    const tile = [...$("last-batch-grid").querySelectorAll(".card-tile")]
      .find(item => Number(item.dataset.cardId) === id);
    if (!tile || !state.lastBatch?.cards.some(card => card.id === id) || $("modal-backdrop").classList.contains("open")) {
      throw new Error("Card is not in the displayed scan.");
    }
    document.querySelector('[data-tab="studio"]').click();
    document.querySelectorAll(".pointed").forEach(item => item.classList.remove("pointed"));
    tile.classList.add("pointed");
    tile.scrollIntoView({ block: "center", behavior: "smooth" });
    return "Highlighted card " + id + " in batch " + state.lastBatchId;
  }

  async function action(name, args = {}) {
    switch (name) {
      case "status":
        return JSON.stringify({ camera: Boolean(state.stream?.active), auto: state.autoScan,
          processing: state.inFlight, capturing: state.capturing, displayed_batch: state.lastBatchId,
          displayed_cards: state.lastBatch?.cards.map(card => [card.id, card.slot_label, card.official_name || card.name]),
          sorting: sort.checked, threshold: sortThreshold(), tab: state.activeTab });
      case "capture":
        requireCamera();
        if (!await captureAndScan(null)) throw new Error("Scanner is busy or capture failed.");
        return "Captured. Identification is pending.";
      case "pause":
      case "resume":
        if (name === "resume") requireCamera();
        setAutoScan(name === "resume");
        return state.autoScan ? "Auto-scan on" : "Auto-scan off";
      case "undo":
        if (state.inFlight || state.capturing) throw new Error("Wait for pending scans to finish before undo.");
        return undoLast();
      case "snapshot": return snapshot();
      case "highlight": return highlight(args.card_id);
      case "sort":
      case "recap": {
        if (name === "sort") {
          if (args.threshold != null) {
            if (!Number.isFinite(args.threshold) || args.threshold < 0 || args.threshold > 1000000) {
              throw new Error("Invalid value threshold.");
            }
            price.value = args.threshold.toFixed(2);
          }
          sort.checked = true;
        }
        panel.open = true;
        const threshold = sortThreshold();
        const { cards, ...summary } = await refresh(threshold);
        return JSON.stringify(name === "sort" ? { threshold, cards } : summary);
      }
      default: throw new Error("Unknown scanner command.");
    }
  }

  $("session-recap").onclick = update;
  $("new-session").onclick = () => {
    if (state.inFlight || state.capturing) return showToast("Wait for pending scans to finish.");
    if (!confirm("Start a new session? Saved cards and batches will stay in the catalog.")) return;
    batches.forEach(liveVoice.forgetBatch);
    batches = [];
    persist();
    update();
    liveVoice.context("New scanning session started. Prior scans remain in the catalog.");
  };
  sort.onchange = decorate;
  price.onchange = () => {
    price.value = sortThreshold();
    update();
  };
  if (batches.length) update();
  return { action, saved, removed, refresh: update };
})();
