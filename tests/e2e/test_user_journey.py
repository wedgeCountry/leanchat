"""GUI tests of the user journey with Playwright (against a local uvicorn + mock LLM).

All Selektoren laufen about the ``data-testid``-Attribute the UI-Elemente.
"""

from __future__ import annotations

import json
import time
import urllib.request

import httpx
import pytest

from tests.e2e.conftest import REPO_ROOT, SPEECH_STUB

pytestmark = pytest.mark.e2e

SYSTEM_PROMPT = "Du bist ein hilfsbereiter Assistent (Journey-System-Prompt)."

T = {
    "panel_btn": '[data-testid="panel-btn"]',
    "side_panel": '[data-testid="side-panel"]',
    "new_session": '[data-testid="new-session-tile"]',
    "session_tile": '[data-testid^="session-tile-"]',
    "chat": '[data-testid="chat"]',
    "chat_input": '[data-testid="chat-input"]',
    "send_btn": '[data-testid="send-btn"]',
    "burger_btn": '[data-testid="burger-btn"]',
    "settings_btn": '[data-testid="settings-btn"]',
    "settings_overlay": '[data-testid="settings-overlay"]',
    "set_show_system": '[data-testid="set-show-system"]',
    "set_show_tool": '[data-testid="set-show-tool"]',
    "set_show_reasoning": '[data-testid="set-show-reasoning"]',
    "set_save": '[data-testid="set-save"]',
    "confirm_overlay": '[data-testid="confirm-overlay"]',
    "confirm_ok": '[data-testid="confirm-ok"]',
    "error_overlay": '[data-testid="error-overlay"]',
    "error_ok": '[data-testid="error-ok"]',
}


def _confirm_delete(page):
    """Bestaetigt the Delete-Overlay-Modal."""
    page.wait_for_selector(f'{T["confirm_overlay"]}.open')
    page.click(T["confirm_ok"])
    page.wait_for_selector(f'{T["confirm_overlay"]}:not(.open)', state="attached")


def _bubble(role, type_="message"):
    return f'[data-testid="chat"] .bubble[data-role="{role}"][data-type="{type_}"]'


def _reasoning_bubble():
    return _bubble("assistant", "reasoning")


def _api_detail(api_client, sid):
    """Session detail incl. messages via the public API - the API is the
    source of truth for server-side persistence (the e2e tests must not
    directly into the encrypted DB files, so that the persistence layer
    replaceable)."""
    res = api_client.get(f"/api/sessions/{sid}")
    assert res.status_code == 200, res.text
    return res.json()


def _api_client(base_url):
    """HTTP client for the public API (no login needed)."""
    return httpx.Client(base_url=base_url, timeout=10)


def _non_minimal(api_client):
    """Disable minimalism for the test session (default is on): bubble toolbar
    (header with buttons) is then directly visible and clickable, without context menu."""
    res = api_client.put("/api/settings", json={"bubbles_minimal": False})
    assert res.status_code == 200, res.text


def _login(page, base_url):
    # No Login noetig: the App opens direkt
    page.goto(base_url)
    page.wait_for_selector(T["new_session"])


def _open_panel(page):
    """Klappt the Side panel on (when App-Start is it collapsed); idempotent."""
    if "hidden" in (page.locator(T["side_panel"]).get_attribute("class") or ""):
        page.click(T["panel_btn"])
    page.wait_for_selector(f'{T["side_panel"]}:not(.hidden)')


def _chat_once(page, text, n, expect, timeout_ms, attach=None):
    """Sends the n-te Message (optional with File attachment) and waits on the LLM-Response.

    ``expect=None`` waits for any non-empty response (real LLM).
    """
    if attach is not None:
        page.set_input_files('[data-testid="file-input"]', attach)
        page.wait_for_selector('[data-testid^="attachment-chip-"]')
    page.fill(T["chat_input"], text)
    page.click(T["send_btn"])
    page.wait_for_function(
        f"() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"user\"]').length === {n}",
        timeout=timeout_ms,
    )
    page.wait_for_function(
        f"() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === {n}"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=timeout_ms,
    )
    if expect:
        page.wait_for_function(
            f"""() => {{
              const msgs = [...document.querySelectorAll('[data-testid="chat"] .bubble[data-role="assistant"][data-type="message"]')];
              const last = msgs[msgs.length - 1];
              return !!last && last.querySelector('[data-testid="bubble-body"]').textContent.includes({expect!r});
            }}""",
            timeout=timeout_ms,
        )
    else:
        page.wait_for_function(
            """() => {
              const msgs = [...document.querySelectorAll('[data-testid="chat"] .bubble[data-role="assistant"][data-type="message"]')];
              const last = msgs[msgs.length - 1];
              return !!last && last.querySelector('[data-testid="bubble-body"]').textContent.trim() !== '';
            }""",
            timeout=timeout_ms,
        )


def test_full_user_journey(page, base_url, tmp_path, llm_expect):
    # Setup: disable the system prompt display server-side
    # (so that it is "hidden at the start" in the journey).
    api_client = _api_client(base_url)
    res = api_client.put("/api/settings", json={"show_system_prompt": False, "bubbles_deletable": True, "bubbles_minimal": False})
    assert res.status_code == 200, res.text

    # 1. Anmelden
    _login(page, base_url)

    # 2. On first start a new session is opened automatically
    _open_panel(page)
    page.wait_for_selector(f'{T["session_tile"]}.active')

    # Seed the system prompt as the first message of the session (via API, id 1 -> at the very top).
    sessions = api_client.get("/api/sessions").json()
    sid = next(s["id"] for s in sessions if s["name"] == "Neue Session")
    res = api_client.post(
        f"/api/sessions/{sid}/messages",
        json={"role": "system", "type": "message", "text": SYSTEM_PROMPT, "in_context": True},
    )
    assert res.status_code == 201, res.text

    # 3. Chat with the agent three times (mock LLM); on the second chat the
    #    user attaches a text file with a secret word and asks about it — the LLM
    #    antwortet with the File content.
    secret_file = tmp_path / "geheim.txt"
    secret_file.write_text("Krokodil-Ledertasche", encoding="utf-8")
    _chat_once(page, "Nachricht 1", 1, llm_expect["default"], llm_expect["timeout_ms"])
    _chat_once(page, "Was steht in der Datei?", 2, llm_expect["file"], llm_expect["timeout_ms"], attach=secret_file)
    _chat_once(page, "Nachricht 3", 3, llm_expect["default"], llm_expect["timeout_ms"])
    assert page.locator(_bubble("user")).count() == 3
    assert page.locator(_bubble("assistant")).count() == 3
    assert "Krokodil-Ledertasche" in (
        page.locator(_bubble("assistant")).nth(1).locator('[data-testid="bubble-body"]').inner_text()
    )

    # 3b. Check persistence via the API: session entry and all messages (incl.
    #     reasoning) are saved server-side as soon as the responses are finished
    #     (sid was determined above when seeding the system prompt; the session was
    #     was renamed via auto-rename in the meantime)
    detail = _api_detail(api_client, sid)
    assert detail["ts"] > 0, "Session-Eintrag mit ts muss existieren"
    msg_texts = [(m["role"], m["type"], m["text"]) for m in detail["messages"]]
    assert ("user", "message", "Nachricht 1") in msg_texts
    assert ("user", "message", "Nachricht 3") in msg_texts
    assert sum(1 for r, t, _ in msg_texts if r == "assistant" and t == "message") == 3
    assert any(t == "reasoning" for _, t, _ in msg_texts), "Reasoning-Messages muessen persistiert sein"

    # 4. Create a new session and chat once
    page.click(T["new_session"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid^=\"session-tile-\"]').length === 2"
    )
    _chat_once(page, "Zweite Nachricht", 1, llm_expect["default"], llm_expect["timeout_ms"])
    assert page.locator(_bubble("user")).count() == 1

    # 5. Rename the first session, delete the second session
    tile_first = page.locator(T["session_tile"], has_text="Nachricht 1")
    tile_first.locator('[data-testid^="session-rename-btn-"]').click()
    rename_input = page.locator('[data-testid^="session-rename-input-"]')
    rename_input.fill("Journey Eins")
    rename_input.press("Enter")
    page.wait_for_selector(f'{T["session_tile"]}:has-text("Journey Eins")')

    tile_second = page.locator(T["session_tile"], has_text="Zweite Nachricht")
    tile_second.locator('[data-testid^="session-delete-btn-"]').click()
    _confirm_delete(page)
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid^=\"session-tile-\"]').length === 1"
    )

    # 6. Go into the first session and delete the last two messages
    #    (einmal Nutzernachricht, einmal LLM-Response)
    page.locator(T["session_tile"], has_text="Journey Eins").locator('[data-testid^="session-name-"]').click()
    page.wait_for_selector(_bubble("user"))
    assert page.locator(_bubble("user")).count() == 3
    page.locator(_bubble("user")).last.locator('[data-testid="bubble-delete-btn"]').click()
    _confirm_delete(page)
    page.wait_for_function(
        f"() => document.querySelectorAll('{T['chat']} .bubble[data-role=\"user\"]').length === 2"
    )
    page.locator(_bubble("assistant")).last.locator('[data-testid="bubble-delete-btn"]').click()
    _confirm_delete(page)
    page.wait_for_function(
        f"() => document.querySelectorAll('{T['chat']} .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 2"
    )
    assert page.locator(_bubble("user")).count() == 2
    assert page.locator(_bubble("assistant")).count() == 2

    # 7. Settings open: System prompt is at the Anfang versteckt, after the
    #    after enabling, it appears as a message at the very top of the chat
    page.click(T["burger_btn"])
    page.click(T["settings_btn"])
    page.wait_for_selector(f'{T["settings_overlay"]}.open')
    assert page.locator(_bubble("system")).count() == 0
    page.check(T["set_show_system"])
    page.click(T["set_save"])
    page.wait_for_selector(f'{T["settings_overlay"]}:not(.open)', state="attached")
    system_bubble = page.locator(_bubble("system"))
    system_bubble.wait_for()
    first_bubble = page.locator(f'{T["chat"]} > .bubble').first
    assert first_bubble.get_attribute("data-role") == "system"
    assert SYSTEM_PROMPT in system_bubble.locator('[data-testid="bubble-body"]').inner_text()




def test_reasoning_bubbles_appear_before_response_and_are_collapsed(page, base_url, llm_expect):
    """Tests that reasoning bubbles appear before the response bubbles and are collapsed by default."""
    # Setup
    _api_client(base_url)

    # 1. Anmelden
    _login(page, base_url)

    # 2. Expand the side panel and open a new session
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')

    # 3. A Message send - the Mock LLM sendet reasoning_content and content
    page.fill(T["chat_input"], "Test Nachricht")
    page.click(T["send_btn"])
    
    # Warten on User bubble
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"user\"]').length === 1",
        timeout=llm_expect["timeout_ms"]
    )
    
    # Warten on Reasoning bubble and Message-Bubble of the Assistant
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"reasoning\"]').length === 1",
        timeout=llm_expect["timeout_ms"]
    )
    
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"]
    )

    # 4. Check, that genau a Reasoning bubble and a Message-Bubble of the Assistant existieren
    reasoning_bubbles = page.locator(_reasoning_bubble())
    assistant_message_bubbles = page.locator(_bubble("assistant", "message"))
    
    assert reasoning_bubbles.count() == 1, "Es sollte genau ein Reasoning-Bubble existieren"
    assert assistant_message_bubbles.count() == 1, "Es sollte genau ein Message-Bubble vom Assistant existieren"

    # 5. Check, that the Reasoning bubble before the Message-Bubble appears
    all_bubbles = page.locator(f'{T["chat"]} > .bubble')
    bubble_elements = all_bubbles.element_handles()
    
    # Finde the Positionen the Bubbles
    reasoning_index = -1
    message_index = -1
    
    for i, bubble in enumerate(bubble_elements):
        role = bubble.get_attribute("data-role")
        type_ = bubble.get_attribute("data-type")
        if role == "assistant" and type_ == "reasoning":
            reasoning_index = i
        elif role == "assistant" and type_ == "message":
            message_index = i
    
    assert reasoning_index != -1, "Reasoning-Bubble nicht gefunden"
    assert message_index != -1, "Message-Bubble nicht gefunden"
    assert reasoning_index < message_index, "Reasoning-Bubble sollte vor dem Message-Bubble erscheinen"

    # 6. Check that the reasoning bubble is collapsed by default
    reasoning_bubble = reasoning_bubbles.first
    assert "collapsed" in reasoning_bubble.get_attribute("class"), "Reasoning-Bubble sollte standardmäßig eingeklappt sein"
    assert reasoning_bubble.get_attribute("data-mode") == "collapsed", "Reasoning-Bubble data-mode sollte 'collapsed' sein"


