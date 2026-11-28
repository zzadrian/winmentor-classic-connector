"""Allowlisted COM calls in one STA process. No arbitrary method dispatch from requests."""

import gc
import os
import time
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace

from .documents import render_article, render_incoming
from .errors import ConnectorError
from .models import CATALOG_WRITES, PARADOX_CATALOGS, READ_METHODS, READS, WRITES, fiscal_key

VERIFIED_DOCIMP_SHA256 = "7cbba47d34842a554178d85546e39c9cad4b06cb077c0c18f11c47a310d2921b"
# Windows SDK CLSCTX_ACTIVATE_32_BIT_SERVER, not exported by pywin32 312.
CLSCTX_ACTIVATE_32_BIT_SERVER = 0x40000


def rows(doc, method):
    reply = getattr(doc, method)(0)
    if not isinstance(reply, (tuple, list)) or len(reply) != 2:
        raise ConnectorError("UNEXPECTED_COM_RESPONSE")
    data, error = reply
    if error:
        raise ConnectorError("COM_READ_FAILED")
    # An empty table comes back as None or, e.g. GetIntrari on a new company, "".
    if data is None or data == "":
        return []
    if (
        not isinstance(data, (tuple, list))
        or len(data) > 100000
        or not all(isinstance(r, str) and len(r) <= 10000 for r in data)
    ):
        raise ConnectorError("UNEXPECTED_COM_RESPONSE")
    return list(data)


def read_tables(doc, operation, payload):
    """Each table whole, filtered, then cut to the requested page; totals say how many remain."""
    offset = payload.get("offset", 0)
    end = offset + payload["limit"] if "limit" in payload else None
    wanted = {fiscal_key(c) for c in payload.get("fiscal_codes", ())}
    tables, totals = {}, {}
    for name in payload.get("tables") or READ_METHODS[operation]:
        data = rows(doc, name)
        if wanted:
            # Partner rows: id field, name, fiscal code, ...
            data = [r for r in data if len(p := r.split(";")) > 2 and fiscal_key(p[2]) in wanted]
        totals[name] = len(data)
        tables[name] = data[offset:end]
    if payload.get("partner_names"):
        # Balance rows start with the partner's fiscal code (partner_id CodFiscal).
        present = {fiscal_key(r.split(";", 1)[0]) for rows_ in tables.values() for r in rows_}
        present.discard("")
        partners = [
            r
            for r in rows(doc, "GetListaParteneri")
            if len(p := r.split(";")) > 2 and fiscal_key(p[2]) in present
        ]
        tables["GetListaParteneri"] = partners
        totals["GetListaParteneri"] = len(partners)
    return {
        "verification": "com_read",
        "tables": tables,
        "totals": totals,
        "offset": offset,
        "format": "docimp-semicolon-rows",
        "completeness": "method_specific_not_full_ledger",
    }


def match_incoming(request, data, partner=None):
    """Partial readback only: GetIntrari omits type/series/NIR/accounting evidence."""
    p = request.payload
    partner = partner or p["partner"]
    expected_date = date.fromisoformat(p["date"]).strftime("%d.%m.%Y")
    candidates = []
    try:
        for raw in data:
            parts = raw.split(";")
            if len(parts) < 9:
                raise ValueError()
            if parts[0] == partner and parts[2] == str(p["number"]):
                if parts[1] != expected_date:
                    return False
                candidates.append(
                    (
                        parts[3],
                        parts[5],
                        str(Decimal(parts[4].replace(",", ".")).normalize()),
                        str(Decimal(parts[6].replace(",", ".")).normalize()),
                        parts[7],
                    )
                )
        expected = [
            (
                r["article"],
                r["unit"],
                str(Decimal(r["quantity"]).normalize()),
                str(Decimal(r["price"]).normalize()),
                r["warehouse"],
            )
            for r in p["lines"]
        ]
        return sorted(candidates) == sorted(expected)
    except (ValueError, InvalidOperation):
        return False


