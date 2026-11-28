# Security Policy

## Architectural security boundaries

`winmentor-connector` is designed to integrate **WinMENTOR Classic + DocImpServer** with cloud or internal applications **without ever exposing COM/DCOM or Paradox files over the network**:

- **Outbound-only HTTPS:** Windows initiates all connections. No listening socket is opened on the accounting machine.
- **Per-integration isolation:** Each upstream integration has its own bearer token, allowed companies, allowed months, and allowed operations.
- **Local secret protection (Windows):** Credentials, bearer tokens, and journal payloads/results are encrypted with **Windows DPAPI** under a dedicated least-privilege Windows account, with non-inheriting NTFS ACLs on `state_dir`.
- **Binary & COM registration pinning:** Preflight verifies the SHA-256 hash of `DocImpServer.exe` and its 32-bit COM registration before launching any COM session.
- **No blind retries:** Every write passes through a durable SQLite journal. Crashes, timeouts, or ambiguous shutdowns transition to `unknown` and quarantine the queue until verified locally—preventing silent duplicate stock or ledger entries.
- **Read-only Paradox access:** Tables read for balances, schedules, or statements are opened read-only with default Windows sharing and verified by double SHA-256 snapshot. The connector never writes, locks, renames, or reindexes `.DB` files.

> **Important:** DPAPI and NTFS ACLs protect against other standard Windows accounts, not against a compromised Administrator account or physical access to the Windows host.

## Reporting a vulnerability

If you discover a security vulnerability in this repository, please report it privately to **contact@azai.ro** instead of opening a public issue. Include reproduction steps and affected version.