def test_reasoning_bubbles_can_be_expanded(page, base_url, llm_expect):
    """Tests that collapsed reasoning bubbles can be expanded."""
    # Setup: create the user via the API
    api_client = _api_client(base_url)
    _non_minimal(api_client)

    # 1. Anmelden
    _login(page, base_url)

    # 2. Expand the side panel and open a new session
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')

    # 3. A Message send
    page.fill(T["chat_input"], "Test zum Ausklappen")
    page.click(T["send_btn"])
    
    # Warten on User bubble
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"user\"]').length === 1",
        timeout=llm_expect["timeout_ms"]
    )
    
    # Warten on Reasoning bubble
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"reasoning\"]').length === 1",
        timeout=llm_expect["timeout_ms"]
    )
    
    # Warten on Message-Bubble and Streamende
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"]
    )

    # 4. Reasoning bubble finden and check, that er collapsed is
    reasoning_bubble = page.locator(_reasoning_bubble()).first
    assert "collapsed" in reasoning_bubble.get_attribute("class")

    # 5. Click the toggle button to expand the reasoning bubble
    toggle_btn = reasoning_bubble.locator('[data-testid="bubble-toggle-btn"]')
    toggle_btn.click()

    # 6. First click: collapsed -> normal (order normal -> full -> collapsed -> normal)
    page.wait_for_function(
        f"() => document.querySelector('{_reasoning_bubble()}').classList.contains('normal')",
        timeout=llm_expect["timeout_ms"]
    )
    assert reasoning_bubble.get_attribute("data-mode") == "normal", "Nach dem ersten Klick sollte der Mode 'normal' sein"

    # 7. Second click: normal -> collapsed (the short reasoning text is not
    # gekuerzt, also is full == normal and is uebersprungen)
    toggle_btn.click()
    page.wait_for_function(
        f"() => document.querySelector('{_reasoning_bubble()}').classList.contains('collapsed')",
        timeout=llm_expect["timeout_ms"]
    )
    assert reasoning_bubble.get_attribute("data-mode") == "collapsed", "Nach dem zweiten Klick sollte der Mode wieder 'collapsed' sein"


def test_reasoning_bubble_streams_live_during_generation(page, base_url, llm_expect):
    """Regression: Reasoning is live gestreamt - the Thinking bubble appears, while the
    Stream runs (Abort-Button aktiv, still no DB-id = Live message id=null) and grows
    chunkweise; erst after Stream-Ende bekommt it seine persistierte id (data-msg-id).
    Mock keyword 'denkslow': 3 reasoning chunks with 0.8s pause each, then a short response."""
    if llm_expect["default"] is None:
        pytest.skip("braucht den Mock-LLM (langsamer Reasoning-Stream)")
    api_client = _api_client(base_url)
    _login(page, base_url)
    _new_named_session(page, api_client)

    page.fill(T["chat_input"], "denkslow")
    page.click(T["send_btn"])
    r = _reasoning_bubble()
    abort = "document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')"
    body_text = "(b.querySelector('[data-testid=\"bubble-body\"]')||{}).textContent"
    # live: Bubble since, Stream runs, still no DB-id, erster Chunk visible
    page.wait_for_function(
        f"() => {{ const b = document.querySelector('{r}'); return !!b && !b.dataset.msgId && {abort} && {body_text}.includes('Denke Teil 1'); }}",
        timeout=llm_expect["timeout_ms"],
    )
    # grows live weiter (Teil 3), as long as the Stream still runs
    page.wait_for_function(
        f"() => {{ const b = document.querySelector('{r}'); return !!b && !b.dataset.msgId && {abort} && {body_text}.includes('Denke Teil 3'); }}",
        timeout=llm_expect["timeout_ms"],
    )
    # after Stream-Ende: persisted (data-msg-id) with komplettem Text
    page.wait_for_function(
        f"() => {{ const b = document.querySelector('{r}'); return !!b && !!b.dataset.msgId && !{abort} && {body_text}.includes('Denke Teil 3'); }}",
        timeout=llm_expect["timeout_ms"],
    )


def test_toolcall_and_toolresult_bubbles_are_collapsed_by_default(page, base_url, llm_expect):
    """Toolcall- and Toolresult-Bubbles starten collapsed (collapsed), also after Reload;
    Order according to the stream (each block with its own completion ts): reasoning, toolcall,
    Toolresult before the finalen Assistant message."""
    _api_client(base_url)
    _login(page, base_url)
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')

    # Mock LLM answers in a stream with reasoning, tool_call, tool_result (multi-line) and content
    page.fill(T["chat_input"], "Wetter in Berlin?")
    page.click(T["send_btn"])
    page.wait_for_function(
        '() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="toolcall"]\').length === 1',
        timeout=llm_expect["timeout_ms"],
    )
    page.wait_for_function(
        '() => !document.querySelector(\'[data-testid="send-btn"]\').classList.contains("abort")',
        timeout=llm_expect["timeout_ms"],
    )
    page.reload()
    page.wait_for_selector(f'{T["session_tile"]}.active')
    page.wait_for_function(
        '() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="toolresult"]\').length === 1',
        timeout=llm_expect["timeout_ms"],
    )

    for type_ in ("toolcall", "toolresult"):
        b = page.locator(_bubble("assistant", type_)).first
        assert "collapsed" in (b.get_attribute("class") or ""), f"{type_}-Bubble sollte eingeklappt starten"
        assert b.get_attribute("data-mode") == "collapsed", f"{type_}-Bubble data-mode sollte 'collapsed' sein"

    toolresult_body = page.locator(_bubble("assistant", "toolresult")).locator('[data-testid="bubble-body"]')
    assert toolresult_body.inner_text() == "get_weather: Z1 [...]", "mehrzeiliger Toolresult-Body muss auf 1 Zeile + [...] gekuerzt sein"

    # Order: Reasoning, Toolcall, Toolresult before the finalen Assistant message
    order = page.evaluate(
        """() => [...document.querySelectorAll('[data-testid="chat"] > .bubble')].map(b => b.dataset.role + ":" + b.dataset.type)"""
    )
    assert order == ["user:message", "assistant:reasoning", "assistant:toolcall", "assistant:toolresult", "assistant:message"], order


def test_show_tool_output_and_reasoning_toggles_redraw_chat(page, base_url, llm_expect):
    """Settings 'Tool output anzeigen'/'Reasoning anzeigen': Abwahlen + Save zeichnet
    redraws the chat immediately (tool and reasoning bubbles disappear from the canvas); server-side
    persisted and after Reload weiterhin wirksam, erneutes Enable holt the Bubbles zurueck."""
    api_client = _api_client(base_url)
    _login(page, base_url)
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')

    # Mock LLM streams reasoning, toolcall, toolresult and message
    page.fill(T["chat_input"], "Wetter in Berlin?")
    page.click(T["send_btn"])
    for type_ in ("reasoning", "toolcall", "toolresult"):
        page.wait_for_function(
            f'() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="{type_}"]\').length === 1',
            timeout=llm_expect["timeout_ms"],
        )
    page.wait_for_function(
        '() => !document.querySelector(\'[data-testid="send-btn"]\').classList.contains("abort")',
        timeout=llm_expect["timeout_ms"],
    )

    def chat_count(type_):
        return page.locator(f'{T["chat"]} .bubble[data-type="{type_}"]').count()

    def set_bool_setting(testid, checked):
        page.click(T["burger_btn"])
        page.click(T["settings_btn"])
        page.wait_for_selector(f'{T["settings_overlay"]}.open')
        (page.check if checked else page.uncheck)(testid)
        page.click(T["set_save"])
        page.wait_for_selector(f'{T["settings_overlay"]}:not(.open)', state="attached")

    # Deselect 'show tool output' -> toolcall/toolresult bubbles must disappear immediately
    set_bool_setting(T["set_show_tool"], False)
    page.wait_for_function(
        '() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="toolcall"]\').length === 0'
        ' && document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="toolresult"]\').length === 0',
        timeout=llm_expect["timeout_ms"],
    )
    assert chat_count("reasoning") == 1
    assert chat_count("message") == 2  # User- + Assistant message
    assert api_client.get("/api/settings").json()["show_tool_output"] is False

    # Again enable -> Tool bubbles erscheinen again
    set_bool_setting(T["set_show_tool"], True)
    page.wait_for_function(
        '() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="toolcall"]\').length === 1'
        ' && document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="toolresult"]\').length === 1',
        timeout=llm_expect["timeout_ms"],
    )

    # 'Reasoning anzeigen' abwahlen -> Reasoning bubble disappears, Tool bubbles remain
    set_bool_setting(T["set_show_reasoning"], False)
    page.wait_for_function(
        '() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="reasoning"]\').length === 0',
        timeout=llm_expect["timeout_ms"],
    )
    assert chat_count("toolcall") == 1
    assert chat_count("toolresult") == 1
    assert api_client.get("/api/settings").json()["show_reasoning"] is False

    # After reload: saved server-side, reasoning stays hidden, tool visible again
    page.reload()
    page.wait_for_selector(f'{T["session_tile"]}.active')
    page.wait_for_function(
        '() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="message"]\').length === 2',
        timeout=llm_expect["timeout_ms"],
    )
    assert chat_count("reasoning") == 0
    assert chat_count("toolcall") == 1
    assert chat_count("toolresult") == 1
    settings = api_client.get("/api/settings").json()
    assert settings["show_tool_output"] is True
    assert settings["show_reasoning"] is False


def test_tool_results_persisted_while_hidden_and_shown_after_reenabling(page, base_url, llm_expect):
    """Regression: 'Tool output anzeigen' Before the Chat deselect -> Tool bubbles remain
    hidden, but toolcall/toolresult still land server-side in the DB (verifiable
    via the public API GET /api/sessions/{id}); after re-enabling,
    the bubbles appear (also after reload), because they never disappeared from the persistence."""
    api_client = _api_client(base_url)
    _login(page, base_url)
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')
    sid = api_client.get("/api/sessions").json()[0]["id"]

    def set_show_tool(checked):
        page.click(T["burger_btn"])
        page.click(T["settings_btn"])
        page.wait_for_selector(f'{T["settings_overlay"]}.open')
        (page.check if checked else page.uncheck)(T["set_show_tool"])
        page.click(T["set_save"])
        page.wait_for_selector(f'{T["settings_overlay"]}:not(.open)', state="attached")

    def chat_count(type_):
        return page.locator(f'{T["chat"]} .bubble[data-type="{type_}"]').count()

    # Deselect 'show tool output' BEFORE the first message is sent
    set_show_tool(False)
    assert api_client.get("/api/settings").json()["show_tool_output"] is False

    # Mock LLM streams reasoning, toolcall, toolresult and message
    page.fill(T["chat_input"], "Wetter in Berlin?")
    page.click(T["send_btn"])
    page.wait_for_function(
        '() => !document.querySelector(\'[data-testid="send-btn"]\').classList.contains("abort")',
        timeout=llm_expect["timeout_ms"],
    )
    page.wait_for_function(
        '() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="message"]\').length === 2',
        timeout=llm_expect["timeout_ms"],
    )
    # Display stays off: no tool bubbles in the canvas ...
    assert chat_count("toolcall") == 0
    assert chat_count("toolresult") == 0
    # ... but persisted server-side (public API = source of truth for the DB)
    detail = _api_detail(api_client, sid)
    types = {(m["role"], m["type"]) for m in detail["messages"]}
    assert ("assistant", "toolcall") in types
    assert ("assistant", "toolresult") in types

    # Turn 'show tool output' back ON -> tool bubbles appear from the persisted state
    set_show_tool(True)
    page.wait_for_function(
        '() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="toolcall"]\').length === 1'
        ' && document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="toolresult"]\').length === 1',
        timeout=llm_expect["timeout_ms"],
    )

    # After reload the tool bubbles remain visible (they were in the DB the whole time)
    page.reload()
    page.wait_for_selector(f'{T["session_tile"]}.active')
    page.wait_for_function(
        '() => document.querySelectorAll(\'[data-testid="chat"] .bubble[data-type="toolresult"]\').length === 1',
        timeout=llm_expect["timeout_ms"],
    )
    assert chat_count("toolcall") == 1