def stored_partner(doc, code):
    """The supplier's fiscal code as WinMENTOR stores it: the same company may be written with
    or without RO, and DocImp matches the exact text. None when absent or not unique."""
    key = fiscal_key(code)
    found = [
        p[0]
        for raw in rows(doc, "GetListaParteneri")
        if (p := raw.split(";"))[0] and fiscal_key(p[0]) == key
    ]
    return found[0] if len(found) == 1 else (None if not found else "")


MAX_REPLACEMENT_MONTHS = 2


def observable(payload):
    """What GetIntrari shows of a delivery note: date and lines."""
    return (
        payload["date"],
        sorted(
            (r["article"], r["unit"], str(Decimal(r["quantity"]).normalize()), str(Decimal(r["price"]).normalize()), r["warehouse"])
            for r in payload["lines"]
        ),
    )


def invoices_now(request, context, code):
    """The invoices on the note the check selected (its CodDoc), as WinMENTOR has it now; None when
    that note is no longer in its table."""
    from . import paradox

    notes = paradox.notices(
        context["data_dir"], context["directory"], request.year, request.month,
        context["replacement_partner"], request.payload["number"],
    )
    if not any(n["code"] == code for n in notes):
        return None
    # A replacement keeps the checked note as the only live one; anything else is not what was checked.
    live = [n["code"] for n in notes if not n["annulled"]]
    if not request.payload.get("annul") and live != [code]:
        return None
    return paradox.invoices_on(
        context["data_dir"], context["directory"], request.year, request.month, [code], date.today()
    )


def replacement_check(doc, request, context, partner):
    """Before a later revision of a delivery note is written: WinMENTOR must still hold, unchanged,
    the revision it replaces (nobody corrected it by hand), and no invoice may be on it. WinMENTOR
    itself accepts overwriting an invoiced note and leaves the linked invoice inconsistent,
    so the connector refuses it. With a group (0.1.12), the ticket's other notes too, before
    anything is written. None when the write may go ahead."""
    if context.get("partner_id") != "CodFiscal":
        return {"code": "REPLACEMENT_CHECK_UNAVAILABLE"}
    # Only a recent note: the invoice check reads each month from the note's to today.
    today = date.today()
    if (today.year - request.year) * 12 + today.month - request.month > MAX_REPLACEMENT_MONTHS:
        return {"code": "REPLACEMENT_PERIOD_TOO_OLD"}
    # A change GetIntrari cannot show (notes, NIR, accounting type) could not be confirmed after it.
    if not request.payload.get("annul") and observable(request.payload) == observable(context["previous_payload"]):
        return {"code": "NO_OBSERVABLE_CHANGE"}
    before = rows(doc, "GetIntrari")
    refused, note = held_unchanged(before, request, context, partner, context["previous_payload"])
    if refused:
        return refused
    # The ticket's other notes, all still as sent and none invoiced, or this one is not written either.
    for held in context.get("group_previous") or ():
        member_refused, _ = held_unchanged(before, request, context, partner, held)
        if member_refused:
            return {**member_refused, "code": "GROUP_" + member_refused["code"], "member": held["number"]}
    # The note checked here is the one checked again after the write.
    context["replacement_note"] = note
    context["replacement_partner"] = partner
    return None


