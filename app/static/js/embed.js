// ?embed=1: render the app as a pure chat panel (without header/side panel), e.g.
// for embedding in another app via webview/iframe. The hiding
// happens via a CSS class on <html> so that the existing event wiring in
// main.js stays unchanged.
export function isEmbedMode(search) {
  return new URLSearchParams(search).has("embed");
}

export function applyEmbedMode(search = location.search, doc = document) {
  if (isEmbedMode(search)) doc.documentElement.classList.add("embed");
}
