// Codex negotiates the call locally; only the microphone goes on the WebRTC track.
const liveVoice = (() => {
  const startButtons = document.querySelectorAll("#voice-start, #notes-voice");
  const panel = document.getElementById("voice-panel");
  const status = document.getElementById("voice-status");
  const caption = document.getElementById("voice-caption");
  const mute = document.getElementById("voice-mute");
  const end = document.getElementById("voice-end");
  const audio = document.getElementById("voice-audio");
  const play = document.getElementById("voice-play");
  const readout = document.getElementById("btn-voice");
  let current = null;

  function stop(call, error = "") {
    if (current !== call) return;
    current = null;
    clearTimeout(call.timer);
    call.mic?.stop();
    call.pc?.close();
    call.socket?.close();
    audio.pause();
    audio.srcObject = null;
    play.hidden = true;
    panel.hidden = !error;
    status.textContent = "Chat unavailable";
    caption.textContent = error;
    end.textContent = "Dismiss";
    mute.disabled = true;
    for (const button of startButtons) button.disabled = false;
    readout.disabled = false;
  }

  async function playAudio(call) {
    try {
      await audio.play();
      play.hidden = true;
    } catch {
      if (current === call) play.hidden = false;
    }
  }

  function updateStatus(call) {
    status.textContent = call.mic.enabled ? "Live · Mic on" : "Live · Muted";
    mute.textContent = call.mic.enabled ? "Mute" : "Unmute";
    mute.setAttribute("aria-pressed", !call.mic.enabled);
  }

  function sendBatch(call, batch) {
    // Codex v3 accepts at most 500 UTF-8 bytes per context append.
    const cards = batch.cards.map((c) => [
      c.slot_label, c.official_name || c.name, c.official_set_name || c.set_name,
      c.official_number || c.card_number, c.variant, c.market_price,
      c.condition_estimate, c.worth_grading, c.user_auth_status || c.fake_risk,
    ]);
    const text = `Batch ${batch.batch_id} (full photo available by batch ID; slot, name, set, number, finish, USD, condition, worth grading, authenticity): ` +
      JSON.stringify(cards) + `\nBatch complete: ${batch.card_count} cards, $${batch.total_value} total.`;
    const bytes = new TextEncoder().encode(text);
    const decoder = new TextDecoder();
    for (let start = 0; start < bytes.length;) {
      let end = Math.min(start + 500, bytes.length);
      while (end < bytes.length && (bytes[end] & 0xc0) === 0x80) end--;
      const chunk = decoder.decode(bytes.subarray(start, end));
      try {
        call.events.send(JSON.stringify({ type: "session.context.append", content: [{ type: "input_text", text: chunk }] }));
      } catch (err) {
        // A call dropping during a scan must not turn a saved batch into a scan failure.
        stop(call, "Could not share the new batch: " + err.message);
        return;
      }
      start = end;
    }
  }

  function onEvent(call, msg) {
    if (current !== call) return;
    if (msg.type === "error") {
      stop(call, msg.error?.message || "Codex Live reported an error.");
    } else if (msg.type === "session.started") {
      clearTimeout(call.timer);
      call.ready = true;
      mute.disabled = false;
      updateStatus(call);
      caption.textContent = "Ask about a batch photo, search your collection, or update your notes.";
      for (const batch of call.pending) sendBatch(call, batch);
      call.pending.length = 0;
    } else if (msg.type === "input_transcript.added" || msg.type === "output_transcript.added") {
      // The final fragment of a question may arrive after the answer starts.
      const user = msg.type === "input_transcript.added";
      const line = user ? call.user : call.assistant;
      const now = performance.now();
      if (now - line.at > 3000) line.text = "";
      line.at = now;
      line.text = (line.text + msg.item.text).slice(-240);
      if (user && now - call.assistant.at < 1000 && !/[\p{L}\p{N}]/u.test(msg.item.text)) return;
      caption.textContent = (user ? "You: " : "PokéBatch: ") + line.text;
      caption.scrollTop = caption.scrollHeight;
    }
  }

  async function connect() {
    const call = { pending: [], user: { text: "", at: -Infinity }, assistant: { text: "", at: -Infinity } };
    current = call;
    for (const button of startButtons) button.disabled = true;
    readout.disabled = true;
    window.speechSynthesis?.cancel();
    panel.hidden = false;
    mute.disabled = true;
    mute.textContent = "Mute";
    end.textContent = "End chat";
    status.textContent = "Starting chat…";
    caption.textContent = "OpenAI receives microphone audio, card details, and any batch photos or notes accessed during chat.";
    try {
      if (!navigator.mediaDevices || !window.RTCPeerConnection) throw new Error("Use HTTPS or localhost in a WebRTC browser.");
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      const [mic] = stream.getAudioTracks();
      if (current !== call) { mic.stop(); return; }
      call.mic = mic;
      mic.onended = () => stop(call, "Microphone disconnected.");
      caption.textContent = "Connecting to Codex Live…";
      call.timer = setTimeout(() => stop(call, "Connection timed out. Check your network and Codex login."), 45000);
      const pc = call.pc = new RTCPeerConnection();
      pc.addTrack(mic, stream);
      pc.ontrack = (ev) => {
        if (current !== call) return;
        audio.srcObject = new MediaStream([ev.track]);
        playAudio(call);
      };
      pc.onconnectionstatechange = () => {
        if (pc.connectionState === "failed") stop(call, "Voice connection lost. Start a new chat.");
      };
      const events = call.events = pc.createDataChannel("oai-events");
      events.onmessage = (e) => onEvent(call, JSON.parse(e.data));
      events.onclose = () => stop(call, "Voice session closed.");
      await pc.setLocalDescription(await pc.createOffer());
      if (current !== call) return;
      const url = new URL("/api/voice", location.href);
      url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
      const socket = call.socket = new WebSocket(url);
      socket.onopen = () => socket.send(pc.localDescription.sdp);
      socket.onclose = () => stop(call, "Voice server disconnected. Use localhost or the authorized Tailscale account.");
      socket.onmessage = async (e) => {
        if (current !== call) return;
        const msg = JSON.parse(e.data);
        if (msg.type === "error") stop(call, msg.message);
        if (msg.type === "lookup") {
          call.assistant.text = "";
          caption.textContent = {
            read_notes: "Reading your notes…",
            edit_notes: "Updating your notes…",
            inspect_batch_photo: "Inspecting the full batch photo…",
            lookup_cards: "Looking up cards in your catalog…",
          }[msg.tool];
        }
        if (msg.type === "notes_changed") {
          notesEditor.refresh();
          showToast("Live Chat updated collection.md");
        }
        if (msg.type === "answer") {
          try {
            await pc.setRemoteDescription({ type: "answer", sdp: msg.sdp });
          } catch (err) {
            stop(call, "Could not establish voice audio: " + err.message);
          }
        }
      };
    } catch (err) {
      stop(call, err.name === "NotAllowedError" ? "Microphone permission denied. Allow access and try again." : err.message);
    }
  }

  for (const button of startButtons) button.onclick = connect;
  mute.onclick = () => {
    current.mic.enabled = !current.mic.enabled;
    updateStatus(current);
  };
  end.onclick = () => { if (current) stop(current); else panel.hidden = true; };
  play.onclick = () => playAudio(current);
  window.addEventListener("pagehide", () => { if (current) stop(current); });

  return {
    get active() { return current !== null; },
    batch(data) {
      if (!current) return;
      if (!current.ready) current.pending.push(data);
      else if (current.events.readyState === "open") sendBatch(current, data);
    },
  };
})();
