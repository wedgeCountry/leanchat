import { api } from "./api.js";
import { state } from "./state.js";
import { openSession } from "./sessions.js";

// In-app views of the SPA are encoded as their own path ("/s/<id>") and additionally
// reported server-side in the visit stack so that the back button also within
// the app (same page, different state) returns to the last visited view.
let suppressViewPush = false;

export function viewPath() {
  return state.activeId ? `/s/${state.activeId}` : "/";
}

export function sessionIdFromPath(pathname) {
  const m = /^\/s\/([^/]+)$/.exec(pathname || "");
  return m ? decodeURIComponent(m[1]) : null;
}

function report(path) {
  api.post("/visits", { path }).catch(() => {});
}

export function pushView() {
  if (suppressViewPush) return;
  const path = viewPath();
  history.pushState({ lcView: path }, "", path);
  report(path);
}

export function replaceView() {
  const path = viewPath();
  history.replaceState({ lcView: path }, "", path);
  report(path);
}

export function initViewHistory() {
  window.addEventListener("popstate", () => {
    const id = sessionIdFromPath(location.pathname);
    if (id && id !== state.activeId && state.sessions.some((s) => s.id === id)) {
      suppressViewPush = true;
      openSession(id);
      suppressViewPush = false;
    }
  });
}
