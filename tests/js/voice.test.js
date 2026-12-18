// voice.js is now a thin adapter over the optional speak-web wheel's shipped JS
// (/vendor/speak-web/*). The wheel's own modules (codecs, protocol) are tested in
// the speak repo (packages/speak-web/tests/js). Here we test the adapter's
// fallback behavior when the wheel is not installed (as in this node env).
import test from "node:test";
import assert from "node:assert/strict";
import {
  SPEAK_WEB,
  voiceStatus,
  voiceAvailable,
  transcribeAudio,
  synthesizeSpeech,
  openSttStream,
  VOICE_UNAVAILABLE_MSG,
} from "../../app/static/js/voice.js";

test("without the speak-web wheel the adapter reports unavailable", async () => {
  assert.equal(SPEAK_WEB, false);
  assert.deepEqual(await voiceStatus(), { available: false, stt: false, tts: false });
  assert.equal(await voiceAvailable(), false);
});

test("server speech functions fail with the unavailable message", async () => {
  await assert.rejects(() => transcribeAudio(new Blob(["x"])), new Error(VOICE_UNAVAILABLE_MSG));
  await assert.rejects(() => synthesizeSpeech("hallo"), new Error(VOICE_UNAVAILABLE_MSG));
  assert.throws(() => openSttStream({}), new Error(VOICE_UNAVAILABLE_MSG));
});