def held_unchanged(before, request, context, partner, held):
    """Whether WinMENTOR holds this note as it was sent, once and not annulled, with no invoice on it:
    (refusal, None) or (None, its CodDoc)."""
    from . import paradox

    number = held["number"]
    mine = [r for r in before if (p := r.split(";"))[0] == partner and len(p) > 2 and p[2] == str(number)]
    if not mine:
        return {"code": "DOCUMENT_NOT_FOUND"}, None
    previous = SimpleNamespace(payload=held, operation=request.operation)
    if not match_incoming(previous, before, partner):
        return {"code": "CHANGED_IN_WINMENTOR"}, None
    live = [
        n
        for n in paradox.notices(
            context["data_dir"], context["directory"], request.year, request.month, partner, number
        )
        if not n["annulled"]
    ]
    if len(live) != 1:
        return {"code": "DOCUMENT_NOT_FOUND" if not live else "DOCUMENT_AMBIGUOUS"}, None
    invoices = paradox.invoices_on(
        context["data_dir"], context["directory"], request.year, request.month,
        [live[0]["code"]], date.today(),
    )
    if invoices:
        return {"code": "HAS_INVOICE", "invoices": invoices[:20]}, None
    return None, live[0]["code"]


def invoice_absent(request, context, partner):
    """Before a supplier invoice is written: none with this supplier, series and number in the month, not
    even an annulled one (someone dealt with it by hand). None when the write may go ahead."""
    from . import paradox

    p = request.payload
    found = paradox.supplier_invoices(
        context["data_dir"], context["directory"], request.year, request.month, partner, p["series"], p["number"]
    )
    if found:
        return {"code": "EXISTING_DOCUMENT_REQUIRES_REVIEW"}
    # Each delivery note the invoice is on: live, of this supplier, exactly once in the invoice's month and the
    # two before (a number the supplier reused would let DocImp take another note). DocImp's behaviour for a
    # number it does not find is not proven, so it never gets one. One read of each month's table.
    numbers = {line["notice"] for line in p["lines"] if "notice" in line}
    codes = {}
    months = []
    y, m = request.year, request.month
    for _ in range(MAX_REPLACEMENT_MONTHS + 1 if numbers else 0):
        if (Path(context["data_dir"]) / context["directory"] / f"{y:04}_{m:02}").is_dir():
            months.append((y, m))
            for number, found in paradox.live_notices(context["data_dir"], context["directory"], y, m, partner, numbers).items():
                codes.setdefault(number, []).extend((y, m, code) for code in found)
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    for number in sorted(numbers):
        if len(codes.get(number, [])) != 1:
            return {"code": "NOTICE_NOT_FOUND" if not codes.get(number) else "NOTICE_AMBIGUOUS", "notice": number}
    # A note is invoiced once: one already on a live invoice is not invoiced again. Read per note month.
    by_month = {}
    for (y, m, code), in codes.values():
        by_month.setdefault((y, m), []).append(code)
    for (y, m), month_codes in sorted(by_month.items()):
        invoiced = paradox.invoices_on(context["data_dir"], context["directory"], y, m, month_codes, invoice_scan_end(request))
        if invoiced:
            return {"code": "NOTICE_ALREADY_INVOICED", "invoices": invoiced[:20]}
    # A note deleted and entered again: DocImp may put the line on the deleted one (0.1.16). Entered by hand.
    # The deletion is looked for in every month read, the first copy may have had another month.
    if by_month:
        reentered = paradox.reentered_notices(context["data_dir"], context["directory"], by_month, months)
        if reentered:
            return {"code": "NOTICE_REENTERED", "notice": reentered[0]}
    context["invoice_notes"] = {number: found[0][2] for number, found in codes.items()}
    context["invoice_note_months"] = {key: sorted(value) for key, value in by_month.items()}
    context["invoice_partner"] = partner
    return None


def invoice_scan_end(request):
    """Invoices on a note are looked for up to today, or the invoice's own month when it is later."""
    return max(date.today(), date(request.year, request.month, 1))


