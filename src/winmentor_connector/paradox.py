"""Read-only access to WinMENTOR's Paradox tables, for what DocImpServer does not expose.

The original files are only ever opened for reading, with Windows' default sharing, and read whole
into memory; nothing is written, renamed, locked, repaired or reindexed. A table that changes while
it is read is read again. The parser knows the Paradox 4-7 table layout and only the field types
the tables below use; a table whose header or fields do not match fails, it is never guessed.
"""

import hashlib
import struct
import unicodedata
from datetime import date
from pathlib import Path

from .errors import ConnectorError

# One table in memory at a time, read once whole and once more only to hash it. NPART, the
# largest of those read, is around 8 MiB for large partner tables (thousands of rows).
MAX_TABLE_BYTES = 32 * 1024 * 1024
MAX_ROWS = 200_000
READ_ATTEMPTS = 3
CHUNK = 1024 * 1024

ALPHA, DATE, SHORT, LONG, CURRENCY, NUMBER, LOGICAL, AUTOINC = 1, 2, 3, 4, 5, 6, 9, 0x16
SIZES = {DATE: 4, SHORT: 2, LONG: 4, CURRENCY: 8, NUMBER: 8, LOGICAL: 1, AUTOINC: 4}
KNOWN_TYPES = {ALPHA, *SIZES}
BLOCK_KB = {1, 2, 3, 4, 8, 16, 32}
EMPTY_DATE = date(1899, 12, 30)


def fail():
    raise ConnectorError("PARADOX_FORMAT_UNEXPECTED")


def snapshot(path):
    """The file's bytes, the same in two consecutive reads (WinMENTOR may be writing it). The
    second read is only hashed, so a single copy is held."""
    for _ in range(READ_ATTEMPTS):
        first = _read(path)
        if _digest(path) == hashlib.sha256(first).digest():
            return first
    raise ConnectorError("PARADOX_READ_UNSTABLE")


def _digest(path):
    digest, size = hashlib.sha256(), 0
    try:
        with open(path, "rb") as handle:
            while chunk := handle.read(CHUNK):
                size += len(chunk)
                if size > MAX_TABLE_BYTES:
                    raise ConnectorError("PARADOX_TABLE_TOO_LARGE")
                digest.update(chunk)
    except OSError:
        raise ConnectorError("PARADOX_TABLE_UNAVAILABLE") from None
    return digest.digest()


def _read(path):
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_TABLE_BYTES + 1)
    except OSError:
        raise ConnectorError("PARADOX_TABLE_UNAVAILABLE") from None
    if len(data) > MAX_TABLE_BYTES:
        raise ConnectorError("PARADOX_TABLE_TOO_LARGE")
    return data


def parse(data, wanted, keep=None):
    """Rows of the fields in wanted {name: type}, as dicts; the other fields are skipped. With
    keep, only the rows it accepts are kept."""
    try:
        return _parse(data, wanted, keep)
    except (struct.error, IndexError, ValueError, UnicodeDecodeError, LookupError):
        fail()


def _parse(data, wanted, keep):
    record_size, header_size, file_type, block_kb, count = struct.unpack_from("<HHBBI", data, 0)
    first_block = struct.unpack_from("<H", data, 0x0E)[0]
    field_count = struct.unpack_from("<H", data, 0x21)[0]
    version = data[0x39]
    # Paradox 4 to 7, a primary-keyed or plain table; block sizes as the format defines them.
    if (
        version < 5
        or file_type not in (0, 2)
        or block_kb not in BLOCK_KB
        or not 0 < field_count <= 1024
        or not 0 < record_size <= 4000
        or header_size < 0x78 + 2 * field_count
    ):
        fail()
    encoding = f"cp{struct.unpack_from('<H', data, 0x6A)[0]}"
    "".encode(encoding)  # an unknown code page fails here, as a format error
    types = list(struct.unpack_from(f"<{2 * field_count}B", data, 0x78))
    layout, offset = [], 0
    for i in range(field_count):
        kind, size = types[2 * i], types[2 * i + 1]
        layout.append((kind, size, offset))
        offset += size
    if offset != record_size:
        fail()
    # After the field types: a pointer to the table name, one per field name, the table name, then
    # the field names, each ended by a zero byte.
    position = 0x78 + 2 * field_count + 4 + 4 * field_count
    position += 261 if version >= 12 else 79
    field_names = []
    for _ in range(field_count):
        end = data.index(b"\0", position, header_size)
        field_names.append(data[position:end].decode(encoding))
        position = end + 1
    columns = {}
    for name, kind in wanted.items():
        if field_names.count(name) != 1:
            fail()
        found = layout[field_names.index(name)]
        if found[0] != kind or (kind in SIZES and found[1] != SIZES[kind]):
            fail()
        columns[name] = found
    block_size = block_kb * 1024
    if count > MAX_ROWS:
        raise ConnectorError("PARADOX_TABLE_TOO_LARGE")
    rows, block, seen, seen_rows = [], first_block, set(), 0
    while block:
        if block in seen:
            fail()
        seen.add(block)
        start = header_size + (block - 1) * block_size
        if start + block_size > len(data):
            fail()
        following, _, last = struct.unpack_from("<HHh", data, start)
        if last >= 0:
            if last % record_size or last + record_size > block_size - 6:
                fail()
            for at in range(start + 6, start + 6 + last + record_size, record_size):
                seen_rows += 1
                if seen_rows > count:
                    fail()
                row = {
                    name: _value(data[at + off : at + off + size], kind, encoding)
                    for name, (kind, size, off) in columns.items()
                }
                if keep is None or keep(row):
                    rows.append(row)
        block = following
    if seen_rows != count:
        fail()
    return rows