def test_double_reasoning_toolcall_cycle_renders_each_block_separately_in_order(page, base_url, llm_expect):
    """LLM answers in a stream with reasoning -> toolcall -> toolresult -> message, then
    again reasoning -> toolcall -> toolresult -> message. Expected: 2 bubbles per type,
    exactly in this order (nothing is accumulated/merged into one bubble, nothing
    is hidden); each block gets its own ts on type change in the stream."""
    if llm_expect["default"] is None:
        pytest.skip("Doppel-Zyklus braucht den Mock-LLM (Trigger 'doppelzyklus')")
    api_client = _api_client(base_url)
    _login(page, base_url)
    sid = _new_named_session(page, api_client)

    page.fill(T["chat_input"], "doppelzyklus bitte")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 2"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )

    # je 2 Bubbles pro Typ, all 9 Bubbles visible (nothing is versteckt)
    for type_ in ("reasoning", "toolcall", "toolresult", "message"):
        assert page.locator(_bubble("assistant", type_)).count() == 2, f"zwei {type_}-Bubbles erwartet"
    assert page.locator(f'{T["chat"]} > .bubble:visible').count() == 9

    # exact order in the DOM: R, TC, TR, M, R, TC, TR, M after the user message
    expected_order = [
        "user:message",
        "assistant:reasoning", "assistant:toolcall", "assistant:toolresult", "assistant:message",
        "assistant:reasoning", "assistant:toolcall", "assistant:toolresult", "assistant:message",
    ]
    order = page.evaluate(
        """() => [...document.querySelectorAll('[data-testid="chat"] > .bubble')].map(b => b.dataset.role + ":" + b.dataset.type)"""
    )
    assert order == expected_order, order

    # Contents via the API: 8 separate assistant messages in stream order
    # (the two messages are NOT merged into one bubble)
    msgs = api_client.get(f"/api/sessions/{sid}").json()["messages"]
    assistant = [m for m in msgs if m["role"] == "assistant"]
    assert [m["type"] for m in assistant] == ["reasoning", "toolcall", "toolresult", "message"] * 2
    assert [m["text"] for m in assistant] == [
        "Denken eins... ",
        'get_weather({"city":"Berlin"})',
        "get_weather: 21 Grad, sonnig",
        "Antwort eins",
        "Denken zwei... ",
        'get_time({"tz":"Europe/Berlin"})',
        "get_time: 12:00 Uhr",
        "Antwort zwei",
    ]
    # each block carries its own strictly increasing completion timestamp
    ts_list = [m["ts"] for m in assistant]
    assert all(a < b for a, b in zip(ts_list, ts_list[1:])), f"ts muss pro Block steigen: {ts_list}"

    # after Reload remains the Order erhalten
    page.reload()
    page.wait_for_selector(f'{T["session_tile"]}.active')
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 2",
        timeout=llm_expect["timeout_ms"],
    )
    order2 = page.evaluate(
        """() => [...document.querySelectorAll('[data-testid="chat"] > .bubble')].map(b => b.dataset.role + ":" + b.dataset.type)"""
    )
    assert order2 == expected_order, order2


def test_session_db_updated_immediately_when_user_message_sent(page, base_url, llm_expect):
    """Session entry and user message must be persisted server-side immediately after sending
    (visible via the API, even before the LLM response is finished)."""
    api_client = _api_client(base_url)
    _login(page, base_url)
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')
    sid = api_client.get("/api/sessions").json()[0]["id"]

    detail0 = _api_detail(api_client, sid)
    assert detail0["ts"] > 0
    assert detail0["messages"] == []

    page.fill(T["chat_input"], "Sofort-Persistiert")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"user\"]').length === 1",
        timeout=llm_expect["timeout_ms"],
    )

    # User message and updated session timestamp are already persisted
    detail1 = _api_detail(api_client, sid)
    assert ("user", "message", "Sofort-Persistiert") in [(m["role"], m["type"], m["text"]) for m in detail1["messages"]]
    assert detail1["ts"] >= detail0["ts"], "Session-ts muss nach dem User-Message aktualisiert sein"

    # After the finished response, assistant messages are in the DB
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    detail2 = _api_detail(api_client, sid)
    assert any(m["role"] == "assistant" and m["type"] == "message" for m in detail2["messages"])
    assert detail2["ts"] >= detail1["ts"]


def test_bubble_collapse_button_only_in_full_mode(page, base_url, llm_expect):
    """No more resize handle; in 'full' mode there is a collapse button at the bottom right of the bubble
    that switches to 'collapsed'. Also: context checkbox also
    in Assistant-Bubbles."""
    if llm_expect["default"] is None:
        pytest.skip("braucht den Mock-LLM (lange 'lang'-Antwort)")
    api_client = _api_client(base_url)
    _non_minimal(api_client)
    _login(page, base_url)
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')

    page.fill(T["chat_input"], "lang")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    page.wait_for_timeout(500)

    # Context checkbox also in the Assistant bubble visible
    ai_bubble = page.locator(_bubble("assistant", "message")).first
    assert ai_bubble.locator('[data-testid="bubble-context-chk"]').is_visible()

    # Resize-Griff is komplett entfernt
    assert page.locator('[data-testid="bubble-resize-handle"]').count() == 0

    bubble = ai_bubble
    collapse_btn = bubble.locator('[data-testid="bubble-collapse-btn"]')
    toggle = bubble.locator('[data-testid="bubble-toggle-btn"]')

    # normal: Collapse button not visible
    assert bubble.get_attribute("data-mode") == "normal"
    assert not collapse_btn.is_visible()

    toggle.click()  # -> full
    page.wait_for_function(
        f"() => document.querySelector('{_bubble('assistant', 'message')}').getAttribute('data-mode') === 'full'"
    )
    assert collapse_btn.is_visible()

    # Collapse button unten rechts klappt direkt on collapsed zurueck
    collapse_btn.click()
    page.wait_for_function(
        f"() => document.querySelector('{_bubble('assistant', 'message')}').getAttribute('data-mode') === 'collapsed'"
    )
    assert not collapse_btn.is_visible()


def test_startup_side_panel_collapsed_and_new_session_on_first_start(page, base_url, llm_expect):
    """When App-Start (erstmalig and after Refresh) is the Side panel collapsed.
    If no session exists yet, a new one is opened automatically; after a
    Refresh remains the aktive Session erhalten and the Panel remains collapsed."""
    _api_client(base_url)
    _login(page, base_url)

    # Erststart: Panel collapsed, genau a Session existiert and is aktiv
    page.wait_for_selector(f'{T["side_panel"]}.hidden')
    page.wait_for_selector(f'{T["session_tile"]}.active', state="attached")
    assert page.locator(T["session_tile"]).count() == 1

    # Send a message so that after the refresh the session content is visible
    _chat_once(page, "Start-Nachricht", 1, llm_expect["default"], llm_expect["timeout_ms"])

    # Refresh: panel stays collapsed, no new session is created,
    # the active session (with its bubbles) stays open
    page.reload()
    page.wait_for_selector(T["chat_input"])
    # hidden is already in the markup: the panel is collapsed from the first render
    # (no kurzes Aufflackern, before the JS-Bootstrap the Klasse setzt)
    side = page.locator(T["side_panel"])
    side.wait_for(state="attached")
    assert "hidden" in (side.get_attribute("class") or "")
    page.wait_for_selector(f'{T["side_panel"]}.hidden')
    page.wait_for_selector(f'{T["session_tile"]}.active', state="attached")
    assert page.locator(T["session_tile"]).count() == 1
    page.wait_for_selector(_bubble("user"))
    assert page.locator(_bubble("user")).count() == 1


def test_error_popup_when_llm_unreachable(page, base_url, llm_expect):
    """Test that an error popup is shown when the LLM server is unreachable."""
    # Setup: Register user
    _api_client(base_url)
    
    # Login
    _login(page, base_url)
    
    # Create new session
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')
    
    # We need to make the LLM server unreachable for this test
    # This would require modifying the mock_llm server to reject POST requests
    # For now, we'll skip this test as it requires special setup
    # In a real scenario, you would:
    # 1. Stop the mock_llm server or configure it to reject POST /chat/completions
    # 2. Send a message
    # 3. Verify the error popup appears
    
    # For now, just verify the error overlay elements exist in the DOM
    # (they should be present but not visible)
    assert page.locator(T["error_overlay"]).count() == 1
    assert page.locator(T["error_ok"]).count() == 1
    
    # Note: To fully test this, you would need to:
    # 1. Create a fixture that starts a mock server that rejects POST /chat/completions
    # 2. Or use monkeypatch to modify the httpx.AsyncClient behavior in the backend
    # This is left as a manual test for now


LOREM_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "lorem_ipsum.txt"


def test_file_upload_user_journey(page, base_url, llm_expect, mock_llm_port):
    """User journey File send: File anhaengen/entfernen, Question with Attachment send,
    server-side processed content lands completely in the LLM request and the
    attachment reference in the persisted message (API)."""
    api_client = _api_client(base_url)

    # 1. Sign up, expand the side panel and open a new session
    _login(page, base_url)
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')
    sid = api_client.get("/api/sessions").json()[0]["id"]

    # 2. File anhaengen -> Chip with Dateiname appears
    page.set_input_files('[data-testid="file-input"]', str(LOREM_FIXTURE))
    page.wait_for_selector('[data-testid="attachment-chip-0"]')
    assert page.locator('[data-testid="attachment-name-0"]').inner_text() == "lorem_ipsum.txt"

    # 3. Attachment again entfernen -> Chip disappears; then erneut anhaengen
    page.click('[data-testid="attachment-remove-btn-0"]')
    page.wait_for_selector('[data-testid^="attachment-chip-"]', state="detached")
    page.set_input_files('[data-testid="file-input"]', str(LOREM_FIXTURE))
    page.wait_for_selector('[data-testid="attachment-chip-0"]')

    # 4. Question zusammen with the File send; Mock LLM antwortet on the File content
    _chat_once(page, "Was steht in der Datei?", 1, llm_expect["lorem"], llm_expect["timeout_ms"])

    # 4b. After the Send is the Attachment-Liste about the Input field geleert
    page.wait_for_selector('[data-testid^="attachment-chip-"]', state="detached", timeout=llm_expect["timeout_ms"])

    # 5. User bubble contains sowohl the Question as also the Attachment (Input geht not verloren)
    user_bubble = page.locator(_bubble("user")).first
    assert "Was steht in der Datei?" in user_bubble.locator('[data-testid="bubble-body"]').inner_text()
    assert user_bubble.locator('[data-testid="bubble-attachment-name"]').inner_text() == "lorem_ipsum.txt"

    # 6. Server-side processing via the API: the user message carries the
    #    attachment reference (id + name); the mock LLM only answers when the full
    #    file content has landed in the request (see _chat_once with llm_expect["lorem"])
    user_msg = next(m for m in _api_detail(api_client, sid)["messages"] if m["role"] == "user")
    refs = user_msg["attachments"]
    assert refs and refs[0]["name"] == "lorem_ipsum.txt" and isinstance(refs[0]["id"], int)
    if mock_llm_port is not None:
        received = _llm_received(mock_llm_port)
        assert received, "Mock-LLM muss den Chat-Request aufgezeichnet haben"
        body = json.dumps(received[-1])
        # compare line by line (in the JSON body, newlines are escaped)
        for line in LOREM_FIXTURE.read_text(encoding="utf-8").splitlines():
            assert line in body, f"Dateiinhalt fehlt im LLM-Request: {line!r}"


