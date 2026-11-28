"""The partner statement (0.1.19), rebuilt from WinMENTOR's own tables as its report prints it."""
from datetime import date

import pytest
from test_paradox import ALPHA, DATE, LONG, NUMBER, SHORT, build

from winmentor_connector import adapter, paradox
from winmentor_connector.errors import ConnectorError
from winmentor_connector.models import Request

LOGICAL = paradox.LOGICAL
NCONT = [("Cod", SHORT, 2), ("Simbol", ALPHA, 30)]
SOLDPART = [("Cod", LONG, 4), ("Cont", SHORT, 2), ("Moneda", SHORT, 2), ("SoldLei", NUMBER, 8), ("SoldValuta", NUMBER, 8)]
IESIRI = [("CodDoc", LONG, 4), ("TipDoc", SHORT, 2), ("Anulat", LOGICAL, 1), ("PrefixDoc", ALPHA, 2), ("NrDoc", LONG, 4),
          ("Zi", SHORT, 2), ("Part", LONG, 4), ("ValDoc", NUMBER, 8), ("Moneda", SHORT, 2), ("Curs", NUMBER, 8),
          ("SerieDoc", ALPHA, 30)]
TREZOR1 = [("CodParinte", LONG, 4), ("IndexLocal", SHORT, 2), ("TipTranz", SHORT, 2), ("TipDoc", ALPHA, 5),
           ("NrDoc", LONG, 4), ("DataDoc", DATE, 4), ("ValDoc", NUMBER, 8), ("CodTranz", LONG, 4)]
TREZOR2 = [("CodParinte", LONG, 4), ("IndexDoc", SHORT, 2), ("Tipdoc", SHORT, 2), ("CodDoc", LONG, 4),
           ("TipTranz", LONG, 4), ("Suma", NUMBER, 8), ("Curs_TVA", NUMBER, 8)]
COMPENS = [("Cod", LONG, 4), ("NrPv", LONG, 4), ("ZiPv", SHORT, 2), ("PartD", LONG, 4), ("PartC", LONG, 4)]
COMPENS1 = [("Cod", LONG, 4), ("Tip", ALPHA, 1), ("Moneda", SHORT, 2), ("Cont", SHORT, 2), ("Curs", NUMBER, 8),
            ("Suma", NUMBER, 8)]
REGULAR = [("CodSursa", LONG, 4), ("TipSursa", SHORT, 2), ("Zi", SHORT, 2), ("SoldReg", NUMBER, 8),
           ("EchivValuta", NUMBER, 8), ("Curs", NUMBER, 8), ("Moneda", SHORT, 2)]
CLIENTS, OTHER = 528, 148  # 4111 and 401, as account codes


def invoice(code, part, number, day, value, tip=19, moneda=0, curs=1.0, serie="KR", annulled=False):
    return {"CodDoc": code, "TipDoc": tip, "Anulat": annulled, "PrefixDoc": "F", "NrDoc": number, "Zi": day,
            "Part": part, "ValDoc": value, "Moneda": moneda, "Curs": curs, "SerieDoc": serie}


def month(root, period, *, sold=(), iesiri=(), trezor1=(), trezor2=(), compens=(), compens1=(), regular=()):
    folder = root / "DEMO26" / period
    folder.mkdir(parents=True)
    (folder / "NCONT.DB").write_bytes(build(NCONT, [{"Cod": CLIENTS, "Simbol": "4111"}, {"Cod": OTHER, "Simbol": "401"}]))
    (folder / "SoldPart.DB").write_bytes(build(SOLDPART, list(sold)))
    for name, fields, rows in (("IESIRI", IESIRI, iesiri), ("TREZOR1", TREZOR1, trezor1), ("TREZOR2", TREZOR2, trezor2),
                               ("COMPENS", COMPENS, compens), ("COMPENS1", COMPENS1, compens1),
                               ("REGULAR", REGULAR, regular)):
        (folder / f"{name}.DB").write_bytes(build(fields, list(rows)))


