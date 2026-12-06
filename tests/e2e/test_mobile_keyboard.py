"""e2e tests: composer stays visible and at the bottom edge while the soft keyboard is open.

Mobile format (iPhone-like viewport with touch). Desktop Chromium shows no
real keyboard - the keyboard state is therefore simulated via the exported
``applyVisualViewport`` handler with a stubbed visual viewport.
All Selektoren laufen about ``data-testid``.
"""

from __future__ import annotations

import pytest

from tests.e2e.conftest import SPEECH_STUB
from tests.e2e.test_user_journey import T, _api_client, _confirm_delete, _login

pytestmark = pytest.mark.e2e

MOBILE_VIEWPORT = {"width": 390, "height": 844}


@pytest.fixture()
def mobile_page(server_port):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            viewport=MOBILE_VIEWPORT,
            is_mobile=True,
            has_touch=True,
            device_scale_factor=3,
        )
        pg = context.new_page()
        yield pg
        context.close()
        browser.close()


@pytest.fixture()
def mobile_speech_page(server_port):
    """Touch page with stubbed speechSynthesis (system TTS without real audio)."""
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(
            viewport=MOBILE_VIEWPORT,
            is_mobile=True,
            has_touch=True,
            device_scale_factor=3,
        )
        pg = context.new_page()
        pg.add_init_script(SPEECH_STUB)
        yield pg
        context.close()
        browser.close()


def _register(base_url, email):
    _api_client(base_url)


def test_viewport_meta_declares_resizes_content(mobile_page, base_url):
    _login(mobile_page, base_url)
    content = mobile_page.evaluate("() => document.querySelector('meta[name=\"viewport\"]').content")
    assert "interactive-widget=resizes-content" in content
    assert "viewport-fit=cover" in content


def test_composer_stays_at_bottom_of_visual_viewport_when_keyboard_open(mobile_page, base_url):
    _login(mobile_page, base_url)
    mobile_page.wait_for_selector(T["chat_input"])
    mobile_page.locator(T["chat_input"]).click()

    # Simulate keyboard open: visual viewport shrinks to 400px, window pan active
    result = mobile_page.evaluate(
        """async () => {
          const mod = await import('/js/viewport.js');
          window.scrollTo(0, 200); // Pan, wie ihn der Browser beim Fokussieren setzt
          const fakeWin = {
            visualViewport: { height: 400, scale: 1 },
            scrollTo: (x, y) => window.scrollTo(x, y),
          };
          mod.applyVisualViewport(document.documentElement, fakeWin);
          const wrap = document.querySelector('[data-testid="composer-wrap"]').getBoundingClientRect();
          const input = document.querySelector('[data-testid="chat-input"]').getBoundingClientRect();
          return {
            rootHeight: document.documentElement.style.height,
            scrollY: window.scrollY,
            wrapBottom: wrap.bottom,
            inputBottom: input.bottom,
          };
        }"""
    )
    assert result["rootHeight"] == "400px", f"Root-Hoehe muss an den Visual Viewport gekoppelt sein, got {result['rootHeight']!r}"
    assert result["scrollY"] == 0, "bestehender Fenster-Pan muss zurueckgesetzt werden"
    assert abs(result["wrapBottom"] - 400) < 1, f"Composer muss am unteren Rand des sichtbaren Bereichs kleben, bottom={result['wrapBottom']}"
    assert result["inputBottom"] <= 400 + 0.5, f"Eingabefeld muss vollstaendig sichtbar sein, bottom={result['inputBottom']}"


