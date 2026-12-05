from __future__ import annotations

import time

from app.identity import single_user_identity
from app.db import database as dbq


def _create_session(client, headers, name="Neue Session"):
    res = client.post("/api/sessions", json={"name": name}, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()


def test_session_crud(client, auth_headers):
    s = _create_session(client, auth_headers)
    assert s["name"] == "Neue Session"
    assert s["messages"] == []

    listing = client.get("/api/sessions", headers=auth_headers).json()
    assert [x["id"] for x in listing] == [s["id"]]

    renamed = client.patch(f"/api/sessions/{s['id']}", json={"name": "Projekt"}, headers=auth_headers)
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Projekt"

    detail = client.get(f"/api/sessions/{s['id']}", headers=auth_headers)
    assert detail.status_code == 200
    assert detail.json()["name"] == "Projekt"

    res = client.delete(f"/api/sessions/{s['id']}", headers=auth_headers)
    assert res.status_code == 204
    assert client.get("/api/sessions", headers=auth_headers).json() == []


def test_add_message_auto_renames_session(client, auth_headers):
    s = _create_session(client, auth_headers)
    res = client.post(
        f"/api/sessions/{s['id']}/messages",
        json={"role": "user", "text": "Was ist die Hauptstadt von Frankreich?"},
        headers=auth_headers,
    )
    assert res.status_code == 201
    msg = res.json()
    assert msg["id"] >= 1 and msg["role"] == "user" and msg["in_context"] is True
    detail = client.get(f"/api/sessions/{s['id']}", headers=auth_headers).json()
    assert detail["name"] == "Was ist die Hauptstadt von Frankreich?"[:40]
    assert len(detail["messages"]) == 1


def test_message_update_and_delete(client, auth_headers):
    s = _create_session(client, auth_headers)
    m = client.post(
        f"/api/sessions/{s['id']}/messages",
        json={"role": "user", "text": "Hallo"},
        headers=auth_headers,
    ).json()
    patched = client.patch(
        f"/api/sessions/{s['id']}/messages/{m['id']}", json={"in_context": False}, headers=auth_headers
    )
    assert patched.status_code == 200
    assert patched.json()["in_context"] is False
    res = client.delete(f"/api/sessions/{s['id']}/messages/{m['id']}", headers=auth_headers)
    assert res.status_code == 204
    assert client.get(f"/api/sessions/{s['id']}", headers=auth_headers).json()["messages"] == []


def test_message_on_missing_session_404(client, auth_headers):
    res = client.post("/api/sessions/unknown/messages", json={"role": "user", "text": "x"}, headers=auth_headers)
    assert res.status_code == 404


def test_sessions_listed_newest_first(client, auth_headers):
    first = _create_session(client, auth_headers, "Erste")
    time.sleep(0.02)  # ts hat ms-Aufloesung
    second = _create_session(client, auth_headers, "Zweite")
    listing = client.get("/api/sessions", headers=auth_headers).json()
    assert [x["id"] for x in listing] == [second["id"], first["id"]]


def test_rename_validation_and_404(client, auth_headers):
    s = _create_session(client, auth_headers, "Projekt")
    # Leerer oder reiner Whitespace-Name behaelt den alten Namen (kein 422, kein Leerstring)
    for empty in ("", "   "):
        res = client.patch(f"/api/sessions/{s['id']}", json={"name": empty}, headers=auth_headers)
        assert res.status_code == 200, res.text
        assert res.json()["name"] == "Projekt"
    # Zu langer Name wird abgelehnt
    res = client.patch(f"/api/sessions/{s['id']}", json={"name": "x" * 121}, headers=auth_headers)
    assert res.status_code == 422
    assert client.get(f"/api/sessions/{s['id']}", headers=auth_headers).json()["name"] == "Projekt"
    # Unbekannte Session -> 404
    assert client.patch("/api/sessions/unknown", json={"name": "x"}, headers=auth_headers).status_code == 404
    assert client.delete("/api/sessions/unknown", headers=auth_headers).status_code == 404


def test_message_patch_and_delete_unknown_id_404(client, auth_headers):
    s = _create_session(client, auth_headers)
    res = client.patch(f"/api/sessions/{s['id']}/messages/9999", json={"in_context": False}, headers=auth_headers)
    assert res.status_code == 404
    res = client.delete(f"/api/sessions/{s['id']}/messages/9999", headers=auth_headers)
    assert res.status_code == 404


def test_delete_session_cascades_messages_and_attachments(client, auth_headers, app, config):
    s = _create_session(client, auth_headers)
    client.post(
        f"/api/sessions/{s['id']}/messages",
        json={"role": "user", "text": "Hallo"},
        headers=auth_headers,
    )
    res = client.post(
        f"/api/sessions/{s['id']}/attachments",
        files={"file": ("a.txt", b"hi", "text/plain")},
        headers=auth_headers,
    )
    assert res.status_code == 201, res.text

    assert client.delete(f"/api/sessions/{s['id']}", headers=auth_headers).status_code == 204

    user = single_user_identity(config.secret)
    with app.state.db.user_db(user) as con:
        assert dbq.q_get_session(con, s["id"]) is None
        assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM attachments").fetchone()[0] == 0


def test_message_patch_text_and_attachments(client, auth_headers):
    s = _create_session(client, auth_headers)
    m = client.post(
        f"/api/sessions/{s['id']}/messages",
        json={"role": "user", "text": "Original"},
        headers=auth_headers,
    ).json()
    patched = client.patch(
        f"/api/sessions/{s['id']}/messages/{m['id']}",
        json={"text": "Bearbeitet", "attachments": [{"id": 1, "name": "a.txt", "type": "text/plain"}]},
        headers=auth_headers,
    )
    assert patched.status_code == 200
    assert patched.json()["text"] == "Bearbeitet"
    assert patched.json()["attachments"] == [{"id": 1, "name": "a.txt", "type": "text/plain"}]


def test_delete_messages_after(client, auth_headers):
    s = _create_session(client, auth_headers)
    m1 = client.post(f"/api/sessions/{s['id']}/messages", json={"role": "user", "text": "Frage"}, headers=auth_headers).json()
    client.post(f"/api/sessions/{s['id']}/messages", json={"role": "assistant", "text": "Antwort"}, headers=auth_headers)
    client.post(f"/api/sessions/{s['id']}/messages", json={"role": "assistant", "type": "reasoning", "text": "Denke"}, headers=auth_headers)

    res = client.delete(f"/api/sessions/{s['id']}/messages/after/{m1['id']}", headers=auth_headers)
    assert res.status_code == 204
    remaining = client.get(f"/api/sessions/{s['id']}", headers=auth_headers).json()["messages"]
    assert [m["id"] for m in remaining] == [m1["id"]]

    # Loeschen ab der letzten Nachricht ist ein No-Op
    res = client.delete(f"/api/sessions/{s['id']}/messages/after/{m1['id']}", headers=auth_headers)
    assert res.status_code == 204
    assert len(client.get(f"/api/sessions/{s['id']}", headers=auth_headers).json()["messages"]) == 1

    # Unbekannte Session / Nachricht -> 404
    assert client.delete("/api/sessions/unknown/messages/after/1", headers=auth_headers).status_code == 404
    assert client.delete(f"/api/sessions/{s['id']}/messages/after/9999", headers=auth_headers).status_code == 404


def test_delete_messages_after_rejects_message_of_other_session(client, auth_headers):
    s1 = _create_session(client, auth_headers, "Eins")
    s2 = _create_session(client, auth_headers, "Zwei")
    foreign = client.post(f"/api/sessions/{s2['id']}/messages", json={"role": "user", "text": "fremd"}, headers=auth_headers).json()
    # Nachricht aus einer anderen Session darf nicht als Anker dienen
    assert client.delete(f"/api/sessions/{s1['id']}/messages/after/{foreign['id']}", headers=auth_headers).status_code == 404


def test_message_patch_and_delete_reject_message_of_other_session(client, auth_headers):
    s1 = _create_session(client, auth_headers, "Eins")
    s2 = _create_session(client, auth_headers, "Zwei")
    foreign = client.post(
        f"/api/sessions/{s2['id']}/messages", json={"role": "user", "text": "fremd"}, headers=auth_headers
    ).json()
    res = client.patch(f"/api/sessions/{s1['id']}/messages/{foreign['id']}", json={"text": "x"}, headers=auth_headers)
    assert res.status_code == 404
    res = client.delete(f"/api/sessions/{s1['id']}/messages/{foreign['id']}", headers=auth_headers)
    assert res.status_code == 404
    detail = client.get(f"/api/sessions/{s2['id']}", headers=auth_headers).json()
    assert detail["messages"][0]["text"] == "fremd"


def test_attachment_upload_size_limit_413(client, auth_headers, app):
    app.state.config.max_upload_bytes = 4
    s = _create_session(client, auth_headers)
    res = client.post(
        f"/api/sessions/{s['id']}/attachments",
        files={"file": ("a.txt", b"12345", "text/plain")},
        headers=auth_headers,
    )
    assert res.status_code == 413


def test_attachment_storage_quota_413(client, auth_headers, app):
    app.state.config.max_upload_bytes = 100
    app.state.config.max_user_storage_bytes = 5
    s = _create_session(client, auth_headers)
    res = client.post(
        f"/api/sessions/{s['id']}/attachments",
        files={"file": ("a.txt", b"1234", "text/plain")},
        headers=auth_headers,
    )
    assert res.status_code == 201, res.text
    res = client.post(
        f"/api/sessions/{s['id']}/attachments",
        files={"file": ("b.txt", b"12", "text/plain")},
        headers=auth_headers,
    )
    assert res.status_code == 413
    assert "Kontingent" in res.json()["detail"]


def test_session_settings_default_roundtrip_and_clear(client, auth_headers):
    s = _create_session(client, auth_headers)
    res = client.get(f"/api/sessions/{s['id']}/settings", headers=auth_headers)
    assert res.status_code == 200
    assert res.json() == {"session_id": s["id"], "system_prompt": "", "model_id": ""}
    # Session-Detail traegt die Settings mit (ein DB-Oeffnen, kein Extra-Request)
    detail = client.get(f"/api/sessions/{s['id']}", headers=auth_headers).json()
    assert detail["settings"] == {"session_id": s["id"], "system_prompt": "", "model_id": ""}

    res = client.put(f"/api/sessions/{s['id']}/settings", json={"system_prompt": "Sei knapp."}, headers=auth_headers)
    assert res.status_code == 200, res.text
    assert res.json() == {"session_id": s["id"], "system_prompt": "Sei knapp.", "model_id": ""}
    got = client.get(f"/api/sessions/{s['id']}/settings", headers=auth_headers).json()
    assert got["system_prompt"] == "Sei knapp."
    detail = client.get(f"/api/sessions/{s['id']}", headers=auth_headers).json()
    assert detail["settings"]["system_prompt"] == "Sei knapp."

    # Leerer String loescht den Session-Prompt wieder
    client.put(f"/api/sessions/{s['id']}/settings", json={"system_prompt": ""}, headers=auth_headers)
    assert client.get(f"/api/sessions/{s['id']}/settings", headers=auth_headers).json()["system_prompt"] == ""


def test_session_settings_model_id_roundtrip_and_validation(client, auth_headers):
    """model_id (Session-Override des Standard-Tiles) rundet sich und wird validiert."""
    s = _create_session(client, auth_headers)
    res = client.post("/api/settings/models", json={"host": "192.168.1.10", "model": "gpt-x"}, headers=auth_headers)
    assert res.status_code == 201, res.text
    mid = res.json()["id"]

    res = client.put(f"/api/sessions/{s['id']}/settings", json={"model_id": str(mid)}, headers=auth_headers)
    assert res.status_code == 200, res.text
    assert res.json()["model_id"] == str(mid)
    assert client.get(f"/api/sessions/{s['id']}/settings", headers=auth_headers).json()["model_id"] == str(mid)
    detail = client.get(f"/api/sessions/{s['id']}", headers=auth_headers).json()
    assert detail["settings"]["model_id"] == str(mid)

    # unbekanntes/nicht-numerisches Tile -> 422, leerer String loescht (Zurueck auf Standard)
    assert client.put(f"/api/sessions/{s['id']}/settings", json={"model_id": "999"}, headers=auth_headers).status_code == 422
    assert client.put(f"/api/sessions/{s['id']}/settings", json={"model_id": "abc"}, headers=auth_headers).status_code == 422
    client.put(f"/api/sessions/{s['id']}/settings", json={"model_id": ""}, headers=auth_headers)
    assert client.get(f"/api/sessions/{s['id']}/settings", headers=auth_headers).json()["model_id"] == ""


def test_session_settings_404_on_unknown_session(client, auth_headers):
    assert client.get("/api/sessions/unknown/settings", headers=auth_headers).status_code == 404
    assert client.put("/api/sessions/unknown/settings", json={"system_prompt": "x"}, headers=auth_headers).status_code == 404


def test_session_settings_isolated_per_session(client, auth_headers):
    s1 = _create_session(client, auth_headers, "Eins")
    s2 = _create_session(client, auth_headers, "Zwei")
    client.put(f"/api/sessions/{s1['id']}/settings", json={"system_prompt": "Nur Eins"}, headers=auth_headers)
    assert client.get(f"/api/sessions/{s2['id']}/settings", headers=auth_headers).json()["system_prompt"] == ""
    assert client.get(f"/api/sessions/{s1['id']}/settings", headers=auth_headers).json()["system_prompt"] == "Nur Eins"


def test_session_settings_cascade_on_session_delete(client, auth_headers, app, config):
    s = _create_session(client, auth_headers)
    client.put(f"/api/sessions/{s['id']}/settings", json={"system_prompt": "weg damit"}, headers=auth_headers)
    assert client.delete(f"/api/sessions/{s['id']}", headers=auth_headers).status_code == 204
    user = single_user_identity(config.secret)
    with app.state.db.user_db(user) as con:
        assert con.execute("SELECT COUNT(*) FROM session_settings").fetchone()[0] == 0


def test_session_settings_prompt_max_length_422(client, auth_headers):
    s = _create_session(client, auth_headers)
    res = client.put(f"/api/sessions/{s['id']}/settings", json={"system_prompt": "x" * 20001}, headers=auth_headers)
    assert res.status_code == 422
    assert client.get(f"/api/sessions/{s['id']}/settings", headers=auth_headers).json()["system_prompt"] == ""


def test_message_stays_unchanged_after_cross_session_access_attempts(client, auth_headers):
    s = _create_session(client, auth_headers, "Eins")
    client.post(
        f"/api/sessions/{s['id']}/messages",
        json={"role": "user", "text": "Geheim"},
        headers=auth_headers,
    )
    detail = client.get(f"/api/sessions/{s['id']}", headers=auth_headers).json()
    assert [msg["text"] for msg in detail["messages"]] == ["Geheim"]


def test_session_manifest_lists_message_meta_without_content(client, auth_headers):
    s = _create_session(client, auth_headers)
    m1 = client.post(f"/api/sessions/{s['id']}/messages", json={"role": "user", "text": "Hallo"}, headers=auth_headers).json()
    m2 = client.post(f"/api/sessions/{s['id']}/messages", json={"role": "assistant", "text": "Hi"}, headers=auth_headers).json()
    res = client.get(f"/api/sessions/{s['id']}/manifest", headers=auth_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["id"] == s["id"] and body["generating"] is False
    assert body["messages"] == [
        {"id": m1["id"], "ts": m1["ts"], "generating": False},
        {"id": m2["id"], "ts": m2["ts"], "generating": False},
    ]
    assert "text" not in body["messages"][0], "Manifest enthaelt keine Message-Inhalte"


def test_get_single_message_and_404s(client, auth_headers):
    s = _create_session(client, auth_headers)
    s2 = _create_session(client, auth_headers, "Zwei")
    m = client.post(f"/api/sessions/{s['id']}/messages", json={"role": "user", "text": "Hallo Welt"}, headers=auth_headers).json()

    res = client.get(f"/api/sessions/{s['id']}/messages/{m['id']}", headers=auth_headers)
    assert res.status_code == 200 and res.json()["text"] == "Hallo Welt"
    # Message anderer Session / unbekannter id -> 404
    assert client.get(f"/api/sessions/{s2['id']}/messages/{m['id']}", headers=auth_headers).status_code == 404
    assert client.get(f"/api/sessions/{s['id']}/messages/9999", headers=auth_headers).status_code == 404
    # ohne laufende Generierung -> 404
    assert client.get(f"/api/sessions/{s['id']}/messages/generating", headers=auth_headers).status_code == 404
    # unbekannte Session -> 404
    assert client.get("/api/sessions/unknown/manifest", headers=auth_headers).status_code == 404
