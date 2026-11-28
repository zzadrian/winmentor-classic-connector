"""New articles (catalogs.article.create) and the nomenclature read from WinMENTOR's tables (0.1.14)."""

import pytest

from winmentor_connector import adapter, paradox
from winmentor_connector.documents import render_article
from winmentor_connector.errors import ConnectorError
from winmentor_connector.models import Request


def request(**payload):
    base = {"code": "MT17", "name": "SERVICII CURATENIE", "unit": "Buc", "kind": "service", "vat": 21, "account": "628"}
    base.update(payload)
    base = {k: v for k, v in base.items() if v is not None}
    return Request.parse({"version": 1, "request_id": "erp-art-17", "company": "demo26",
                          "operation": "catalogs.article.create", "year": 2026, "month": 11, "payload": base})


def test_service_and_good_payloads():
    assert request().payload["account"] == "628"
    good = request(kind="good", account=None, accounting_type="CONS")
    assert good.payload["accounting_type"] == "CONS"
    with pytest.raises(ConnectorError):
        request(kind="good", account=None)  # a good needs its accounting type
    with pytest.raises(ConnectorError):
        request(account=None)  # a service needs its account
    with pytest.raises(ConnectorError):
        request(accounting_type="CONS")
    for bad in ({"code": "MT 17"}, {"code": ""}, {"name": "A;B"}, {"name": " A"}, {"vat": 101}, {"account": "6O2"},
                {"kind": "asset"}, {"kind": []}, {"kind": {}}, {"unit": "x" * 11}):
        with pytest.raises(ConnectorError):
            request(**bad)


def test_one_job_per_code():
    assert request().business_key == request(name="ALT NUME").business_key == request(code="mt17").business_key
    assert request().business_key != request(code="MT18").business_key
    assert request().reservation_keys == []


def test_addproduct_fields():
    values = render_article(request(account="6028.1")).split(";")
    assert len(values) == 21
    assert values[:7] == ["MT17", "SERVICII CURATENIE", "", "1", "Buc", "0", "21"]
    assert values[12] == "" and values[16] == "6028.1"
    good = render_article(request(kind="good", account=None, accounting_type="CONS")).split(";")
    assert good[3] == "0" and good[12] == "CONS" and good[16] == ""


class Doc:
    def __init__(self, articles=(), value=1, errors=""):
        self.articles, self.value, self.errors, self.added = list(articles), value, errors, []

    def GetNomenclatorArticole(self, _):
        return (self.articles, 0)

    def AddProduct(self, info):
        self.added.append(info)
        return self.value

    def GetListaErori(self):
        return self.errors


@pytest.fixture
def world(monkeypatch):
    state = {"doc": Doc(), "table": [], "unit": 3, "written": False}

    def session(context, request, action):
        state["written"], before = False, len(state["doc"].added)
        outcome = action(state["doc"])
        state["written"] = len(state["doc"].added) > before
        return outcome, {"clean": True}

    monkeypatch.setattr(adapter, "session", session)

    def article(data_dir, company, code):
        # Before the write the table has no such article; after it, what the test says WinMENTOR wrote.
        return state["table"] if state["written"] else []

    monkeypatch.setattr(paradox, "article", article)
    monkeypatch.setattr(paradox, "unit_code", lambda d, c, name: state["unit"])
    state["default"] = 10298
    monkeypatch.setattr(paradox, "default_code", lambda *a, **k: state["default"])
    return state


CONTEXT = {"data_dir": "D:/data", "directory": "TESTDEV"}


def test_created_and_read_back(world):
    world["table"] = [{"Cod": 2190, "Denumire": "SERVICII CURATENIE", "CodExtern": "MT17", "UM": 3, "TipArticol": "S", "ContImplicit": 10298}]
    state, result = adapter.create_article(CONTEXT, request())
    assert state == "succeeded" and result["article"] == 2190 and result["persisted_readback_matches"] is True
    assert world["doc"].added == [render_article(request())]


def test_existing_code_is_not_written(world):
    world["doc"] = Doc(articles=["MT17;ALTCEVA;Buc;;"])
    state, result = adapter.create_article(CONTEXT, request())
    assert (state, result["code"], result["write_attempted"]) == ("failed", "ARTICLE_EXISTS", False)
    assert world["doc"].added == []


def test_unknown_unit_is_not_written(world):
    world["unit"] = None
    state, result = adapter.create_article(CONTEXT, request())
    assert (state, result["code"]) == ("failed", "UNIT_NOT_FOUND")
    assert world["doc"].added == []


def test_unknown_account_is_not_written(world):
    world["default"] = None
    state, result = adapter.create_article(CONTEXT, request(account="999999"))
    assert (state, result["code"], result["write_attempted"]) == ("failed", "ACCOUNT_NOT_FOUND", False)
    assert world["doc"].added == []


def test_written_on_another_account_is_uncertain(world):
    world["table"] = [{"Cod": 2190, "Denumire": "SERVICII CURATENIE", "CodExtern": "MT17", "UM": 3, "TipArticol": "S", "ContImplicit": 0}]
    assert adapter.create_article(CONTEXT, request())[0] == "unknown"