def _value(raw, kind, encoding):
    if kind == ALPHA:
        # A byte outside the table's Windows code page is a character issue, not a layout mismatch
        # (e.g. a UTF-8 foreign partner name stored in a CP1250/1252 field). Replace it and keep the row.
        return raw.split(b"\0", 1)[0].decode(encoding, "replace") or None
    if not any(raw):
        return None
    if kind == LOGICAL:
        return raw[0] == 0x81
    if kind in (CURRENCY, NUMBER):
        # Big-endian, sign bit flipped for positives and every bit inverted for negatives.
        flipped = bytes([raw[0] ^ 0x80]) + raw[1:] if raw[0] & 0x80 else bytes(b ^ 0xFF for b in raw)
        return struct.unpack(">d", flipped)[0]
    value = int.from_bytes(raw, "big") ^ (1 << (8 * len(raw) - 1))
    value -= (1 << (8 * len(raw))) if value >= 1 << (8 * len(raw) - 1) else 0
    return date.fromordinal(value) if kind == DATE else value


def table(directory, name, wanted, keep=None):
    """The table's rows; the file name is matched without regard to case, as Windows does."""
    folder = Path(directory)
    try:
        matches = [p for p in folder.iterdir() if p.name.casefold() == f"{name}.db".casefold()]
    except OSError:
        raise ConnectorError("PARADOX_TABLE_UNAVAILABLE") from None
    if len(matches) != 1 or not matches[0].is_file():
        raise ConnectorError("PARADOX_TABLE_UNAVAILABLE")
    return parse(snapshot(matches[0]), wanted, keep)


def money(value):
    return f"{round(value or 0.0, 2):.2f}".replace(".", ",").replace("-0,00", "0,00")


def _references(partners, accounts, currencies, partner_code, account_code, currency_code):
    """A row's partner, account symbol and currency name. A partner ID absent from NPART (e.g. an
    orphaned bank-statement reference on account 581) does not abort the whole read: the row is returned
    with an empty fiscal code and a placeholder name so the caller can display or filter it by account.
    An account or currency that is not found still stops it: the row could not be placed, and dropping it
    could hide a balance."""
    symbol, name = accounts.get(account_code), currencies.get(currency_code or 0)
    if not symbol or not name:
        raise ConnectorError("PARADOX_REFERENCE_MISSING")
    partner = partners.get(partner_code) or {
        "CodFiscal": "", "Denumire": f"Partener {partner_code or 0} negasit in WinMENTOR"}
    return partner, symbol, name


def account_balances(data_dir, company, year, month):
    """One row per partner and account with a balance in the month: fiscal code; account symbol;
    currency name; balance in lei; balance in currency; partner name. From the month's SoldPart
    (balances at the end of the month, the month's documents included), the month's chart of
    accounts, and the company's partners and currencies. Balances under half a ban are left out.
    """
    root = Path(data_dir) / company
    month_dir = root / f"{year:04}_{month:02}"
    balances = table(
        month_dir,
        "SoldPart",
        {"Cod": LONG, "Cont": SHORT, "Moneda": SHORT, "SoldLei": NUMBER, "SoldValuta": NUMBER},
    )
    accounts = {r["Cod"]: r["Simbol"] for r in table(month_dir, "NCONT", {"Cod": SHORT, "Simbol": ALPHA})}
    currencies = {
        r["Cod"]: r["Denumire"] for r in table(root, "NMONEDE", {"Cod": SHORT, "Denumire": ALPHA})
    }
    present = {r["Cod"] for r in balances}
    partners = {
        r["Cod"]: r
        for r in table(
            root,
            "NPART",
            {"Cod": LONG, "CodFiscal": ALPHA, "Denumire": ALPHA},
            keep=lambda r: r["Cod"] in present,
        )
    }
    result = []
    for r in balances:
        lei, currency = r["SoldLei"] or 0.0, r["SoldValuta"] or 0.0
        if abs(lei) < 0.005 and abs(currency) < 0.005:
            continue
        partner, symbol, name = _references(partners, accounts, currencies, r["Cod"], r["Cont"], r["Moneda"])
        result.append(
            ";".join(
                [
                    _clean(partner["CodFiscal"] or ""),
                    _clean(symbol),
                    _clean(name),
                    money(lei),
                    money(currency),
                    _clean(partner["Denumire"] or ""),
                ]
            )
        )
    return result


