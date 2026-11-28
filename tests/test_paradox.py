"""WinMENTOR's Paradox tables, read only: the parser, the balances per account, the read."""
import struct
from datetime import date

import pytest

from winmentor_connector import adapter, paradox
from winmentor_connector.config import Config
from winmentor_connector.errors import ConnectorError
from winmentor_connector.models import Request

ALPHA, DATE, SHORT, LONG, NUMBER = (
    paradox.ALPHA, paradox.DATE, paradox.SHORT, paradox.LONG, paradox.NUMBER,
)


def encode(kind, size, value):
    if value is None:
        return b"\0" * size
    if kind == ALPHA:
        return value.encode("cp1252").ljust(size, b"\0")
    if kind == NUMBER:
        raw = struct.pack(">d", value)
        return bytes([raw[0] ^ 0x80]) + raw[1:] if value >= 0 else bytes(b ^ 0xFF for b in raw)
    number = value.toordinal() if kind == DATE else value
    return ((number + (1 << (8 * size))) % (1 << (8 * size)) ^ (1 << (8 * size - 1))).to_bytes(
        size, "big"
    )


def build(fields, rows, block_kb=1, per_block=None):
    """A Paradox 7 table as WinMENTOR writes it: header, then chained data blocks."""
    record = sum(size for _, _, size in fields)
    header_size = 0x800
    head = bytearray(header_size)
    blocks = []
    per_block = per_block or (block_kb * 1024 - 6) // record
    for start in range(0, len(rows), per_block):
        chunk = rows[start : start + per_block]
        body = b"".join(
            encode(kind, size, row[name]) for row in chunk for name, kind, size in fields
        )
        blocks.append(((len(chunk) - 1) * record, body))
    data = bytearray()
    for i, (last, body) in enumerate(blocks):
        following = i + 2 if i + 1 < len(blocks) else 0
        block = struct.pack("<HHh", following, i, last) + body
        data += block.ljust(block_kb * 1024, b"\0")
    struct.pack_into("<HHBBI", head, 0, record, header_size, 0, block_kb, len(rows))
    struct.pack_into("<H", head, 0x0E, 1 if blocks else 0)
    struct.pack_into("<H", head, 0x21, len(fields))
    head[0x39] = 12
    struct.pack_into("<H", head, 0x6A, 1252)
    at = 0x78
    for _, kind, size in fields:
        head[at : at + 2] = bytes([kind, size])
        at += 2
    at += 4 + 4 * len(fields) + 261
    for name, _, _ in fields:
        head[at : at + len(name) + 1] = name.encode() + b"\0"
        at += len(name) + 1
    return bytes(head) + bytes(data)


SOLDPART = [("Cod", LONG, 4), ("Cont", SHORT, 2), ("Moneda", SHORT, 2),
            ("SoldLei", NUMBER, 8), ("SoldValuta", NUMBER, 8)]


def company(tmp_path, balances, period="2026_11"):
    month = tmp_path / "DEMO26" / period
    month.mkdir(parents=True)
    (month / "SoldPart.DB").write_bytes(build(SOLDPART, balances, per_block=2))
    (month / "NCONT.db").write_bytes(build([("Cod", SHORT, 2), ("Simbol", ALPHA, 30)], [
        {"Cod": 1, "Simbol": "4111"}, {"Cod": 2, "Simbol": "461.2"}, {"Cod": 3, "Simbol": "4118"},
    ]))
    (tmp_path / "DEMO26" / "NMONEDE.DB").write_bytes(
        build([("Cod", SHORT, 2), ("Denumire", ALPHA, 30)], [
            {"Cod": 0, "Denumire": "Lei"}, {"Cod": 25, "Denumire": "USD"},
        ])
    )
    (tmp_path / "DEMO26" / "NPART.DB").write_bytes(build(
        [("Cod", LONG, 4), ("Denumire", ALPHA, 100), ("CodFiscal", ALPHA, 25)],
        [
            {"Cod": 10, "Denumire": "ALFA; SRL", "CodFiscal": "RO10000004"},
            {"Cod": 11, "Denumire": "BETA SA", "CodFiscal": "10000005"},
            {"Cod": 12, "Denumire": "GAMMA", "CodFiscal": "TR9000000001"},
        ],
    ))


OBLIG = [("Part", LONG, 4), ("Moneda", SHORT, 2), ("Cont", SHORT, 2), ("Doc", ALPHA, 20),
         ("NrDoc", LONG, 4), ("DataDoc", DATE, 4), ("Valoare", NUMBER, 8), ("Rest", NUMBER, 8)]
