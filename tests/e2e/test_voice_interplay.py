"""e2e tests: Zusammenspiel von TTS (Speaker-Button the Bubbles) and STT (Mikrofon-Button).

Abgedecktes Verhalten:
- runs the Playback (Speaker-Button), is a Recording unterdrueckt
- Sending in the composer stops the recording; chat line and recording buffer are cleared
- another click on the speaker button stops the playback
- Recording running + click on speaker button -> recording stops (buffer is discarded)

The Voice-Companion is per ``page.route`` stubbed (Status ok, TTS provides a WAV,
STT counts the Aufrufe); the Mikrofon runs about Chromiums Fake-Media-Device.
All Selektoren laufen about ``data-testid``.
"""

from __future__ import annotations

import io
import math
import wave

import pytest

from tests.e2e.test_user_journey import T, _api_client, _chat_once, _login

pytestmark = pytest.mark.e2e

MIC = '[data-testid="mic-btn"]'
TTS_BTN = '[data-testid="bubble-tts-btn"]'
ERROR_OVERLAY = '[data-testid="error-overlay"]'
ERROR_OK = '[data-testid="error-ok"]'

MIC_ON = '() => document.querySelector(\'[data-testid="mic-btn"]\').classList.contains("on")'
MIC_OFF = '() => !document.querySelector(\'[data-testid="mic-btn"]\').classList.contains("on")'
TTS_ON = '() => !!document.querySelector(\'[data-testid="bubble-tts-btn"].on\')'
TTS_OFF = '() => !document.querySelector(\'[data-testid="bubble-tts-btn"].on\')'