def obligations(data_dir, company, year, month):
    """One row per document or payment still open at the end of the month, the ones WinMENTOR's
    own schedules list ("Obligatii de plata", the partners' balances per document): fiscal code;
    account symbol; currency name; Document (an invoice, a receipt, a note, from ObligPI) or Plata
    (a payment not yet set against an invoice, from ObligF); WinMENTOR's numeric type; document
    as WinMENTOR shows it (prefix and number, e.g. F.ABC501); date; due date (documents only);
    value; amount left; partner name. Amounts as WinMENTOR keeps them, positive. DocImpServer's
    GetSolduriFurn leaves out the invoices on a supplier's delivery notes (type 9); these do not.
    Rows with under half a ban left are left out.
    """
    root = Path(data_dir) / company
    month_dir = root / f"{year:04}_{month:02}"
    common = {"Part": LONG, "Moneda": SHORT, "Cont": SHORT, "Doc": ALPHA, "NrDoc": LONG,
              "DataDoc": DATE, "Valoare": NUMBER, "Rest": NUMBER}

    def open_only(row):
        return abs(row["Rest"] or 0.0) >= 0.005

    documents = table(month_dir, "ObligPI", {**common, "TipDoc": SHORT, "Termen": DATE}, open_only)
    payments = table(month_dir, "ObligF", {**common, "TipTranz": SHORT}, open_only)
    accounts = {r["Cod"]: r["Simbol"] for r in table(month_dir, "NCONT", {"Cod": SHORT, "Simbol": ALPHA})}
    currencies = {
        r["Cod"]: r["Denumire"] for r in table(root, "NMONEDE", {"Cod": SHORT, "Denumire": ALPHA})
    }
    present = {r["Part"] for r in documents + payments}
    partners = {
        r["Cod"]: r
        for r in table(
            root,
            "NPART",
            {"Cod": LONG, "CodFiscal": ALPHA, "Denumire": ALPHA},
            keep=lambda r: r["Cod"] in present,
        )
    }
    result = []
    for kind, rows, type_field in (("Document", documents, "TipDoc"), ("Plata", payments, "TipTranz")):
        for r in rows:
            partner, symbol, name = _references(partners, accounts, currencies, r["Part"], r["Cont"], r["Moneda"])
            number = (r["Doc"] or "").strip() + (str(r["NrDoc"]) if r["NrDoc"] else "")
            result.append(
                ";".join(
                    [
                        _clean(partner["CodFiscal"] or ""),
                        _clean(symbol),
                        _clean(name),
                        kind,
                        str(r[type_field] or 0),
                        _clean(number),
                        _day(r["DataDoc"]),
                        _day(r.get("Termen")),
                        money(r["Valoare"]),
                        money(r["Rest"]),
                        _clean(partner["Denumire"] or ""),
                    ]
                )
            )
    return result


def notices(data_dir, company, year, month, partner, number):
    """The delivery notes (type 2) of a supplier with this number in the month, annulled ones too:
    [{"code": CodDoc, "annulled": bool}]. partner is the fiscal code as WinMENTOR stores it."""
    month_dir = Path(data_dir) / company / f"{year:04}_{month:02}"
    rows = table(
        month_dir,
        "INTRARI",
        {"CodDoc": LONG, "TipDoc": SHORT, "NrDoc": LONG, "CodFiscal": ALPHA, "Anulat": LOGICAL},
        keep=lambda r: r["TipDoc"] == 2 and r["NrDoc"] == number,
    )
    return [
        {"code": r["CodDoc"], "annulled": bool(r["Anulat"])}
        for r in rows
        if (r["CodFiscal"] or "").strip() == partner
    ]


def live_notices(data_dir, company, year, month, partner, numbers):
    """The live delivery notes (type 2) of a supplier with these numbers in the month, in one read of the table:
    {number: [CodDoc, ...]}. partner is the fiscal code as WinMENTOR stores it."""
    month_dir = Path(data_dir) / company / f"{year:04}_{month:02}"
    wanted = set(numbers)
    found = {}
    for r in table(
        month_dir,
        "INTRARI",
        {"CodDoc": LONG, "TipDoc": SHORT, "NrDoc": LONG, "CodFiscal": ALPHA, "Anulat": LOGICAL},
        keep=lambda r: r["TipDoc"] == 2 and r["NrDoc"] in wanted and not r["Anulat"],
    ):
        if (r["CodFiscal"] or "").strip() == partner:
            found.setdefault(r["NrDoc"], []).append(r["CodDoc"])
    return found