OBLIGPI = OBLIG[:2] + [("TipDoc", SHORT, 2)] + OBLIG[2:] + [("Termen", DATE, 4), ("Curs", NUMBER, 8)]
# ObligF keeps its due date as a timestamp, a type the parser does not know: it is not read.
OBLIGF = OBLIG[:2] + [("TipTranz", SHORT, 2)] + OBLIG[2:] + [("Termen", 21, 8)]


def obligations(tmp_path, documents, payments, period="2026_11"):
    month = tmp_path / "DEMO26" / period
    company(tmp_path, [], period)
    (month / "NCONT.db").write_bytes(build([("Cod", SHORT, 2), ("Simbol", ALPHA, 30)], [
        {"Cod": 1, "Simbol": "4111"}, {"Cod": 4, "Simbol": "401"},
    ]))
    (month / "ObligPI.DB").write_bytes(build(OBLIGPI, documents, per_block=2))
    (month / "ObligF.DB").write_bytes(build(OBLIGF, payments))


def document(part, cont, doc, number, day, due, value, rest, tip=9, moneda=0):
    return {"Part": part, "Moneda": moneda, "TipDoc": tip, "Cont": cont, "Doc": doc, "NrDoc": number,
            "DataDoc": day, "Valoare": value, "Rest": rest, "Termen": due, "Curs": 1.0}


def payment(part, cont, doc, number, day, value, rest):
    return {"Part": part, "Moneda": 0, "TipTranz": 201, "Cont": cont, "Doc": doc, "NrDoc": number,
            "DataDoc": day, "Valoare": value, "Rest": rest, "Termen": None}


def balance(cod, cont, lei, currency=0.0, moneda=0):
    return {"Cod": cod, "Cont": cont, "Moneda": moneda, "SoldLei": lei, "SoldValuta": currency}


def test_values_round_trip_across_blocks():
    fields = [("A", ALPHA, 10), ("D", DATE, 4), ("S", SHORT, 2), ("L", LONG, 4), ("N", NUMBER, 8)]
    rows = [
        {"A": "Între", "D": date(2023, 12, 31), "S": -2, "L": -70000, "N": -1804.2},
        {"A": None, "D": None, "S": 7, "L": 2147483647, "N": 0.0},
        {"A": "x", "D": date(2026, 11, 4), "S": -32767, "L": 0, "N": 437000.0},
    ]
    data = build(fields, rows, per_block=2)
    wanted = {name: kind for name, kind, _ in fields}
    assert paradox.parse(data, wanted) == rows
    # An all-zero field is Paradox's empty value; a stored zero has its sign bit set.
    empty = build([("N", NUMBER, 8)], [{"N": None}, {"N": 0.0}])
    assert paradox.parse(empty, {"N": NUMBER}) == [{"N": None}, {"N": 0.0}]


@pytest.mark.parametrize("wanted", [{"Missing": LONG}, {"Cod": ALPHA}, {"SoldLei": SHORT}])
def test_unexpected_fields_fail_instead_of_guessing(wanted):
    with pytest.raises(ConnectorError, match="PARADOX_FORMAT_UNEXPECTED"):
        paradox.parse(build(SOLDPART, [balance(1, 1, 1.0)]), wanted)


def test_damaged_tables_fail():
    data = bytearray(build(SOLDPART, [balance(1, 1, 1.0), balance(2, 1, 2.0)]))
    with pytest.raises(ConnectorError, match="PARADOX_FORMAT_UNEXPECTED"):
        paradox.parse(bytes(data[:0x900]), {"Cod": LONG})
    struct.pack_into("<I", data, 6, 3)  # a record count that the blocks do not hold
    with pytest.raises(ConnectorError, match="PARADOX_FORMAT_UNEXPECTED"):
        paradox.parse(bytes(data), {"Cod": LONG})
    looped = bytearray(build(SOLDPART, [balance(1, 1, 1.0)]))
    struct.pack_into("<H", looped, 0x800, 1)  # a block chained to itself
    with pytest.raises(ConnectorError, match="PARADOX_FORMAT_UNEXPECTED"):
        paradox.parse(bytes(looped), {"Cod": LONG})


