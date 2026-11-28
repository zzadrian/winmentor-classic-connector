# Contributing

Thank you for your interest in improving `winmentor-classic-connector`.

## Development setup

```bash
uv sync --locked --extra dev --no-install-project
uv pip install --offline --no-deps --no-build-isolation -e .
uv run --no-sync pytest
uv run --no-sync ruff check .
```

## Guidelines

- **Never commit real company data:** No real fiscal codes (CUI), partner names, invoice series/numbers, WinMENTOR `.DB` files, or TH Junior binaries/DLLs. Use clearly synthetic values (`RO10000001`, `TESTDEV`, `DEMO26`).
- **Keep Paradox access strictly read-only:** Pull requests that write to, lock, rename, or reindex Paradox/BDE files will not be accepted. All writes must go through `DocImpServer` COM.
- **No blind retries on writes:** Any ambiguous COM state must remain `unknown` and quarantine the queue until verified.
- **Test coverage:** Add unit tests (and mock/Paradox synthetic fixtures where applicable) for every protocol or parser change.