def invoice_persisted(request, context, state, result):
    """The invoice read back from WinMENTOR's tables after its process ended (DocImpServer flushes then):
    once, live, of the expected type, with every line and the totals sent. Otherwise uncertain."""
    from . import paradox

    p = request.payload
    try:
        found = paradox.supplier_invoices(
            context["data_dir"], context["directory"], request.year, request.month,
            context.get("invoice_partner") or result.get("partner_code"), p["series"], p["number"],
        )
    except ConnectorError:
        return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
    expected_type = 9 if any("notice" in line for line in p["lines"]) else 1
    net = sum(Decimal(line["quantity"]) * Decimal(line["price"]) for line in p["lines"])
    vat = sum(Decimal(line.get("vat", "0")) for line in p["lines"])

    def key(quantity, price, note):
        return (round(Decimal(str(quantity)), 3), round(Decimal(str(price)), 2), note or 0)

    # A line on a delivery note must be on the very note checked before the write.
    notes = context.get("invoice_notes") or {}
    sent = sorted(key(line["quantity"], line["price"], notes.get(line["notice"]) if "notice" in line else None) for line in p["lines"])
    # Someone may have put another invoice on one of the notes between the check and the write: the note would
    # then be invoiced twice. Only this invoice may be on them now.
    # Told apart by WinMENTOR's own identity (month and CodDoc), not by its label.
    own = (request.year, request.month, found[0]["code"]) if len(found) == 1 else None
    try:
        for (y, m), month_codes in (context.get("invoice_note_months") or {}).items():
            others = [label for iy, im, code, label in paradox.invoice_documents_on(
                context["data_dir"], context["directory"], y, m, month_codes, invoice_scan_end(request)) if (iy, im, code) != own]
            if others:
                return "unknown", {**result, "code": "INVOICE_APPEARED_ON_NOTICE", "invoices": others[:20]}
    except ConnectorError:
        return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
    if (
        len(found) != 1
        or found[0]["annulled"]
        or found[0]["type"] != expected_type
        # Every line as sent: quantity, price and the delivery note it is on.
        or sorted(key(*line) for line in found[0]["lines"]) != sent
        # WinMENTOR rounds each line to the ban; a cent per line is the most it may differ.
        or abs(Decimal(str(found[0]["vat"])) - vat) > Decimal("0.01") * len(p["lines"])
        or abs(Decimal(str(found[0]["value"])) - (net + vat)) > Decimal("0.01") * len(p["lines"])
    ):
        return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
    # Whether WinMENTOR operated it, as asked (0.1.15): said, not required, so a person sees one it left aside.
    return state, {**result, "persisted_readback_matches": True, "operated": found[0]["operated"]}


def operate(doc, request, operator, partner_id="CodExtern", check=None):
    if request.operation in READS:
        return "succeeded", read_tables(doc, request.operation, request.payload)
    if request.operation not in WRITES:
        raise ConnectorError("CAPABILITY_UNAVAILABLE")
    partner = request.payload["partner"]
    if partner_id == "CodFiscal":
        partner = stored_partner(doc, partner)
        if not partner:
            code = "PARTNER_NOT_FOUND" if partner is None else "PARTNER_AMBIGUOUS"
            return "failed", {"code": code, "write_attempted": False}
    # A supplier invoice is looked for in WinMENTOR's own tables by the check: GetIntrari leaves out one on
    # delivery notes, and its number may be all series.
    if request.revision == 1 and request.operation != "incoming.invoice.import":
        before = rows(doc, "GetIntrari")
        for raw in before:
            parts = raw.split(";")
            if len(parts) < 9:
                raise ConnectorError("UNEXPECTED_COM_RESPONSE")
            # A delivery note belongs to its supplier; invoices keep the number-only check.
            same_partner = request.operation != "incoming.delivery.import" or parts[0] == partner
            if same_partner and parts[2] == str(request.payload["number"]):
                return "failed", {
                    "code": "EXISTING_DOCUMENT_REQUIRES_REVIEW",
                    "write_attempted": False,
                }
    if check is not None and (refused := check(doc, partner)):
        return "failed", {**refused, "write_attempted": False, "partner_code": partner}
    doc.SetDocsData(tuple(render_incoming(request, operator, partner)))
    if doc.FactIntrareValida() != 1 or doc.GetListaErori():
        return "failed", {"code": "DOCIMP_VALIDATION_REJECTED", "write_attempted": False}
    # Any exception from this point is ambiguous; never return failed/safe-to-retry.
    try:
        value = doc.ImportaFactIntrare()
        errors = bool(doc.GetListaErori())
        after = rows(doc, "GetIntrari")
    except Exception:
        return "unknown", {"code": "WRITE_RESULT_UNKNOWN", "write_attempted": True}
    return "needs_review", {
        "code": "ACCOUNTING_REVIEW_REQUIRED",
        "write_attempted": True,
        "import_returned_one": value == 1,
        "vendor_errors_present": errors,
        **({"line_readback_matches": match_incoming(request, after, partner)}
           if request.operation == "incoming.delivery.import" else {}),
        "partner_code": partner,
        "verification": "partial_com_readback",
        "accounting_verified": False,
    }