def test_balances_per_account(tmp_path):
    company(tmp_path, [
        balance(10, 1, 436999.99999999953),
        balance(11, 3, 20000.0),
        balance(10, 2, -0.004),
        balance(12, 1, 782553.8438, 159298.3500000001, 25),
        balance(11, 2, -14152.38),
    ])
    assert paradox.account_balances(tmp_path, "DEMO26", 2026, 11) == [
        "RO10000004;4111;Lei;437000,00;0,00;ALFA, SRL",
        "10000005;4118;Lei;20000,00;0,00;BETA SA",
        "TR9000000001;4111;USD;782553,84;159298,35;GAMMA",
        "10000005;461.2;Lei;-14152,38;0,00;BETA SA",
    ]


def test_open_documents_per_account(tmp_path):
    obligations(tmp_path, [
        document(10, 4, "F.ABC", 501, date(2026, 10, 27), date(2026, 10, 27), 150000.0, 120000.0),
        document(10, 4, "F.ABC", 502, date(2026, 10, 27), date(2026, 10, 27), 30000.0, 30000.0),
        # Paid: not open any more.
        document(11, 4, "F.XYZ", 7001, date(2026, 10, 28), date(2026, 10, 28), 5000.0, 0.0, tip=1),
        # No number of its own, no due date; a credit note is minus.
        document(11, 4, "F.9900012345", 0, date(2026, 9, 30), date(1899, 12, 30), -300.0, -300.0, 1),
        document(12, 1, "F.CEM", 300, date(2026, 9, 3), None, 70000.0, 40000.0, 19, 25),
    ], [
        payment(11, 4, "Ex", 9, date(2026, 9, 30), 800.0, 800.0),
        payment(12, 4, "EX", 10, date(2026, 10, 28), 100.0, 0.004),
    ])
    assert paradox.obligations(tmp_path, "DEMO26", 2026, 11) == [
        "RO10000004;401;Lei;Document;9;F.ABC501;27.10.2026;27.10.2026;150000,00;120000,00;ALFA, SRL",
        "RO10000004;401;Lei;Document;9;F.ABC502;27.10.2026;27.10.2026;30000,00;30000,00;ALFA, SRL",
        "10000005;401;Lei;Document;1;F.9900012345;30.09.2026;;-300,00;-300,00;BETA SA",
        "TR9000000001;4111;USD;Document;19;F.CEM300;03.09.2026;;70000,00;40000,00;GAMMA",
        "10000005;401;Lei;Plata;201;Ex9;30.09.2026;;800,00;800,00;BETA SA",
    ]


def test_a_missing_partner_is_marked_a_missing_account_or_currency_fails(tmp_path):
    company(tmp_path, [balance(99, 1, 5.0), balance(10, 1, 7.0)])
    # 23.11.2026: one partner absent from NPART stopped the whole accounting report.
    assert paradox.account_balances(tmp_path, "DEMO26", 2026, 11) == [
        ";4111;Lei;5,00;0,00;Partener 99 negasit in WinMENTOR",
        "RO10000004;4111;Lei;7,00;0,00;ALFA, SRL",
    ]
    with pytest.raises(ConnectorError, match="PARADOX_TABLE_UNAVAILABLE"):
        paradox.account_balances(tmp_path, "DEMO26", 2026, 10)


@pytest.mark.parametrize("row", [balance(10, 9, 7.0), balance(11, 1, 3.0, 2.0, 31)])
def test_a_row_whose_account_or_currency_is_missing_still_fails(tmp_path, row):
    # Unmapped accounts could hide a balance: never guessed.
    company(tmp_path, [row])
    with pytest.raises(ConnectorError, match="PARADOX_REFERENCE_MISSING"):
        paradox.account_balances(tmp_path, "DEMO26", 2026, 11)


def test_an_open_document_of_a_partner_missing_from_npart_is_kept(tmp_path):
    # Example: a statement on 581 (here account 1) with partner 10 absent from NPART.
    obligations(tmp_path, [
        document(10, 4, "F.ABC", 501, date(2026, 10, 27), date(2026, 10, 27), 150.0, 150.0),
        document(77, 1, "Ex", 11, date(2026, 11, 20), date(1899, 12, 30), 8000.0, 8000.0, tip=601),
    ], [])
    assert paradox.obligations(tmp_path, "DEMO26", 2026, 11) == [
        "RO10000004;401;Lei;Document;9;F.ABC501;27.10.2026;27.10.2026;150,00;150,00;ALFA, SRL",
        ";4111;Lei;Document;601;Ex11;20.11.2026;;8000,00;8000,00;Partener 77 negasit in WinMENTOR",
    ]


