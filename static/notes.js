const notesEditor = (() => {
  const editor = document.getElementById("notes-editor");
  const status = document.getElementById("notes-status");
  const saveButton = document.getElementById("notes-save");
  const conflict = document.getElementById("notes-conflict");
  const latest = document.getElementById("notes-latest");
  const useLatest = document.getElementById("notes-use-latest");
  const saveDraft = document.getElementById("notes-save-draft");
  let saved = null;
  let remote = null;
  let busy = false;
  let refreshPending = false;
  let timer;

  const dirty = () => saved && editor.value !== saved.content;
  const visible = () => document.getElementById("tab-notes").classList.contains("active");

  function show(message, error = false) {
    status.textContent = message;
    status.classList.toggle("warn", error);
    saveButton.disabled = busy || !!remote || (saved && !dirty());
    saveButton.textContent = saved ? "Save" : "Retry";
    useLatest.disabled = saveDraft.disabled = busy;
  }

  function accept(note) {
    saved = note;
    remote = null;
    conflict.hidden = true;
    latest.value = "";
    editor.disabled = false;
    if (editor.value !== note.content) editor.value = note.content;
  }

  function reconcile(note) {
    if (!dirty() || note.content === editor.value) {
      accept(note);
    } else if (note.version !== saved.version) {
      remote = note;
      latest.value = note.content;
      conflict.hidden = false;
    }
  }

  async function sync(write = false) {
    if (busy) {
      if (!write) refreshPending = true;
      return;
    }
    clearTimeout(timer);
    busy = true;
    show(write ? "Saving…" : "Checking notes…");
    const content = editor.value;
    let error;
    try {
      const response = await fetch("/api/notes", write ? {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content, version: (remote || saved).version }),
      } : { cache: "no-store" });
      if (response.status === 403) throw new Error("Use localhost or your authorized Tailscale account.");
      if (!response.ok && response.status !== 409) throw new Error("Notes unavailable. Try again.");
      const note = await response.json();
      if (write && response.ok) {
        // The user may still be typing while the save is in flight.
        saved = { content, version: note.version };
        remote = null;
        conflict.hidden = true;
      } else {
        reconcile(note);
      }
    } catch (err) {
      error = err.message;
    } finally {
      busy = false;
    }
    if (error) show(error, true);
    else if (remote) show("Two versions — autosave paused", true);
    else if (dirty()) schedule();
    else show("Saved");
    if (refreshPending) {
      refreshPending = false;
      sync();
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (busy || remote) return;
    if (!dirty()) return show("Saved");
    show("Unsaved changes");
    timer = setTimeout(() => sync(true), 700);
  }

  function refresh() {
    if (visible()) sync();
  }

  editor.oninput = schedule;
  editor.onkeydown = (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      saveButton.click();
    }
  };
  saveButton.onclick = () => sync(!!saved);
  useLatest.onclick = () => {
    if (!confirm("Discard your unsaved draft and use the saved Markdown?")) return;
    accept(remote);
    show("Saved");
  };
  saveDraft.onclick = () => {
    if (confirm("Replace the saved Markdown below with your edited draft?")) sync(true);
  };
  window.addEventListener("focus", refresh);
  window.addEventListener("beforeunload", (event) => {
    if (dirty()) {
      event.preventDefault();
      event.returnValue = true;
    }
  });
  return { refresh };
})();