def _wav_bytes(seconds: float = 6.0, rate: int = 8000) -> bytes:
    """Small 440 Hz tone as WAV (so that playback lasts a while in the test)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for i in range(int(seconds * rate)):
            v = int(12000 * math.sin(2 * math.pi * 440 * i / rate))
            frames += v.to_bytes(2, "little", signed=True)
        w.writeframes(bytes(frames))
    return buf.getvalue()


WAV = _wav_bytes()


@pytest.fixture()
def voice_page(server_port):
    """Seite with gestubbtem Voice-Companion and Fake-Mikrofon; provides (page, {"stt_calls": n})."""
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    voice_state = {"stt_calls": 0}
    with sync_playwright() as p:
        browser = p.chromium.launch(
            args=[
                "--use-fake-device-for-media-stream",
                "--use-fake-ui-for-media-stream",
                "--autoplay-policy=no-user-gesture-required",
            ]
        )
        context = browser.new_context(permissions=["microphone"])
        pg = context.new_page()

        def _status(route):
            route.fulfill(json={"available": True, "stt": True, "tts": True}, content_type="application/json")

        def _tts(route):
            route.fulfill(body=WAV, content_type="audio/wav")

        def _stt(route):
            voice_state["stt_calls"] += 1
            route.fulfill(json={"text": "transkribierter Text"}, content_type="application/json")

        pg.route("**/api/voice/status", _status)
        pg.route("**/api/voice/tts", _tts)
        pg.route("**/api/voice/stt", _stt)
        yield pg, voice_state
        context.close()
        browser.close()


def _dismiss_error_if_open(page):
    if page.locator(f"{ERROR_OVERLAY}.open").count():
        page.click(ERROR_OK)
        page.wait_for_selector(f"{ERROR_OVERLAY}:not(.open)", state="attached")


def _setup_with_answer(page, base_url, llm_expect, email):
    """Register/log in and send a message so that an assistant bubble with a speaker button exists."""
    api_client = _api_client(base_url)
    # Disable minimalism (default on): speaker button directly visible in the bubble head
    res = api_client.put("/api/settings", json={"bubbles_minimal": False})
    assert res.status_code == 200, res.text
    _login(page, base_url)
    _chat_once(page, "Bitte vorlesen", 1, llm_expect["default"], llm_expect["timeout_ms"])
    page.locator(TTS_BTN).first.wait_for(state="visible")
    page.locator(MIC).wait_for(state="visible")


def test_speaker_pressed_again_stops_playback(voice_page, base_url, llm_expect):
    """Playback running -> another click on the speaker button stops it."""
    page, _ = voice_page
    _setup_with_answer(page, base_url, llm_expect, "voice-toggle@example.com")

    page.locator(TTS_BTN).first.click()
    page.wait_for_function(TTS_ON, timeout=10000)

    # another click on the same speaker button -> playback stops (without error overlay)
    page.locator(TTS_BTN).first.click()
    page.wait_for_function(TTS_OFF, timeout=10000)
    assert page.locator(f"{ERROR_OVERLAY}.open").count() == 0, "Stopp der Wiedergabe darf kein Fehler-Overlay oeffnen"

    # then is the Mikrofon again normal nutzbar (Recording startet)
    page.locator(MIC).click()
    page.wait_for_function(MIC_ON, timeout=10000)
    page.locator(MIC).click()
    page.wait_for_function(MIC_OFF, timeout=10000)


def test_playback_suppresses_recording(voice_page, base_url, llm_expect):
    """Playback running -> microphone click does NOT start a recording (suppressed)."""
    page, voice_state = voice_page
    _setup_with_answer(page, base_url, llm_expect, "voice-suppress@example.com")

    page.locator(TTS_BTN).first.click()
    page.wait_for_function(TTS_ON, timeout=10000)

    # Mikrofon while the Playback press: Recording darf not starten
    page.locator(MIC).click()
    page.wait_for_timeout(800)
    assert page.evaluate(MIC_ON) is False, "Aufnahme wurde trotz Wiedergabe gestartet"
    assert voice_state["stt_calls"] == 0
    _dismiss_error_if_open(page)

    # Playback stoppen -> then funktioniert the Mikrofon again
    page.locator(TTS_BTN).first.click()
    page.wait_for_function(TTS_OFF, timeout=10000)
    page.locator(MIC).click()
    page.wait_for_function(MIC_ON, timeout=10000)
    page.locator(MIC).click()
    page.wait_for_function(MIC_OFF, timeout=10000)


def test_speaker_press_stops_recording(voice_page, base_url, llm_expect):
    """Recording running -> click on the speaker button stops the recording (buffer is discarded)."""
    page, voice_state = voice_page
    _setup_with_answer(page, base_url, llm_expect, "voice-tts-stops-rec@example.com")

    page.locator(MIC).click()
    page.wait_for_function(MIC_ON, timeout=10000)

    # Speaker-Button press: Playback startet, Recording stoppt
    page.locator(TTS_BTN).first.click()
    page.wait_for_function(TTS_ON, timeout=10000)
    page.wait_for_function(MIC_OFF, timeout=10000)

    # Recording buffer was discarded: no STT call, no text in the composer
    page.wait_for_timeout(1000)
    assert voice_state["stt_calls"] == 0, "Puffer der abgebrochenen Aufnahme wurde doch transkribiert"
    assert page.locator(T["chat_input"]).input_value() == ""


def test_submit_stops_recording_and_clears_input_and_buffer(voice_page, base_url, llm_expect):
    """Send stoppt the Recording; Chat line and Recording-Puffer are geleert."""
    page, voice_state = voice_page
    _api_client(base_url)
    _login(page, base_url)
    page.locator(MIC).wait_for(state="visible")

    # Recording starten, then Text type and send
    page.locator(MIC).click()
    page.wait_for_function(MIC_ON, timeout=10000)
    page.fill(T["chat_input"], "Nachricht trotz laufender Aufnahme")
    page.click(T["send_btn"])

    # Recording was stopped by sending
    page.wait_for_function(MIC_OFF, timeout=10000)
    # Chat line was cleared
    page.wait_for_function(
        "() => document.querySelector('[data-testid=\"chat-input\"]').value === ''",
        timeout=10000,
    )

    # LLM-Response abwarten (Mock: "Hallo Welt")
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )

    # Recording buffer was discarded: no STT call, and later also
    # no transcribed text inserted into the cleared chat line
    page.wait_for_timeout(1000)
    assert voice_state["stt_calls"] == 0, "Puffer wurde nach dem Senden doch transkribiert"
    assert page.locator(T["chat_input"]).input_value() == ""
    assert page.evaluate(MIC_ON) is False


def test_speech_mode_radio_applies_immediately_without_save(voice_page, base_url, llm_expect):
    """Firefox-artig (no SpeechRecognition, speechSynthesis vorhanden): Selection von
    System API in the settings overlay hides the microphone immediately (without saving),
    the Speaker remains (TTS verfuegbar) and the Label nennt the fehlende Richtung;
    Abort stellt the gespeicherten Mode again her."""
    page, _ = voice_page
    # Firefox has no SpeechRecognition, aber speechSynthesis
    page.add_init_script("window.SpeechRecognition = undefined; window.webkitSpeechRecognition = undefined;")
    _setup_with_answer(page, base_url, llm_expect, "voice-radio@example.com")
    # Voice-Companion stubbed ok + Mode "server" -> Mic and Speaker visible
    page.locator(MIC).wait_for(state="visible")
    page.locator(TTS_BTN).first.wait_for(state="visible")

    page.click(T["burger_btn"])
    page.click(T["settings_btn"])
    page.wait_for_selector(f'{T["settings_overlay"]}.open')
    page.click('[data-testid="set-speech-system"]')
    # without saving: mic disappears immediately, speaker remains, label per direction
    page.locator(MIC).wait_for(state="hidden")
    assert page.locator(TTS_BTN).first.is_visible()
    assert page.locator('[data-testid="speech-status"]').inner_text() == "Nur TTS verfügbar"

    # Abort without Save: persistierter Mode (server) is wiederhergestellt
    page.click('[data-testid="set-cancel"]')
    page.wait_for_selector(f'{T["settings_overlay"]}:not(.open)', state="attached")
    page.locator(MIC).wait_for(state="visible")
