# LeanChat

Ein schlanker Chat für OpenAI-kompatible LLM-Endpunkte — mit FastAPI-Backend und verschlüsselter SQLite-Speicherung. Single-User, ohne Login.

Eine minimalistische Alternative zu OpenWebUI: nur die Features, die du wirklich brauchst, ein elegantes Hell/Dunkel-Theme, und sonst nichts.

## Features

- **Sessions** mit Live-Streaming, Abbrechen sowie Bearbeiten & erneut senden
- **Mehrere LLM-Modelle** — Endpunkte einmal einrichten, pro Session wählen, Verbindung testen
- **Anhänge & Sprache** — Datei-Upload, Kamera, Spracheingabe und Vorlesen
- **Einstellungen pro Session** — System-Prompt und Modell individuell überschreiben
- **Hell/Dunkel-Theme**, mobil-freundlich, einbettbar per `?embed=1`
- **Verschlüsselt at rest** — eine verschlüsselte Datenbankdatei, kein Login nötig

## Quick Start

```bash
pip install -e ".[dev]"
python -m app    # legt beim ersten Start automatisch eine .env aus env-example an
```

Dann `http://127.0.0.1:8000` im Browser öffnen, `.env` anpassen (z. B. `LEANCHAT_API_KEY`) und loschatten — kein Login nötig.

## Konfiguration

Alle Einstellungen liegen in der **`.env`** (wird beim ersten Start aus [`env-example`](env-example) erzeugt; echte Umgebungsvariablen haben Vorrang):

- `LEANCHAT_LLM_HOST` / `LEANCHAT_LLM_PORT` / `LEANCHAT_MODEL` / `LEANCHAT_API_KEY` — dein LLM-Endpunkt
- `LEANCHAT_DATA_DIR` / `LEANCHAT_SECRET` / `LEANCHAT_HOST` / `LEANCHAT_PORT` — Server & Speicher

Alle Optionen inklusive Upload- und Request-Limits siehe [`env-example`](env-example).

> **Hinweis:** Es gibt keinen Login — wer den Server erreicht, kann die App nutzen. Nur auf Loopback oder in vertrauenswürdigen Netzwerken betreiben.

## Dokumentation

- [SPEC.md](SPEC.md) — fachliche Spezifikation
- [docs/features.md](docs/features.md) — detaillierte Feature-Dokumentation
- [docs/architecture.md](docs/architecture.md) — Architektur, Speicherlayout, Sicherheitsdetails
- [docs/](docs/) — e2e-Tests (auch gegen ein echtes LLM)
- [AGENTS.md](AGENTS.md) — Entwicklung, Tests & Contributor-Guidelines

## Lizenz

MIT
