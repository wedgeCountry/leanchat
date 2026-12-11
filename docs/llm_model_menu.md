# LLM-Modell-Menü: Aufbau, Datenstruktur und DB-Modell

Dokumentation des LLM-Modell-Konfigurationsmenüs (die „Tiles“ in den LLM-Einstellungen)
aus dem Projekt `leanchat` / `chat`. Die Struktur ist in beiden Projekten identisch (Parität).

---

## 1. Menüaufbau (UI-Reihenfolge)

Modal `modelOverlay` (`app/static/partials/model-overlay.html`):

| # | Element | ID / data-testid | Typ |
|---|---------|------------------|-----|
| 1 | **Modell** | `modelModel` / `field-model-model` | Text-Input, z. B. `gpt-4o-mini` |
| 2 | **Anbieter (optional)** | `modelProvider` / `field-model-provider` | Text-Input, z. B. „Ollama lokal“ |
| 3 | **LLM IP/Host** | `modelHost` / `field-model-host` | Text-Input, z. B. `192.168.1.10` |
| 4 | **Port** | `modelPort` / `field-model-port` | Number-Input, 1–65535, z. B. `8000` |
| 5 | **API-Schlüssel** | `modelKey` / `field-model-key` | Password-Input; serverseitig gespeichert, write-only (leerer String = unverändert), wird nie per API ausgeliefert |
| 6 | **Base-URL (berechnet)** | `modelBase` / `field-model-base` | Readonly-Input, wird aus Host/Port/Base berechnet, z. B. `https://api.example.com/v1/chat/completions` |
| 7 | **Verbindung testen** + Ergebnis | `modelTestConn` / `modelConnStatus` (`model-conn-test-row`) | Button + Status-Anzeige |
| 8 | **Löschen** (nur bei bestehendem Tile, `hidden` beim Neu-Anlegen) | `modelDelete` / `model-delete` | Button (danger) |
| 9 | **Abbrechen** | `modelCancel` / `model-cancel` | Button |
| 10 | **Speichern** | `modelSave` / `model-save` | Button (primary) |

Die JS-Logik (`app/static/js/models.js`) adressiert alle Elemente per ID –
die Reihenfolge im HTML ist rein darstellungsbedingt und hat keine funktionale Auswirkung.

---

## 2. Datenstruktur (Domain / API)

### Domain-Modell `LlmModel` (`app/domain.py`)

```python
class LlmModel(BaseModel):
    """Ein LLM-Modell-Tile: Verbindungsdaten fuer einen Provider/Modell-Setup.

    ``api_key`` ist ein Secret und darf nie in eine API-Antwort (LlmModelOut) gelangen.
    """
    id: int
    provider: str = ""
    host: str = ""
    port: str = ""
    base: str = ""
    api_key: str = ""
    model: str = ""
```

### DB-Zeilenformat `LlmModelRow` (`app/types.py`)

```python
class LlmModelRow(TypedDict):
    id: int
    provider: str
    host: str
    port: str
    base: str
    api_key: str
    model: str
```

### API-Schicht

- **Router:** `app/routers/models.py`, Prefix `/api/settings/models`
  - `GET /api/settings/models` → `list[LlmModelOut]`
  - `POST /api/settings/models` → erstellt ein Tile (201)
  - `PUT /api/settings/models/{id}` → aktualisiert Felder; `api_key` ist write-only
  - `DELETE /api/settings/models/{id}`
  - `POST /api/settings/models/test` → Verbindungstest
- **Ausgabe `LlmModelOut`:** alle Felder **außer** `api_key`
- **Eingabe `LlmModelIn`:** `provider, host, port, base, api_key, model` (alle optional)
- **Felder, die per PUT löschbar sind:** alle außer `api_key`

### Ableitung der effektiven Verbindung

- `default_model_id` in den User-Settings zeigt auf ein Tile (String-Referenz, `app/models.py`, `app/services/settings.py`).
- `resolve_llm_connection(session_settings, user_settings, llm_models, config)`
  in `app/routers/chat.py` baut daraus die effektive Verbindung:

```python
class LlmConnection(BaseModel):
    base_url: str   # berechnet aus host/port/base
    api_key: str
    model: str
```

- Pro Chat-Request lädt `ChatContext.llm_models: list[LlmModel]` alle Tiles des Users
  (`app/domain.py`).

---

## 3. DB-Modell (SQLite)

Schema `app/db/schema.sql`:

```sql
-- LLM-Modelle (Tiles in den LLM-Einstellungen): Verbindungsdaten pro
-- Provider/Modell-Setup; api_key ist ein Secret und wird nie per API ausgeliefert
CREATE TABLE IF NOT EXISTS llm_models (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL DEFAULT '',
    host     TEXT NOT NULL DEFAULT '',
    port     TEXT NOT NULL DEFAULT '',
    base     TEXT NOT NULL DEFAULT '',
    api_key  TEXT NOT NULL DEFAULT '',
    model    TEXT NOT NULL DEFAULT ''
);
```

### Zugriffsschicht (`app/db/database.py`)

| Funktion | Zweck |
|----------|-------|
| `q_list_llm_models(con)` | `SELECT * FROM llm_models ORDER BY id ASC` |
| `q_get_llm_model(con, model_id)` | einzelnes Tile per `id` |
| `q_insert_llm_model(con, values)` | neues Tile anlegen |
| `q_update_llm_model(con, model_id, values)` | Felder aktualisieren |
| `q_delete_llm_model(con, model_id)` | Tile löschen |

### Store-Abstraktion (`app/services/store.py`)

- `list_llm_models(user)`, `get_llm_model(user, id)`, `create_llm_model(user, values)`,
  `update_llm_model(...)`, `delete_llm_model(...)`
- Beim Löschen des aktiven Tiles (`default_model_id`) wird ein verbleibendes Tile
  als neuer Default übernommen.
- In-Memory-Implementierung: `app/services/memory_store.py`
  (`_llm_models: dict[uid, dict[model_id, LlmModel]]`)

---

## 4. Merkpunkte für die Übernahme in ein anderes Projekt

1. Pro Tile ein Datensatz mit den 6 Feldern `provider, host, port, base, api_key, model` (+ auto-inkrement `id`).
2. `api_key` ist ein Secret: nie in API-Antworten, write-only beim Schreiben (leer = unverändert), nie loggen.
3. `base_url` wird serverseitig aus `host`/`port`/`base` berechnet und im UI nur readonly angezeigt.
4. Das gewählte Tile wird per `default_model_id` referenziert und pro Request zu einer
   effektiven `LlmConnection` aufgelöst.
5. Feldreihenfolge im Menü: Modell → Anbieter → Host → Port → API-Schlüssel → Base-URL → Test → Aktionen.