def test_composer_flush_at_bottom_when_keyboard_collapsed(mobile_page, base_url):
    """Keyboard closed again (after opening): root height is reset to the full visual viewport
    height, the pan is reset and the composer sticks to the bottom visible
    edge - below it only the composer padding (10px; in the emulation the safe area is 0)."""
    _login(mobile_page, base_url)
    mobile_page.wait_for_selector(T["chat_input"])
    mobile_page.locator(T["chat_input"]).click()

    result = mobile_page.evaluate(
        """async () => {
          const mod = await import('/js/viewport.js');
          const apply = (h) => {
            window.scrollTo(0, 200); // Pan, wie ihn der Browser beim Fokussieren setzt
            const fakeWin = { visualViewport: { height: h, scale: 1 }, scrollTo: (x, y) => window.scrollTo(x, y) };
            mod.applyVisualViewport(document.documentElement, fakeWin);
          };
          apply(400); // Tastatur offen
          apply(844); // Tastatur wieder eingeklappt
          const wrapEl = document.querySelector('[data-testid="composer-wrap"]');
          const wrap = wrapEl.getBoundingClientRect();
          const composer = document.querySelector('[data-testid="composer"]').getBoundingClientRect();
          return {
            rootHeight: document.documentElement.style.height,
            scrollY: window.scrollY,
            wrapBottom: wrap.bottom,
            composerBottom: composer.bottom,
            padBottom: getComputedStyle(wrapEl).paddingBottom,
          };
        }"""
    )
    assert result["rootHeight"] == "844px", f"Root-Hoehe muss nach dem Zuklappen wieder voll sein, got {result['rootHeight']!r}"
    assert result["scrollY"] == 0, "bestehender Fenster-Pan muss zurueckgesetzt werden"
    assert abs(result["wrapBottom"] - 844) < 1, f"Composer-Wrap muss am unteren sichtbaren Rand kleben, bottom={result['wrapBottom']}"
    assert result["padBottom"] == "10px", f"unten nur das Composer-Padding, keine zusaetzliche Safe-Area-Schicht, got {result['padBottom']!r}"
    assert abs((result["wrapBottom"] - result["composerBottom"]) - 10) < 1, "Abstand Composer-Unterkante -> unterer Rand muss genau dem padding-bottom entsprechen"