def reentered_notices(data_dir, company, notes, months):
    """The numbers of the live delivery notes ({(year, month): [CodDoc, ...]}) that were deleted and entered again:
    WinMENTOR's log of deleted documents (LOG1) of one of months has a note of the same supplier and number under
    another CodDoc. DocImpServer can otherwise link an invoice line to the deleted delivery note."""
    live = {}
    for (year, month), codes in notes.items():
        codes = set(codes)
        for r in table(
            Path(data_dir) / company / f"{year:04}_{month:02}", "INTRARI", {"CodDoc": LONG, "NrDoc": LONG, "Part": LONG},
            keep=lambda r, codes=codes: r["CodDoc"] in codes,
        ):
            live[(r["NrDoc"], r["Part"])] = (year, month, r["CodDoc"])
    found = set()
    for year, month in months:
        for r in table(
            Path(data_dir) / company / f"{year:04}_{month:02}", "LOG1",
            {"CodParinte": LONG, "Tabla": ALPHA, "TipDoc": LONG, "NrDoc": LONG, "Part": LONG},
            keep=lambda r: (r["Tabla"] or "").strip().casefold() == "intrari" and r["TipDoc"] == 2,
        ):
            note = live.get((r["NrDoc"], r["Part"]))
            # CodDoc is per month: the same code in another month is another document.
            if note and note != (year, month, r["CodParinte"]):
                found.add(r["NrDoc"])
    return sorted(found)


def supplier_invoices(data_dir, company, year, month, partner, series, number):
    """The supplier invoices (type 1, or 9 on delivery notes) with this series and number in the month,
    annulled ones too: [{"code", "type", "annulled", "operated", "value", "vat", "lines"}]. partner is the fiscal code
    as WinMENTOR stores it; value is the total with VAT, as WinMENTOR keeps it."""
    month_dir = Path(data_dir) / company / f"{year:04}_{month:02}"
    rows = [
        r
        for r in table(
            month_dir,
            "INTRARI",
            {"CodDoc": LONG, "TipDoc": SHORT, "SerieDoc": ALPHA, "NrDoc": LONG, "CodFiscal": ALPHA,
             "Anulat": LOGICAL, "Operat": LOGICAL, "ValDoc": NUMBER, "TVADoc": NUMBER},
            keep=lambda r: r["TipDoc"] in (1, 9) and (r["NrDoc"] or 0) == number
            and (r["SerieDoc"] or "").strip().casefold() == series.casefold(),
        )
        if (r["CodFiscal"] or "").strip() == partner
    ]
    if not rows:
        return []
    codes = {r["CodDoc"] for r in rows}
    lines = {}
    for line in table(
        month_dir, "INTRARI1",
        {"CodParinte": LONG, "Cant": NUMBER, "Pret": NUMBER, "TipSursa": ALPHA, "Sursa": LONG},
        keep=lambda r: r["CodParinte"] in codes,
    ):
        # Quantity, price, and the delivery note the line is on (source AE: the note's CodDoc), or None.
        on_note = (line["TipSursa"] or "").strip() == "AE" and bool(line["Sursa"])
        lines.setdefault(line["CodParinte"], []).append(
            (line["Cant"] or 0.0, line["Pret"] or 0.0, line["Sursa"] if on_note else None)
        )
    return [
        {"code": r["CodDoc"], "type": r["TipDoc"], "annulled": bool(r["Anulat"]), "operated": bool(r["Operat"]),
         "value": r["ValDoc"] or 0.0,
         "vat": r["TVADoc"] or 0.0, "lines": lines.get(r["CodDoc"], [])}
        for r in rows
    ]


def invoices_on(data_dir, company, year, month, codes, until):
    """The invoices on these delivery notes (type 9 lines whose source is the note), from the note's
    month to until's month: ["F.SERIE NR/dd.mm.yyyy"]. A month folder that does not exist is one
    WinMENTOR has not opened yet. An annulled invoice does not count."""
    return [label for _, _, _, label in invoice_documents_on(data_dir, company, year, month, codes, until)]


