# Verified WinMENTOR Classic (`DocImpServer`) COM Quirks & Traps

Empirical findings verified on **WinMENTOR Classic BDE `26.071/1`** and **`DocImpServer` BDE `26.071/3`** using Python 3.12–3.14 (`x64`) + `pywin32` (`32-bit` COM local server). All findings come from isolated test databases (`TESTDEV`), with zero client data.

> Always verify on a fresh copy of your own company database before enabling writes in production.

---

## 1. Imports flush to disk only on `DocImpServer` shutdown

Killing a `DocImpServer` process forcefully after `ImportaFactIntrare` **loses the imported document**, even if the same COM session could read it back moments earlier.

**Rule:** Never kill `DocImpServer` during or after a write. Confirm persistence by starting a **brand-new `DocImpServer` process** after the writing process exits cleanly, then reading the document back (or reading the Paradox table snapshot).

## 2. Native `Runtime error 217` on shutdown & Session 0 (`S4U`)

`DocImpServer` `26.071` raises a modal **`Runtime error 217 at ...`** (`EInvalidPointer`) during process finalization after imports—even with Administrator rights and every field populated. The import is already saved before the dialog appears.

- In an interactive desktop session, the dialog blocks process exit until OK is clicked.
- In **Session 0** (Task Scheduler `S4U` / `-WithoutLogon`), the dialog is invisible and appears up to ~10 seconds after COM release.
- **Safe handling:** Only after COM has returned a confirmed result, the worker acknowledges specifically the Error 217 dialog belonging to the child PID it spawned, and checks for exit code `216`/`217`. Any other dialog or timeout transitions the job to `unknown` and pauses the queue.

## 3. Incoming delivery notes (`Aviz intrare`) reject `TipDocument=AVIZ INTRARE`

- Sending `TipDocument=AVIZ INTRARE` fails validation with **error `112`**.
- Working format: `TipDocument=FACTURA INTRARE`, `TipDocImpus=3`, `Operatie=A`.
- Using `Operatie=M` fails with **error `202`**. Resending with `Operatie=A` overwrites the notice—which is dangerous if the notice was already invoiced (see #4).

## 4. Invoice linked to delivery note (`Factura la aviz`) — two critical traps

- **Price mismatch corrupts accounting:** On linked invoices (`TipDocImpus=9` incoming, `20`/`26` outgoing, `Item_n_NrAviz`), modifying the line price on the invoice vs. the delivery note updates the document while leaving the accounting journal mismatched. Validate line prices against the delivery note in your upstream app before submitting (v0.1.19 checks duplicates, prior invoicing, and `LOG1` re-entry, not unit-price deltas).
- **Overwriting an invoiced delivery note:** WinMENTOR itself allows overwriting a delivery note that already has a linked invoice, leaving the invoice orphaned/inconsistent. The connector checks Paradox `INTRARI`/`INTRARI1` across subsequent months and refuses with `HAS_INVOICE`.
- **Deleted & re-entered delivery note (`LOG1`):** If a delivery note with the same supplier and number was deleted and re-entered under a new `CodDoc`, `DocImpServer` can attach the invoice line to the **deleted** notice. Check `LOG1.DB` before importing linked invoices (`NOTICE_REENTERED`).

## 5. The Currency Trap (`Moneda=Euro` vs `EUR`)

Sending `Moneda=Euro` instead of the exact currency symbol configured in WinMENTOR (e.g. `EUR`) **passes `FactIntrareValida` silently** and imports the document in **RON at exchange rate `1`**!

**Rule:** Always query `GetMonede` first and strictly match the configured symbol before rendering any foreign-currency document.

## 6. Treasury (`Încasări` & `Plăți`) is NOT idempotent

`ImportaIncasariExt` and `ImportaPlatiExt` create **duplicate documents** if the exact same payload is resent. Additionally, tested payment imports did not produce complete accounting journal notes. Both remain disabled in this connector by default until strict bank/ledger reconciliation rules are implemented.

## 7. COM read-back omissions & silent quirks

| Method | Observed quirk |
| --- | --- |
| `LogOn` | Case-sensitive username; returns `0` on wrong casing **yet still returns data** in subsequent calls! Always enforce `LogOn == 1`. |
| `GetIntrari` & `GetSolduriFurn` | Omit supplier invoices linked to delivery notes (`TipDocImpus=9`) and `BA` documents. |
| `CheckDocument` | Returning `0` does **not** prove non-existence for all document types. |
| `GetSoldFactNeop` | Raises `Type mismatch in expression` in tested BDE builds. |
| `GetProducts(since, ...)` | Can return an empty list even right after modifying an article. |
| `ModificaArticol` | Can return `0` with an empty error list even when the edit actually succeeded. |
| `SetIDPartField("CodFiscal")` | Matches exact string—mixed `RO12345678` vs `12345678` rows in `NPART` fail unless resolved via `GetListaParteneri` first. |
| `NrNir` | Mandatory on incoming delivery notes (errors `225`/`227` if missing), yet WinMENTOR **does not enforce NIR uniqueness**—your journal must reserve NIR numbers. |
| `Bon achiziție` (REMAT) | No direct COM import method in the tested typelib (manual import file only). |

## 8. Windows BDE & DCOM pitfalls

- **Working directory:** Launching `DocImpServer` via default Windows SCM sets `cwd` to `C:\Windows\System32`, causing BDE temp-table write failures under least-privilege accounts. Spawn the verified executable directly with `-Embedding` and `cwd` set to the WinMENTOR directory.
- **BDE `NET DIR`:** Move `NET DIR` out of `C:\` via BDE Administrator into a dedicated folder writable by the connector account. Never grant write access to `C:\` or `System32`.
- **DCOM Event 10016:** By default only Administrators, Interactive users, and SYSTEM can activate `DocImpServer`. Configure an explicit 32-bit `AppID` entry granting Launch & Activation rights to the dedicated connector account, plus the `Log on as a batch job` user right.