@pytest.fixture
def demo_db(tmp_path):
    root = tmp_path / "DEMO26"
    root.mkdir()
    (root / "NMONEDE.DB").write_bytes(build([("Cod", SHORT, 2), ("Simbol", ALPHA, 10)], [
        {"Cod": 0, "Simbol": "lei"}, {"Cod": 23, "Simbol": "EUR"}]))
    (root / "NPART.DB").write_bytes(build([("Cod", LONG, 4), ("CodFiscal", ALPHA, 25), ("Denumire", ALPHA, 100)], [
        {"Cod": 41806, "CodFiscal": "RO10000006", "Denumire": "EXEMPLU TRADE S.R.L."},
        {"Cod": 43467, "CodFiscal": "", "Denumire": "ANA IONESCU"},
        {"Cod": 44296, "CodFiscal": "", "Denumire": "Ana  Ionescu"},
        {"Cod": 50, "CodFiscal": "1900101000001", "Denumire": "POPESCU ION-MIHAI"},
    ]))
    month(tmp_path, "2026_08", sold=[{"Cod": 41806, "Cont": CLIENTS, "Moneda": 0, "SoldLei": 4053.5, "SoldValuta": 0.0}])
    month(
        tmp_path, "2026_09",
        sold=[{"Cod": 41806, "Cont": CLIENTS, "Moneda": 0, "SoldLei": 8509.5, "SoldValuta": 0.0},
              {"Cod": 43467, "Cont": CLIENTS, "Moneda": 23, "SoldLei": 350.39, "SoldValuta": 66.38}],
        iesiri=[invoice(1, 41806, 6786, 2, 4356.0), invoice(2, 41806, 6848, 11, 2238.5),
                invoice(3, 41806, 6900, 12, 999.0, annulled=True), invoice(4, 41806, 15, 12, 500.0, tip=20),
                invoice(5, 43467, 17610, 24, 66.38, tip=22, moneda=23, curs=5.2788, serie="APT")],
        # One receipt line settling two invoices is one row; a refund is a negative credit.
        trezor1=[{"CodParinte": 9, "IndexLocal": 1, "TipTranz": 1, "TipDoc": "CD", "NrDoc": 0,
                  "DataDoc": date(2026, 9, 2), "ValDoc": 2238.5, "CodTranz": 41806},
                 {"CodParinte": 9, "IndexLocal": 2, "TipTranz": 0, "TipDoc": "DP", "NrDoc": 7,
                  "DataDoc": date(2026, 9, 20), "ValDoc": 100.0, "CodTranz": 41806},
                 {"CodParinte": 9, "IndexLocal": 3, "TipTranz": 0, "TipDoc": "OP", "NrDoc": 8,
                  "DataDoc": date(2026, 9, 21), "ValDoc": 900.0, "CodTranz": 41806}],
        trezor2=[{"CodParinte": 9, "IndexDoc": 1, "Tipdoc": 19, "CodDoc": 1, "TipTranz": CLIENTS, "Suma": 1850.0, "Curs_TVA": None},
                 {"CodParinte": 9, "IndexDoc": 1, "Tipdoc": 19, "CodDoc": 2, "TipTranz": CLIENTS, "Suma": 388.5, "Curs_TVA": None},
                 {"CodParinte": 9, "IndexDoc": 2, "Tipdoc": 19, "CodDoc": 1, "TipTranz": CLIENTS, "Suma": 100.0, "Curs_TVA": None},
                 # Paid to a supplier account: not on the customer's statement.
                 {"CodParinte": 9, "IndexDoc": 3, "Tipdoc": 1, "CodDoc": 0, "TipTranz": OTHER, "Suma": 900.0, "Curs_TVA": None}],
        compens=[{"Cod": 70, "NrPv": 23171, "ZiPv": 24, "PartD": 41806, "PartC": 41806}],
        compens1=[{"Cod": 70, "Tip": "E", "Moneda": 0, "Cont": CLIENTS, "Curs": 1.0, "Suma": 100.0},
                  {"Cod": 70, "Tip": "I", "Moneda": 0, "Cont": CLIENTS, "Curs": 1.0, "Suma": 100.0}],
        regular=[{"CodSursa": 43467, "TipSursa": CLIENTS, "Zi": 30, "SoldReg": 350.41, "EchivValuta": 66.38,
                  "Curs": 5.2785, "Moneda": 23}],
    )
    return tmp_path


def test_lei_statement_as_winmentor_prints_it(demo_db):
    partners, rows = paradox.statement(demo_db, "DEMO26", [41806], (2026, 9), (2026, 9), currency="lei")
    assert partners == ["41806;RO10000006;EXEMPLU TRADE S.R.L.;4053,50;8509,50"]
    assert rows == [
        "41806;02.09.2026;F.KR;6786;4356,00;lei;4356,0000;0,0000",
        "41806;02.09.2026;CD;0;2238,50;lei;0,0000;2238,5000",
        "41806;11.09.2026;F.KR;6848;2238,50;lei;2238,5000;0,0000",
        "41806;20.09.2026;DP;7;100,00;lei;0,0000;-100,0000",
        "41806;24.09.2026;PV;23171;100,00;lei;0,0000;100,0000",
        "41806;24.09.2026;PV;23171;100,00;lei;100,0000;0,0000",
    ]
    # Opening plus the rows is WinMENTOR's own closing balance.
    moved = sum(float(r.split(";")[6].replace(",", ".")) - float(r.split(";")[7].replace(",", ".")) for r in rows)
    assert round(4053.5 + moved, 2) == 8509.5


def test_lei_equivalent_of_a_currency_customer_with_its_revaluation(demo_db):
    partners, rows = paradox.statement(demo_db, "DEMO26", [43467], (2026, 9), (2026, 9))
    assert partners == ["43467;;ANA IONESCU;0,00;350,39"]
    assert rows == [
        "43467;24.09.2026;Iv.APT;17610;66,38;EUR;350,4100;0,0000",
        "43467;30.09.2026;Reg;;66,38;EchivLei;0,0000;0,0232",
    ]
    _, in_euro = paradox.statement(demo_db, "DEMO26", [43467], (2026, 9), (2026, 9), currency="EUR")
    assert in_euro == ["43467;24.09.2026;Iv.APT;17610;66,38;EUR;66,3800;0,0000"]
    assert paradox.statement(demo_db, "DEMO26", [41806], (2026, 9), (2026, 9), currency="lei")[1] != []
    with pytest.raises(ConnectorError, match="CURRENCY_NOT_FOUND"):
        paradox.statement(demo_db, "DEMO26", [43467], (2026, 9), (2026, 9), currency="CHF")