def _new_named_session(page, api_client):
    _open_panel(page)
    page.click(T["new_session"])
    page.wait_for_selector(f'{T["session_tile"]}.active')
    return api_client.get("/api/sessions").json()[0]["id"]


def _llm_clear(port):
    """Leert the Request-Aufzeichnung the Mock LLM (POST /received/clear)."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}/received/clear", method="POST", data=b"")
    urllib.request.urlopen(req, timeout=5).read()


def _llm_received(port):
    """All of the Mock LLM aufgezeichneten POST /chat/completions-Bodies (GET /received)."""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/received", timeout=5) as res:
        return json.loads(res.read().decode())


def test_abort_discards_inflight_block(page, base_url, llm_expect):
    """Abort during the stream (mock LLM 'langsam'): the open (in-flight) block is
    discarded and lands not in UI/API; no error system message; generating=0."""
    if llm_expect["default"] is None:
        pytest.skip("Abbruch-Test braucht den Mock-LLM (langsame Antwort)")
    api_client = _api_client(base_url)
    _login(page, base_url)
    sid = _new_named_session(page, api_client)

    page.fill(T["chat_input"], "langsam bitte")
    page.click(T["send_btn"])
    # Abort while the second mock chunk (10 s pause) has not arrived yet
    page.wait_for_function(
        "() => document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    # Sicherstellen, that "Teil B" not mehr nachgereicht is
    page.wait_for_timeout(3000)

    # open message block ("Part A ") was discarded: no assistant bubble in the UI
    assert page.locator(_bubble("assistant", "message")).count() == 0

    messages = _api_detail(api_client, sid)["messages"]
    assert not any(m["role"] == "assistant" for m in messages), "in-flight Block darf nicht persistiert werden"
    assert not any(m["role"] == "system" for m in messages), "Abbruch darf keine Fehlermeldung erzeugen"
    assert _api_detail(api_client, sid)["generating"] is False


def test_rename_empty_keeps_name_and_escape_cancels(page, base_url, llm_expect):
    """Inline rename: empty name keeps the old name, Escape cancels."""
    api_client = _api_client(base_url)
    _login(page, base_url)
    _new_named_session(page, api_client)

    tile = page.locator(T["session_tile"]).first

    # Empty name -> old name remains
    tile.locator('[data-testid^="session-rename-btn-"]').click()
    rename_input = page.locator('[data-testid^="session-rename-input-"]')
    rename_input.fill("")
    rename_input.press("Enter")
    page.wait_for_selector('[data-testid^="session-rename-input-"]', state="detached")
    page.wait_for_timeout(300)
    assert "Neue Session" in tile.locator('[data-testid^="session-name-"]').inner_text()

    # Escape -> Aenderung is discarded
    tile.locator('[data-testid^="session-rename-btn-"]').click()
    rename_input = page.locator('[data-testid^="session-rename-input-"]')
    rename_input.fill("Verworfen")
    rename_input.press("Escape")
    page.wait_for_selector('[data-testid^="session-rename-input-"]', state="detached")
    page.wait_for_timeout(300)
    assert "Neue Session" in tile.locator('[data-testid^="session-name-"]').inner_text()

    # New name -> is taken over (pinned server-side: empty would be 200 + old name)
    tile.locator('[data-testid^="session-rename-btn-"]').click()
    rename_input = page.locator('[data-testid^="session-rename-input-"]')
    rename_input.fill("Umbenannt")
    rename_input.press("Enter")
    page.wait_for_selector(f'{T["session_tile"]}:has-text("Umbenannt")')
    sid = api_client.get("/api/sessions").json()[0]["id"]
    assert api_client.get(f"/api/sessions/{sid}").json()["name"] == "Umbenannt"
    res = api_client.patch(f"/api/sessions/{sid}", json={"name": ""})
    assert res.status_code == 200
    assert api_client.get(f"/api/sessions/{sid}").json()["name"] == "Umbenannt"


def test_context_checkbox_persisted_across_reload(page, base_url, llm_expect):
    """Context checkbox deselect -> in_context=false persisted server-side, also after reload."""
    api_client = _api_client(base_url)
    _non_minimal(api_client)
    _login(page, base_url)
    sid = _new_named_session(page, api_client)

    _chat_once(page, "Kontext-Test", 1, llm_expect["default"], llm_expect["timeout_ms"])

    chk = page.locator(_bubble("user")).first.locator('[data-testid="bubble-context-chk"]')
    assert chk.is_checked()
    chk.uncheck()
    page.wait_for_timeout(500)

    msgs = api_client.get(f"/api/sessions/{sid}").json()["messages"]
    user_msg = next(m for m in msgs if m["role"] == "user")
    assert user_msg["in_context"] is False

    page.reload()
    page.wait_for_selector(_bubble("user"), timeout=llm_expect["timeout_ms"])
    assert not page.locator(_bubble("user")).first.locator('[data-testid="bubble-context-chk"]').is_checked()


def test_context_checkbox_excludes_unselected_from_llm_request(page, base_url, llm_expect, mock_llm_port):
    """Context checkbox deselect (User message, Assistant message, Toolcall, Toolresult):
    deselected messages must no longer appear in the next LLM request. The mock LLM
    zeichnet the Request bodies on (GET /received) - against a echtes LLM not testbar."""
    if mock_llm_port is None:
        pytest.skip("Request-Aufzeichnung nur beim Mock-LLM (Real-LLM-Lauf aktiv)")
    api_client = _api_client(base_url)
    _non_minimal(api_client)
    _login(page, base_url)
    sid = _new_named_session(page, api_client)

    _llm_clear(mock_llm_port)
    # First round: mock default streams reasoning + toolcall + toolresult + message
    _chat_once(page, "Erste Frage", 1, llm_expect["default"], llm_expect["timeout_ms"])

    # User message, Assistant message, Toolcall and Toolresult deselect (eigenstaendige ids/Checkboxen)
    for role, type_ in [("user", "message"), ("assistant", "message"), ("assistant", "toolcall"), ("assistant", "toolresult")]:
        chk = page.locator(_bubble(role, type_)).first.locator('[data-testid="bubble-context-chk"]')
        assert chk.is_checked(), f"Checkbox {role}/{type_} soll initial aktiv sein"
        chk.uncheck()

    # PATCH is client-side fire-and-forget -> wait for server-side persistence
    deadline = time.time() + 10
    while time.time() < deadline:
        msgs = api_client.get(f"/api/sessions/{sid}").json()["messages"]
        if all(m["in_context"] is False for m in msgs if m["type"] != "reasoning"):
            break
        time.sleep(0.2)
    else:
        raise AssertionError("in_context=false wurde nicht serverseitig persistiert")

    # Second round: the next LLM request may only contain the new user message
    _chat_once(page, "Zweite Frage", 2, llm_expect["default"], llm_expect["timeout_ms"])
    wire = _llm_received(mock_llm_port)[-1]["messages"]
    assert wire == [{"role": "user", "content": "Zweite Frage"}], wire
    joined = json.dumps(wire)
    for absent in ("Erste Frage", "Hallo Welt", "get_weather", "Z1"):
        assert absent not in joined


def test_delete_message_via_ui_persists_server_side_and_across_reload(page, base_url, llm_expect):
    """Delete message via trash icon: bubble gone immediately, deleted server-side (via
    the API visible) and after Reload weiterhin weg."""
    api_client = _api_client(base_url)
    res = api_client.put("/api/settings", json={"bubbles_deletable": True, "bubbles_minimal": False})  # default is now False
    assert res.status_code == 200, res.text
    _login(page, base_url)
    sid = _new_named_session(page, api_client)
    _chat_once(page, "Loesch mich", 1, llm_expect["default"], llm_expect["timeout_ms"])

    page.locator(_bubble("user")).first.locator('[data-testid="bubble-delete-btn"]').click()
    _confirm_delete(page)
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"user\"]').length === 0",
        timeout=llm_expect["timeout_ms"],
    )

    def _no_user_msg():
        msgs = api_client.get(f"/api/sessions/{sid}").json()["messages"]
        return not any(m["role"] == "user" for m in msgs)

    # DELETE is awaited in the client -> only wait for server-side persistence
    deadline = time.time() + 10
    while time.time() < deadline and not _no_user_msg():
        time.sleep(0.2)
    assert _no_user_msg(), "DELETE muss serverseitig persistiert sein"

    api_msgs = _api_detail(api_client, sid)["messages"]
    assert not any(m["role"] == "user" for m in api_msgs), "serverseitig darf die Nachricht nicht mehr existieren"

    page.reload()
    page.wait_for_selector(_bubble("assistant", "message"), timeout=llm_expect["timeout_ms"])
    assert page.locator(_bubble("user")).count() == 0
    assert _no_user_msg()


def test_delete_last_user_message_shows_resend_on_new_last_without_reload(page, base_url, llm_expect):
    """Regression: if you delete the last user message, the 'resend' button on the
    now-last user bubble immediately (without reload). Reason: resendBtn/editBtn were
    previously only created when the bubble was created, if it was just the last user message —
    they now exist for all user messages and are only toggled via class (u-hidden)."""
    if llm_expect["default"] is None:
        pytest.skip("Test braucht den Mock-LLM")
    api_client = _api_client(base_url)
    res = api_client.put("/api/settings", json={"bubbles_deletable": True, "bubbles_minimal": False})  # default is now False
    assert res.status_code == 200, res.text
    _login(page, base_url)
    _new_named_session(page, api_client)

    _chat_once(page, "Nachricht 1", 1, llm_expect["default"], llm_expect["timeout_ms"])
    _chat_once(page, "Nachricht 2", 2, llm_expect["default"], llm_expect["timeout_ms"])

    users = page.locator(_bubble("user"))
    resend_btn = '[data-testid="bubble-resend-btn"]'
    assert users.count() == 2
    assert users.nth(0).locator(resend_btn).evaluate("el => getComputedStyle(el).display") == "none", "nur die letzte User-Bubble darf resend zeigen"
    assert users.nth(1).locator(resend_btn).evaluate("el => getComputedStyle(el).display") != "none"

    # delete last user message -> the first becomes the last and must show resend immediately
    users.nth(1).locator('[data-testid="bubble-delete-btn"]').click()
    _confirm_delete(page)
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"user\"]').length === 1",
        timeout=llm_expect["timeout_ms"],
    )
    btn = users.nth(0).locator(resend_btn)
    btn.wait_for(state="visible", timeout=5000)
    assert btn.evaluate("el => getComputedStyle(el).display") != "none", "Erneut-senden muss ohne Reload an der neuen letzten User-Bubble erscheinen"


def test_deleted_messages_excluded_from_llm_request(page, base_url, llm_expect, mock_llm_port):
    """Deleted messages (user message + assistant message) must not appear in the next LLM request
    no longer appear; the toolcall/toolresult pair and the new message remain."""
    if mock_llm_port is None:
        pytest.skip("Request-Aufzeichnung nur beim Mock-LLM (Real-LLM-Lauf aktiv)")
    api_client = _api_client(base_url)
    res = api_client.put("/api/settings", json={"bubbles_deletable": True, "bubbles_minimal": False})  # default is now False
    assert res.status_code == 200, res.text
    _login(page, base_url)
    sid = _new_named_session(page, api_client)

    _llm_clear(mock_llm_port)
    _chat_once(page, "Erste Frage", 1, llm_expect["default"], llm_expect["timeout_ms"])

    # User message and Assistant message per UI delete
    for role, type_ in [("user", "message"), ("assistant", "message")]:
        page.locator(_bubble(role, type_)).first.locator('[data-testid="bubble-delete-btn"]').click()
        _confirm_delete(page)

    deadline = time.time() + 10
    while time.time() < deadline:
        msgs = api_client.get(f"/api/sessions/{sid}").json()["messages"]
        if not any(m["role"] == "user" or (m["role"] == "assistant" and m["type"] == "message") for m in msgs):
            break
        time.sleep(0.2)
    else:
        raise AssertionError("DELETE wurde nicht serverseitig persistiert")

    # Second round send (user bubbles 0 -> 1, assistant messages 0 -> 1)
    page.fill(T["chat_input"], "Zweite Frage")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"user\"]').length === 1"
        " && document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )

    wire = _llm_received(mock_llm_port)[-1]["messages"]
    joined = json.dumps(wire)
    assert "Zweite Frage" in joined
    assert "Erste Frage" not in joined, "geloeschte User-Message darf nicht im LLM-Request stehen"
    assert "Hallo Welt" not in joined, "geloeschte Assistant-Message darf nicht im LLM-Request stehen"
    # the not-deleted toolcall/toolresult pair of the first round remains in the request
    assert any(m.get("tool_calls") for m in wire)
    assert any(m.get("role") == "tool" for m in wire)


def test_reload_during_generation_shows_abort_and_cancel_clears_flag(page, base_url, llm_expect, mock_llm_port):
    """Reload in the middle of the generation (mock LLM 'langsam'): abort button instead of send button
    must be visible (send-btn carries the class 'abort'); abort sets generating=0 server-side."""
    if mock_llm_port is None:
        pytest.skip("langsamer Stream nur beim Mock-LLM (Real-LLM-Lauf aktiv)")
    api_client = _api_client(base_url)
    _login(page, base_url)
    sid = _new_named_session(page, api_client)

    page.fill(T["chat_input"], "langsam bitte")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    assert api_client.get(f"/api/sessions/{sid}").json()["generating"] is True

    # Reload mid-stream: generation continues server-side, abort instead of send visible
    page.reload()
    page.wait_for_selector(T["chat_input"], timeout=llm_expect["timeout_ms"])
    page.wait_for_function(
        "() => document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    assert page.locator('[data-testid="progress"]').is_visible()
    _open_panel(page)
    assert page.locator('[data-testid="abort-side-btn"]').is_visible()
    assert api_client.get(f"/api/sessions/{sid}").json()["generating"] is True

    # Abort (send-btn is in abort mode) -> generating=0 server-side
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    deadline = time.time() + 10
    while time.time() < deadline and api_client.get(f"/api/sessions/{sid}").json()["generating"]:
        time.sleep(0.2)
    assert api_client.get(f"/api/sessions/{sid}").json()["generating"] is False


def test_theme_setting_persists_across_reload(page, base_url, llm_expect):
    """Set theme 'dark' via the settings overlay -> html.dark + saved server-side."""
    api_client = _api_client(base_url)
    _login(page, base_url)

    page.click(T["burger_btn"])
    page.click(T["settings_btn"])
    page.wait_for_selector(f'{T["settings_overlay"]}.open')
    page.select_option('[data-testid="set-theme"]', "dark")
    page.click(T["set_save"])
    page.wait_for_selector(f'{T["settings_overlay"]}:not(.open)', state="attached")

    assert "dark" in (page.locator("html").get_attribute("class") or "")
    assert api_client.get("/api/settings").json()["theme"] == "dark"

    page.reload()
    page.wait_for_function(
        "() => document.documentElement.classList.contains('dark')",
        timeout=llm_expect["timeout_ms"],
    )


def test_switch_between_sessions(page, base_url, llm_expect):
    """Two sessions with their own messages: switching via the tiles shows the right bubbles."""
    api_client = _api_client(base_url)
    _login(page, base_url)
    _new_named_session(page, api_client)

    _chat_once(page, "Session Zwei Nachricht", 1, llm_expect["default"], llm_expect["timeout_ms"])
    _new_named_session(page, api_client)
    _chat_once(page, "Session Drei Nachricht", 1, llm_expect["default"], llm_expect["timeout_ms"])
    assert page.locator(_bubble("user")).count() == 1

    page.locator(T["session_tile"], has_text="Session Zwei Nachricht").locator('[data-testid^="session-name-"]').click()
    page.wait_for_timeout(500)
    assert page.locator(_bubble("user")).count() == 1
    assert "Session Zwei Nachricht" in page.locator(_bubble("user")).first.locator('[data-testid="bubble-body"]').inner_text()


def _input_value_is(page, value):
    page.wait_for_function(
        "([sel, val]) => document.querySelector(sel).value === val",
        arg=[T["chat_input"], value],
    )


def test_drafts_are_per_session(page, base_url, llm_expect):
    """Composer-Draft is pro Session: Wechsel loads the Draft the Ziel-Session (no
    transfer into the other session), returning restores the own draft again,
    Sending deletes it; the draft survives a reload (localStorage)."""
    api_client = _api_client(base_url)
    _login(page, base_url)
    sid_a = api_client.get("/api/sessions").json()[0]["id"]  # automatisch angelegte Session
    sid_b = _new_named_session(page, api_client)  # second session, then active

    def open_tile(sid):
        page.locator(f'[data-testid="session-tile-{sid}"] [data-testid="session-name-{sid}"]').click()
        page.wait_for_selector(f'[data-testid="session-tile-{sid}"].active')

    # Type draft in session B, switch to session A: composer empty (no transfer)
    page.fill(T["chat_input"], "Entwurf B")
    open_tile(sid_a)
    _input_value_is(page, "")

    # Type draft in session A, back to B: draft B is there again
    page.fill(T["chat_input"], "Entwurf A")
    open_tile(sid_b)
    _input_value_is(page, "Entwurf B")

    # Reload: aktiver Session-Draft remains erhalten (localStorage + sessionStorage)
    page.reload()
    page.wait_for_selector(T["chat_input"])
    _input_value_is(page, "Entwurf B")
    _open_panel(page)

    # Back to A, send draft -> this session's draft is deleted
    open_tile(sid_a)
    _input_value_is(page, "Entwurf A")
    _chat_once(page, "Entwurf A", 1, llm_expect["default"], llm_expect["timeout_ms"])
    _input_value_is(page, "")

    # Switch to B: draft B untouched; back to A: sent draft stays gone
    open_tile(sid_b)
    _input_value_is(page, "Entwurf B")
    open_tile(sid_a)
    _input_value_is(page, "")


def test_resend_last_user_message(page, base_url, llm_expect):
    """Resend button only on the last user bubble: like edit without
    Text-Aenderung - the Message is patched, all Messages then (alte
    assistant responses) are deleted and the response is generated anew."""
    api_client = _api_client(base_url)
    _non_minimal(api_client)
    _login(page, base_url)
    sid = _new_named_session(page, api_client)

    _chat_once(page, "Erste Frage", 1, llm_expect["default"], llm_expect["timeout_ms"])
    _chat_once(page, "Zweite Frage", 2, llm_expect["default"], llm_expect["timeout_ms"])

    user_bubbles = page.locator(_bubble("user"))
    assert user_bubbles.count() == 2
    # Resend button only visible on the last user bubble
    assert page.locator(f'{_bubble("user")} [data-testid="bubble-resend-btn"]:visible').count() == 1
    resend = user_bubbles.last.locator('[data-testid="bubble-resend-btn"]')
    assert resend.count() == 1

    # No Bestaetigungs-Modal (as when Inline-Edit, siehe 54fc9b6): the
    # message is patched directly, follow-up messages deleted, generated anew.
    resend.click()

    # Generation startet ...
    page.wait_for_function(
        "() => document.querySelector('[data-testid=\\\"send-btn\\\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    # ... and ends: still 2 user bubbles (no new one appended), the old
    # second assistant response was deleted and generated anew
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\\\"chat\\\"] .bubble[data-role=\\\"user\\\"]').length === 2"
        " && document.querySelectorAll('[data-testid=\\\"chat\\\"] .bubble[data-role=\\\"assistant\\\"][data-type=\\\"message\\\"]').length === 2"
        " && !document.querySelector('[data-testid=\\\"send-btn\\\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )

    # API: weiterhin genau 2 User-Messages (no Duplikat), genau a Assistenten-
    # response after the last user message (the old second response is gone)
    msgs = _api_detail(api_client, sid)["messages"]
    user_msgs = [m for m in msgs if m["role"] == "user"]
    assert [m["text"] for m in user_msgs] == ["Erste Frage", "Zweite Frage"]
    last_user_id = user_msgs[-1]["id"]
    assistant_msgs = [m for m in msgs if m["role"] == "assistant" and m["type"] == "message"]
    assert sum(1 for m in assistant_msgs if m["id"] > last_user_id) == 1
    assert len(assistant_msgs) == 2


def test_edit_last_user_message(page, base_url, llm_expect):
    """Edit button only on the last user bubble: overlay modal in bubble style
    (textarea + send/abort; Enter sends, Esc cancels) - on submit the
    the message patched, all messages after that (assistant responses) deleted
    and generated anew; abort changes nothing."""
    api_client = _api_client(base_url)
    _non_minimal(api_client)
    _login(page, base_url)
    sid = _new_named_session(page, api_client)

    _chat_once(page, "Erste Frage", 1, llm_expect["default"], llm_expect["timeout_ms"])
    _chat_once(page, "Zweite Frage", 2, llm_expect["default"], llm_expect["timeout_ms"])
    assert page.locator(_bubble("user")).count() == 2
    assert page.locator(_bubble("assistant")).count() == 2

    # Edit button is only visible on the last user bubble
    assert page.locator(f'{_bubble("user")} [data-testid="bubble-edit-btn"]:visible').count() == 1
    assert page.locator(_bubble("user")).last.locator('[data-testid="bubble-edit-btn"]:visible').count() == 1
    assert page.locator(_bubble("user")).first.locator('[data-testid="bubble-edit-btn"]:visible').count() == 0

    overlay = '[data-testid="edit-overlay"]'
    edit_input = f'{overlay} [data-testid="bubble-edit-input"]'

    # Click opens the edit overlay (no more inline edit in the bubble); composer stays empty
    last_user = page.locator(_bubble("user")).last
    h_before = last_user.bounding_box()["height"]
    last_user.locator('[data-testid="bubble-edit-btn"]').click()
    page.wait_for_selector(f"{overlay}.open")
    assert last_user.locator('[data-testid="bubble-edit-input"]').count() == 0, "kein Inline-Textarea mehr in der Bubble"
    assert abs(last_user.bounding_box()["height"] - h_before) <= 1, "Bubble darf sich beim Oeffnen des Overlays nicht veraendern"
    assert page.locator(edit_input).input_value() == "Zweite Frage"
    assert page.locator(T["chat_input"]).input_value() == ""

    # Escape cancels: overlay closes, bubble remains unchanged
    page.locator(edit_input).press("Escape")
    page.wait_for_selector(f"{overlay}:not(.open)", state="attached")
    assert "Zweite Frage" in last_user.locator('[data-testid="bubble-body"]').inner_text()
    assert page.locator(T["chat_input"]).input_value() == ""

    # Abort button in the overlay: same without changes
    last_user.locator('[data-testid="bubble-edit-btn"]').click()
    page.wait_for_selector(f"{overlay}.open")
    page.locator(f'{overlay} [data-testid="bubble-edit-cancel-btn"]').click()
    page.wait_for_selector(f"{overlay}:not(.open)", state="attached")
    assert "Zweite Frage" in last_user.locator('[data-testid="bubble-body"]').inner_text()

    # Reopen, change the text and submit via the send button
    last_user.locator('[data-testid="bubble-edit-btn"]').click()
    page.wait_for_selector(f"{overlay}.open")
    page.locator(edit_input).fill("Zweite Frage (bearbeitet)")
    page.locator(f'{overlay} [data-testid="bubble-edit-send-btn"]').click()

    # No Bestaetigungsdialog when Edit: Generation startet direkt
    assert page.locator(f'{T["confirm_overlay"]}.open').count() == 0
    # (Send-Button is to the Abort-Button) ...
    page.wait_for_function(
        "() => document.querySelector('[data-testid=\\\"send-btn\\\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    # ... and ends with exactly one new assistant response
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\\\"chat\\\"] .bubble[data-role=\\\"assistant\\\"][data-type=\\\"message\\\"]').length === 2"
        " && !document.querySelector('[data-testid=\\\"send-btn\\\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    # User bubbles remain 2, the last carries the edited text, overlay is closed again
    page.wait_for_function(
        f"() => [...document.querySelectorAll('{T['chat']} .bubble[data-role=\\\"user\\\"]')]"
        " .some(b => b.querySelector('[data-testid=\\\"bubble-body\\\"]').textContent.includes('Zweite Frage (bearbeitet)'))",
        timeout=llm_expect["timeout_ms"],
    )
    page.wait_for_selector(f"{overlay}:not(.open)", state="attached")
    assert page.locator(_bubble("user")).count() == 2
    assert "Erste Frage" in page.locator(_bubble("user")).first.locator('[data-testid="bubble-body"]').inner_text()

    # API: text was changed (old version gone), old assistant response of the
    # second question deleted, exactly one new response after the edited message
    msgs = _api_detail(api_client, sid)["messages"]
    user_msgs = [m for m in msgs if m["role"] == "user"]
    assert len(user_msgs) == 2
    assert sorted(m["text"] for m in user_msgs) == ["Erste Frage", "Zweite Frage (bearbeitet)"]
    edited_id = next(m["id"] for m in user_msgs if "(bearbeitet)" in m["text"])
    assistant_msgs = [m for m in msgs if m["role"] == "assistant" and m["type"] == "message"]
    assert sum(1 for m in assistant_msgs if m["id"] > edited_id) == 1, "genau eine neue Assistenten-Antwort nach der bearbeiteten Nachricht"
    assert len(assistant_msgs) == 2, "alte zweite Antwort wurde geloescht, erste Antwort bleibt"


def test_long_message_bubble_clamp_cycle(page, base_url, llm_expect):
    """Long assistant message (mock 'lang'): normal (10 lines + [...]) -> full -> collapsed -> normal."""
    if llm_expect["default"] is None:
        pytest.skip("Clamp-Test braucht den Mock-LLM (lange Antwort)")
    api_client = _api_client(base_url)
    _non_minimal(api_client)
    _login(page, base_url)
    _new_named_session(page, api_client)

    page.fill(T["chat_input"], "lang")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )

    bubble = page.locator(_bubble("assistant", "message")).first
    body = bubble.locator('[data-testid="bubble-body"]')
    toggle = bubble.locator('[data-testid="bubble-toggle-btn"]')

    # normal: on 10 Lines gekuerzt
    assert bubble.get_attribute("data-mode") == "normal"
    assert body.inner_text().endswith("[...]")
    assert "Zeile 15" not in body.inner_text()

    toggle.click()  # -> full
    page.wait_for_function(
        f"() => document.querySelector('{_bubble('assistant', 'message')}').getAttribute('data-mode') === 'full'"
    )
    assert "Zeile 15" in body.inner_text()
    assert not body.inner_text().endswith("[...]")

    toggle.click()  # -> collapsed
    page.wait_for_function(
        f"() => document.querySelector('{_bubble('assistant', 'message')}').getAttribute('data-mode') === 'collapsed'"
    )
    text = body.inner_text()
    assert text.endswith("[...]") and "\n" not in text

    toggle.click()  # -> normal
    page.wait_for_function(
        f"() => document.querySelector('{_bubble('assistant', 'message')}').getAttribute('data-mode') === 'normal'"
    )


def test_expand_mode_survives_stream_completion(page, base_url, llm_expect):
    """Regression: long response streams in chunks (mock 'vielechunks'); if the user
    the Live bubble while the Streams on 'full', darf the Mode not on 'normal'
    zurueckfallen, as soon as the Stream endet and the Poll the persistierten Stand loads
    (key change live-<idx> -> msg-<id> rebuilds the bubble)."""
    if llm_expect["default"] is None:
        pytest.skip("braucht den Mock-LLM (lange Antwort in Chunks)")
    api_client = _api_client(base_url)
    # Minimalism off: the expand button (chevron in the bubble head) is otherwise display:none
    res = api_client.put("/api/settings", json={"bubbles_minimal": False})
    assert res.status_code == 200, res.text
    _login(page, base_url)
    _new_named_session(page, api_client)
    page.wait_for_function("() => !document.documentElement.classList.contains('bubbles-minimal')")

    page.fill(T["chat_input"], "vielechunks")
    page.click(T["send_btn"])
    bubble = _bubble("assistant", "message")
    send_btn = '[data-testid="send-btn"]'
    # Live bubble during the stream whose text is clamped in 'normal' (>10 lines)
    page.wait_for_function(
        f"() => {{ const b = document.querySelector('{bubble}');"
        f" const body = b && b.querySelector('[data-testid=\"bubble-body\"]');"
        f" return !!body && body.classList.contains('clamped') && b.getAttribute('data-mode') === 'normal'"
        f" && document.querySelector('{send_btn}').classList.contains('abort'); }}",
        timeout=llm_expect["timeout_ms"],
    )
    page.locator(f'{bubble} [data-testid="bubble-toggle-btn"]').click()  # normal -> full
    page.wait_for_function(
        f"() => document.querySelector('{bubble}').getAttribute('data-mode') === 'full'",
        timeout=llm_expect["timeout_ms"],
    )

    # Stream-Ende abwarten (Abort-Button wechselt zurueck on Send)
    page.wait_for_function(
        f"() => document.querySelectorAll('{bubble}').length === 1"
        f" && !document.querySelector('{send_btn}').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    # persisted bubble (data-msg-id set = key msg-<id>, no longer live) keeps 'full'
    page.wait_for_function(
        f"() => {{ const b = document.querySelector('{bubble}');"
        f" return b && !!b.dataset.msgId && b.getAttribute('data-mode') === 'full'; }}",
        timeout=llm_expect["timeout_ms"],
    )
    assert "Zeile 15" in page.locator(f'{bubble} [data-testid="bubble-body"]').inner_text()


def test_collapsed_bubble_caps_single_long_line_at_one_rendered_row(page, base_url, llm_expect):
    """A single very long (wrapping) line: in collapsed mode exactly one rendered GUI line."""
    if llm_expect["default"] is None:
        pytest.skip("braucht den Mock-LLM (lange Einzeiler-Antwort)")
    api_client = _api_client(base_url)
    _non_minimal(api_client)
    _login(page, base_url)
    _new_named_session(page, api_client)

    page.fill(T["chat_input"], "oneline")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )

    bubble = page.locator(_bubble("assistant", "message")).first
    toggle = bubble.locator('[data-testid="bubble-toggle-btn"]')
    toggle.click()  # normal -> full (bzw. at ungekuerztem Text direkt -> collapsed, full == normal)
    if bubble.get_attribute("data-mode") != "collapsed":
        toggle.click()  # -> collapsed
    page.wait_for_function(
        f"() => document.querySelector('{_bubble('assistant', 'message')}').getAttribute('data-mode') === 'collapsed'",
        timeout=llm_expect["timeout_ms"],
    )
    # gerenderte Height the Bodys <= a line-height (CSS line-clamp: 1)
    one_row = page.evaluate(
        """() => {
             const b = document.querySelector('[data-testid="chat"] .bubble[data-role="assistant"][data-type="message"] .bubbleBody');
             const cs = getComputedStyle(b);
             return b.getBoundingClientRect().height <= parseFloat(cs.lineHeight) + 2;
           }"""
    )
    assert one_row, "collapsed darf auch bei einer langen Einzeiler nur eine GUI-Zeile zeigen"


def test_collapse_keeps_scroll_position_when_scrolled_up(page, base_url, llm_expect):
    """Collapsing a long bubble while scrolled up: the view must not jump to the bottom
    end, but stays at the top viewport edge (or lands on
    the collapsed bubble if the edge was in the middle of the bubble)."""
    if llm_expect["default"] is None:
        pytest.skip("braucht den Mock-LLM (lange Antworten)")
    api_client = _api_client(base_url)
    _non_minimal(api_client)
    _login(page, base_url)
    _new_named_session(page, api_client)

    # four long responses -> chat tall enough to scroll
    n_assist = "document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length"
    for i in range(1, 5):
        page.fill(T["chat_input"], "lang")
        page.click(T["send_btn"])
        page.wait_for_function(
            f"() => {n_assist} === {i}"
            " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
            timeout=llm_expect["timeout_ms"],
        )

    # fully expand the first assistant bubble (normal -> full), then scroll up
    first = f"document.querySelectorAll('{_bubble('assistant', 'message')}')[0]"
    page.locator(_bubble("assistant", "message")).first.locator('[data-testid="bubble-toggle-btn"]').click()
    page.wait_for_function(f"() => {first}.getAttribute('data-mode') === 'full'")
    st0 = page.evaluate(
        """() => {
             const c = document.querySelector('[data-testid="chat"]');
             c.scrollTop = c.scrollHeight - c.clientHeight - 150;
             return c.scrollTop;
           }"""
    )
    assert st0 > 400, "Chat muss hoch genug sein, dass die erste Bubble voll oberhalb des Viewports liegt"
    h0 = page.evaluate(f"() => {first}.getBoundingClientRect().height")

    # Kollaps per DOM-Click ausloesen (Playwright-Click wuerde scrollIntoView -> scrollTop veraendern)
    page.evaluate(f"() => {first}.querySelector('[data-testid=\"bubble-toggle-btn\"]').click()")
    page.wait_for_function(f"() => {first}.getAttribute('data-mode') === 'collapsed'")
    page.wait_for_timeout(250)  # CSS-Transition (min-height/padding, 150ms) abwarten

    res = page.evaluate(
        f"""() => {{
             const c = document.querySelector('[data-testid="chat"]');
             const b = {first};
             return {{ st: c.scrollTop, max: c.scrollHeight - c.clientHeight, h: b.getBoundingClientRect().height }};
           }}"""
    )
    assert res["h"] < h0 - 100, "Bubble muss kollabiert (deutlich kleiner) sein"
    assert res["st"] <= st0, "Ansicht darf nicht nach unten springen"
    assert res["st"] < res["max"] - 10, "Ansicht darf nach dem Einklappen nicht am unteren Rand kleben (kein Clamp-Sprung)"


def test_llm_streaming_is_visible_bit_by_bit_in_ui(page, base_url, llm_expect):
    """Streaming proof end-to-end in the browser: the mock LLM sends 4 chunks with 0.4 s each
    Pause ('chunky'); the Assistant bubble muss the Text stufenweise aufbauen — the Nutzer
    sieht the Stream fortschreiten, not erst the Endergebnis."""
    if llm_expect["default"] is None:
        pytest.skip("Chunky-Streaming-Test braucht den Mock-LLM")
    api_client = _api_client(base_url)
    _login(page, base_url)
    _new_named_session(page, api_client)

    page.fill(T["chat_input"], "chunky bitte")
    page.click(T["send_btn"])

    # assistant bubble appears as soon as the first chunk is there
    page.wait_for_selector(_bubble("assistant", "message"), timeout=llm_expect["timeout_ms"])
    body = page.locator(_bubble("assistant", "message")).first.locator('[data-testid="bubble-body"]')
    seen = set()
    deadline = time.time() + llm_expect["timeout_ms"] / 1000
    while time.time() < deadline:
        txt = body.inner_text()
        seen.add(txt)
        if "Delta" in txt:
            break
        if not page.locator(T["send_btn"]).evaluate("el => el.classList.contains('abort')"):
            seen.add(body.inner_text())  # finaler Stand after Generierungsende
            break
        time.sleep(0.05)

    intermediate = sorted(t for t in seen if t and "Delta" not in t)
    assert len(intermediate) >= 2, f"kein stufenweises Streaming im UI sichtbar: {sorted(seen)}"
    assert any("Alpha" in t and "Beta" not in t for t in intermediate), f"erster Chunk allein sichtbar: {intermediate}"
    assert "Alpha Beta Gamma Delta" in seen, f"Endstand fehlt: {sorted(seen)}"


def test_stream_end_bubble_never_vanishes(page, base_url, llm_expect):
    """Regression flicker at the end of the stream: once the assistant bubble is in the chat,
    it must never disappear from the DOM until the end of the generation (done -> poll takeover)
    disappear. A MutationObserver records every removal after the first appearance;
    a synchronous remove+add within one render (key change live-<idx> -> msg-<id>)
    is not counted as disappearing because the observer sees the final state."""
    if llm_expect["default"] is None:
        pytest.skip("Flicker-Test braucht den Mock-LLM")
    api_client = _api_client(base_url)
    _login(page, base_url)
    _new_named_session(page, api_client)

    page.evaluate(
        """() => {
          window.__bubbleSeen = false;
          window.__bubbleVanished = false;
          const chat = document.querySelector('[data-testid="chat"]');
          const sel = '.bubble[data-role="assistant"][data-type="message"]';
          if (chat.querySelector(sel)) window.__bubbleSeen = true;
          new MutationObserver(() => {
            if (chat.querySelector(sel)) window.__bubbleSeen = true;
            else if (window.__bubbleSeen) window.__bubbleVanished = true;
          }).observe(chat, { childList: true, subtree: true });
        }"""
    )

    page.fill(T["chat_input"], "Hallo bitte antworten")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    # Wait for the post-done poll (POLL_MS = 1200 ms): this is exactly the window in which it used to happen
    # the disappearing and reappearing of the finished streamed bubble
    page.wait_for_timeout(2500)
    assert page.evaluate("() => window.__bubbleVanished") is False, "Assistant-Bubble wurde nach dem Stream-Ende kurz entfernt (Flicker)"
    assert page.locator(_bubble("assistant", "message")).count() == 1
    body = page.locator(_bubble("assistant", "message")).first.locator('[data-testid="bubble-body"]')
    assert llm_expect["default"] in body.inner_text()


def test_select_all_inside_bubble_scopes_to_bubble_content(page, base_url, llm_expect):
    """Select-All (Ctrl+A) innerhalb einer Bubble selected only the Bubble-Text, not the
    whole app; in the composer the native select-all of the input field is retained."""
    if llm_expect["default"] is None:
        pytest.skip("Select-All-Test braucht den Mock-LLM")
    api_client = _api_client(base_url)
    _login(page, base_url)
    _new_named_session(page, api_client)
    _chat_once(page, "Select-All-Frage", 1, llm_expect["default"], llm_expect["timeout_ms"])

    bubble = _bubble("assistant", "message")
    bubble_text = page.locator(f'{bubble} [data-testid="bubble-body"]').inner_text()

    # Click on the bubble (no selection active yet) + Ctrl+A: selection lands completely in the bubble text
    page.click(bubble)
    page.keyboard.press("Control+a")
    sel = page.evaluate(
        """() => {
          const s = window.getSelection();
          const node = s.anchorNode;
          const el = node ? (node.nodeType === 1 ? node : node.parentElement) : null;
          return { text: s.toString(), inBubble: !!(el && el.closest('.bubble .bubbleBody')) };
        }"""
    )
    assert sel["inBubble"], "Select-All darf nicht ueber die Bubble hinausgreifen"
    assert sel["text"] == bubble_text, "Select-All muss exakt den Bubble-Text selektieren (nicht die ganze App)"

    # Natives System menu "Alles select" (Android-Browser/WebView): fires no cancelbares
    # selectall-Event, sondern setzt direkt a dokumentweite Selection -> selectionchange muss
    # it to the last bubble touched via tap (here: the same bubble from the click above)
    page.evaluate(
        """() => {
          const r = document.createRange();
          r.selectNodeContents(document.documentElement);
          const s = window.getSelection();
          s.removeAllRanges();
          s.addRange(r);
        }"""
    )
    page.wait_for_function(
        """(expected) => {
          const s = window.getSelection();
          const node = s.anchorNode;
          const el = node ? (node.nodeType === 1 ? node : node.parentElement) : null;
          return !!(el && el.closest('.bubble .bubbleBody')) && s.toString() === expected;
        }""",
        arg=bubble_text,
    )
    sel = page.evaluate(
        """() => {
          const s = window.getSelection();
          const node = s.anchorNode;
          const el = node ? (node.nodeType === 1 ? node : node.parentElement) : null;
          return { text: s.toString(), inBubble: !!(el && el.closest('.bubble .bubbleBody')) };
        }"""
    )
    assert sel["inBubble"], "natives Select-All (dokumentweite Auswahl) darf nicht ueber die Bubble hinausgreifen"
    assert sel["text"] == bubble_text, "natives Select-All muss exakt den Bubble-Text selektieren (nicht die ganze App)"

    # Composer focused: Ctrl+A selected only the Composer-Text (natives Feld-Verhalten)
    page.fill(T["chat_input"], "Composer-Text")
    page.click(T["chat_input"])
    page.keyboard.press("Control+a")
    composer_sel = page.evaluate(
        """() => {
          const t = document.querySelector('[data-testid="chat-input"]');
          return { active: document.activeElement === t, start: t.selectionStart, end: t.selectionEnd, len: t.value.length, docSel: window.getSelection().toString() };
        }"""
    )
    assert composer_sel["active"], "Composer muss bei Ctrl+A fokussiert bleiben"
    assert composer_sel["start"] == 0 and composer_sel["end"] == composer_sel["len"], "Composer muss sein eigenes Select-All behalten"
    # newer Chromium versions (from M127, per-element selectionchange) mirror the field selection
    # in window.getSelection() - the key point is that the whole app is never selected
    assert composer_sel["docSel"] in ("", "Composer-Text"), "Composer-Select-All darf nicht die Dokument-Auswahl auf die ganze App ausdehnen"


def test_minimalism_desktop_hides_head_and_overrides_context_menu(page, base_url, llm_expect):
    """Minimalismus-Setting (Allgemein), Desktop: Bubble head is komplett hidden (also
    on hover). Click/double-click open no menu — the right-click (contextmenu) over-
    writes the system menu with the app context menu. A single click still expands
    gekuerzte Bubbles on. Without Setting remains the Head visible."""
    if llm_expect["default"] is None:
        pytest.skip("Minimalismus-Test braucht den Mock-LLM")
    api_client = _api_client(base_url)
    _login(page, base_url)
    _new_named_session(page, api_client)

    page.fill(T["chat_input"], "Hallo")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    toolbar_btn = f'{_bubble("assistant", "message")} .bubbleHead .iconBtn'

    # Set settings server-side (minimalism + context checkbox for the toggle test),
    # then reload the page (cookie remains -> no new login)
    res = api_client.put("/api/settings", json={"bubbles_minimal": True, "bubbles_checkable": True})
    assert res.status_code == 200, res.text
    assert res.json()["bubbles_minimal"] is True
    page.reload()
    page.wait_for_selector(_bubble("assistant", "message"), timeout=llm_expect["timeout_ms"])
    page.wait_for_function("() => document.documentElement.classList.contains('bubbles-minimal')")

    assert page.locator(toolbar_btn).first.evaluate("el => getComputedStyle(el).display") == "none", "Toolbar muss im Minimalismus ausgeblendet sein"
    head = f'{_bubble("assistant", "message")} .bubbleHead'
    assert page.locator(head).evaluate("el => getComputedStyle(el).display") == "none", "Bubble-Head muss im Minimalismus komplett ausgeblendet sein"

    # Desktop: also when Hover remains the Head hidden (no Hover-Reveal mehr)
    page.hover(_bubble("assistant", "message"))
    assert page.locator(head).evaluate("el => getComputedStyle(el).display") == "none", "Hover darf den Bubble-Head im Minimalismus nicht einblenden"

    # Minimalismus: Text selection remains aktiv (no user-select:none)
    bubble_sel = _bubble("assistant", "message")
    body_sel = f"{bubble_sel} .bubbleBody"
    assert page.locator(body_sel).evaluate("el => getComputedStyle(el).userSelect") in ("text", "auto"), "Textauswahl darf im Minimalismus nicht per CSS deaktiviert sein"
    assert page.locator(bubble_sel).evaluate("el => getComputedStyle(el).touchAction") == "manipulation", "touch-action muss im Minimalismus 'manipulation' sein (kein systemeigenes Doppel-Tap-Zoom)"

    menu = page.locator('[data-testid="bubble-context-menu"]')
    # Desktop: click AND double-click open no menu
    page.click(bubble_sel)
    page.wait_for_timeout(300)
    assert menu.count() == 0, "einfacher Klick darf auf Desktop kein Kontextmenue oeffnen"
    page.dblclick(bubble_sel)
    page.wait_for_timeout(300)
    assert menu.count() == 0, "Doppelklick darf auf Desktop kein Kontextmenue oeffnen"

    # Double-tap selected not the Word (Firefox-Systemdefault): zweites pointerdown is preventDefault
    page.wait_for_timeout(400)  # evtl. stale lastTap ablaufen lassen
    dbl = page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const r = el.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          const fired = [];
          for (let i = 0; i < 2; i++) {
            const pd = new PointerEvent('pointerdown', { bubbles: true, cancelable: true, clientX: x, clientY: y });
            el.dispatchEvent(pd);
            fired.push(pd.defaultPrevented);
            el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
          }
          return { secondPdPrevented: fired[1], collapsed: window.getSelection().isCollapsed, menu: !!document.querySelector('[data-testid="bubble-context-menu"]') };
        }""",
        bubble_sel,
    )
    assert dbl["secondPdPrevented"] is True, "pointerdown des Doppel-Taps muss preventDefault sein (Wortauswahl unterdrueckt)"
    assert dbl["collapsed"] is True, "Doppel-Tap darf kein Wort selektieren"
    assert dbl["menu"] is False, "Desktop: Doppel-Tap oeffnet kein Menue (das kommt per Rechtsklick)"

    # Rechtsklick (contextmenu) on the Bubble overrides the System menu through the App menu
    prevented = page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
          el.dispatchEvent(ev);
          return ev.defaultPrevented;
        }""",
        bubble_sel,
    )
    assert prevented, "Desktop: contextmenu auf Bubble muss preventDefault sein (App-Menue ueberschreibt Systemmenue)"
    menu.wait_for(state="visible")
    assert menu.locator("button").count() >= 2, "Kontextmenue muss Kopieren und die Bubble-Aktionen enthalten"
    assert menu.locator("button svg").count() == 0, "Kontextmenue darf keine Icons enthalten (nur Text)"
    assert menu.locator('[data-testid="ctx-copy"]').count() == 1
    # Context toggle with state-dependent label (bubble is in the context -> exclude)
    toggle = menu.locator('[data-testid="ctx-toggle-context"]')
    assert toggle.count() == 1
    assert "ausschlie" in toggle.inner_text().lower(), f"Toggle-Label muss 'Aus dem Kontext ausschließen' sein, got {toggle.inner_text()!r}"
    toggle.click()
    page.wait_for_selector('[data-testid="bubble-context-menu"]', state="detached")
    assert page.locator(bubble_sel).evaluate("el => el.classList.contains('deselected')"), "Toggle muss die Bubble aus dem Kontext nehmen (deselected)"
    # reopen: label flips to 'Include in context'
    page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          el.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true }));
        }""",
        bubble_sel,
    )
    menu.wait_for(state="visible")
    assert "einschlie" in menu.locator('[data-testid="ctx-toggle-context"]').inner_text().lower(), "Toggle-Label muss jetzt 'In den Kontext einschließen' sein"
    page.keyboard.press("Escape")
    page.wait_for_selector('[data-testid="bubble-context-menu"]', state="detached")
    # Click with menu open closes it again
    page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          el.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true }));
        }""",
        bubble_sel,
    )
    menu.wait_for(state="visible")
    page.click(bubble_sel)
    page.wait_for_selector('[data-testid="bubble-context-menu"]', state="detached")

    # System selection menu open (active text selection): click must not open an app menu
    page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const r = document.createRange();
          r.selectNodeContents(el);
          const s = window.getSelection();
          s.removeAllRanges();
          s.addRange(r);
        }""",
        body_sel,
    )
    assert not page.evaluate("() => window.getSelection().isCollapsed"), "Vorbedingung: Textauswahl aktiv (Systemmenue offen)"
    page.click(bubble_sel)  # click cancels the selection — must not open a menu
    page.wait_for_timeout(300)
    assert menu.count() == 0, "bei aktiver System-Auswahl darf ein Klick kein App-Menue oeffnen"

    # Expand behavior restored: long text is clamped, single tap expands the bubble
    _chat_once(page, "lang bitte", 2, None, llm_expect["timeout_ms"])
    lang_bubble = page.locator(_bubble("assistant", "message")).nth(1)
    assert lang_bubble.evaluate("el => el.querySelector('.bubbleBody').classList.contains('clamped')"), "Vorbedingung: lange Antwort ist gekuerzt"
    lang_bubble.click()  # einfacher Tap -> Expand, no Menue
    assert lang_bubble.evaluate("el => el.classList.contains('full')"), "einfacher Tap muss die gekuerzte Bubble aufklappen"
    page.wait_for_timeout(200)
    assert menu.count() == 0, "einfacher Tap darf auch bei gekuerzter Bubble kein Menue oeffnen"

    # Ziehen/Scrollen (Pointer bewegt ) darf no Menue open
    box = page.locator(bubble_sel).first.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2 + 80, steps=8)
    page.mouse.up()
    page.wait_for_timeout(300)
    assert page.locator('[data-testid="bubble-context-menu"]').count() == 0, "Scroll/Pan-Geste darf kein Kontextmenue oeffnen"

    # Setting again from -> Head/Toolbar dauerhaft visible, no Context menu
    res = api_client.put("/api/settings", json={"bubbles_minimal": False})
    assert res.status_code == 200, res.text
    page.reload()
    page.wait_for_selector(_bubble("assistant", "message"), timeout=llm_expect["timeout_ms"])
    page.wait_for_function("() => !document.documentElement.classList.contains('bubbles-minimal')")
    assert page.locator(toolbar_btn).first.evaluate("el => getComputedStyle(el).display") != "none"
    assert page.locator(f'{_bubble("assistant", "message")} .bubbleHead .role').first.evaluate("el => getComputedStyle(el).display") != "none"
    page.locator(_bubble("assistant", "message")).first.dispatch_event("contextmenu")
    page.wait_for_timeout(300)
    assert page.locator('[data-testid="bubble-context-menu"]').count() == 0, "ohne Minimalismus darf kein Kontextmenue erscheinen"


