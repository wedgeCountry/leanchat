"""Unit tests for server-side request filtering (app/services/llm.py).

The LLM response stream is deliberately not filtered: display settings
(``show_reasoning``/``show_tool_output``) act client-side (visibility.js),
so that reasoning/tool calls/tool results are persisted in the
per-user DB despite deselected display (regression: see tests/test_chat_api.py).
"""

from __future__ import annotations

from app.services.llm import filter_request_messages


def test_filter_request_messages_keeps_system_when_enabled():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    assert filter_request_messages(msgs, True) == msgs


def test_filter_request_messages_strips_system_when_disabled():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    assert filter_request_messages(msgs, False) == [{"role": "user", "content": "u"}]


def test_filter_request_messages_does_not_mutate_input():
    msgs = [{"role": "system", "content": "s"}]
    filter_request_messages(msgs, False)
    assert msgs == [{"role": "system", "content": "s"}]
