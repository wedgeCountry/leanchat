# Run the e2e user journey manually against a real LLM

The GUI test `tests/e2e/test_user_journey.py` runs by default against the
local mock LLM (`tests/e2e/mock_llm.py`) — that is the automatic run
(`npm run test:e2e` resp. `python3 -m pytest -m e2e tests/e2e`) and never
happens against a real LLM.

The same test can be run **manually, one to one identically** against a real
OpenAI-compatible LLM — switched only via environment variables, no code
change to the test:

```bash
export LEANCHAT_E2E_REAL_LLM=1                          # disables the mock LLM (opt-in, never automatic)
export LEANCHAT_E2E_LLM_BASE="https://api.openai.com/v1"  # real endpoint (required in real mode)
export LEANCHAT_E2E_API_KEY="sk-..."                       # real API key (do not commit!)
export LEANCHAT_MODEL="gpt-4o-mini"                        # optional, default from the app config

python3 -m pytest -m e2e tests/e2e -q
```

## Behavior in real-LLM mode

- `tests/e2e/conftest.py` then starts **no** mock LLM; the app gets
  `LEANCHAT_LLM_HOST`/`LEANCHAT_LLM_PORT`/`LEANCHAT_API_KEY` from the dedicated
  variables `LEANCHAT_E2E_LLM_BASE`/`LEANCHAT_E2E_API_KEY` (not from `.env`, so
  the run never accidentally starts with example values).
- Without `LEANCHAT_E2E_REAL_LLM=1` everything stays on the mock — CI and local
  default runs are unaffected.
- If `LEANCHAT_E2E_LLM_BASE` is missing despite `LEANCHAT_E2E_REAL_LLM=1`, the run
  is skipped with a clear skip message.
- Expectations (fixture `llm_expect`): with the mock the LLM answers exactly
  "Hallo Welt"; against a real LLM any non-empty answer is awaited (timeout
  120 s instead of 30 s). The file question ("What does the file say?") must be
  answered in both modes with the secret word **"Krokodil-Ledertasche"** — this
  verifies that the LLM actually read the attachment.

## Notes

- The API key lives only in the local environment/shell — do not commit it to
  `.env` (`.env` is gitignored, but keys don't belong in the repo).
- Rootless Playwright/Chromium see [rootless_install.md](rootless_install.md).