def test_refused_and_absent_may_be_asked_again(world):
    world["doc"] = Doc(value=0, errors=("414;Articolul cu ID-ul precizat exista deja",))
    state, result = adapter.create_article(CONTEXT, request())
    assert (state, result["code"], result["write_attempted"]) == ("failed", "DOCIMP_REJECTED", False)
    assert result["vendor_errors"] == ["414;Articolul cu ID-ul precizat exista deja"]


def test_written_otherwise_is_uncertain(world):
    world["table"] = [{"Cod": 2190, "Denumire": "SERVICII CURATENIE", "CodExtern": "MT17", "UM": 3, "TipArticol": "D", "ContImplicit": None}]
    assert adapter.create_article(CONTEXT, request())[0] == "unknown"
    world["table"] = world["table"] * 2
    assert adapter.create_article(CONTEXT, request())[0] == "unknown"


def test_exception_in_addproduct_is_uncertain(world):
    class Broken(Doc):
        def AddProduct(self, info):
            raise RuntimeError("COM")

    world["doc"] = Broken()
    state, result = adapter.create_article(CONTEXT, request())
    assert (state, result["code"]) == ("unknown", "WRITE_RESULT_UNKNOWN")


def test_catalog_read_without_docimp(monkeypatch):
    monkeypatch.setattr(adapter, "session", lambda *a: pytest.fail("no DocImpServer for WinMENTOR's own tables"))
    monkeypatch.setattr(paradox, "catalog", lambda d, c, y, m, name: [f"{name};{i}" for i in range(5)])
    read = Request.parse({"version": 1, "request_id": "erp-read-1", "company": "demo26", "operation": "catalogs.read",
                          "year": 2026, "month": 11, "payload": {"tables": ["Articole", "Conturi"], "offset": 1, "limit": 2}})
    state, result = adapter.read({"data_dir": "D:/data", "directory": "DEMO26"}, read)
    assert state == "succeeded"
    assert result["tables"] == {"Articole": ["Articole;1", "Articole;2"], "Conturi": ["Conturi;1", "Conturi;2"]}
    assert result["totals"] == {"Articole": 5, "Conturi": 5}


def test_catalog_rows(monkeypatch):
    tables = {
        "NCONT": [{"Cod": 10298, "Simbol": "628", "Denumire": "Alte servicii", "Clasa": 6},
                  {"Cod": 10126, "Simbol": "3711", "Denumire": "Marfa", "Clasa": 3}],
        "IOART": [{"Cod": 15, "Denumire": "Alte materiale consumabile", "Simbol": None, "Cont": 10126, "Cheltuieli": 10298}],
        "NUM": [{"Cod": 3, "Denumire": "Buc"}],
        "NTVA": [{"Cod": 27, "Procent": 21.0}],
        "NART1": [{"Art": 23, "TVA": 27}],
        "NART": [{"Cod": None, "Denumire": "---- nedefinit ----", "CodExtern": "...", "UM": None, "TipArticol": None, "ContImplicit": None},
                 {"Cod": 23, "Denumire": "SERVICII; DIVERSE", "CodExtern": None, "UM": 3, "TipArticol": "S", "ContImplicit": 10298},
                 {"Cod": 64, "Denumire": "CONSUMABILE", "CodExtern": "64", "UM": 3, "TipArticol": "D", "ContImplicit": 15}],
        "NARTFURN": [{"Art": 23, "Part": 7, "Denumire": "Curatenie birou", "CodExtern": "SKU1"}],
        "NPART": [{"Cod": 7, "CodFiscal": "RO123"}],
    }
    monkeypatch.setattr(paradox, "table", lambda directory, name, wanted, keep=None: [r for r in tables[name] if keep is None or keep(r)])
    assert paradox.catalog("D", "S", 2026, 11, "Articole") == [
        "23;;SERVICII, DIVERSE;Buc;S;;628;21", "64;64;CONSUMABILE;Buc;D;15;;"]
    assert paradox.catalog("D", "S", 2026, 11, "TipuriContabile") == ["15;Alte materiale consumabile;;3711;628"]
    assert paradox.catalog("D", "S", 2026, 11, "ArticoleFurnizori") == ["23;RO123;Curatenie birou;SKU1"]
    assert paradox.catalog("D", "S", 2026, 11, "Conturi") == ["628;Alte servicii;6", "3711;Marfa;3"]
    # The supplier lines need no month: none of its tables is read.
    monthly = {"NCONT", "IOART", "NTVA", "NART1"}
    monkeypatch.setattr(paradox, "table", lambda directory, name, wanted, keep=None: (
        pytest.fail(name) if name in monthly else [r for r in tables[name] if keep is None or keep(r)]))
    assert paradox.catalog("D", "S", 2026, 11, "ArticoleFurnizori") == ["23;RO123;Curatenie birou;SKU1"]