def invoice_documents_on(data_dir, company, year, month, codes, until):
    """As invoices_on, each invoice with its identity: [(year, month, CodDoc, label)]."""
    codes = set(codes)
    found = []
    y, m = year, month
    while (y, m) <= (until.year, until.month):
        month_dir = Path(data_dir) / company / f"{y:04}_{m:02}"
        if month_dir.is_dir():
            parents = {
                r["CodParinte"]
                for r in table(
                    month_dir,
                    "INTRARI1",
                    {"CodParinte": LONG, "TipSursa": ALPHA, "Sursa": LONG},
                    keep=lambda r: (r["TipSursa"] or "").strip() == "AE" and r["Sursa"] in codes,
                )
            }
            if parents:
                for r in table(
                    month_dir,
                    "INTRARI",
                    {"CodDoc": LONG, "NrDoc": LONG, "SerieDoc": ALPHA, "Data": DATE, "Anulat": LOGICAL},
                    keep=lambda r: r["CodDoc"] in parents,
                ):
                    if not r["Anulat"]:
                        found.append((y, m, r["CodDoc"],
                            f"F.{_clean((r['SerieDoc'] or '').strip())}{r['NrDoc'] or ''}/{_day(r['Data'])}"))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return found


def _day(value):
    """dd.mm.yyyy, as DocImpServer writes dates; empty for none or WinMENTOR's empty 30.12.1899."""
    return "" if value is None or value == EMPTY_DATE else value.strftime("%d.%m.%Y")


def _clean(value):
    return value.replace(";", ",").replace("\r", " ").replace("\n", " ").strip()


def catalog(data_dir, company, year, month, name):
    """The article nomenclature read directly from Paradox tables, one semicolon row each:

    Articole: Cod; CodExtern; name; unit; S (service) or D (good); accounting type code (a good's, from
      IOART) or empty; account symbol (a service's, from NCONT) or empty; VAT percent of the month.
    ArticoleFurnizori: article Cod; supplier's fiscal code; the supplier's own name of the item; its code. What
      WinMENTOR remembered when the accountants took supplier invoices from SPV (NARTFURN).
    TipuriContabile: code; name; symbol (empty when none is set); stock account; expense account.
    Conturi: account symbol; name; class.
    """
    root = Path(data_dir) / company
    month_dir = root / f"{year:04}_{month:02}"
    # The company's own tables only: no month needed.
    if name == "ArticoleFurnizori":
        known = table(root, "NARTFURN", {"Art": LONG, "Part": LONG, "Denumire": ALPHA, "CodExtern": ALPHA})
        wanted = {r["Part"] for r in known}
        partners = {r["Cod"]: r["CodFiscal"] for r in table(root, "NPART", {"Cod": LONG, "CodFiscal": ALPHA},
                                                            keep=lambda r: r["Cod"] in wanted)}
        return [";".join([str(r["Art"]), _clean(partners.get(r["Part"]) or ""), _clean(r["Denumire"] or ""),
                          _clean(r["CodExtern"] or "")]) for r in known if r["Art"] and r["Denumire"]]
    accounts = {r["Cod"]: r for r in table(month_dir, "NCONT", {"Cod": SHORT, "Simbol": ALPHA, "Denumire": ALPHA, "Clasa": SHORT})}
    if name == "Conturi":
        return [";".join([_clean(r["Simbol"] or ""), _clean(r["Denumire"] or ""), str(r["Clasa"] or "")])
                for r in accounts.values() if r["Cod"] and r["Simbol"]]
    types = {r["Cod"]: r for r in table(month_dir, "IOART", {"Cod": SHORT, "Denumire": ALPHA, "Simbol": ALPHA,
                                                             "Cont": SHORT, "Cheltuieli": SHORT})}
    symbol = lambda code: (accounts.get(code) or {}).get("Simbol") or ""  # noqa: E731
    if name == "TipuriContabile":
        return [";".join([str(r["Cod"]), _clean(r["Denumire"] or ""), _clean(r["Simbol"] or ""), _clean(symbol(r["Cont"])),
                          _clean(symbol(r["Cheltuieli"]))]) for r in types.values() if r["Cod"]]
    if name != "Articole":
        raise ConnectorError("CAPABILITY_UNAVAILABLE")
    units = {r["Cod"]: r["Denumire"] for r in table(root, "NUM", {"Cod": LONG, "Denumire": ALPHA})}
    rates = {r["Cod"]: r["Procent"] for r in table(month_dir, "NTVA", {"Cod": SHORT, "Procent": NUMBER})}
    vat = {r["Art"]: rates.get(r["TVA"]) for r in table(month_dir, "NART1", {"Art": LONG, "TVA": SHORT})}
    rows = []
    for r in table(root, "NART", {"Cod": LONG, "Denumire": ALPHA, "CodExtern": ALPHA, "UM": SHORT,
                                  "TipArticol": ALPHA, "ContImplicit": SHORT}):
        if not r["Cod"]:
            continue
        default = r["ContImplicit"] or 0
        kind = "S" if r["TipArticol"] == "S" else "D"
        accounting = str(default) if kind == "D" and default in types else ""
        account = symbol(default) if kind == "S" or default not in types else ""
        rate = vat.get(r["Cod"])
        rows.append(";".join([str(r["Cod"]), _clean(r["CodExtern"] or ""), _clean(r["Denumire"] or ""),
                              _clean(units.get(r["UM"]) or ""), kind, accounting, _clean(account),
                              "" if rate is None else f"{rate:g}"]))
    return rows


