import calendar
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .validation import decimal, digest, fail, fields, identifier, integer, text

FISCAL_CODE = re.compile(r"[A-Za-z0-9]{1,20}\Z")
# A ticket's notes are one per price; more than this is not a ticket.
GROUP_MAX = 20

READS = {
    "catalogs.read",
    "stock.read",
    "suppliers.balance.read",
    "customers.balance.read",
    "incoming.read",
    "customers.statement.read",
}
# The COM tables each read returns; a request may ask for a subset.
READ_METHODS = {
    "catalogs.read": (
        "GetNomenclatorArticole",
        "GetListaParteneri",
        "GetListaGestiuni",
        "GetMonede",
    ),
    "stock.read": ("GetStocArticoleExt4",),
    "suppliers.balance.read": ("GetSolduriFurn",),
    "customers.balance.read": ("GetSolduri",),
    "incoming.read": ("GetIntrari",),
    # WinMENTOR's partner statement (0.1.19), rebuilt from its own tables: no DocImpServer method.
    "customers.statement.read": (),
}
# Tables read only when a request names them: a read with {} stays what it was, under the wire limit.
# GetStocuriPeGestiuni carries each lot's stock account (e.g. 371.x),
# which GetStocArticoleExt4 lacks.
# The article nomenclature read directly from WinMENTOR's Paradox tables: GetNomenclator-
# Articole names an article only by CodExtern, which most articles lack, and leaves out its accounting type.
# Read from the Paradox files, never through COM (paradox.catalog).
PARADOX_CATALOGS = ("Articole", "ArticoleFurnizori", "TipuriContabile", "Conturi")
EXPLICIT_READ_METHODS = {"stock.read": ("GetStocuriPeGestiuni",), "catalogs.read": PARADOX_CATALOGS}
# How partners are identified in the rows. Imports use the company's partner_id (CodExtern by
# default); reads of companies whose partners have no CodExtern ask for the fiscal code.
PARTNER_ID_FIELDS = ("CodExtern", "CodFiscal")
BALANCE_READS = ("customers.balance.read", "suppliers.balance.read")
READ_PAGE_MAX = 20000
FISCAL_CODES_MAX = 2000
WRITES = {"incoming.invoice.import", "incoming.delivery.import"}
# Creates a new article in the nomenclature (AddProduct); never modifies an existing one.
CATALOG_WRITES = {"catalogs.article.create"}
EXPORTS = {"timesheet.export"}
OPERATIONS = READS | WRITES | CATALOG_WRITES | EXPORTS
BLOCKED = {
    "payment.import",
    "receipt.import",
    "remat.import",
    "incoming.linked_invoice.import",
    "outgoing.linked_invoice.import",
}


def document_date(value, year, month):
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        fail()
    if parsed.isoformat() != value or (parsed.year, parsed.month) != (year, month):
        fail("PERIOD_MISMATCH")
    return value


def incoming(payload, year, month):
    fields(
        payload,
        {"number", "date", "partner", "series", "receipt_number", "receipt_date", "lines"},
        {"notes", "annul", "group"},
    )
    result = {
        "number": integer(payload["number"], 1, 2147483647),
        "date": document_date(payload["date"], year, month),
        "partner": text(payload["partner"], limit=40),
        "series": text(payload["series"], empty=True, limit=20),
        "receipt_number": integer(payload["receipt_number"], 1, 2147483647),
        "receipt_date": document_date(payload["receipt_date"], year, month),
        "notes": text(payload.get("notes", ""), empty=True, limit=200),
        "lines": [],
    }
    # A later revision may annul the document when the upstream record was deleted.
    if "annul" in payload:
        if payload["annul"] is not True:
            fail()
        result["annul"] = True
    # The ticket's other notes, checked before this one is written (0.1.12): a ticket at three prices that
    # now has one is one replacement and two annulments, written only if none of the notes is invoiced or
    # changed by hand.
    if "group" in payload:
        members = payload["group"]
        if not isinstance(members, list) or not 1 <= len(members) <= GROUP_MAX:
            fail()
        result["group"] = []
        for member in members:
            fields(member, {"number", "replaces"})
            result["group"].append(
                {"number": integer(member["number"], 1, 2147483647), "replaces": identifier(member["replaces"])}
            )
        numbers = [m["number"] for m in result["group"]]
        if len(set(numbers)) != len(numbers) or result["number"] in numbers:
            fail()
    if result["series"]:
        fail("DOCUMENT_SERIES_NOT_VALIDATED")
    if not isinstance(payload["lines"], list) or not 1 <= len(payload["lines"]) <= 500:
        fail()
    for line in payload["lines"]:
        fields(line, {"article", "unit", "quantity", "price", "warehouse", "accounting_type"})
        result["lines"].append(
            {
                **{k: text(line[k], limit=40) for k in ("article", "unit", "warehouse")},
                # Empty: WinMENTOR inherits the article's default accounting type.
                "accounting_type": text(line["accounting_type"], empty=True, limit=40),
                "quantity": decimal(line["quantity"], positive=True),
                "price": decimal(line["price"]),
            }
        )
    # Foreign currency, linked invoices, returns and optional unproven fields fail closed.
    return result