def test_a_month_not_kept_stops_the_statement_the_one_before_is_an_opening_of_zero(demo_db):
    with pytest.raises(ConnectorError, match="PARADOX_TABLE_UNAVAILABLE"):
        paradox.statement(demo_db, "DEMO26", [41806], (2026, 9), (2026, 10))
    partners, _ = paradox.statement(demo_db, "DEMO26", [41806], (2026, 8), (2026, 9), currency="lei")
    assert partners == ["41806;RO10000006;EXEMPLU TRADE S.R.L.;0,00;8509,50"]


def test_partners_by_fiscal_code_or_cnp_else_by_name(demo_db):
    assert [r["Cod"] for r in paradox.statement_partners(demo_db, "DEMO26", fiscal_code="10000006")] == [41806]
    assert [r["Cod"] for r in paradox.statement_partners(demo_db, "DEMO26", fiscal_code="1900101000001")] == [50]
    # The same customer kept twice: both, each its own statement.
    assert [r["Cod"] for r in paradox.statement_partners(demo_db, "DEMO26", "RO1", "Ana Ionescu")] == [43467, 44296]
    assert paradox.statement_partners(demo_db, "DEMO26", name="Nimeni") == []
    # As stoc writes them: another order, diacritics, dots.
    assert [r["Cod"] for r in paradox.statement_partners(demo_db, "DEMO26", name="Ion-Mihai Popescu")] == [50]
    assert [r["Cod"] for r in paradox.statement_partners(demo_db, "DEMO26", name="Exemplu Trade SRL")] == [41806]


def test_a_name_in_another_code_page_does_not_stop_the_table(demo_db):
    # Real NPART tables can contain a non-codepage UTF-8 name; it must not abort the read.
    rows = [{"Cod": 1, "CodFiscal": "", "Denumire": "x"}, {"Cod": 2, "CodFiscal": "", "Denumire": "y"}]
    data = bytearray(build([("Cod", LONG, 4), ("CodFiscal", ALPHA, 25), ("Denumire", ALPHA, 100)], rows))
    at = data.index(b"y\0")
    data[at:at + 4] = "Πα".encode()
    (demo_db / "DEMO26" / "NPART.DB").write_bytes(bytes(data))
    assert [r["Cod"] for r in paradox.statement_partners(demo_db, "DEMO26", name="x")] == [1]


def wire(**payload):
    return {"version": 1, "request_id": "erp-statement-1", "company": "demo26", "operation": "customers.statement.read",
            "year": 2026, "month": 9, "payload": payload}


def test_the_request_is_checked():
    request = Request.parse(wire(from_year=2026, from_month=1, fiscal_code="RO10000006"))
    assert request.payload == {"from_year": 2026, "from_month": 1, "fiscal_code": "RO10000006", "account": "4111",
                               "currency": "echivalent"}
    assert Request.parse(wire(from_year=2026, from_month=9, name="POPESCU ION-MIHAI", currency="lei")).payload[
        "currency"] == "lei"
    for bad in ({"from_year": 2026, "from_month": 1},  # no partner
                {"from_year": 2026, "from_month": 10, "name": "X"},  # after the last month
                {"from_year": 2016, "from_month": 1, "name": "X"},  # more than ten years
                {"from_year": 2026, "from_month": 1, "name": "X;Y"},
                {"from_year": 2026, "from_month": 1, "name": "X", "account": "4111; DROP"},
                {"from_year": 2026, "from_month": 1, "name": "X", "currency": "euro!"},
                {"from_year": 2026, "from_month": 1, "name": "X", "tables": ["Fisa"]}):
        with pytest.raises(ConnectorError):
            Request.parse(wire(**bad))


def test_the_read_needs_no_docimpserver(demo_db, monkeypatch):
    monkeypatch.setattr(adapter, "session", lambda *a, **k: pytest.fail("no DocImpServer for a statement"))
    request = Request.parse(wire(from_year=2026, from_month=9, name="exemplu trade s.r.l.", currency="lei"))
    state, result = adapter.execute_docimp({"operator": "TEST_OPERATOR", "directory": "DEMO26", "data_dir": str(demo_db)}, request)
    assert state == "succeeded"
    assert result["tables"]["Parteneri"] == ["41806;RO10000006;EXEMPLU TRADE S.R.L.;4053,50;8509,50"]
    assert result["totals"]["Fisa"] == 6
    nobody = Request.parse(wire(from_year=2026, from_month=9, name="Nimeni"))
    assert adapter.execute_docimp({"operator": "TEST_OPERATOR", "directory": "DEMO26", "data_dir": str(demo_db)}, nobody)[1][
        "tables"] == {"Parteneri": [], "Fisa": []}
