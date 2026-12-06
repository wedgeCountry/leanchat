import { api } from "./api.js";
import { state } from "./state.js";
import { $, esc } from "./util.js";
import { ICONS } from "./icons.js";

export function addAttachments(files) {
  for (const f of files) {
    if (!f) continue;
    state.pendingAttachments.push({ name: f.name, type: f.type || "application/octet-stream", file: f });
  }
  renderAttachments();
}

// Uploads the attached raw files to the session (multipart, no base64 overhead);
// reading/decoding happens server-side (POST /api/sessions/{sid}/attachments).
// Returns references. ``pending`` default: the current pending list (send() splices it
// earlier for the optimistic UI and passes it through here).
export async function uploadPendingAttachments(sid, pending = state.pendingAttachments.splice(0)) {
  const refs = [];
  for (const a of pending) {
    if (a.file) {
      const form = new FormData();
      form.append("file", a.file, a.name);
      const res = await api.postForm(`/sessions/${sid}/attachments`, form);
      refs.push({ id: res.id, name: res.name, type: res.mime });
    } else {
      refs.push(a);
    }
  }
  renderAttachments();
  return refs;
}

export function renderAttachments() {
  const box = $("attachments");
  box.innerHTML = "";
  state.pendingAttachments.forEach((a, i) => {
    const el = document.createElement("div");
    el.className = "att";
    el.dataset.testid = `attachment-chip-${i}`;
    el.innerHTML = `<span data-testid="attachment-name-${i}">${esc(a.name)}</span><button data-testid="attachment-remove-btn-${i}" title="Entfernen">${ICONS.x}</button>`;
    el.querySelector("button").onclick = () => {
      state.pendingAttachments.splice(i, 1);
      renderAttachments();
    };
    box.appendChild(el);
  });
}
