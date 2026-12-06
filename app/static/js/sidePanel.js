import { $ } from "./util.js";

// When the side panel opens, its own history entry is pushed so that
// the browser's back button closes the panel instead of leaving the page.
// updateHistory=false only when a pushState follows in the same event
// (e.g. session switch): history.back() is asynchronous and would race with the
// pushState and reset the URL again.
export function setSideHidden(hidden, updateHistory = true) {
  const side = $("side");
  const wasHidden = side.classList.contains("hidden");
  side.classList.toggle("hidden", hidden);
  if (!updateHistory) return;
  if (!hidden && wasHidden) {
    history.pushState({ sidePanelOpen: true }, "", location.pathname + location.search + location.hash);
  } else if (hidden && !wasHidden && history.state?.sidePanelOpen) {
    history.back(); // per UI geschlossen: gepushten Eintrag wieder entfernen
  }
}

export function initSidePanelHistory() {
  window.addEventListener("popstate", () => {
    // Panel open -> back closes it. Toggle the class directly (not via
    // setSideHidden), otherwise popstate would trigger history.back() again.
    if (!$("side").classList.contains("hidden")) {
      $("side").classList.add("hidden");
    }
  });
}