def article(data_dir, company, code):
    """The articles WinMENTOR holds with this CodExtern, as written: Cod, name, unit code, kind, default account."""
    return table(Path(data_dir) / company, "NART",
                 {"Cod": LONG, "Denumire": ALPHA, "CodExtern": ALPHA, "UM": SHORT, "TipArticol": ALPHA, "ContImplicit": SHORT},
                 keep=lambda r: (r["CodExtern"] or "").casefold() == code.casefold())


def unit_code(data_dir, company, name):
    found = [r["Cod"] for r in table(Path(data_dir) / company, "NUM", {"Cod": LONG, "Denumire": ALPHA})
             if (r["Denumire"] or "").casefold() == name.casefold()]
    return found[0] if len(found) == 1 else None


def default_code(data_dir, company, year, month, account=None, accounting_type=None):
    """The ContImplicit WinMENTOR gives an article: a service's account (NCONT, by symbol) or a good's
    accounting type (IOART, by its symbol). None when absent or not unique."""
    month_dir = Path(data_dir) / company / f"{year:04}_{month:02}"
    if account is not None:
        found = [r["Cod"] for r in table(month_dir, "NCONT", {"Cod": SHORT, "Simbol": ALPHA}) if r["Cod"] and r["Simbol"] == account]
    else:
        found = [r["Cod"] for r in table(month_dir, "IOART", {"Cod": SHORT, "Simbol": ALPHA})
                 if r["Cod"] and (r["Simbol"] or "").casefold() == accounting_type.casefold()]
    return found[0] if len(found) == 1 else None


# The partner statement ("Fisa analitica partener", 0.1.19). WinMENTOR has no table of it and DocImpServer no
# method: it is rebuilt from the month's documents, matching WinMENTOR's own report. Verified across
# multi-month datasets on account 4111: the opening balance plus
# these rows is the month's SoldPart, in lei, in currency and in the lei equivalent of currency.
STATEMENT_CURRENCY_MODES = ("lei", "echivalent")
INVOICE_TYPES = {19: "F", 22: "Iv", 26: "F"}  # 20 (delivery notes) go to 418, 24 (bonuri de consum) nowhere
STATEMENT_PARTNERS_MAX = 20
_INVOICE_FIELDS = {"CodDoc": LONG, "TipDoc": SHORT, "Anulat": LOGICAL, "PrefixDoc": ALPHA, "NrDoc": LONG, "Zi": SHORT,
                   "Part": LONG, "ValDoc": NUMBER, "Moneda": SHORT, "Curs": NUMBER, "SerieDoc": ALPHA}


def _months(first, last):
    index, end = first[0] * 12 + first[1] - 1, last[0] * 12 + last[1] - 1
    while index <= end:
        yield index // 12, index % 12 + 1
        index += 1


