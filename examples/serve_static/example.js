// KI-Button oeffnet das Chat-Panel der LeanChat-App (aus dem Wheel) als Overlay-Iframe.
const fab = document.getElementById("ki-fab");
const overlay = document.getElementById("ki-overlay");
const frame = document.getElementById("ki-frame");
const closeBtn = document.getElementById("ki-close");

fab.addEventListener("click", () => {
  if (!frame.src) frame.src = "/s/?embed=1";
  overlay.classList.remove("hidden");
});

function close() {
  overlay.classList.add("hidden");
}

closeBtn.addEventListener("click", close);
overlay.addEventListener("click", (e) => {
  if (e.target === overlay) close();
});