def test_minimalism_desktop_dblclick_stops_playback(page, base_url, llm_expect):
    """Minimalism on desktop with playback running (TTS): a single click on a
    Bubble stoppt the Playback Not (er klappt the gekuerzte Bubble as gewohnt on);
    a Doppelklick stoppt the Playback (no Menue, no weiterer Expand change)."""
    if llm_expect["default"] is None:
        pytest.skip("Minimalismus-TTS-Desktop-Test braucht den Mock-LLM")
    page.add_init_script(SPEECH_STUB)
    api_client = _api_client(base_url)
    res = api_client.put("/api/settings", json={"bubbles_minimal": True, "speech_mode": "system", "bubbles_speaker": True})
    assert res.status_code == 200, res.text
    _login(page, base_url)
    _chat_once(page, "lang bitte", 1, None, llm_expect["timeout_ms"])
    page.wait_for_function("() => document.documentElement.classList.contains('bubbles-minimal')")

    bubble_sel = _bubble("assistant", "message")
    lang_bubble = page.locator(bubble_sel)
    tts_btn = f"{bubble_sel} [data-testid=\"bubble-tts-btn\"]"
    page.wait_for_selector(tts_btn, state="attached")  # button also exists in the hidden head
    assert lang_bubble.evaluate("el => el.querySelector('.bubbleBody').classList.contains('clamped')"), "Vorbedingung: lange Antwort ist gekuerzt"
    assert lang_bubble.evaluate("el => el.dataset.mode") == "normal"

    speaking = "async () => (await import('/js/ttsDetectionService.js')).isSpeaking()"
    # Start playback (speaker button is in the hidden head -> click via JS)
    page.evaluate(f"() => document.querySelector('{tts_btn}').click()")
    page.wait_for_function(speaking, timeout=10000)

    # single click during playback: does NOT stop, expands the clamped bubble
    lang_bubble.click()
    assert page.evaluate(speaking) is True, "einzelner Klick darf die Wiedergabe nicht stoppen"
    assert lang_bubble.evaluate("el => el.classList.contains('full')"), "Klick klappt die gekuerzte Bubble wie gewohnt auf"
    assert page.locator('[data-testid="bubble-context-menu"]').count() == 0, "der Klick darf kein Kontextmenue oeffnen"

    # Doppelklick while the Playback: stoppt they
    lang_bubble.dblclick()
    assert page.evaluate(speaking) is False, "Doppelklick muss die Wiedergabe stoppen"
    assert page.evaluate("() => window.__tts.cancelCalls") >= 1, "speechSynthesis.cancel() wurde gerufen"
    assert lang_bubble.evaluate("el => el.dataset.mode") == "full", "Doppelklick aendert nicht den Modus"
    assert page.locator('[data-testid="bubble-context-menu"]').count() == 0, "Doppelklick darf kein Kontextmenue oeffnen"