def test_a_table_changing_while_read_is_read_again(tmp_path, monkeypatch):
    import hashlib

    path = tmp_path / "T.DB"
    path.write_bytes(b"3")
    reads = iter([b"1", b"2", b"3"])
    monkeypatch.setattr(paradox, "_read", lambda _: next(reads))
    assert paradox.snapshot(path) == b"3"
    monkeypatch.setattr(paradox, "_digest", lambda _: hashlib.sha256(b"other").digest())
    monkeypatch.setattr(paradox, "_read", lambda _: b"3")
    with pytest.raises(ConnectorError, match="PARADOX_READ_UNSTABLE"):
        paradox.snapshot(path)


def test_oversized_tables_fail_before_they_fill_memory(tmp_path, monkeypatch):
    path = tmp_path / "T.DB"
    path.write_bytes(b"x" * 20)
    monkeypatch.setattr(paradox, "MAX_TABLE_BYTES", 10)
    with pytest.raises(ConnectorError, match="PARADOX_TABLE_TOO_LARGE"):
        paradox.snapshot(path)
    monkeypatch.setattr(paradox, "MAX_ROWS", 1)
    with pytest.raises(ConnectorError, match="PARADOX_TABLE_TOO_LARGE"):
        paradox.parse(build(SOLDPART, [balance(1, 1, 1.0), balance(2, 1, 2.0)]), {"Cod": LONG})


def test_keep_drops_rows_while_parsing():
    data = build(SOLDPART, [balance(1, 1, 1.0), balance(2, 1, 2.0), balance(3, 1, 3.0)], per_block=2)
    assert paradox.parse(data, {"Cod": LONG}, keep=lambda r: r["Cod"] != 2) == [{"Cod": 1}, {"Cod": 3}]


def test_files_are_only_opened_for_reading(tmp_path, monkeypatch):
    obligations(tmp_path, [document(10, 4, "F.", 1, None, None, 5.0, 5.0)], [])
    (tmp_path / "DEMO26" / "2026_11" / "SoldPart.DB").write_bytes(build(SOLDPART, [balance(10, 4, 5.0)]))
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in tmp_path.rglob("*") if p.is_file()}
    modes = []
    real_open = open

    def watched(path, mode="r", *args, **kwargs):
        modes.append(mode)
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", watched)
    paradox.account_balances(tmp_path, "DEMO26", 2026, 11)
    paradox.obligations(tmp_path, "DEMO26", 2026, 11)
    assert modes and set(modes) == {"rb"}
    after = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in tmp_path.rglob("*") if p.is_file()}
    assert after == before


def read(job, payload):
    return Request.parse(job.wire() | {"operation": "customers.balance.read", "payload": payload})


def test_accounts_only_on_balance_reads(job):
    assert read(job, {"accounts": True}).payload == {"accounts": True}
    for payload in ({"accounts": False}, {"accounts": 1}):
        with pytest.raises(ConnectorError):
            read(job, payload)
    with pytest.raises(ConnectorError):
        Request.parse(job.wire() | {"operation": "stock.read", "payload": {"accounts": True}})


def test_supplier_read_with_accounts_adds_the_open_documents(job, monkeypatch, tmp_path):
    request = Request.parse(job.wire() | {"operation": "suppliers.balance.read", "payload": {
        "partner_id": "CodFiscal", "accounts": True}})
    period = f"{request.year:04}_{request.month:02}"
    obligations(tmp_path, [
        document(10, 4, "F.ABC", 501, date(2026, 10, 27), date(2026, 10, 27), 150000.0, 120000.0),
    ], [payment(11, 4, "Ex", 9, date(2026, 9, 30), 800.0, 800.0)], period)
    monkeypatch.setattr(adapter, "session", lambda context, request, action: (
        ("succeeded", {"tables": {"GetSolduriFurn": []}, "totals": {"GetSolduriFurn": 0}}), "clean"))
    context = {"operator": "TEST_OPERATOR", "directory": "DEMO26", "data_dir": str(tmp_path)}
    _, result = adapter.execute_docimp(context, request)
    assert result["tables"]["Obligatii"] == [
        "RO10000004;401;Lei;Document;9;F.ABC501;27.10.2026;27.10.2026;150000,00;120000,00;ALFA, SRL",
        "10000005;401;Lei;Plata;201;Ex9;30.09.2026;;800,00;800,00;BETA SA",
    ]
    assert result["totals"] == {"GetSolduriFurn": 0, "SoldPart": 0, "Obligatii": 2}
    # The customers' read keeps SoldPart alone.
    customers = read(job, {"partner_id": "CodFiscal", "accounts": True})
    _, result = adapter.execute_docimp(context, customers)
    assert "Obligatii" not in result["tables"]
    # A documents field of its own is refused, as any unknown field.
    with pytest.raises(ConnectorError):
        Request.parse(job.wire() | {"operation": "suppliers.balance.read", "payload": {"documents": True}})