def session(context, request, action, read_only=False):
    """Run action(doc) in one fresh DocImpServer process; return (outcome, shutdown).

    read_only: the action only reads, e.g. the read that confirms a write. Its server holds nothing
    to flush, so a server left on its dialog is stopped, as after a read."""
    from .windows import finish_vendor, preflight, start_vendor

    preflight(context["winmentor_dir"], context["vendor_sha256"])
    import pythoncom
    import win32com.client

    os.chdir(context["winmentor_dir"])
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    doc = None
    server = None
    failure = None
    outcome = None
    shutdown = None
    # Where an unclassified failure happened, for the journal: never the vendor's own text.
    stage = "start"
    try:
        server = start_vendor(context["winmentor_dir"])
        stage = "connect"
        doc = win32com.client.Dispatch(
            "DocImpServer.DocImpObject",
            clsctx=pythoncom.CLSCTX_LOCAL_SERVER | CLSCTX_ACTIVATE_32_BIT_SERVER,
        )
        stage = "login"
        if doc.LogOn(context["operator"], context["password"]) != 1:
            raise ConnectorError("DOCIMP_LOGIN_FAILED")
        if doc.SetNumeFirma(context["directory"]) != 1:
            raise ConnectorError("COMPANY_SELECTION_FAILED")
        if doc.SetLunaLucru(request.year, request.month) != 1:
            raise ConnectorError("PERIOD_SELECTION_FAILED")
        doc.SetIDArtField("CodExtern")
        reads = request.operation in READS
        doc.SetIDPartField(
            request.payload.get("partner_id", "CodExtern")
            if reads
            else context.get("partner_id", "CodExtern")
        )
        doc.SetFiltruDocNeoperate(0)
        doc.SetInclusivFactAviz(0)
        stage = "action"
        outcome = action(doc)
    except ConnectorError as error:
        # Preserve the classification without retaining traceback frames that
        # still own a COM proxy, including the doc parameter in rows/operate.
        failure = ConnectorError(error.code)
    except Exception:
        failure = RuntimeError(f"Unclassified COM operation failure at {stage}")
    finally:
        doc = None
        gc.collect()
        pythoncom.CoUninitialize()
        if server is not None:
            # Only a settled outcome (COM alive) survives the known 216/217 box from
            # vendor finalization. Failures and interruptions keep strict shutdown.
            shutdown = finish_vendor(
                server,
                acknowledge_runtime_error=failure is None and outcome is not None,
                terminate_read=read_only or request.operation in READS,
            )
    if failure is not None:
        raise failure from None
    return outcome, shutdown