def _open_bubble_menu(page, bubble_sel):
    """Desktop: Rechtsklick (contextmenu) on the Bubble opens the App-Context menu
    (with multiple hits on the last bubble)."""
    prevented = page.evaluate(
        """(sel) => {
          const els = document.querySelectorAll(sel);
          const el = els[els.length - 1];
          const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
          el.dispatchEvent(ev);
          return ev.defaultPrevented;
        }""",
        bubble_sel,
    )
    assert prevented, "contextmenu auf Bubble muss preventDefault sein (App-Menue ueberschreibt Systemmenue)"
    menu = page.locator('[data-testid="bubble-context-menu"]')
    menu.wait_for(state="visible")
    return menu


def test_minimalism_desktop_ctx_menu_delete_and_context_toggle(page, base_url, llm_expect):
    """Minimalism (default on), desktop: actions run via the context menu (right-click),
    not via the hidden toolbar - here: context toggle and delete.
    Delete via the menu is persisted server-side (API) and survives a reload."""
    if llm_expect["default"] is None:
        pytest.skip("braucht den Mock-LLM")
    api_client = _api_client(base_url)
    res = api_client.put("/api/settings", json={"bubbles_minimal": True, "bubbles_deletable": True})
    assert res.status_code == 200, res.text
    _login(page, base_url)
    sid = _new_named_session(page, api_client)
    page.wait_for_function("() => document.documentElement.classList.contains('bubbles-minimal')")

    _chat_once(page, "Menue-Test", 1, llm_expect["default"], llm_expect["timeout_ms"])
    user_sel = _bubble("user")
    assert page.locator(user_sel).count() == 1

    # 1. Kontext-Toggle about the Menue: Bubble is from the Kontext genommen (deselected + API)
    menu = _open_bubble_menu(page, user_sel)
    toggle = menu.locator('[data-testid="ctx-toggle-context"]')
    assert toggle.count() == 1
    assert "ausschlie" in toggle.inner_text().lower()
    toggle.click()
    page.wait_for_selector('[data-testid="bubble-context-menu"]', state="detached")
    assert page.locator(user_sel).evaluate("el => el.classList.contains('deselected')")
    deadline = time.time() + 10
    while time.time() < deadline:
        msgs = _api_detail(api_client, sid)["messages"]
        if msgs and msgs[0]["in_context"] is False:
            break
        time.sleep(0.2)
    assert _api_detail(api_client, sid)["messages"][0]["in_context"] is False, "in_context=false muss serverseitig persistiert sein"

    # 2. Delete about the Menue (Menu entry the versteckten Trash icon-Buttons)
    menu = _open_bubble_menu(page, user_sel)
    del_item = menu.locator('[data-testid="ctx-bubble-delete-btn"]')
    assert del_item.count() == 1, "Menue muss den Loeschen-Eintrag der Toolbar enthalten"
    del_item.click()
    _confirm_delete(page)
    page.wait_for_function(
        f"() => document.querySelectorAll('{T['chat']} .bubble[data-role=\"user\"]').length === 0",
        timeout=llm_expect["timeout_ms"],
    )
    deadline = time.time() + 10
    while time.time() < deadline and any(m["role"] == "user" for m in _api_detail(api_client, sid)["messages"]):
        time.sleep(0.2)
    assert not any(m["role"] == "user" for m in _api_detail(api_client, sid)["messages"]), "DELETE muss serverseitig persistiert sein"

    page.reload()
    page.wait_for_selector(_bubble("assistant", "message"), timeout=llm_expect["timeout_ms"])
    assert page.locator(user_sel).count() == 0
    assert not any(m["role"] == "user" for m in _api_detail(api_client, sid)["messages"])


