# winmentor-classic-connector

**Outbound-only Python connector for WinMENTOR Classic (`DocImpServer` COM + read-only Paradox tables)**, built by [azai.ro](https://azai.ro/integrari/winmentor-api).

It bridges modern cloud/internal systems (ERPs, CRMs, e-commerce backends, WMS, ANAF SPV workflows) with **WinMENTOR Classic** running on Windows—**without exposing COM/DCOM to the internet**, **without writing directly to Paradox/BDE files**, and **without silent duplicate imports**.

> **Disclaimer:** Independent open-source project maintained by [azai (Terra Cycle SRL)](https://azai.ro). Not affiliated with or endorsed by TH Junior / WinMENTOR. Contains **no** TH Junior binaries, DLLs, licenses, or manuals. Running against a real database requires a valid **WinMENTOR Classic Extins** and **DocImpServer** license from TH Junior.

---

## Why this exists

Integrating with **WinMENTOR Classic** via `DocImpServer` looks simple in brochures, until you hit production realities:

1. **DocImpServer flushes imports on process shutdown** — killing a hung process loses a document even if the same COM session just read it back.
2. **Runtime Error 217 (`EInvalidPointer`) on shutdown** — `DocImpServer` (BDE `26.071`) pops a modal Error 217 dialog after imports; in Session 0 (`S4U` scheduled tasks) that dialog is invisible and freezes the worker unless handled safely after COM confirms the result.
3. **Silent COM pitfalls** — `TipDocument=AVIZ INTRARE` fails with error `112` (requires `FACTURA INTRARE` + `TipDocImpus=3`), `Moneda=Euro` passes validation silently and imports in RON at rate `1`, overwriting an invoiced delivery note corrupts the linked invoice, and `GetSolduriFurn` / `GetIntrari` omit supplier invoices linked to delivery notes (`TipDocImpus=9`).
4. **Never retry blindly** — COM crashes/timeouts can leave an import applied on disk; blind auto-retry creates duplicate stock and ledger entries.

Read the full empirical field guide:
- [docs/docimp-quirks.md](docs/docimp-quirks.md) (English quick reference)
- [docs/compatibilitate-docimp.md](docs/compatibilitate-docimp.md) & [docs/probe-extinse.md](docs/probe-extinse.md) (Romanian lab logs)
- [Full guide & architecture on azai.ro](https://azai.ro/integrari/winmentor-api)

---

## Architecture

```text
  Your ERP / CRM / SPV Backend (HTTPS)
                 ▲
                 │ Outbound HTTPS polling only (zero open ports on Windows)
                 │ Per-integration bearer token + TLS verification
  ┌──────────────┴──────────────────────────────────────────────────┐
  │ Windows Host (least-privilege account, DPAPI + NTFS ACLs)       │
  │                                                                 │
  │  winmentor-connector serve / work-once                          │
  │   ├── Durable SQLite Journal (idempotency keys, NIR reserve,    │
  │   │   queued → running → succeeded | failed | needs_review |    │
  │   │   unknown + automatic queue quarantine)                     │
  │   ├── Isolated STA COM Worker subprocess                        │
  │   │    └── SHA-256 pinned DocImpServer.exe (-Embedding, 32-bit) │
  │   └── Read-Only Paradox Snapshot Reader (double SHA-256 read)   │
  │        └── SoldPart / ObligPI / ObligF / NPART / INTRARI / LOG1 │
  └─────────────────────────────────────────────────────────────────┘
```

- **Zero DCOM over the network:** All connections originate from Windows.
- **WinMENTOR stays open for operators:** Tested with WinMENTOR Classic open concurrently during reads and imports.
- **Strictly read-only Paradox reader (`paradox.py`):** Used exclusively for data `DocImpServer` omits (per-account partner balances, open payables/receivables schedules, partner analytical statements, pre-write safety checks). Files are opened read-only with default Windows sharing and verified via two consecutive SHA-256 reads; index and lock files are never touched.

---

## Supported operations (Protocol v1)

| Operation | Channel | Notes |
| --- | --- | --- |
| `catalogs.read` | COM + read-only Paradox | Partners, items, warehouses, currencies (`offset`/`limit`, `fiscal_codes` filter) |
| `catalogs.article.create` | COM (`AddProduct`) + Paradox verify | Creates new articles only; refuses duplicates or invalid accounts/units pre-write |
| `stock.read` | COM (`GetStocArticoleExt4`, `GetStocuriPeGestiuni`) | Lot quantities, prices, and stock accounting accounts |
| `suppliers.balance.read` | COM (`GetSolduriFurn`) + optional Paradox | Optional `accounts: true` adds per-account `SoldPart` and open `Obligatii` (including `TipDocImpus=9`) |
| `customers.balance.read` | COM (`GetSolduri`) + optional Paradox | Optional `accounts: true` adds per-account `SoldPart` |
| `customers.statement.read` | Read-only Paradox | Rebuilds WinMENTOR's analytical partner statement (`Fișa partenerului`), lei / currency / lei-equivalent with revaluations |
| `incoming.read` | COM (`GetIntrari`) | Incoming documents for a period |
| `incoming.delivery.import` | COM (`TipDocImpus=3`, `Operatie=A`) | Delivery notes (`Aviz intrare`) + NIR, revisions/annulments with pre-write invoice & edit guards, fresh-process readback |
| `incoming.invoice.import` | COM (`TipDocImpus=1` / `9`) | Supplier / SPV invoices (380/381, reverse charge, optional delivery-note link with re-entered-notice `LOG1` guard) |
| `timesheet.export` | Local BIFF8 XLS (`xlwt`) | 44-column XLS export for manual WinMENTOR import (honest warning: `zile active` & payroll remain manual) |

Intentionally blocked by default (non-idempotent or incomplete accounting notes in COM tests): `receipt.import`, `payment.import`, `remat.import`.

---

## 60-second Quickstart (Mock Mode — Linux, macOS, or Windows)

No WinMENTOR installation is required to run tests or explore the protocol, SQLite idempotency journal, and BIFF8 XLS export (CI runs on Ubuntu and Windows; mock mode also works on macOS). The Python package and CLI binary are named `winmentor-connector`:

```bash
git clone https://github.com/zzadrian/winmentor-classic-connector.git
cd winmentor-classic-connector

# Install with uv (recommended) or pip
uv sync --locked --extra dev --no-install-project
uv pip install --offline --no-deps --no-build-isolation -e .

# Run the full test suite (283 tests) and linter
uv run --no-sync pytest
uv run --no-sync ruff check .
```

Try submitting an example incoming delivery note and exporting a timesheet in mock mode:

```bash
# 1. Create a temporary mock config (works on Linux, macOS, and Windows PowerShell/Git Bash)
uv run --no-sync python -c "import json, pathlib, tempfile; root = pathlib.Path(tempfile.mkdtemp(prefix='wm-demo-')); cfg = json.loads(pathlib.Path('examples/config.mock.json').read_text()); cfg['state_dir'] = str(root / 'state'); out = root / 'mock.json'; out.write_text(json.dumps(cfg, indent=2)); print(out)"

# 2. Replace <CONFIG_PATH> with the path printed above, then initialize and run:
uv run --no-sync winmentor-connector --config <CONFIG_PATH> check-config
uv run --no-sync winmentor-connector --config <CONFIG_PATH> init

# 3. Submit an example delivery note and a BIFF8 XLS timesheet export, then execute both:
uv run --no-sync winmentor-connector --config <CONFIG_PATH> submit --integration erp-demo examples/incoming-delivery.json
uv run --no-sync winmentor-connector --config <CONFIG_PATH> submit --integration erp-demo examples/timesheet.json
uv run --no-sync winmentor-connector --config <CONFIG_PATH> work-once
uv run --no-sync winmentor-connector --config <CONFIG_PATH> work-once
uv run --no-sync winmentor-connector --config <CONFIG_PATH> status
```

For real Windows deployment (`DocImpServer` SHA-256 pinning, DPAPI secrets, Session 0 `S4U` scheduled task, BDE `NET DIR`, DCOM Event 10016 AppID setup), see [docs/operare.md](docs/operare.md).

---

## Documentation

- [docs/docimp-quirks.md](docs/docimp-quirks.md) — Concise English cheat sheet of verified `DocImpServer` COM quirks & traps
- [docs/protocol-v1.md](docs/protocol-v1.md) — Full JSON request/response protocol v1, states, and revision rules (RO)
- [docs/arhitectura-si-securitate.md](docs/arhitectura-si-securitate.md) — Architecture, threat model, and DPAPI/ACL design (RO)
- [docs/compatibilitate-docimp.md](docs/compatibilitate-docimp.md) — Core `DocImpServer` COM compatibility matrix (RO)
- [docs/probe-extinse.md](docs/probe-extinse.md) — Extended lab tests: linked invoices, treasury, orders, transfers, consumptions (RO)
- [docs/operare.md](docs/operare.md) — Windows installation, Session 0, reconciliation, and recovery runbook (RO)
- [docs/decizie-runtime.md](docs/decizie-runtime.md) — Why Python + `pywin32` + isolated STA subprocesses (RO)

---

## Need a production WinMENTOR Classic integration?

This repository provides the open-source local connector and protocol. If you need help mapping your accounting accounts, integrating an ERP/CRM/store/SPV pipeline, configuring DCOM & Session 0 on Windows, or validating on a copy of your real WinMENTOR database, get in touch at **[azai.ro/integrari/winmentor-api](https://azai.ro/integrari/winmentor-api)** or **contact@azai.ro**.

## License

[MIT](LICENSE) — Copyright © 2026 Terra Cycle SRL ([azai.ro](https://azai.ro)).