def read(context, request):
    """A read through DocImpServer; with accounts, then each partner's balance per account, and for
    suppliers the open documents per account, from WinMENTOR's own tables, which DocImpServer does
    not expose. Those files are only read."""
    if request.operation == "customers.statement.read":
        return statement_read(context, request)
    names = request.payload.get("tables")
    catalogs = [t for t in names or () if t in PARADOX_CATALOGS]
    com = [t for t in names or () if t not in PARADOX_CATALOGS]
    if catalogs and not com:
        # Only WinMENTOR's own tables: no DocImpServer process at all.
        state, result = "succeeded", {
            "verification": "paradox_read", "tables": {}, "totals": {},
            "offset": request.payload.get("offset", 0), "format": "docimp-semicolon-rows",
            "completeness": "method_specific_not_full_ledger",
        }
    else:
        payload = {**request.payload, "tables": com} if catalogs else request.payload
        (state, result), shutdown = session(
            context, request, lambda doc: ("succeeded", read_tables(doc, request.operation, payload))
        )
        result = {**result, "vendor_shutdown": shutdown}
    if catalogs:
        if not context.get("data_dir"):
            raise ConnectorError("PARADOX_TABLE_UNAVAILABLE")
        from .paradox import catalog

        offset = request.payload.get("offset", 0)
        end = offset + request.payload["limit"] if "limit" in request.payload else None
        for name in catalogs:
            found = catalog(context["data_dir"], context["directory"], request.year, request.month, name)
            result["tables"] = {**result["tables"], name: found[offset:end]}
            result["totals"] = {**result["totals"], name: len(found)}
    if request.payload.get("accounts"):
        if not context.get("data_dir"):
            raise ConnectorError("PARADOX_TABLE_UNAVAILABLE")
        from .paradox import account_balances

        balances = account_balances(
            context["data_dir"], context["directory"], request.year, request.month
        )
        # Paged like the COM tables: the whole count in totals, the requested page in tables.
        offset = request.payload.get("offset", 0)
        end = offset + request.payload["limit"] if "limit" in request.payload else None
        result["tables"] = {**result["tables"], "SoldPart": balances[offset:end]}
        result["totals"] = {**result["totals"], "SoldPart": len(balances)}
    # The supplier read also brings the open documents per account (0.1.10): GetSolduriFurn leaves
    # out invoices linked to delivery notes (TipDocImpus=9). Kept inside tables[] for backward compatibility
    # with upstream clients that only read known keys.
    if request.payload.get("accounts") and request.operation == "suppliers.balance.read":
        from .paradox import obligations

        rows = obligations(context["data_dir"], context["directory"], request.year, request.month)
        offset = request.payload.get("offset", 0)
        end = offset + request.payload["limit"] if "limit" in request.payload else None
        result["tables"] = {**result["tables"], "Obligatii": rows[offset:end]}
        result["totals"] = {**result["totals"], "Obligatii": len(rows)}
    return state, result


def statement_read(context, request):
    """WinMENTOR's partner statement (0.1.19), from its own tables only: no DocImpServer process."""
    from .paradox import statement, statement_partners

    if not context.get("data_dir"):
        raise ConnectorError("PARADOX_TABLE_UNAVAILABLE")
    p = request.payload
    found = statement_partners(context["data_dir"], context["directory"], p.get("fiscal_code"), p.get("name"))
    partners, rows = statement(
        context["data_dir"], context["directory"], [r["Cod"] for r in found],
        (p["from_year"], p["from_month"]), (request.year, request.month), p["account"], p["currency"],
    ) if found else ([], [])
    return "succeeded", {
        "verification": "paradox_read", "format": "docimp-semicolon-rows",
        "completeness": "method_specific_not_full_ledger",
        "tables": {"Parteneri": partners, "Fisa": rows}, "totals": {"Parteneri": len(partners), "Fisa": len(rows)},
    }


