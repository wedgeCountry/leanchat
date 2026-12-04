const fab = document.createElement("button");
fab.id = "ki-fab";
fab.type = "button";
fab.textContent = "KI";
fab.title = "KI-Chat öffnen";

const overlay = document.createElement("div");
overlay.id = "ki-overlay";
overlay.className = "hidden";

const panel = document.createElement("div");
panel.id = "ki-panel";

const header = document.createElement("div");
header.id = "ki-header";
const title = document.createElement("span");
title.textContent = "KI-Chat";
const closeBtn = document.createElement("button");
closeBtn.type = "button";
closeBtn.id = "ki-close";
closeBtn.textContent = "×";
closeBtn.title = "Schließen";
header.append(title, closeBtn);

const log = document.createElement("div");
log.id = "ki-log";

const form = document.createElement("form");
form.id = "ki-form";
const input = document.createElement("input");
input.id = "ki-input";
input.type = "text";
input.placeholder = "Frage an das LLM…";
input.autocomplete = "off";
const send = document.createElement("button");
send.type = "submit";
send.id = "ki-send";
send.textContent = "Senden";
form.append(input, send);

panel.append(header, log, form);
overlay.append(panel);
document.body.append(fab, overlay);

const history = [];

function addMessage(role, text) {
  const el = document.createElement("div");
  el.className = `ki-msg ki-msg-${role}`;
  el.textContent = text;
  log.append(el);
  log.scrollTop = log.scrollHeight;
}

function setBusy(busy) {
  send.disabled = busy;
  input.disabled = busy;
  if (busy) input.placeholder = "LLM antwortet…";
  else input.placeholder = "Frage an das LLM…";
}

fab.addEventListener("click", () => {
  overlay.classList.remove("hidden");
  input.focus();
});
closeBtn.addEventListener("click", () => overlay.classList.add("hidden"));
overlay.addEventListener("click", (e) => {
  if (e.target === overlay) overlay.classList.add("hidden");
});

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const message = input.value.trim();
  if (!message) return;
  input.value = "";
  addMessage("user", message);
  history.push({ role: "user", content: message });
  setBusy(true);
  try {
    const res = await fetch("/api/example-chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, history: history.slice(0, -1) }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    addMessage("assistant", data.reply);
    history.push({ role: "assistant", content: data.reply });
  } catch (err) {
    addMessage("assistant", `Fehler: ${err.message}`);
  } finally {
    setBusy(false);
    input.focus();
  }
});