def test_minimalism_hides_toolbar_on_touch_and_longpress_opens_menu(mobile_page, base_url, llm_expect):
    """Minimalism on touch device (no hover): bubble toolbar is permanently hidden —
    even without a hover event — and opens via long press (contextmenu) as a context menu."""
    if llm_expect["default"] is None:
        pytest.skip("Minimalismus-Touch-Test braucht den Mock-LLM")
    api_client = _api_client(base_url)
    _login(mobile_page, base_url)

    assert mobile_page.evaluate("() => matchMedia('(hover: none) and (pointer: coarse)').matches"), "Test braucht Touch-Emulation ohne Hover"

    mobile_page.fill(T["chat_input"], "Hallo")
    mobile_page.click(T["send_btn"])
    mobile_page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    bubble = '[data-testid="chat"] .bubble[data-role="assistant"][data-type="message"]'
    toolbar_btn = f"{bubble} .bubbleHead .iconBtn"

    res = api_client.put("/api/settings", json={"bubbles_minimal": True})
    assert res.status_code == 200, res.text
    mobile_page.reload()
    mobile_page.wait_for_selector(bubble, timeout=llm_expect["timeout_ms"])
    mobile_page.wait_for_function("() => document.documentElement.classList.contains('bubbles-minimal')")

    # Touch device: there is no hover — the toolbar must still be hidden
    assert mobile_page.locator(toolbar_btn).first.evaluate("el => getComputedStyle(el).display") == "none", (
        "Toolbar muss im Minimalismus auf Touch-Geraeten ausgeblendet sein"
    )
    assert mobile_page.locator(f"{bubble} .bubbleHead .role").evaluate("el => getComputedStyle(el).display") == "none", (
        "Rollen-Label muss im Minimalismus ausgeblendet sein"
    )

    # Touch + minimalism: text selection stays active (long press = native system menu),
    # double-tap opens the app menu, tap with menu open closes it, scroll gesture opens nothing
    body_sel = f"{bubble} .bubbleBody"
    assert mobile_page.locator(body_sel).evaluate("el => getComputedStyle(el).userSelect") in ("text", "auto"), "Textauswahl darf im Minimalismus nicht per CSS deaktiviert sein"
    # system double-tap zoom (Firefox Android) disabled on the bubbles — the
    # double-tap is ours (app context menu); scrolling/pan remains via touch-action:manipulation
    assert mobile_page.locator(bubble).evaluate("el => getComputedStyle(el).touchAction") == "manipulation", "touch-action muss im Minimalismus 'manipulation' sein (kein systemeigenes Doppel-Tap-Zoom)"
    menu = mobile_page.locator('[data-testid="bubble-context-menu"]')

    box = mobile_page.locator(bubble).bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    mobile_page.touchscreen.tap(cx, cy)  # single tap -> NO menu
    mobile_page.wait_for_timeout(300)
    assert menu.count() == 0, "einfacher Tap darf im Minimalismus kein Kontextmenue oeffnen"
    # Double-tap (zwei pointerdown+click-Paare in a Tick -> deterministisch schnell genug);
    # the second pointerdown must be preventDefault so Firefox does not select the word
    mobile_page.wait_for_timeout(400)  # evtl. stale lastTap ablaufen lassen
    dbl = mobile_page.evaluate(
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
          return { secondPdPrevented: fired[1], collapsed: window.getSelection().isCollapsed };
        }""",
        bubble,
    )
    assert dbl["secondPdPrevented"] is True, "pointerdown des Doppel-Taps muss preventDefault sein (Wortauswahl unterdrueckt)"
    assert dbl["collapsed"] is True, "Doppel-Tap darf kein Wort selektieren"
    menu.wait_for(state="visible")
    assert menu.locator("button").count() >= 2, "Kontextmenue muss Kopieren und die Bubble-Aktionen enthalten"
    assert menu.locator("button svg").count() == 0, "Kontextmenue darf keine Icons enthalten (nur Text)"
    assert menu.locator('[data-testid="ctx-copy"]').count() == 1, "Menue-Eintrag fehlt: ctx-copy"
    # Tap on the bubble (outside the menu that opens at the double-tap point) closes it
    mobile_page.touchscreen.tap(box["x"] + 20, box["y"] + 6)
    mobile_page.wait_for_selector('[data-testid="bubble-context-menu"]', state="detached")

    # Double-tap on ANOTHER bubble: the open app menu closes again (exactly one open)
    other = '[data-testid="chat"] .bubble[data-role="user"]'
    mobile_page.wait_for_timeout(400)  # evtl. stale lastTap ablaufen lassen
    mobile_page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const r = el.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          for (let i = 0; i < 2; i++) {
            el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
            el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
          }
        }""",
        other,
    )
    menu.wait_for(state="visible")
    assert menu.count() == 1, "Doppel-Tap auf einer anderen Bubble: das alte Menue muss geschlossen sein (genau eines offen)"
    mobile_page.keyboard.press("Escape")
    mobile_page.wait_for_selector('[data-testid="bubble-context-menu"]', state="detached")

    # System selection menu open (active text selection): tap must not open an app menu
    mobile_page.evaluate(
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
    mobile_page.touchscreen.tap(cx, cy)
    mobile_page.wait_for_timeout(300)
    assert menu.count() == 0, "bei aktiver System-Auswahl darf ein Tap kein App-Menue oeffnen"
    mobile_page.evaluate("() => window.getSelection().removeAllRanges()")
    mobile_page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const r = el.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          for (let i = 0; i < 2; i++) {
            el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
            el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
          }
        }""",
        bubble,
    )
    menu.wait_for(state="visible")
    mobile_page.keyboard.press("Escape")
    mobile_page.wait_for_selector('[data-testid="bubble-context-menu"]', state="detached")

    # Scroll gesture (pointer moves, click lands offset) must not open a menu
    opened = mobile_page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const r = el.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
          el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: x, clientY: y + 60 }));
          return !!document.querySelector('[data-testid="bubble-context-menu"]');
        }""",
        bubble,
    )
    assert opened is False, "Scroll/Pan-Geste darf kein Kontextmenue oeffnen"

    # Long press (contextmenu) stays native: no preventDefault, no own menu
    not_prevented = mobile_page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
          el.dispatchEvent(ev);
          return !ev.defaultPrevented;
        }""",
        body_sel,
    )
    assert not_prevented, "contextmenu (Langdruck) darf nicht preventDefault sein — natives Systemmenue bleibt"
    mobile_page.wait_for_timeout(300)
    assert menu.count() == 0, "beim Langdruck darf kein eigenes Kontextmenue erscheinen"


def test_minimalism_single_tap_cycles_expansion_mode(mobile_page, base_url, llm_expect):
    """Minimalism on touch: a single tap on a bubble cycles the expand mode
    (normal -> full -> collapsed -> normal), like the expand button in
    normal mode. The double-tap opens as its own action
    only the context menu (no mode change); scroll gestures trigger neither menu nor
    mode change."""
    if llm_expect["default"] is None:
        pytest.skip("Minimalismus-Tap-Test braucht den Mock-LLM")
    api_client = _api_client(base_url)
    _login(mobile_page, base_url)

    assert mobile_page.evaluate("() => matchMedia('(hover: none) and (pointer: coarse)').matches"), "Test braucht Touch-Emulation ohne Hover"

    mobile_page.fill(T["chat_input"], "lang")
    mobile_page.click(T["send_btn"])
    mobile_page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    bubble = '[data-testid="chat"] .bubble[data-role="assistant"][data-type="message"]'

    res = api_client.put("/api/settings", json={"bubbles_minimal": True})
    assert res.status_code == 200, res.text
    mobile_page.reload()
    mobile_page.wait_for_selector(bubble, timeout=llm_expect["timeout_ms"])
    mobile_page.wait_for_function("() => document.documentElement.classList.contains('bubbles-minimal')")

    menu = mobile_page.locator('[data-testid="bubble-context-menu"]')

    def mode():
        return mobile_page.locator(bubble).evaluate("el => el.dataset.mode")

    def tap():
        # Bubble height changes per mode -> re-measure the target point each time
        box = mobile_page.locator(bubble).bounding_box()
        mobile_page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        # > double-tap window (350ms): the single tap fires, the next tap does not count as a double-tap
        mobile_page.wait_for_timeout(500)

    assert mode() == "normal"
    tap()
    assert mode() == "full", "erster Tap: normal -> full (Text ist in normal gekuerzt)"
    tap()
    assert mode() == "collapsed", "zweiter Tap: full -> collapsed"
    tap()
    assert mode() == "normal", "dritter Tap: collapsed -> normal (voller Zyklus)"
    assert menu.count() == 0, "Einfach-Taps duerfen kein Kontextmenue oeffnen"

    # Double-tap (two pointerdown+click pairs in one tick): own action — menu yes, mode change no
    mobile_page.wait_for_timeout(400)  # evtl. stale lastTap ablaufen lassen
    opened = mobile_page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const r = el.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          for (let i = 0; i < 2; i++) {
            el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
            el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
          }
          return !!document.querySelector('[data-testid="bubble-context-menu"]');
        }""",
        bubble,
    )
    assert opened is True, "Doppel-Tap muss das Kontextmenue oeffnen"
    mobile_page.wait_for_timeout(500)  # a mode change scheduled by the first tap half must not fire
    assert mode() == "normal", "Doppel-Tap darf den Expand-Modus nicht aendern"
    menu.wait_for(state="visible")
    mobile_page.keyboard.press("Escape")
    mobile_page.wait_for_selector('[data-testid="bubble-context-menu"]', state="detached")

    # Scroll gesture (pointer moves, click lands offset): neither menu nor mode change
    mobile_page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const r = el.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
          el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: x, clientY: y + 60 }));
        }""",
        bubble,
    )
    mobile_page.wait_for_timeout(500)
    assert mode() == "normal", "Scroll-Geste darf den Expand-Modus nicht aendern"
    assert menu.count() == 0, "Scroll-Geste darf kein Kontextmenue oeffnen"


def test_minimalism_dbltap_or_escape_stops_playback(mobile_speech_page, base_url, llm_expect):
    """Minimalism on touch with playback running (TTS): a single tap does NOT stop the
    playback, but cycles the expand mode. Double-tap or Esc
    stop the playback (then no context menu, no expand change)."""
    if llm_expect["default"] is None:
        pytest.skip("Minimalismus-TTS-Test braucht den Mock-LLM")
    page = mobile_speech_page
    api_client = _api_client(base_url)
    _login(page, base_url)

    assert page.evaluate("() => matchMedia('(hover: none) and (pointer: coarse)').matches"), "Test braucht Touch-Emulation ohne Hover"

    page.fill(T["chat_input"], "lang")
    page.click(T["send_btn"])
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    bubble = '[data-testid="chat"] .bubble[data-role="assistant"][data-type="message"]'
    tts_btn = f"{bubble} [data-testid=\"bubble-tts-btn\"]"

    res = api_client.put("/api/settings", json={"bubbles_minimal": True, "speech_mode": "system", "bubbles_speaker": True})
    assert res.status_code == 200, res.text
    page.reload()
    page.wait_for_selector(bubble, timeout=llm_expect["timeout_ms"])
    page.wait_for_function("() => document.documentElement.classList.contains('bubbles-minimal')")
    page.wait_for_selector(tts_btn, state="attached")  # button also exists in the hidden head

    speaking = "async () => (await import('/js/ttsDetectionService.js')).isSpeaking()"
    menu = page.locator('[data-testid="bubble-context-menu"]')

    def mode():
        return page.locator(bubble).evaluate("el => el.dataset.mode")

    def tap():
        # Bubble height changes per mode -> re-measure the target point each time
        box = page.locator(bubble).bounding_box()
        page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        # > double-tap window (350ms): the single tap fires, the next tap does not count as a double-tap
        page.wait_for_timeout(500)

    def dbltap():
        return page.evaluate(
            """(sel) => {
              const el = document.querySelector(sel);
              const r = el.getBoundingClientRect();
              const x = r.x + r.width / 2, y = r.y + r.height / 2;
              for (let i = 0; i < 2; i++) {
                el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
                el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
              }
              return !!document.querySelector('[data-testid="bubble-context-menu"]');
            }""",
            bubble,
        )

    def start_speech():
        # speaker button is in the hidden head -> click via JS
        page.evaluate(f"() => document.querySelector('{tts_btn}').click()")
        page.wait_for_function(speaking, timeout=10000)

    start_speech()
    assert mode() == "normal"

    # Single tap during playback: does NOT stop, but normal expand cycle
    tap()
    assert page.evaluate(speaking) is True, "Einfach-Tap darf die Wiedergabe nicht stoppen"
    assert mode() == "full", "Einfach-Tap feuert den normalen Expand-Zyklus"
    assert menu.count() == 0, "der Tap darf kein Kontextmenue oeffnen"

    # Double-tap during playback: stops it, opens no menu
    page.wait_for_timeout(400)  # evtl. stale lastTap ablaufen lassen
    opened = dbltap()
    page.wait_for_timeout(500)  # an expand scheduled by the first tap half must not fire
    assert opened is False, "Doppel-Tap darf waehrend der Wiedergabe kein Kontextmenue oeffnen"
    assert page.evaluate(speaking) is False, "Doppel-Tap muss die Wiedergabe stoppen"
    assert page.evaluate("() => window.__tts.cancelCalls") >= 1, "speechSynthesis.cancel() wurde gerufen"
    assert mode() == "full", "Doppel-Tap aendert nicht den Expand-Modus"

    # Esc also stops the playback
    start_speech()
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    assert page.evaluate(speaking) is False, "Escape muss die Wiedergabe stoppen"
    assert menu.count() == 0

def test_send_tap_keeps_input_focus_when_keep_keyboard_open(mobile_page, base_url, llm_expect):
    """Setting keep_keyboard_open (default on): tapping send must not close the keyboard on the smartphone -
    the focus change to the button (mousedown default) is
    suppressed, the input stays focused; the click still fires (message goes out).
    With keep_keyboard_open=false the focus moves to the button (keyboard closes)."""
    if llm_expect["default"] is None:
        pytest.skip("braucht den Mock-LLM")
    api_client = _api_client(base_url)
    _login(mobile_page, base_url)
    assert mobile_page.evaluate("() => 'ontouchstart' in window || matchMedia('(hover: none) and (pointer: coarse)').matches"), (
        "Test braucht Touch-Emulation"
    )

    active = "() => document.activeElement?.dataset.testid"

    # Default on: focus input, then tap send -> focus stays in the input
    mobile_page.locator(T["chat_input"]).click()
    assert mobile_page.evaluate(active) == "chat-input"
    mobile_page.fill(T["chat_input"], "Hallo")
    mobile_page.click(T["send_btn"])
    assert mobile_page.evaluate(active) == "chat-input", "Send-Tap darf den Input nicht blur-en (Tastatur bleibt offen)"
    # click fired despite preventDefault of the mousedown: user bubble is on its way
    mobile_page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"user\"]').length === 1",
        timeout=llm_expect["timeout_ms"],
    )

    # Setting off: after reload the focus moves to the send button (keyboard closes)
    res = api_client.put("/api/settings", json={"keep_keyboard_open": False})
    assert res.status_code == 200, res.text
    mobile_page.reload()
    mobile_page.wait_for_selector(T["chat_input"], timeout=llm_expect["timeout_ms"])
    mobile_page.locator(T["chat_input"]).click()
    assert mobile_page.evaluate(active) == "chat-input"
    mobile_page.fill(T["chat_input"], "Zweite Nachricht")
    mobile_page.click(T["send_btn"])
    assert mobile_page.evaluate(active) == "send-btn", "mit keep_keyboard_open=false darf der Send-Tap den Button fokussieren"

def test_minimalism_touch_dbltap_menu_action_delete(mobile_page, base_url, llm_expect):
    """Minimalism on touch: the double-tap opens the context menu; a menu entry
    (here delete, the menu representation of the hidden trash-button) performs the action
    - the user bubble is gone afterwards."""
    if llm_expect["default"] is None:
        pytest.skip("braucht den Mock-LLM")
    api_client = _api_client(base_url)
    res = api_client.put("/api/settings", json={"bubbles_minimal": True, "bubbles_deletable": True})
    assert res.status_code == 200, res.text
    _login(mobile_page, base_url)

    assert mobile_page.evaluate("() => matchMedia('(hover: none) and (pointer: coarse)').matches"), "Test braucht Touch-Emulation ohne Hover"

    mobile_page.fill(T["chat_input"], "Hallo")
    mobile_page.click(T["send_btn"])
    mobile_page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"assistant\"][data-type=\"message\"]').length === 1"
        " && !document.querySelector('[data-testid=\"send-btn\"]').classList.contains('abort')",
        timeout=llm_expect["timeout_ms"],
    )
    user_sel = '[data-testid="chat"] .bubble[data-role="user"]'
    assert mobile_page.locator(user_sel).count() == 1
    mobile_page.wait_for_function("() => document.documentElement.classList.contains('bubbles-minimal')")

    # Double-tap (two pointerdown+click pairs in one tick) opens the app context menu
    opened = mobile_page.evaluate(
        """(sel) => {
          const el = document.querySelector(sel);
          const r = el.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          for (let i = 0; i < 2; i++) {
            el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
            el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, clientX: x, clientY: y }));
          }
          return !!document.querySelector('[data-testid="bubble-context-menu"]');
        }""",
        user_sel,
    )
    assert opened is True, "Doppel-Tap muss das Kontextmenue oeffnen"
    menu = mobile_page.locator('[data-testid="bubble-context-menu"]')
    menu.wait_for(state="visible")

    # Menu entry delete performs the same action as the hidden toolbar button
    del_item = menu.locator('[data-testid="ctx-bubble-delete-btn"]')
    assert del_item.count() == 1, "Menue muss den Loeschen-Eintrag enthalten"
    del_item.click()
    _confirm_delete(mobile_page)
    mobile_page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=\"chat\"] .bubble[data-role=\"user\"]').length === 0",
        timeout=llm_expect["timeout_ms"],
    )
    assert mobile_page.locator(user_sel).count() == 0