def _name_key(value):
    """A name as people write it either way: no case, diacritics or dots ("S.R.L." is "SRL"), words in any order
    ("POPESCU ION-MIHAI" is "Ion-Mihai Popescu")."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", (value or "").casefold()) if not unicodedata.combining(c))
    return " ".join(sorted(plain.replace(".", "").replace(",", " ").split()))


def statement_partners(data_dir, company, fiscal_code=None, name=None):
    """The partners a statement is asked for: by fiscal code (a person's CNP too), else by name, as
    WinMENTOR may hold one customer more than once."""
    from .models import fiscal_key

    root = Path(data_dir) / company
    wanted_code = fiscal_key(fiscal_code) if fiscal_code else None
    wanted_name = _name_key(name) if name else None
    rows = table(root, "NPART", {"Cod": LONG, "CodFiscal": ALPHA, "Denumire": ALPHA})
    found = [r for r in rows if r["Cod"] and wanted_code and fiscal_key(r["CodFiscal"] or "") == wanted_code]
    if not found and wanted_name:
        found = [r for r in rows if r["Cod"] and _name_key(r["Denumire"]) == wanted_name]
    if len(found) > STATEMENT_PARTNERS_MAX:
        raise ConnectorError("TOO_MANY_PARTNERS")
    return found


def statement(data_dir, company, codes, first, last, account="4111", currency="echivalent"):
    """The rows of WinMENTOR's partner statement for these partners (NPART codes), months first..last
    inclusive, on one account. currency: "lei" (documents in lei only), "echivalent" (every currency, in lei,
    with the month-end revaluations) or a currency symbol, e.g. "EUR" (that currency, in it).

    Partners: code; fiscal code; name; opening balance (SoldPart of the month before first, 0 when that
    month is not kept); closing balance as WinMENTOR holds it (SoldPart of last).
    Rows: code; date; type; number; value; currency symbol of the value; debit; credit. In date order, a
    day's invoices before its payments, compensations and revaluations, as WinMENTOR prints them."""
    root = Path(data_dir) / company
    codes = set(codes)
    currencies = {r["Cod"]: r for r in table(root, "NMONEDE", {"Cod": SHORT, "Simbol": ALPHA})}
    if currency in STATEMENT_CURRENCY_MODES:
        only = 0 if currency == "lei" else None
    else:
        matches = [c for c, r in currencies.items() if c > 0 and (r["Simbol"] or "").casefold() == currency.casefold()]
        if len(matches) != 1:
            raise ConnectorError("CURRENCY_NOT_FOUND")
        only = matches[0]
    in_lei = only is None or only == 0
    symbol = lambda code: (currencies.get(code or 0) or {}).get("Simbol") or "?"  # noqa: E731

    def wanted(code):
        return only is None or (code or 0) == only

    def lei(value, rate, code):
        # A document's lei value to the ban, as WinMENTOR keeps it; only the revaluations carry more decimals.
        return round((value or 0.0) * (rate or 0.0), 2) if (code or 0) and in_lei else value or 0.0

    def balances(year, month):
        month_dir = root / f"{year:04}_{month:02}"
        if not month_dir.is_dir():
            return None
        cont = [c for c, s in _accounts(month_dir).items() if s == account]
        out = {}
        for r in table(month_dir, "SoldPart",
                       {"Cod": LONG, "Cont": SHORT, "Moneda": SHORT, "SoldLei": NUMBER, "SoldValuta": NUMBER},
                       keep=lambda r: r["Cod"] in codes):
            if r["Cont"] in cont and wanted(r["Moneda"]):
                out[r["Cod"]] = out.get(r["Cod"], 0.0) + ((r["SoldLei"] if in_lei else r["SoldValuta"]) or 0.0)
        return out

    before = first[0] * 12 + first[1] - 2
    opening = balances(before // 12, before % 12 + 1) or {}
    closing = None
    rows = []
    for year, month in _months(first, last):
        month_dir = root / f"{year:04}_{month:02}"
        if not month_dir.is_dir():
            raise ConnectorError("PARADOX_TABLE_UNAVAILABLE")
        accounts = _accounts(month_dir)
        cont = {c for c, s in accounts.items() if s == account}
        day = lambda d: date(year, month, d).isoformat()  # noqa: E731
        if account == "4111":
            for r in table(month_dir, "IESIRI", _INVOICE_FIELDS, keep=lambda r: r["Part"] in codes):
                if r["Anulat"] or r["TipDoc"] not in INVOICE_TYPES or not wanted(r["Moneda"]):
                    continue
                kind = INVOICE_TYPES[r["TipDoc"]] + "." + (r["SerieDoc"] or "").strip()
                value = r["ValDoc"] or 0.0
                rows.append((r["Part"], day(r["Zi"]), 0, kind, str(r["NrDoc"] or ""), value, symbol(r["Moneda"]),
                             lei(value, r["Curs"], r["Moneda"]), 0.0))
        lines = {(r["CodParinte"], r["IndexLocal"]): r for r in table(
            month_dir, "TREZOR1", {"CodParinte": LONG, "IndexLocal": SHORT, "TipTranz": SHORT, "TipDoc": ALPHA,
                                   "NrDoc": LONG, "DataDoc": DATE, "ValDoc": NUMBER, "CodTranz": LONG},
            keep=lambda r: r["CodTranz"] in codes)}
        payment_currency = _payment_currencies(month_dir, codes)
        # One row per payment line and what it settles (documents, or an advance left over), as WinMENTOR
        # prints it, however many documents the line settles; the value is the whole line's.
        paid = {}
        for a in table(month_dir, "TREZOR2", {"CodParinte": LONG, "IndexDoc": SHORT, "Tipdoc": SHORT, "CodDoc": LONG,
                                              "TipTranz": LONG, "Suma": NUMBER, "Curs_TVA": NUMBER},
                       keep=lambda r: r["TipTranz"] in cont):
            key = (a["CodParinte"], a["IndexDoc"])
            line = lines.get(key)
            if line is None:
                continue
            rate = a["Curs_TVA"] if a["Curs_TVA"] and a["Curs_TVA"] > 1.5 else None
            code = payment_currency.get(line["CodTranz"], 23) if rate else 0
            if not wanted(code):
                continue
            settles = 0 if a["Tipdoc"] in INVOICE_TYPES else a["Tipdoc"] or 0
            group = (key, -settles, code)
            paid[group] = paid.get(group, 0.0) + lei(a["Suma"], rate, code)
        for (key, _, code), amount in sorted(paid.items()):
            line = lines[key]
            value = line["ValDoc"] or 0.0
            when = line["DataDoc"] if line["DataDoc"] and line["DataDoc"] != EMPTY_DATE else date(year, month, 1)
            # Money paid back to a customer is a negative credit on WinMENTOR's statement, not a debit.
            credit = amount if line["TipTranz"] == 1 else -amount
            rows.append((line["CodTranz"], when.isoformat(), 1, (line["TipDoc"] or "").strip(), str(line["NrDoc"] or 0),
                         value, symbol(code), 0.0, credit))
        headers = {r["Cod"]: r for r in table(month_dir, "COMPENS", {"Cod": LONG, "NrPv": LONG, "ZiPv": SHORT,
                                                                      "PartD": LONG, "PartC": LONG},
                                              keep=lambda r: r["PartD"] in codes or r["PartC"] in codes)}
        for r in table(month_dir, "COMPENS1", {"Cod": LONG, "Tip": ALPHA, "Moneda": SHORT, "Cont": SHORT,
                                               "Curs": NUMBER, "Suma": NUMBER},
                       keep=lambda r: r["Cod"] in headers and r["Cont"] in cont):
            header = headers[r["Cod"]]
            # The paying side ("E") is the partner credited, the other ("I") the one debited.
            partner = header["PartC"] if r["Tip"] == "E" else header["PartD"]
            if partner not in codes or not wanted(r["Moneda"]):
                continue
            value = r["Suma"] or 0.0
            amount = lei(value, r["Curs"], r["Moneda"])
            debit, credit = (0.0, amount) if r["Tip"] == "E" else (amount, 0.0)
            rows.append((partner, day(header["ZiPv"] or 1), 2, "PV", str(header["NrPv"] or ""), value,
                         symbol(r["Moneda"]), debit, credit))
        if only is None:
            for r in table(month_dir, "REGULAR", {"CodSursa": LONG, "TipSursa": SHORT, "Zi": SHORT, "SoldReg": NUMBER,
                                                  "EchivValuta": NUMBER, "Curs": NUMBER, "Moneda": SHORT},
                           keep=lambda r: r["CodSursa"] in codes and r["TipSursa"] in cont):
                # Printed even when nothing changed, as WinMENTOR does.
                change = (r["EchivValuta"] or 0.0) * (r["Curs"] or 0.0) - (r["SoldReg"] or 0.0)
                rows.append((r["CodSursa"], day(r["Zi"] or 1), 3, "Reg", "", r["EchivValuta"] or 0.0, "EchivLei",
                             max(change, 0.0), max(-change, 0.0)))
        closing = balances(year, month)
    names = {r["Cod"]: r for r in table(root, "NPART", {"Cod": LONG, "CodFiscal": ALPHA, "Denumire": ALPHA},
                                        keep=lambda r: r["Cod"] in codes)}
    partners = [";".join([str(c), _clean((names.get(c) or {}).get("CodFiscal") or ""),
                          _clean((names.get(c) or {}).get("Denumire") or ""), money(opening.get(c, 0.0)),
                          money((closing or {}).get(c, 0.0))]) for c in sorted(codes)]
    rows.sort(key=lambda r: (r[1], r[2]))
    out = [";".join([str(r[0]), _day(date.fromisoformat(r[1])), _clean(r[3]), _clean(r[4]), money(r[5]), _clean(r[6]),
                     exact(r[7]), exact(r[8])]) for r in rows]
    return partners, out


def exact(value):
    """An amount with four decimals, for sums the reader rounds itself."""
    return f"{value or 0.0:.4f}".replace(".", ",").replace("-0,0000", "0,0000")


def _accounts(month_dir):
    return {r["Cod"]: r["Simbol"] for r in table(month_dir, "NCONT", {"Cod": SHORT, "Simbol": ALPHA})}


def _payment_currencies(month_dir, codes):
    """A partner's currency for payments in currency, which TREZOR2 does not name: the one other than lei it
    holds a balance in this month, EUR (23) when none or several."""
    found = {}
    for r in table(month_dir, "SoldPart", {"Cod": LONG, "Moneda": SHORT}, keep=lambda r: r["Cod"] in codes):
        if r["Moneda"]:
            found.setdefault(r["Cod"], set()).add(r["Moneda"])
    return {c: next(iter(m)) for c, m in found.items() if len(m) == 1}