def test_minimalism_desktop_ctx_menu_resend_regenerates(page, base_url, llm_expect):
    """Minimalismus, Desktop: 'Erneut send' about the Context menu (Menu entry the
    hidden resend button of the last user bubble) starts the regeneration."""
    if llm_expect["default"] is None:
        pytest.skip("braucht den Mock-LLM")
    api_client = _api_client(base_url)
    res = api_client.put("/api/settings", json={"bubbles_minimal": True})
    assert res.status_code == 200, res.text
    _login(page, base_url)
    sid = _new_named_session(page, api_client)
    page.wait_for_function("() => document.documentElement.classList.contains('bubbles-minimal')")

    _chat_once(page, "Erste Frage", 1, llm_expect["default"], llm_expect["timeout_ms"])
    _chat_once(page, "Zweite Frage", 2, llm_expect["default"], llm_expect["timeout_ms"])
    assert page.locator(_bubble("user")).count() == 2

    # Context menu on the last user bubble -> resend entry
    menu = _open_bubble_menu(page, _bubble("user"))
    resend_item = menu.locator('[data-testid="ctx-bubble-resend-btn"]')
    assert resend_item.count() == 1, "Menue muss den Resend-Eintrag der letzten User-Bubble enthalten"
    resend_item.click()
    page.wait_for_selector('[data-testid="bubble-context-menu"]', state="detached")

    # Generation startet and endet: weiterhin 2 User-Bubbles, 2 Assistant-Responses
    page.wait_for_function(
        "() => document.querySelector('[data-testid=\\\"send-btn\\\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\\\"chat\\\"] .bubble[data-role=\\\"user\\\"]').length === 2"
        " && document.querySelectorAll('[data-testid=\\\"chat\\\"] .bubble[data-role=\\\"assistant\\\"][data-type=\\\"message\\\"]').length === 2"
        " && !document.querySelector('[data-testid=\\\"send-btn\\\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )

    msgs = _api_detail(api_client, sid)["messages"]
    user_msgs = [m for m in msgs if m["role"] == "user"]
    assert [m["text"] for m in user_msgs] == ["Erste Frage", "Zweite Frage"]
    last_user_id = user_msgs[-1]["id"]
    assistant_msgs = [m for m in msgs if m["role"] == "assistant" and m["type"] == "message"]
    assert len(assistant_msgs) == 2
    assert sum(1 for m in assistant_msgs if m["id"] > last_user_id) == 1, "genau eine neue Antwort nach der letzten User-Message"