def create_article(context, request):
    """A new article (0.1.14): refused before anything is written when its CodExtern is taken or its unit unknown;
    after AddProduct, which validates and writes in one call, WinMENTOR's own table decides
    (duplicate codes are refused with error 414 and nothing is written)."""
    from . import paradox

    p = request.payload
    if not context.get("data_dir"):
        raise ConnectorError("ARTICLE_CHECK_UNAVAILABLE")
    unit = paradox.unit_code(context["data_dir"], context["directory"], p["unit"])
    if unit is None:
        return "failed", {"code": "UNIT_NOT_FOUND", "write_attempted": False}
    # WinMENTOR accepts an unknown account string silently and leaves the article without an account.
    default = paradox.default_code(context["data_dir"], context["directory"], request.year, request.month,
                                   account=p.get("account"), accounting_type=p.get("accounting_type"))
    if default is None:
        return "failed", {"code": "ACCOUNT_NOT_FOUND" if "account" in p else "ACCOUNTING_TYPE_NOT_FOUND", "write_attempted": False}

    def action(doc):
        if paradox.article(context["data_dir"], context["directory"], p["code"]) or any(
            r.split(";", 1)[0].casefold() == p["code"].casefold() for r in rows(doc, "GetNomenclatorArticole")
        ):
            return "failed", {"code": "ARTICLE_EXISTS", "write_attempted": False}
        # Any exception from here on is ambiguous.
        try:
            value = doc.AddProduct(render_article(request))
            errors = doc.GetListaErori()
        except Exception:
            return "unknown", {"code": "WRITE_RESULT_UNKNOWN", "write_attempted": True}
        return "written", {"write_attempted": True, "import_returned_one": value == 1,
                           "vendor_errors": [str(e)[:200] for e in (errors or ())][:5]}

    (state, result), shutdown = session(context, request, action)
    result = {**result, "vendor_shutdown": shutdown}
    if state != "written":
        return state, result
    # DocImpServer has flushed: its process ended with the session.
    try:
        found = paradox.article(context["data_dir"], context["directory"], p["code"])
    except ConnectorError:
        return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
    if not found:
        # Nothing with the code in the table: refused (e.g. a name or account WinMENTOR does not take).
        # Read back by a new reader after the process ended: safe to ask again once the cause is fixed.
        return "failed", {**result, "code": "DOCIMP_REJECTED", "write_attempted": False, "nothing_written": True}
    row = found[0]
    if (
        len(found) != 1
        or (row["Denumire"] or "").strip().casefold() != p["name"].casefold()
        or row["UM"] != unit
        or (row["TipArticol"] == "S") != (p["kind"] == "service")
        or row["ContImplicit"] != default
    ):
        return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
    return "succeeded", {**result, "code": "ARTICLE_CREATED", "article": row["Cod"], "persisted_readback_matches": True}


# A confirming read writes nothing, so a session that fails is tried again in a new server.
# A readback can fail ~4 s after an import while Windows is still tearing down the importing
# server process; retrying in a fresh process confirms persistence cleanly.
READBACK_ATTEMPTS = 3
READBACK_PAUSE_SECONDS = 5
# Another attempt starts only if one that fails slowly (15 s waiting for the last server, startup, 30 s
# shutdown, termination) still ends before the worker's time is up, with the margin left for the answer.
READBACK_ATTEMPT_SECONDS = 70
READBACK_MARGIN_SECONDS = 15
# Errors that pass: a server still closing. A refused login or company would fail the same way again.
READBACK_RETRYABLE = {"VENDOR_ALREADY_RUNNING"}


def read_back(context, request, deadline):
    """GetIntrari from a new DocImpServer process: (rows or None, why each failed attempt failed)."""
    failures = []
    for attempt in range(READBACK_ATTEMPTS):
        if attempt:
            # The first read always runs, as before 0.1.17; only another one has to fit the time left.
            if time.monotonic() + READBACK_PAUSE_SECONDS + READBACK_ATTEMPT_SECONDS > deadline:
                failures.append("NO_TIME_TO_RETRY")
                break
            time.sleep(READBACK_PAUSE_SECONDS)
        try:
            after, _ = session(context, request, lambda doc: rows(doc, "GetIntrari"), read_only=True)
            return after, failures
        except ConnectorError as error:
            failures.append(error.code)
            if error.code not in READBACK_RETRYABLE:
                break
        except RuntimeError as error:
            # The connector's own messages (startup, session stage, shutdown), never vendor data.
            failures.append(f"RuntimeError: {str(error)[:80]}")
        except Exception as error:
            # E.g. an OSError, whose text may carry a local path: the type only.
            failures.append(type(error).__name__)
    return None, failures