# SAF-T classification of a supplier invoice: 380 invoice, 381 storno (credit note).
INVOICE_KINDS = {380, 381}


def invoice(payload, year, month):
    """A supplier invoice, as the night import sends the ones received through SPV (0.1.13): series and
    number as WinMENTOR splits them, VAT per line, reverse charge, unoperated. A line with `notice` is on
    that delivery note (DocImp selector 9: no second stock entry); otherwise the invoice is selector 1."""
    fields(
        payload,
        {"number", "series", "date", "partner", "receipt_number", "receipt_date", "lines"},
        {"notes", "due_date", "kind", "reverse_charge"},
    )
    result = {
        # A number with no digits at its end has all of it in the series, as WinMENTOR's SPV import does.
        "number": integer(payload["number"], 0, 2147483647),
        "series": text(payload["series"], empty=True, limit=20),
        "date": document_date(payload["date"], year, month),
        "partner": text(payload["partner"], limit=40),
        "receipt_number": integer(payload["receipt_number"], 1, 2147483647),
        "receipt_date": document_date(payload["receipt_date"], year, month),
        "notes": text(payload.get("notes", ""), empty=True, limit=200),
        "lines": [],
    }
    # Kept only when sent: a request a previous release saved parses to the same fingerprint.
    if "kind" in payload:
        result["kind"] = integer(payload["kind"], 380, 381)
    if "reverse_charge" in payload:
        if type(payload["reverse_charge"]) is not bool:
            fail()
        result["reverse_charge"] = payload["reverse_charge"]
    if result["number"] == 0 and not result["series"]:
        fail()
    if "due_date" in payload:
        try:
            due = date.fromisoformat(payload["due_date"])
        except (TypeError, ValueError):
            fail()
        if due.isoformat() != payload["due_date"] or due < date.fromisoformat(result["date"]):
            fail()
        result["due_date"] = payload["due_date"]
    if not isinstance(payload["lines"], list) or not 1 <= len(payload["lines"]) <= 500:
        fail()
    for line in payload["lines"]:
        fields(line, {"article", "unit", "quantity", "price", "warehouse", "accounting_type"}, {"vat", "notice", "notes"})
        quantity = decimal(line["quantity"], signed=True)
        if Decimal(quantity) == 0:
            fail()
        clean = {
            **{k: text(line[k], limit=40) for k in ("article", "unit", "warehouse")},
            "accounting_type": text(line["accounting_type"], empty=True, limit=40),
            "quantity": quantity,
            "price": decimal(line["price"]),
        }
        if "vat" in line:
            clean["vat"] = decimal(line["vat"], signed=True)
        if "notice" in line:
            clean["notice"] = integer(line["notice"], 1, 2147483647)
        if "notes" in line:
            clean["notes"] = text(line["notes"], empty=True, limit=100)
        result["lines"].append(clean)
    # The total with VAT is positive on an invoice and negative on a storno; either may have lines of the other
    # sign (a discount, or a discount taken back). A line's VAT has the sign of its value.
    gross = Decimal(0)
    for line in result["lines"]:
        value = Decimal(line["quantity"]) * Decimal(line["price"])
        vat = Decimal(line.get("vat", "0"))
        if vat * value < 0 or (value == 0 and vat != 0):
            fail("STORNO_SIGN_MISMATCH")
        gross += value + vat
    if (gross >= 0) if result.get("kind", 380) == 381 else (gross <= 0):
        fail("STORNO_SIGN_MISMATCH")
    return result


# CodExtern holds up to 25 ASCII alphanumeric characters.
ARTICLE_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,24}\Z")
ACCOUNT = re.compile(r"[0-9][0-9.]{0,29}\Z")
ARTICLE_KINDS = {"service": "1", "good": "0"}


def plain(value, limit):
    """Text that goes into AddProduct's one semicolon-separated string: no separator, no line break."""
    value = text(value, limit=limit)
    if ";" in value or any(c in value for c in "\r\n\t") or value != value.strip():
        fail()
    return value


