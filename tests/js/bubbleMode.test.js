import test from "node:test";
import assert from "node:assert/strict";
import { BUBBLE_MODES, NORMAL_MAX_LINES, clampText, isClamped, nextBubbleMode, bubbleModeTitle, defaultBubbleMode } from "../../app/static/js/bubbleMode.js";

const long = Array.from({ length: 15 }, (_, i) => `Zeile ${i + 1}`).join("\n");

test("normal: bis 10 Zeilen bleibt der Text unveraendert", () => {
  const ten = Array.from({ length: NORMAL_MAX_LINES }, (_, i) => `Z${i + 1}`).join("\n");
  assert.equal(clampText(ten, "normal"), ten);
  assert.equal(clampText("kurz", "normal"), "kurz");
});

test("normal: ab 11 Zeilen werden nur 10 Zeilen + [...] gezeigt", () => {
  const out = clampText(long, "normal");
  const lines = out.split("\n");
  assert.equal(lines.length, NORMAL_MAX_LINES + 1);
  assert.equal(lines[NORMAL_MAX_LINES], "[...]");
  assert.equal(lines[0], "Zeile 1");
  assert.equal(lines[NORMAL_MAX_LINES - 1], `Zeile ${NORMAL_MAX_LINES}`);
});

test("full: kompletter Text, auch bei vielen Zeilen", () => {
  assert.equal(clampText(long, "full"), long);
});

test("collapsed: nur 1 Zeile + [...]", () => {
  assert.equal(clampText(long, "collapsed"), "Zeile 1 [...]");
  assert.equal(clampText("nur eine Zeile", "collapsed"), "nur eine Zeile");
});

test("clampText behandelt null/undefined als leeren String", () => {
  assert.equal(clampText(null, "normal"), "");
  assert.equal(clampText(undefined, "collapsed"), "");
});

test("isClamped: true nur wenn der Text im Modus gekuerzt wird", () => {
  assert.equal(isClamped(long, "normal"), true);
  assert.equal(isClamped(long, "collapsed"), true);
  assert.equal(isClamped(long, "full"), false);
  assert.equal(isClamped("kurz", "normal"), false);
  assert.equal(isClamped("kurz", "collapsed"), false);
  assert.equal(isClamped(null, "normal"), false);
  assert.equal(isClamped(undefined, "collapsed"), false);
});

test("nextBubbleMode zyklisch: normal -> full -> collapsed -> normal (Normal-Ansicht gekuerzt)", () => {
  assert.equal(nextBubbleMode("normal"), "full");
  assert.equal(nextBubbleMode("normal", true), "full");
  assert.equal(nextBubbleMode("full", true), "collapsed");
  assert.equal(nextBubbleMode("full", false), "collapsed");
  assert.equal(nextBubbleMode("collapsed"), "normal");
  assert.equal(nextBubbleMode("collapsed", false), "normal", "von collapsed immer nach normal");
  assert.deepEqual(BUBBLE_MODES, ["normal", "full", "collapsed"]);
});

test("nextBubbleMode: ungekuerzte Normal-Ansicht ueberspringt full (full == normal)", () => {
  assert.equal(nextBubbleMode("normal", false), "collapsed");
});

test("bubbleModeTitle liefert deutsche Tooltips pro Zustand", () => {
  assert.equal(bubbleModeTitle("normal"), "Alles anzeigen");
  assert.equal(bubbleModeTitle("full"), "Einklappen");
  assert.equal(bubbleModeTitle("collapsed"), "Ausklappen");
});

test("defaultBubbleMode: nur message startet normal, reasoning/toolcall/toolresult eingeklappt", () => {
  assert.equal(defaultBubbleMode("message"), "normal");
  assert.equal(defaultBubbleMode("reasoning"), "collapsed");
  assert.equal(defaultBubbleMode("toolcall"), "collapsed");
  assert.equal(defaultBubbleMode("toolresult"), "collapsed");
  assert.equal(defaultBubbleMode(undefined), "normal");
});