def execute_docimp(context, request):
    # The worker is killed at timeout_seconds; a confirming read is not tried again past that.
    deadline = time.monotonic() + int(context.get("timeout_seconds", 60)) - READBACK_MARGIN_SECONDS
    if request.operation in WRITES | CATALOG_WRITES and context["vendor_sha256"] != VERIFIED_DOCIMP_SHA256:
        raise ConnectorError("UNVERIFIED_VENDOR_VERSION")
    if request.operation in READS:
        return read(context, request)
    if request.operation in CATALOG_WRITES:
        return create_article(context, request)
    check = None
    if request.operation == "incoming.invoice.import":
        if request.revision > 1:
            raise ConnectorError("REPLACEMENT_NOT_AUTHORIZED")
        # Found and confirmed by fiscal code in INTRARI: the tables and that identifier are needed.
        if not context.get("data_dir") or context.get("partner_id") != "CodFiscal":
            raise ConnectorError("INVOICE_CHECK_UNAVAILABLE")
        check = lambda doc, partner: invoice_absent(request, context, partner)  # noqa: E731
    elif request.revision > 1:
        # A revision a previous release saved for another operation is never executed (0.1.11).
        if request.operation != "incoming.delivery.import":
            raise ConnectorError("REPLACEMENT_NOT_AUTHORIZED")
        if not context.get("data_dir") or context.get("previous_payload") is None:
            raise ConnectorError("REPLACEMENT_CHECK_UNAVAILABLE")
        check = lambda doc, partner: replacement_check(doc, request, context, partner)  # noqa: E731
    (state, result), shutdown = session(
        context,
        request,
        lambda doc: operate(
            doc, request, context["operator"], context.get("partner_id", "CodExtern"), check
        ),
    )
    result = {**result, "vendor_shutdown": shutdown}
    if request.operation not in WRITES or state != "needs_review":
        return state, result
    if request.operation == "incoming.invoice.import":
        return invoice_persisted(request, context, state, result)
    # DocImpServer flushes an import only when its process ends: a killed server
    # loses a document that its own session could still read. Only a new process
    # proves the write persisted.
    partner = result.get("partner_code")
    after, failures = read_back(context, request, deadline)
    if failures:
        # Why a confirming session failed, kept in the journal (`show --include-result`).
        result = {**result, "readback_failures": failures}
    if after is None:
        return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
    if request.revision > 1:
        # Someone may have put an invoice on the note between the check and the write; WinMENTOR
        # would have let the overwrite through. Nothing can undo it here: the queue stops.
        try:
            appeared = invoices_now(request, context, context.get("replacement_note"))
        except ConnectorError:
            return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
        # The checked note gone from the table is no confirmation either.
        if appeared is None:
            return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
        if appeared:
            return "unknown", {**result, "code": "INVOICE_APPEARED_DURING_REPLACEMENT", "invoices": appeared[:20]}
    if request.payload.get("annul"):
        # GetIntrari leaves out an annulled note; the note itself must be there, annulled.
        number = request.payload["number"]
        listed = any((p := r.split(";"))[0] == partner and len(p) > 2 and p[2] == str(number) for r in after)
        try:
            from . import paradox

            found = paradox.notices(context["data_dir"], context["directory"], request.year, request.month, partner, number)
        except ConnectorError:
            return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
        if listed or not found or not all(n["annulled"] for n in found):
            return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
        return state, {**result, "persisted_readback_matches": True}
    # A replacement differs from the revision it replaces, so the new lines prove it persisted.
    if not match_incoming(request, after, partner):
        return "unknown", {**result, "code": "PERSISTENCE_NOT_CONFIRMED"}
    return state, {**result, "persisted_readback_matches": True}