def test_read_adds_the_balances_per_account(job, monkeypatch, tmp_path):
    request = read(job, {"partner_id": "CodFiscal", "accounts": True})
    company(tmp_path, [balance(10, 1, 5.0)], f"{request.year:04}_{request.month:02}")
    monkeypatch.setattr(adapter, "session", lambda context, request, action: (
        ("succeeded", {"tables": {"GetSolduri": ["x"]}, "totals": {"GetSolduri": 1}}), "clean"))
    context = {"operator": "TEST_OPERATOR", "directory": "DEMO26", "data_dir": str(tmp_path)}
    state, result = adapter.execute_docimp(context, request)
    assert state == "succeeded" and result["vendor_shutdown"] == "clean"
    assert result["tables"] == {
        "GetSolduri": ["x"], "SoldPart": ["RO10000004;4111;Lei;5,00;0,00;ALFA, SRL"],
    }
    assert result["totals"] == {"GetSolduri": 1, "SoldPart": 1}
    # A page, as for the COM tables: the whole count in totals.
    company(tmp_path / "more", [balance(10, 1, 5.0), balance(10, 2, 6.0), balance(11, 1, 7.0)],
            f"{request.year:04}_{request.month:02}")
    paged = read(job, {"partner_id": "CodFiscal", "accounts": True, "offset": 1, "limit": 1})
    _, result = adapter.execute_docimp({**context, "data_dir": str(tmp_path / "more")}, paged)
    assert result["tables"]["SoldPart"] == ["RO10000004;461.2;Lei;6,00;0,00;ALFA, SRL"]
    assert result["totals"]["SoldPart"] == 3
    # Without the flag, the Paradox tables are not touched.
    plain = read(job, {"partner_id": "CodFiscal"})
    state, result = adapter.execute_docimp({**context, "data_dir": None}, plain)
    assert "SoldPart" not in result["tables"]


def test_data_folder_defaults_next_to_docimpserver(config_data, tmp_path):
    data = config_data | {
        "mode": "docimp", "winmentor_dir": str(tmp_path / "WinMENT" / "DocImpServer"),
        "vendor_sha256": "0" * 64,
    }
    for integration in data["integrations"]:
        integration.pop("endpoint", None), integration.pop("token_secret", None)
    assert Config.parse(data).data_dir == tmp_path / "WinMENT" / "DATA"
    assert Config.parse(data | {"winmentor_data_dir": str(tmp_path / "D")}).data_dir == tmp_path / "D"
    with pytest.raises(ConnectorError):
        Config.parse(data | {"winmentor_data_dir": "relative"})
    mock = config_data | {"winmentor_data_dir": str(tmp_path)}
    with pytest.raises(ConnectorError):
        Config.parse(mock)


LOGICAL = paradox.LOGICAL
NOTE_FIELDS = [("CodDoc", LONG, 4), ("TipDoc", SHORT, 2), ("NrDoc", LONG, 4), ("SerieDoc", ALPHA, 30),
               ("Data", DATE, 4), ("CodFiscal", ALPHA, 25), ("Anulat", LOGICAL, 1), ("Part", LONG, 4)]
LOG_FIELDS = [("CodParinte", LONG, 4), ("Tabla", ALPHA, 8), ("IndexLocal", LONG, 4), ("TipDoc", LONG, 4),
              ("NrDoc", LONG, 4), ("Data", DATE, 4), ("Part", LONG, 4)]
LINE_FIELDS = [("CodParinte", LONG, 4), ("TipSursa", ALPHA, 2), ("Sursa", LONG, 4), ("Art", LONG, 4)]


def doc(code, tip, number, fiscal, annulled=False, series="", day=date(2026, 11, 4), part=9664):
    return {"CodDoc": code, "TipDoc": tip, "NrDoc": number, "SerieDoc": series, "Data": day,
            "CodFiscal": fiscal, "Anulat": annulled, "Part": part}


