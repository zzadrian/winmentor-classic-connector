# Changelog

All notable changes to `winmentor-classic-connector` are documented in this file.

## [0.1.19] - 2026-11-28

### Initial Public Open-Source Release (MIT)

- **Protocol v1 (outbound-only HTTPS):** Polling client with per-integration bearer tokens, strict TLS verification, and local company/month/operation allowlists.
- **Durable SQLite journal:** Technical & business idempotency keys, NIR number reservation, explicit `queued` → `running` → `succeeded | failed | needs_review | unknown` state machine, and automatic queue quarantine on ambiguous errors.
- **Isolated STA COM worker (Windows):** 32-bit `DocImpServer` local COM activation via `-Embedding` with SHA-256 executable pinning, safe handling of `Runtime error 217` (including Session 0 `S4U`), fresh-process readback confirmation with bounded retry, and Windows DPAPI + NTFS ACL protection.
- **Supported operations:** `catalogs.read`, `catalogs.article.create`, `stock.read`, `suppliers.balance.read`, `customers.balance.read`, `customers.statement.read`, `incoming.read`, `incoming.delivery.import` (including guarded revisions/annulments), `incoming.invoice.import` (SPV 380/381 + `LOG1` re-entered delivery-note guard), and `timesheet.export` (BIFF8 XLS 44 columns).
- **Read-only Paradox reader (`paradox.py`):** Double-SHA-256 snapshot reader for per-account partner balances (`SoldPart`), open obligations (`ObligPI`/`ObligF`), nomenclature (`NART`), and partner analytical statements (`Fișa partenerului`).
- **Mock mode & test suite:** 283 automated tests runnable on Linux, macOS, and Windows without a WinMENTOR installation.