def article(payload):
    """A new article: a service on an expense account, or a good of an accounting type (its symbol). WinMENTOR
    gives the article its own Cod; the upstream app references it by CodExtern from then on."""
    fields(payload, {"code", "name", "unit", "kind", "vat"}, {"account", "accounting_type"})
    code = payload["code"]
    if not isinstance(code, str) or not ARTICLE_CODE.fullmatch(code):
        fail()
    kind = payload["kind"]
    if not isinstance(kind, str) or kind not in ARTICLE_KINDS:
        fail()
    result = {
        "code": code,
        "name": plain(payload["name"], 100),
        "unit": plain(payload["unit"], 10),
        "kind": kind,
        "vat": integer(payload["vat"], 0, 100),
    }
    if kind == "service":
        account = payload.get("account")
        if "accounting_type" in payload or not isinstance(account, str) or not ACCOUNT.fullmatch(account):
            fail()
        result["account"] = account
    else:
        # A good without an accounting type would have no stock account (by numeric code it is ignored, by
        # name refused).
        if "account" in payload:
            fail()
        result["accounting_type"] = plain(payload.get("accounting_type"), 20)
    return result


def timesheet(payload, year, month):
    fields(payload, {"employees"})
    rows = payload["employees"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1000:
        fail()
    seen = set()
    clean = []
    for row in rows:
        fields(row, {"number", "team", "days"})
        number = integer(row["number"], 1, 2147483647)
        if number in seen:
            fail("DUPLICATE_EMPLOYEE")
        seen.add(number)
        if (
            not isinstance(row["days"], list)
            or len(row["days"]) != calendar.monthrange(year, month)[1]
        ):
            fail()
        days = []
        for value in row["days"]:
            if value in ("", "Co"):
                days.append(value)
            else:
                days.append(integer(value, 1, 24))
        clean.append({"number": number, "team": text(row["team"], limit=20), "days": days})
    return {"employees": sorted(clean, key=lambda r: r["number"])}


def read_payload(raw, operation):
    """Optional read parameters: a subset of tables, the partner id field, a page, for the
    partner list the fiscal codes wanted, and for balances the names of their partners and
    the balances per account.
    One table can exceed a 2 MiB message by itself."""
    fields(
        raw,
        set(),
        {"tables", "partner_id", "offset", "limit", "fiscal_codes", "partner_names", "accounts"},
    )
    payload = {}
    if "tables" in raw:
        tables = raw["tables"]
        # Types first: an unhashable entry must be refused, not raise while building the set.
        if (
            not isinstance(tables, list)
            or not tables
            or not all(
                isinstance(t, str)
                and t in READ_METHODS[operation] + EXPLICIT_READ_METHODS.get(operation, ())
                for t in tables
            )
            or len(set(tables)) != len(tables)
        ):
            fail()
        payload["tables"] = tables
    if "partner_id" in raw:
        if raw["partner_id"] not in PARTNER_ID_FIELDS:
            fail()
        payload["partner_id"] = raw["partner_id"]
    if "offset" in raw:
        payload["offset"] = integer(raw["offset"], 0, 100000)
    if "limit" in raw:
        payload["limit"] = integer(raw["limit"], 1, READ_PAGE_MAX)
    if "fiscal_codes" in raw:
        codes = raw["fiscal_codes"]
        if (
            operation != "catalogs.read"
            or payload.get("tables") != ["GetListaParteneri"]
            or not isinstance(codes, list)
            or not 1 <= len(codes) <= FISCAL_CODES_MAX
            or not all(isinstance(c, str) and FISCAL_CODE.fullmatch(c) for c in codes)
        ):
            fail()
        payload["fiscal_codes"] = codes
    if "partner_names" in raw:
        # The partners of the balance rows, read in the same session, so a report shows names.
        if (
            raw["partner_names"] is not True
            or operation not in BALANCE_READS
            or payload.get("partner_id") != "CodFiscal"
        ):
            fail()
        payload["partner_names"] = True
    if "accounts" in raw:
        # Each partner's balance per account, read from WinMENTOR's own tables (SoldPart).
        if raw["accounts"] is not True or operation not in BALANCE_READS:
            fail()
        payload["accounts"] = True
    return payload


STATEMENT_MONTHS_MAX = 120
STATEMENT_ACCOUNT = re.compile(r"[0-9]{3,4}(?:\.[0-9A-Za-z]{1,10})?\Z")
CURRENCY = re.compile(r"[A-Za-z]{3}\Z")


def statement_payload(raw, year, month):
    """A partner statement: the partner by fiscal code (a person's CNP too) or by name, the first month (the
    request's month is the last), the account (4111 when not given) and lei, echivalent or a currency symbol."""
    fields(raw, {"from_year", "from_month"}, {"fiscal_code", "name", "account", "currency"})
    if "fiscal_code" not in raw and "name" not in raw:
        fail()
    payload = {"from_year": integer(raw["from_year"], 2000, 2100), "from_month": integer(raw["from_month"], 1, 12)}
    first, last = payload["from_year"] * 12 + payload["from_month"], year * 12 + month
    if not 0 <= last - first < STATEMENT_MONTHS_MAX:
        fail("PERIOD_MISMATCH")
    if "fiscal_code" in raw:
        if not isinstance(raw["fiscal_code"], str) or not FISCAL_CODE.fullmatch(raw["fiscal_code"]):
            fail()
        payload["fiscal_code"] = raw["fiscal_code"]
    if "name" in raw:
        payload["name"] = text(raw["name"], limit=120)
    account = raw.get("account", "4111")
    if not isinstance(account, str) or not STATEMENT_ACCOUNT.fullmatch(account):
        fail()
    payload["account"] = account
    currency = raw.get("currency", "echivalent")
    if not isinstance(currency, str) or not (currency in ("lei", "echivalent") or CURRENCY.fullmatch(currency)):
        fail()
    payload["currency"] = currency
    return payload


def fiscal_key(value):
    """The fiscal code without the RO prefix: balances show 10000001, the partner list RO10000001."""
    value = value.strip().upper()
    return value[2:] if value.startswith("RO") else value


@dataclass(frozen=True)
class Request:
    request_id: str
    company: str
    operation: str
    year: int
    month: int
    payload: dict
    revision: int = 1
    replaces: str | None = None

    @classmethod
    def parse(cls, raw):
        fields(
            raw,
            {"version", "request_id", "company", "operation", "year", "month", "payload"},
            {"revision", "replaces"},
        )
        integer(raw["version"], 1, 1)
        op = raw["operation"]
        if not isinstance(op, str) or op not in OPERATIONS:
            fail("CAPABILITY_UNAVAILABLE")
        year, month = integer(raw["year"], 2000, 2100), integer(raw["month"], 1, 12)
        if op == "incoming.invoice.import":
            payload = invoice(raw["payload"], year, month)
        elif op in WRITES:
            payload = incoming(raw["payload"], year, month)
        elif op in CATALOG_WRITES:
            payload = article(raw["payload"])
        elif op in EXPORTS:
            payload = timesheet(raw["payload"], year, month)
        elif op == "customers.statement.read":
            payload = statement_payload(raw["payload"], year, month)
        else:
            payload = read_payload(raw["payload"], op)
        revision = integer(raw.get("revision", 1), 1, 1000000)
        replaces = raw.get("replaces")
        if replaces is not None:
            identifier(replaces)
        if (revision == 1) != (replaces is None) or (revision > 1 and op not in WRITES):
            fail("INVALID_REVISION")
        # A first revision never annuls nor checks a group. (Which operations may be replaced is decided when a request
        # is submitted, so a request a previous release saved still reads back.)
        if (payload.get("annul") or "group" in payload) and revision == 1:
            fail("INVALID_REVISION")
        return cls(
            identifier(raw["request_id"]),
            identifier(raw["company"]),
            op,
            year,
            month,
            payload,
            revision,
            replaces,
        )

    def wire(self):
        data = {"version": 1, **self.__dict__}
        if self.replaces is None:
            data.pop("replaces")
        return data

    @property
    def fingerprint(self):
        data = self.wire()
        del data["request_id"]
        return digest(data)

    @property
    def business_key(self):
        # One article per CodExtern: the same code asked twice is the same job, never a second article.
        if self.operation in CATALOG_WRITES:
            return digest([self.operation, self.payload["code"].casefold()])
        if self.operation not in WRITES:
            return None
        p = self.payload
        return digest(
            [self.year, self.month, self.operation, p["partner"], p["series"], p["number"]]
        )

    @property
    def reservation_keys(self):
        if self.operation not in WRITES:
            return []
        p = self.payload
        if self.operation == "incoming.delivery.import":
            # Suppliers number their own notices independently, so numbers frequently repeat between
            # suppliers within a month. The notice is per supplier, the NIR stays global.
            return [
                digest(
                    [
                        self.year,
                        self.month,
                        "delivery-document",
                        p["partner"],
                        p["series"].casefold(),
                        p["number"],
                    ]
                ),
                digest([self.year, self.month, "receipt-number", p["receipt_number"]]),
            ]
        # A supplier invoice is the supplier's series and number: two suppliers may both issue "F 123".
        return [
            digest([self.year, self.month, "invoice-document", p["partner"], p["series"].casefold(), p["number"]]),
            digest([self.year, self.month, "receipt-number", p["receipt_number"]]),
        ]