def deleted(code, tip, number, part=9664, tabla="INTRARI"):
    return {"CodParinte": code, "Tabla": tabla, "IndexLocal": 1, "TipDoc": tip, "NrDoc": number,
            "Data": date(2026, 11, 18), "Part": part}


def month(tmp_path, period, docs, lines):
    folder = tmp_path / "DEMO26" / period
    folder.mkdir(parents=True)
    (folder / "INTRARI.DB").write_bytes(build(NOTE_FIELDS, docs))
    (folder / "INTRARI1.DB").write_bytes(build(LINE_FIELDS, lines))


def line(parent, source, kind="AE"):
    return {"CodParinte": parent, "TipSursa": kind, "Sursa": source, "Art": 188}


def test_the_notes_of_a_supplier_and_number_annulled_ones_too(tmp_path):
    month(tmp_path, "2026_11", [doc(10, 2, 752, "RO10000003"), doc(11, 2, 752, "RO1", True),
                                doc(12, 2, 752, "RO10000003", True), doc(13, 1, 752, "RO10000003")], [])
    found = paradox.notices(tmp_path, "DEMO26", 2026, 11, "RO10000003", 752)
    assert found == [{"code": 10, "annulled": False}, {"code": 12, "annulled": True}]


def test_invoices_on_a_note_are_found_in_its_month_and_the_months_after(tmp_path):
    month(tmp_path, "2026_11", [doc(10, 2, 752, "RO1"), doc(20, 9, 1227, "RO1", series="EX"),
                                doc(21, 9, 1300, "RO1", annulled=True)],
          [line(20, 10), line(21, 10), line(22, 99), line(23, 10, kind="")])
    month(tmp_path, "2026_12", [doc(30, 9, 1400, "RO1", series="X", day=date(2026, 12, 2))], [line(30, 10)])
    assert paradox.invoices_on(tmp_path, "DEMO26", 2026, 11, [10], date(2026, 11, 30)) == ["F.EX1227/04.11.2026"]
    assert paradox.invoices_on(tmp_path, "DEMO26", 2026, 11, [10], date(2027, 1, 5)) == [
        "F.EX1227/04.11.2026", "F.X1400/02.12.2026"]
    assert paradox.invoices_on(tmp_path, "DEMO26", 2026, 11, [11], date(2026, 12, 31)) == []


def log(tmp_path, period, rows):
    (tmp_path / "DEMO26" / period / "LOG1.DB").write_bytes(build(LOG_FIELDS, rows))


def test_notes_deleted_and_entered_again_are_found_in_the_log(tmp_path):
    # Delivery note 1001 entered as CodDoc 100001, deleted, then re-entered as 100002.
    month(tmp_path, "2026_11", [doc(100002, 2, 1001, "RO10000007"), doc(100003, 2, 1002, "RO10000007"),
                                doc(100004, 2, 500, "RO1", part=1)], [])
    log(tmp_path, "2026_11", [
        deleted(100001, 2, 1001),
        # Not these notes: another supplier's note with the number, an invoice with it, a transfer, the live note itself.
        deleted(100005, 2, 1002, part=1), deleted(100006, 1, 1002), deleted(100007, 2, 1002, tabla="TRANSF"),
        deleted(100003, 2, 1002),
    ])
    nov = [(2026, 11)]
    assert paradox.reentered_notices(tmp_path, "DEMO26", {(2026, 11): [100002, 100003]}, nov) == [1001]
    assert paradox.reentered_notices(tmp_path, "DEMO26", {(2026, 11): [100003, 100004]}, nov) == []


def test_a_note_first_entered_in_another_month_is_found_in_that_months_log(tmp_path):
    month(tmp_path, "2026_11", [doc(100002, 2, 1001, "RO10000007")], [])
    month(tmp_path, "2026_10", [], [])
    log(tmp_path, "2026_11", [])
    log(tmp_path, "2026_10", [deleted(100008, 2, 1001)])
    notes = {(2026, 11): [100002]}
    assert paradox.reentered_notices(tmp_path, "DEMO26", notes, [(2026, 11), (2026, 10)]) == [1001]
    assert paradox.reentered_notices(tmp_path, "DEMO26", notes, [(2026, 11)]) == []
    # A month folder without the log is not read as one without deletions.
    (tmp_path / "DEMO26" / "2026_10" / "LOG1.DB").unlink()
    with pytest.raises(ConnectorError, match="PARADOX_TABLE_UNAVAILABLE"):
        paradox.reentered_notices(tmp_path, "DEMO26", notes, [(2026, 11), (2026, 10)])
