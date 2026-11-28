import sys
import weakref
from copy import deepcopy
from types import SimpleNamespace

import pytest
from conftest import change

from winmentor_connector.adapter import (
    VERIFIED_DOCIMP_SHA256,
    execute_docimp,
    match_incoming,
    operate,
    rows,
)
from winmentor_connector.documents import render_incoming
from winmentor_connector.errors import ConnectorError
from winmentor_connector.models import Request


class FakeDoc:
    def __init__(self, *, valid=1, imported=1, read_error=0, throw=False, select=True):
        self.valid, self.imported = valid, imported
        self.read_error, self.throw, self.select = read_error, throw, select
        self.calls = []
        self.import_calls = 0
        self.lines = []

    def LogOn(self, *args):
        self.calls.append("login")
        return 1

    def SetNumeFirma(self, name):
        self.calls.append(("company", name))
        return int(self.select)

    def SetLunaLucru(self, year, month):
        self.calls.append(("month", year, month))
        return 1

    def SetIDArtField(self, field):
        self.calls.append(("article_id", field))

    def SetIDPartField(self, field):
        self.calls.append(("partner_id", field))

    def SetFiltruDocNeoperate(self, value):
        self.calls.append(("filter", value))

    def SetInclusivFactAviz(self, value):
        self.calls.append(("linked", value))

    def SetDocsData(self, lines):
        self.lines = lines

    def FactIntrareValida(self):
        return self.valid

    def GetListaErori(self):
        return []

    def ImportaFactIntrare(self):
        self.import_calls += 1
        if self.throw:
            raise RuntimeError("credential-sensitive exception")
        return self.imported

    def GetIntrari(self, error):
        return (["1;06.10.2026;911001;TST-MAT4;0,5;T;50;TST;0;;"] if self.import_calls else []), (
            self.read_error if self.import_calls else 0
        )


def test_rejected_validation_does_not_write(job):
    doc = FakeDoc(valid=0)
    state, result = operate(doc, job, "TEST_OPERATOR")
    assert state == "failed" and result["write_attempted"] is False
    assert doc.import_calls == 0


def test_import_return_and_partial_readback_not_accounting_success(job):
    doc = FakeDoc()
    state, result = operate(doc, job, "TEST_OPERATOR")
    assert state == "needs_review"
    assert result["line_readback_matches"] is True
    assert result["accounting_verified"] is False
    assert doc.import_calls == 1


@pytest.mark.parametrize("kwargs", [{"throw": True}, {"read_error": 5}])
def test_post_import_error_is_ambiguous(job, kwargs):
    doc = FakeDoc(**kwargs)
    state, result = operate(doc, job, "TEST_OPERATOR")
    assert state == "unknown"
    assert result["write_attempted"] is True
    assert doc.import_calls == 1
    assert "credential" not in str(result)


@pytest.mark.parametrize("empty", [None, ""])
def test_empty_table_is_an_empty_list(empty):
    assert rows(SimpleNamespace(GetIntrari=lambda _: (empty, 0)), "GetIntrari") == []


def test_out_parameter_checked():
    with pytest.raises(ConnectorError, match="COM_READ_FAILED"):
        rows(SimpleNamespace(GetIntrari=lambda _: ([], 77)), "GetIntrari")


def test_partial_readback_rejects_duplicate_lines(job):
    row = "1;06.10.2026;911001;TST-MAT4;0,5;T;50;TST;0;;"
    assert match_incoming(job, [row])
    assert not match_incoming(job, [row, row])
    assert not match_incoming(job, ["malformed"])


def install_fake_com(monkeypatch, doc):
    monkeypatch.setattr("winmentor_connector.windows.preflight", lambda *args: {})
    monkeypatch.setattr("winmentor_connector.windows.start_vendor", lambda *args: object())
    monkeypatch.setattr(
        "winmentor_connector.windows.finish_vendor", lambda *args, **kwargs: "clean"
    )
    com = SimpleNamespace(
        COINIT_APARTMENTTHREADED=2,
        CLSCTX_LOCAL_SERVER=4,
        CoInitializeEx=lambda _: None,
        CoUninitialize=lambda: None,
    )

    def local_dispatch(_, *, clsctx):
        assert clsctx == 0x40004
        return doc

    client = SimpleNamespace(Dispatch=local_dispatch)
    monkeypatch.setitem(sys.modules, "pythoncom", com)
    monkeypatch.setitem(sys.modules, "win32com", SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "win32com.client", client)


def test_context_failure_cannot_reuse_previously_selected_company(job, monkeypatch, tmp_path):
    doc = FakeDoc(select=False)
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    context = {
        "winmentor_dir": str(tmp_path),
        "vendor_sha256": VERIFIED_DOCIMP_SHA256,
        "operator": "TEST",
        "password": "not-real",
        "directory": "OTHER",
    }
    with pytest.raises(ConnectorError, match="COMPANY_SELECTION_FAILED"):
        execute_docimp(context, job)
    assert doc.import_calls == 0
    assert not doc.lines


def test_context_and_filters_set_before_import(job, monkeypatch, tmp_path):
    doc = FakeDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    context = {
        "winmentor_dir": str(tmp_path),
        "vendor_sha256": VERIFIED_DOCIMP_SHA256,
        "operator": "TEST",
        "password": "not-real",
        "directory": "TESTDEV",
    }
    state, result = execute_docimp(context, job)
    assert state == "needs_review" and result["persisted_readback_matches"] is True
    # The import session, then a fresh verification session with the same context.
    assert doc.calls == 2 * [
        "login",
        ("company", "TESTDEV"),
        ("month", 2026, 10),
        ("article_id", "CodExtern"),
        ("partner_id", "CodExtern"),
        ("filter", 0),
        ("linked", 0),
    ]


def test_shutdown_failure_cannot_report_a_successful_import(job, monkeypatch, tmp_path):
    doc = FakeDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)

    def failed_shutdown(_, **kwargs):
        raise RuntimeError("Vendor remains open")

    monkeypatch.setattr("winmentor_connector.windows.finish_vendor", failed_shutdown)
    with pytest.raises(RuntimeError, match="Vendor remains open"):
        execute_docimp(
            {
                "winmentor_dir": str(tmp_path),
                "vendor_sha256": VERIFIED_DOCIMP_SHA256,
                "operator": "TEST",
                "password": "not-real",
                "directory": "TESTDEV",
            },
            job,
        )
    assert doc.import_calls == 1


def test_read_error_releases_proxy_before_shutdown_wait(job, monkeypatch, tmp_path):
    class ReadErrorDoc(FakeDoc):
        def GetNomenclatorArticole(self, _):
            return [], 77

    install_fake_com(monkeypatch, None)
    monkeypatch.chdir(tmp_path)
    proxies = []

    def dispatch(*args, **kwargs):
        doc = ReadErrorDoc()
        proxies.append(weakref.ref(doc))
        return doc

    def finish(_, **kwargs):
        assert proxies[0]() is None, "Exception traceback still owns the COM proxy"

    monkeypatch.setattr(sys.modules["win32com.client"], "Dispatch", dispatch)
    monkeypatch.setattr("winmentor_connector.windows.finish_vendor", finish)
    request = Request.parse(job.wire() | {"operation": "catalogs.read", "payload": {}})
    with pytest.raises(ConnectorError, match="COM_READ_FAILED"):
        execute_docimp(
            {
                "winmentor_dir": str(tmp_path),
                "vendor_sha256": VERIFIED_DOCIMP_SHA256,
                "operator": "TEST",
                "password": "not-real",
                "directory": "TESTDEV",
            },
            request,
        )


def test_known_finalization_error_keeps_settled_import_result(job, monkeypatch, tmp_path):
    doc = FakeDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    seen = {}

    def finish(_, acknowledge_runtime_error=False, terminate_read=False):
        seen["acknowledge"] = acknowledge_runtime_error
        return "runtime_error_217_acknowledged"

    monkeypatch.setattr("winmentor_connector.windows.finish_vendor", finish)
    state, result = execute_docimp(
        {
            "winmentor_dir": str(tmp_path),
            "vendor_sha256": VERIFIED_DOCIMP_SHA256,
            "operator": "TEST",
            "password": "not-real",
            "directory": "TESTDEV",
        },
        job,
    )
    assert seen["acknowledge"] is True
    assert state == "needs_review"
    assert result["import_returned_one"] and result["line_readback_matches"]
    assert result["vendor_shutdown"] == "runtime_error_217_acknowledged"
    assert doc.import_calls == 1


def test_failure_before_outcome_never_acknowledges_vendor_dialog(job, monkeypatch, tmp_path):
    install_fake_com(monkeypatch, FakeDoc(select=False))
    monkeypatch.chdir(tmp_path)
    seen = {}

    def finish(_, acknowledge_runtime_error=False, terminate_read=False):
        seen["acknowledge"] = acknowledge_runtime_error
        return "clean"

    monkeypatch.setattr("winmentor_connector.windows.finish_vendor", finish)
    with pytest.raises(ConnectorError, match="COMPANY_SELECTION_FAILED"):
        execute_docimp(
            {
                "winmentor_dir": str(tmp_path),
                "vendor_sha256": VERIFIED_DOCIMP_SHA256,
                "operator": "TEST",
                "password": "not-real",
                "directory": "OTHER",
            },
            job,
        )
    assert seen["acknowledge"] is False


def test_interruption_before_outcome_never_acknowledges_vendor_dialog(job, monkeypatch, tmp_path):
    class InterruptedDoc(FakeDoc):
        def ImportaFactIntrare(self):
            raise KeyboardInterrupt

    install_fake_com(monkeypatch, InterruptedDoc())
    monkeypatch.chdir(tmp_path)
    seen = {}

    def finish(_, acknowledge_runtime_error=False, terminate_read=False):
        seen["acknowledge"] = acknowledge_runtime_error
        return "clean"

    monkeypatch.setattr("winmentor_connector.windows.finish_vendor", finish)
    with pytest.raises(KeyboardInterrupt):
        execute_docimp(
            {
                "winmentor_dir": str(tmp_path),
                "vendor_sha256": VERIFIED_DOCIMP_SHA256,
                "operator": "TEST",
                "password": "not-real",
                "directory": "TESTDEV",
            },
            job,
        )
    assert seen["acknowledge"] is False


CONTEXT = {
    # As on the PC: room for the confirming read to be tried again.
    "timeout_seconds": 180,
    "vendor_sha256": VERIFIED_DOCIMP_SHA256,
    "operator": "TEST",
    "password": "not-real",
    "directory": "TESTDEV",
}


@pytest.mark.parametrize("case", ["missing", "session_fails"])
def test_import_not_found_by_a_fresh_server_is_unknown(job, monkeypatch, tmp_path, case):
    class LostDoc(FakeDoc):
        def GetIntrari(self, error):
            # Visible in the importing session only, as when the server is killed.
            if self.calls.count("login") == 1:
                return super().GetIntrari(error)
            if case == "session_fails":
                raise RuntimeError("verification session failed")
            return [], 0

    doc = LostDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp({**CONTEXT, "winmentor_dir": str(tmp_path)}, job)
    assert state == "unknown"
    assert result["code"] == "PERSISTENCE_NOT_CONFIRMED"
    assert doc.import_calls == 1
    if case == "session_fails":
        # Tried in three new servers, each failure kept; the import itself never repeated.
        assert doc.calls.count("login") == 4
        assert result["readback_failures"] == ["RuntimeError: Unclassified COM operation failure at action"] * 3
    else:
        # A fresh server that read the table without the notice is an answer, not a failure.
        assert doc.calls.count("login") == 2 and "readback_failures" not in result


def test_a_confirming_session_that_fails_once_is_tried_again(job, monkeypatch, tmp_path):
    """23.11.2026, aviz 466: the confirming server failed while the importing one was still being reported."""
    class FlakyDoc(FakeDoc):
        def LogOn(self, *args):
            if self.calls.count("login") == 1:
                self.calls.append("login")
                raise RuntimeError("server still closing")
            return super().LogOn(*args)

    doc = FlakyDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp({**CONTEXT, "winmentor_dir": str(tmp_path)}, job)
    assert state == "needs_review" and result["persisted_readback_matches"] is True
    assert result["readback_failures"] == ["RuntimeError: Unclassified COM operation failure at login"]
    assert doc.import_calls == 1


def test_only_the_confirming_read_stops_a_server_left_on_its_dialog(job, monkeypatch, tmp_path):
    doc = FakeDoc()
    install_fake_com(monkeypatch, doc)
    stops = []
    monkeypatch.setattr("winmentor_connector.windows.finish_vendor",
                        lambda *args, **kwargs: stops.append(kwargs["terminate_read"]) or "clean")
    monkeypatch.chdir(tmp_path)
    state, _ = execute_docimp({**CONTEXT, "winmentor_dir": str(tmp_path)}, job)
    # The importing server is never stopped: it flushes the import on exit.
    assert state == "needs_review" and stops == [False, True]


@pytest.mark.parametrize("case", ["refused_login", "no_time"])
def test_a_confirming_read_is_not_tried_again_when_it_cannot_help(job, monkeypatch, tmp_path, case):
    class Refused(FakeDoc):
        def LogOn(self, *args):
            super().LogOn(*args)
            if case == "refused_login":
                return 0 if self.calls.count("login") > 1 else 1
            if self.calls.count("login") > 1:
                raise RuntimeError("server still closing")
            return 1

    doc = Refused()
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    # A worker allowed 20 s has no room for another attempt after the first.
    timeout = 180 if case == "refused_login" else 20
    state, result = execute_docimp({**CONTEXT, "winmentor_dir": str(tmp_path), "timeout_seconds": timeout}, job)
    assert (state, result["code"]) == ("unknown", "PERSISTENCE_NOT_CONFIRMED")
    assert doc.calls.count("login") == 2 and doc.import_calls == 1
    assert result["readback_failures"] == (
        ["DOCIMP_LOGIN_FAILED"] if case == "refused_login"
        else ["RuntimeError: Unclassified COM operation failure at login", "NO_TIME_TO_RETRY"]
    )


def test_reads_use_a_single_server_session(job, monkeypatch, tmp_path):
    doc = FakeDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    request = Request.parse(job.wire() | {"operation": "incoming.read", "payload": {}})
    state, result = execute_docimp({**CONTEXT, "winmentor_dir": str(tmp_path)}, request)
    assert state == "succeeded" and "persisted_readback_matches" not in result
    assert doc.calls.count("login") == 1


class ReplaceDoc(FakeDoc):
    """WinMENTOR holds the earlier revision (0,5 T x 50) until the import, then the new one."""

    def __init__(self, held="1;06.10.2026;911001;TST-MAT4;0,5;T;50;TST;0;;", new=None, **kwargs):
        super().__init__(**kwargs)
        self.held, self.new = held, new

    def GetListaParteneri(self, error):
        return ["1;PARTENER;1;ORAS"], 0

    def GetIntrari(self, error):
        if self.import_calls:
            return ([self.new] if self.new else []), 0
        return [self.held], 0


def replacement(job, **payload):
    return change(
        job, revision=2, replaces=job.request_id,
        payload={**job.payload, "lines": [{**job.payload["lines"][0], "quantity": "0.75"}], **payload},
    )


def replace_context(tmp_path, job):
    return {**CONTEXT, "winmentor_dir": str(tmp_path), "data_dir": str(tmp_path), "previous_payload": job.payload,
            "partner_id": "CodFiscal"}


def no_invoices(monkeypatch, notices=None, invoices=()):
    monkeypatch.setattr("winmentor_connector.paradox.notices",
                        lambda *args: notices if notices is not None else [{"code": 7, "annulled": False}])
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on", lambda *args: list(invoices))


def test_a_replacement_writes_and_is_confirmed_by_a_fresh_read(job, monkeypatch, tmp_path):
    doc = ReplaceDoc(new="1;06.10.2026;911001;TST-MAT4;0,75;T;50;TST;0;;")
    install_fake_com(monkeypatch, doc)
    no_invoices(monkeypatch)
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp(replace_context(tmp_path, job), replacement(job))
    assert state == "needs_review" and result["persisted_readback_matches"] is True
    assert doc.import_calls == 1 and doc.calls.count("login") == 2


def test_a_replacement_of_a_note_changed_by_hand_is_refused_without_writing(job, monkeypatch, tmp_path):
    doc = ReplaceDoc(held="1;06.10.2026;911001;TST-MAT4;0,5;T;49,99;TST;0;;")
    install_fake_com(monkeypatch, doc)
    no_invoices(monkeypatch)
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp(replace_context(tmp_path, job), replacement(job))
    assert (state, result["code"], result["write_attempted"]) == ("failed", "CHANGED_IN_WINMENTOR", False)
    assert doc.import_calls == 0


def test_a_replacement_of_an_invoiced_note_is_refused_without_writing(job, monkeypatch, tmp_path):
    # WinMENTOR itself would accept overwriting an invoiced note and leave the invoice inconsistent.
    doc = ReplaceDoc()
    install_fake_com(monkeypatch, doc)
    no_invoices(monkeypatch, invoices=["F.EX1227/03.11.2026"])
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp(replace_context(tmp_path, job), replacement(job))
    assert (state, result["code"], result["invoices"]) == ("failed", "HAS_INVOICE", ["F.EX1227/03.11.2026"])
    assert doc.import_calls == 0


@pytest.mark.parametrize(("held", "notices", "code"), [
    (None, None, "DOCUMENT_NOT_FOUND"),
    ("1;06.10.2026;911001;TST-MAT4;0,5;T;50;TST;0;;", [{"code": 7, "annulled": False}, {"code": 8, "annulled": False}], "DOCUMENT_AMBIGUOUS"),
])
def test_a_replacement_needs_exactly_one_note(job, monkeypatch, tmp_path, held, notices, code):
    doc = ReplaceDoc(held=held or "2;06.10.2026;911001;TST-MAT4;0,5;T;50;TST;0;;")
    install_fake_com(monkeypatch, doc)
    no_invoices(monkeypatch, notices=notices)
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp(replace_context(tmp_path, job), replacement(job))
    assert (state, result["code"]) == ("failed", code) and doc.import_calls == 0


def test_an_annulment_is_confirmed_only_by_the_annulled_note(job, monkeypatch, tmp_path):
    doc = ReplaceDoc(new=None)
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    annul = change(job, revision=2, replaces=job.request_id, payload={**job.payload, "annul": True})
    assert "Anulat=D" in render_incoming(annul, "TEST")
    monkeypatch.setattr("winmentor_connector.paradox.notices",
                        lambda *args: [{"code": 7, "annulled": bool(doc.import_calls)}])
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on", lambda *args: [])
    state, result = execute_docimp(replace_context(tmp_path, job), annul)
    assert state == "needs_review" and result["persisted_readback_matches"] is True
    # Not marked annulled after the write: not confirmed.
    doc2 = ReplaceDoc(new=None)
    install_fake_com(monkeypatch, doc2)
    monkeypatch.setattr("winmentor_connector.paradox.notices", lambda *args: [{"code": 7, "annulled": False}])
    state, result = execute_docimp(replace_context(tmp_path, job), annul)
    assert (state, result["code"]) == ("unknown", "PERSISTENCE_NOT_CONFIRMED")


def test_a_replacement_without_the_earlier_revision_or_the_tables_is_not_attempted(job, monkeypatch, tmp_path):
    doc = ReplaceDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    for context in ({**replace_context(tmp_path, job), "previous_payload": None}, {**replace_context(tmp_path, job), "data_dir": None}):
        with pytest.raises(ConnectorError, match="REPLACEMENT_CHECK_UNAVAILABLE"):
            execute_docimp(context, replacement(job))
    assert doc.import_calls == 0


def test_an_annulment_only_comes_as_a_later_revision_of_a_delivery_note(job):
    with pytest.raises(ConnectorError, match="INVALID_REVISION"):
        change(job, payload={**job.payload, "annul": True})
    with pytest.raises(ConnectorError):
        change(job, revision=2, replaces=job.request_id, payload={**job.payload, "annul": False})


@pytest.mark.parametrize(("payload", "code"), [
    ({"notes": "only the notes change"}, "NO_OBSERVABLE_CHANGE"),
])
def test_a_replacement_the_readback_could_not_confirm_is_refused(job, monkeypatch, tmp_path, payload, code):
    doc = ReplaceDoc()
    install_fake_com(monkeypatch, doc)
    no_invoices(monkeypatch)
    monkeypatch.chdir(tmp_path)
    request = change(job, revision=2, replaces=job.request_id, payload={**job.payload, **payload})
    state, result = execute_docimp(replace_context(tmp_path, job), request)
    assert (state, result["code"]) == ("failed", code) and doc.import_calls == 0


def test_an_old_note_or_another_partner_identifier_is_not_replaced(job, monkeypatch, tmp_path):
    doc = ReplaceDoc()
    install_fake_com(monkeypatch, doc)
    no_invoices(monkeypatch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("winmentor_connector.adapter.MAX_REPLACEMENT_MONTHS", 0)
    state, result = execute_docimp(replace_context(tmp_path, job), replacement(job))
    assert (state, result["code"]) == ("failed", "REPLACEMENT_PERIOD_TOO_OLD")
    monkeypatch.setattr("winmentor_connector.adapter.MAX_REPLACEMENT_MONTHS", 2)
    state, result = execute_docimp({**replace_context(tmp_path, job), "partner_id": "CodExtern"}, replacement(job))
    assert result["code"] in {"REPLACEMENT_CHECK_UNAVAILABLE"}
    assert doc.import_calls == 0


def test_an_invoice_put_on_the_note_during_the_replacement_stops_the_queue(job, monkeypatch, tmp_path):
    doc = ReplaceDoc(new="1;06.10.2026;911001;TST-MAT4;0,75;T;50;TST;0;;")
    install_fake_com(monkeypatch, doc)
    monkeypatch.setattr("winmentor_connector.paradox.notices", lambda *args: [{"code": 7, "annulled": False}])
    answers = iter([[], ["F.X1/06.10.2026"]])
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on", lambda *args: next(answers))
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp(replace_context(tmp_path, job), replacement(job))
    assert (state, result["code"], result["invoices"]) == ("unknown", "INVOICE_APPEARED_DURING_REPLACEMENT", ["F.X1/06.10.2026"])


class FiscalDoc(FakeDoc):
    """A company whose partners have no external code: the list holds fiscal codes as typed."""

    def __init__(self, partners, **kwargs):
        super().__init__(**kwargs)
        self.partners = partners

    def GetListaParteneri(self, error):
        return [f"{code};PARTENER;{code};ORAS" for code in self.partners], 0

    def GetIntrari(self, error):
        stored = next(
            (line.split("=", 1)[1] for line in self.lines if line.startswith("CodFurnizor=")), ""
        )
        return (
            [f"{stored};06.10.2026;911001;TST-MAT4;0,5;T;50;TST;0;;"] if self.import_calls else []
        ), 0


def fiscal(job, partner):
    return change(job, payload={**job.payload, "partner": partner})


@pytest.mark.parametrize("stored", ["10000002", "RO10000002"])
def test_the_supplier_is_written_as_winmentor_stores_its_fiscal_code(job, stored):
    doc = FiscalDoc(["RO10000001", stored, ""])
    state, result = operate(doc, fiscal(job, "RO10000002"), "TEST_OPERATOR", "CodFiscal")
    assert state == "needs_review" and result["partner_code"] == stored
    assert f"CodFurnizor={stored}" in doc.lines
    assert result["line_readback_matches"] is True


@pytest.mark.parametrize(
    ("partners", "code"),
    [(["RO10000001"], "PARTNER_NOT_FOUND"), (["10000002", "RO10000002"], "PARTNER_AMBIGUOUS")],
)
def test_an_unknown_or_doubled_supplier_is_not_written(job, partners, code):
    doc = FiscalDoc(partners)
    state, result = operate(doc, fiscal(job, "RO10000002"), "TEST_OPERATOR", "CodFiscal")
    assert (state, result) == ("failed", {"code": code, "write_attempted": False})
    assert doc.import_calls == 0


def test_a_line_without_accounting_type_leaves_the_articles_own(job):
    data = deepcopy(job.wire())
    data["payload"]["lines"][0]["accounting_type"] = ""
    doc = FakeDoc()
    operate(doc, Request.parse(data), "TEST_OPERATOR")
    assert not any(line.startswith("Item_1_TipContabil") for line in doc.lines)
    assert "Item_1_TipContabil=MDEP" in render_incoming(job, "TEST_OPERATOR")


def test_a_saved_invoice_revision_is_never_executed(job, monkeypatch, tmp_path):
    doc = ReplaceDoc()
    install_fake_com(monkeypatch, doc)
    no_invoices(monkeypatch)
    monkeypatch.chdir(tmp_path)
    invoice = change(job, operation="incoming.invoice.import", revision=2, replaces=job.request_id)
    with pytest.raises(ConnectorError, match="REPLACEMENT_NOT_AUTHORIZED"):
        execute_docimp(replace_context(tmp_path, job), invoice)
    assert doc.calls == [] and doc.import_calls == 0


def test_after_the_write_only_the_checked_note_counts_and_it_must_still_be_there(job, monkeypatch, tmp_path):
    doc = ReplaceDoc(new="1;06.10.2026;911001;TST-MAT4;0,75;T;50;TST;0;;")
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    # An older annulled note with the same number has an invoice: not the one replaced.
    monkeypatch.setattr("winmentor_connector.paradox.notices",
                        lambda *args: [{"code": 6, "annulled": True}, {"code": 7, "annulled": False}])
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on",
                        lambda *args: ["F.OLD1/01.10.2026"] if 6 in args[4] else [])
    state, result = execute_docimp(replace_context(tmp_path, job), replacement(job))
    assert state == "needs_review" and result["persisted_readback_matches"] is True
    # The checked note gone from the table after the write: unknown.
    doc2 = ReplaceDoc(new="1;06.10.2026;911001;TST-MAT4;0,75;T;50;TST;0;;")
    install_fake_com(monkeypatch, doc2)
    monkeypatch.setattr("winmentor_connector.paradox.notices",
                        lambda *args: [] if doc2.import_calls else [{"code": 7, "annulled": False}])
    state, result = execute_docimp(replace_context(tmp_path, job), replacement(job))
    assert (state, result["code"]) == ("unknown", "PERSISTENCE_NOT_CONFIRMED")


def test_a_checked_note_annulled_and_replaced_by_another_during_the_write_is_unknown(job, monkeypatch, tmp_path):
    doc = ReplaceDoc(new="1;06.10.2026;911001;TST-MAT4;0,75;T;50;TST;0;;")
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("winmentor_connector.paradox.notices", lambda *args: (
        [{"code": 7, "annulled": True}, {"code": 8, "annulled": False}] if doc.import_calls else [{"code": 7, "annulled": False}]))
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on", lambda *args: [])
    state, result = execute_docimp(replace_context(tmp_path, job), replacement(job))
    assert (state, result["code"]) == ("unknown", "PERSISTENCE_NOT_CONFIRMED")


# A ticket's other notes, checked before the first write of its correction (0.1.12).
SIBLING = {"number": 9110010, "date": "2026-10-06", "partner": "1", "series": "", "receipt_number": 931002,
           "receipt_date": "2026-10-06", "notes": "TEST FICTIV CONECTOR",
           "lines": [{"article": "TST-MAT4", "unit": "T", "quantity": "0.250", "price": "40.00", "warehouse": "TST", "accounting_type": "MDEP"}]}
SIBLING_ROW = "1;06.10.2026;9110010;TST-MAT4;0,25;T;40;TST;0;;"


class GroupDoc(ReplaceDoc):
    def __init__(self, sibling=SIBLING_ROW, **kwargs):
        super().__init__(**kwargs)
        self.sibling = sibling

    def GetIntrari(self, error):
        rows, code = super().GetIntrari(error)
        return [*rows, *([self.sibling] if self.sibling else [])], code


def grouped(job):
    return replacement(job, group=[{"number": SIBLING["number"], "replaces": "demo-aviz-1-p2"}])


def group_context(tmp_path, job):
    return {**replace_context(tmp_path, job), "group_previous": [SIBLING]}


def test_a_group_is_written_when_every_note_is_as_sent(job, monkeypatch, tmp_path):
    doc = GroupDoc(new="1;06.10.2026;911001;TST-MAT4;0,75;T;50;TST;0;;")
    install_fake_com(monkeypatch, doc)
    no_invoices(monkeypatch)
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp(group_context(tmp_path, job), grouped(job))
    assert state == "needs_review" and result["persisted_readback_matches"] is True
    assert doc.import_calls == 1


def test_an_invoiced_note_of_the_group_stops_the_write(job, monkeypatch, tmp_path):
    doc = GroupDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.setattr("winmentor_connector.paradox.notices",
                        lambda data, directory, year, month, partner, number: [{"code": number, "annulled": False}])
    # Only the sibling has an invoice.
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on",
                        lambda data, directory, year, month, codes, today: ["F.X1/07.10.2026"] if codes == [SIBLING["number"]] else [])
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp(group_context(tmp_path, job), grouped(job))
    assert (state, result["code"], result["member"], result["invoices"], result["write_attempted"]) == (
        "failed", "GROUP_HAS_INVOICE", SIBLING["number"], ["F.X1/07.10.2026"], False)
    assert doc.import_calls == 0


@pytest.mark.parametrize(("sibling", "code"), [
    ("1;06.10.2026;9110010;TST-MAT4;0,25;T;39,99;TST;0;;", "GROUP_CHANGED_IN_WINMENTOR"),
    (None, "GROUP_DOCUMENT_NOT_FOUND"),
])
def test_a_note_of_the_group_changed_by_hand_or_gone_stops_the_write(job, monkeypatch, tmp_path, sibling, code):
    doc = GroupDoc(sibling=sibling)
    install_fake_com(monkeypatch, doc)
    no_invoices(monkeypatch)
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp(group_context(tmp_path, job), grouped(job))
    assert (state, result["code"], result["member"]) == ("failed", code, SIBLING["number"])
    assert doc.import_calls == 0


def test_a_group_comes_only_on_a_later_revision_and_names_other_notes(job):
    with pytest.raises(ConnectorError, match="INVALID_REVISION"):
        change(job, payload={**job.payload, "group": [{"number": 2, "replaces": "x-1"}]})
    for group in ([], [{"number": job.payload["number"], "replaces": "x-1"}],
                  [{"number": 2, "replaces": "x-1"}, {"number": 2, "replaces": "x-2"}],
                  [{"number": 2}], [{"number": 2, "replaces": "x-1", "extra": 1}]):
        with pytest.raises(ConnectorError):
            replacement(job, group=group)
    assert grouped(job).payload["group"] == [{"number": SIBLING["number"], "replaces": "demo-aviz-1-p2"}]


# Supplier invoices from SPV (0.1.13).
def invoice_request(job, **payload):
    data = deepcopy(job.wire())
    data.update(request_id="spv-invoice-1", operation="incoming.invoice.import", payload={
        "number": 1375, "series": "OTSAF", "date": "2026-10-06", "due_date": "2026-11-05", "partner": "1",
        "receipt_number": 26100501, "receipt_date": "2026-10-06", "notes": "SPV", "kind": 380, "reverse_charge": False,
        "lines": [{"article": "DE-STABILIT", "unit": "BUC", "quantity": "1", "price": "4000", "warehouse": "TST",
                   "accounting_type": "", "vat": "840", "notes": "Servicii transport 2 curse"}],
        **payload})
    return Request.parse(data)


def test_an_invoice_renders_unoperated_with_its_series_vat_and_due_date(job):
    lines = render_incoming(invoice_request(job), "TEST", "RO1")
    assert "TipDocImpus=1" in lines and "SerieDoc=OTSAF" in lines and "NrDoc=1375" in lines
    assert {"Operat=D", "ClasificareSAFT=380", "Scadenta=05.11.2026", "CodFurnizor=RO1", "Item_1_TVA=840"} <= set(lines)
    assert "Item_1=DE-STABILIT;BUC;1;4000;TST;;;;;;Servicii transport 2 curse" in lines
    assert not any(line.startswith("TaxareInversa") or "_NrAviz" in line for line in lines)


def test_an_invoice_on_delivery_notes_is_selector_9_with_reverse_charge(job):
    request = invoice_request(job, reverse_charge=True, lines=[
        {"article": "188", "unit": "T", "quantity": "7.18", "price": "1400.08", "warehouse": "TST", "accounting_type": "", "vat": "0", "notice": 940},
        {"article": "DIF-PRET", "unit": "BUC", "quantity": "1", "price": "71.80", "warehouse": "TST", "accounting_type": "", "vat": "0"}])
    lines = render_incoming(request, "TEST", "RO1")
    assert {"TipDocImpus=9", "TaxareInversa=D", "Item_1_NrAviz=940", "TotalArticole=2"} <= set(lines)
    assert "Item_2_NrAviz=940" not in lines


@pytest.mark.parametrize("change_payload", [
    {"number": 0, "series": ""},
    {"kind": 384},
    {"due_date": "2026-10-01"},
    {"reverse_charge": "D"},
    {"lines": [{"article": "A", "unit": "T", "quantity": "0", "price": "1", "warehouse": "TST", "accounting_type": ""}]},
])
def test_an_invoice_with_no_number_a_bad_kind_or_a_zero_line_is_refused(job, change_payload):
    with pytest.raises(ConnectorError):
        invoice_request(job, **change_payload)


def test_a_storno_has_negative_quantities_and_a_number_may_be_all_series(job):
    request = invoice_request(job, kind=381, number=0, series="EX996002107505", lines=[
        {"article": "DE-STABILIT", "unit": "BUC", "quantity": "-1", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "-21"}])
    lines = render_incoming(request, "TEST", "RO1")
    assert {"ClasificareSAFT=381", "NrDoc=", "SerieDoc=EX996002107505", "Item_1_TVA=-21"} <= set(lines)


def test_two_suppliers_may_each_have_the_same_invoice_number(job):
    a = invoice_request(job)
    b = Request.parse(a.wire() | {"request_id": "spv-invoice-2", "payload": {**a.payload, "partner": "2", "receipt_number": 26100502}})
    assert set(a.reservation_keys).isdisjoint(b.reservation_keys)


def invoice_context(tmp_path):
    return {**CONTEXT, "winmentor_dir": str(tmp_path), "data_dir": str(tmp_path), "partner_id": "CodFiscal"}


class PartnerDoc(FakeDoc):
    def GetListaParteneri(self, error):
        return ["1;PARTENER;1;ORAS"], 0


def test_an_invoice_already_in_winmentor_is_not_written_again(job, monkeypatch, tmp_path):
    doc = PartnerDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.setattr("winmentor_connector.paradox.supplier_invoices",
                        lambda *args: [{"code": 7, "type": 1, "annulled": True, "operated": True, "value": 0, "vat": 0, "lines": [(1.0, 4000.0, None)]}])
    monkeypatch.chdir(tmp_path)
    state, result = execute_docimp(invoice_context(tmp_path), invoice_request(job))
    assert (state, result["code"], result["write_attempted"]) == ("failed", "EXISTING_DOCUMENT_REQUIRES_REVIEW", False)
    assert doc.import_calls == 0


ONE_LINE = [(1.0, 4000.0, None)]


@pytest.mark.parametrize(("after", "state"), [
    ([{"code": 7, "type": 1, "annulled": False, "operated": True, "value": 4840.0, "vat": 840.0, "lines": ONE_LINE}], "needs_review"),
    ([{"code": 7, "type": 9, "annulled": False, "operated": True, "value": 4840.0, "vat": 840.0, "lines": ONE_LINE}], "unknown"),
    ([{"code": 7, "type": 1, "annulled": False, "operated": True, "value": 4800.0, "vat": 840.0, "lines": ONE_LINE}], "unknown"),
    # The same totals on another line: not what was sent.
    ([{"code": 7, "type": 1, "annulled": False, "operated": True, "value": 4840.0, "vat": 840.0, "lines": [(2.0, 2000.0, None)]}], "unknown"),
    # A second row with the key, even annulled: the invoice is not there exactly once.
    ([{"code": 7, "type": 1, "annulled": False, "operated": True, "value": 4840.0, "vat": 840.0, "lines": ONE_LINE},
      {"code": 8, "type": 1, "annulled": True, "operated": True, "value": 4840.0, "vat": 840.0, "lines": ONE_LINE}], "unknown"),
    ([], "unknown"),
])
def test_an_invoice_is_confirmed_only_by_its_document_read_back(job, monkeypatch, tmp_path, after, state):
    doc = PartnerDoc()
    install_fake_com(monkeypatch, doc)
    calls = []
    monkeypatch.setattr("winmentor_connector.paradox.supplier_invoices",
                        lambda *args: (calls.append(args), [] if len(calls) == 1 else after)[1])
    monkeypatch.chdir(tmp_path)
    result_state, result = execute_docimp(invoice_context(tmp_path), invoice_request(job))
    assert result_state == state and doc.import_calls == 1
    assert calls[0][4:] == ("1", "OTSAF", 1375)
    if state == "needs_review":
        assert result["persisted_readback_matches"] is True and result["operated"] is True
    else:
        assert result["code"] == "PERSISTENCE_NOT_CONFIRMED"


def test_an_invoice_needs_the_tables_and_fiscal_codes(job, monkeypatch, tmp_path):
    doc = PartnerDoc()
    install_fake_com(monkeypatch, doc)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConnectorError, match="INVOICE_CHECK_UNAVAILABLE"):
        execute_docimp({**invoice_context(tmp_path), "data_dir": None}, invoice_request(job))
    assert doc.import_calls == 0


@pytest.mark.parametrize(("kind", "lines"), [
    (381, [("1", "100", "21")]),
    (380, [("-1", "100", "-21")]),
    # Net and gross of different signs: the VAT decides the total.
    (380, [("1", "100", "-200")]),
    (381, [("-1", "100", "200")]),
    # VAT without a value under it.
    (380, [("1", "100", "21"), ("1", "0", "21")]),
])
def test_the_total_with_vat_follows_the_kind_and_a_line_vat_its_value(job, kind, lines):
    with pytest.raises(ConnectorError, match="STORNO_SIGN_MISMATCH"):
        invoice_request(job, kind=kind, lines=[
            {"article": "DE-STABILIT", "unit": "BUC", "quantity": q, "price": p, "warehouse": "TST", "accounting_type": "", "vat": v}
            for q, p, v in lines])


def test_a_storno_may_take_back_a_discount_line(job):
    request = invoice_request(job, kind=381, lines=[
        {"article": "DE-STABILIT", "unit": "BUC", "quantity": "-1", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "-21"},
        {"article": "DE-STABILIT", "unit": "BUC", "quantity": "1", "price": "10", "warehouse": "TST", "accounting_type": "", "vat": "2.1"}])
    assert request.payload["kind"] == 381


def test_an_invoice_saved_before_kind_and_reverse_charge_keeps_its_fingerprint(job):
    data = invoice_request(job).wire()
    for field in ("kind", "reverse_charge", "due_date"):
        del data["payload"][field]
    request = Request.parse(data)
    assert "kind" not in request.payload and "reverse_charge" not in request.payload
    assert Request.parse(request.wire()).fingerprint == request.fingerprint
    lines = render_incoming(request, "TEST", "RO1")
    assert "ClasificareSAFT=380" in lines and not any(line.startswith("TaxareInversa") for line in lines)


def note_months(tmp_path, *months):
    for month in months:
        (tmp_path / "TESTDEV" / month).mkdir(parents=True)


@pytest.mark.parametrize(("found", "code"), [
    ({}, "NOTICE_NOT_FOUND"),
    # The supplier used the number again: two live notes in the window.
    ({(2026, 10): {940: [7]}, (2026, 9): {940: [3]}}, "NOTICE_AMBIGUOUS"),
])
def test_an_invoice_on_a_note_not_found_once_is_not_written(job, monkeypatch, tmp_path, found, code):
    doc = PartnerDoc()
    install_fake_com(monkeypatch, doc)
    note_months(tmp_path, "2026_10", "2026_09")
    monkeypatch.setattr("winmentor_connector.paradox.supplier_invoices", lambda *args: [])
    reads = []
    monkeypatch.setattr("winmentor_connector.paradox.live_notices",
                        lambda data, company, year, month, partner, numbers: (reads.append((year, month)), found.get((year, month), {}))[1])
    monkeypatch.chdir(tmp_path)
    request = invoice_request(job, reverse_charge=True, lines=[
        {"article": "188", "unit": "T", "quantity": "1", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "0", "notice": 940},
        {"article": "188", "unit": "T", "quantity": "2", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "0", "notice": 941}])
    state, result = execute_docimp(invoice_context(tmp_path), request)
    assert (state, result["code"], result["notice"], result["write_attempted"]) == ("failed", code, 940, False)
    # One read per month folder, for every number at once.
    assert doc.import_calls == 0 and reads == [(2026, 10), (2026, 9)]


def test_an_invoice_is_confirmed_only_on_the_note_checked(job, monkeypatch, tmp_path):
    note_months(tmp_path, "2026_10")
    monkeypatch.setattr("winmentor_connector.paradox.live_notices", lambda *args: {940: [7]})
    request = invoice_request(job, reverse_charge=True, lines=[
        {"article": "188", "unit": "T", "quantity": "1", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "0", "notice": 940}])
    for on_note, state in ((7, "needs_review"), (8, "unknown")):
        doc = PartnerDoc()
        install_fake_com(monkeypatch, doc)
        # Before the write none; after it only this invoice (F.OTSAF1375/06.10.2026).
        monkeypatch.setattr("winmentor_connector.paradox.invoices_on", lambda *args: [])
        monkeypatch.setattr("winmentor_connector.paradox.reentered_notices", lambda *args: [])
        # After the write only this invoice (month 10, CodDoc 9) is on the note.
        monkeypatch.setattr("winmentor_connector.paradox.invoice_documents_on",
                            lambda *args, doc=doc: [] if doc.import_calls == 0 else [(2026, 10, 9, "F.OTSAF1375/06.10.2026")])
        calls = []
        after = [{"code": 9, "type": 9, "annulled": False, "operated": True, "value": 100.0, "vat": 0.0, "lines": [(1.0, 100.0, on_note)]}]
        monkeypatch.setattr("winmentor_connector.paradox.supplier_invoices",
                            lambda *args, after=after, calls=calls: (calls.append(args), [] if len(calls) == 1 else after)[1])
        monkeypatch.chdir(tmp_path)
        assert execute_docimp(invoice_context(tmp_path), request)[0] == state


def test_an_invoice_on_a_note_already_invoiced_is_not_written(job, monkeypatch, tmp_path):
    doc = PartnerDoc()
    install_fake_com(monkeypatch, doc)
    note_months(tmp_path, "2026_10")
    monkeypatch.setattr("winmentor_connector.paradox.supplier_invoices", lambda *args: [])
    monkeypatch.setattr("winmentor_connector.paradox.live_notices", lambda *args: {940: [7]})
    asked = []
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on",
                        lambda data, company, year, month, codes, until: (asked.append((year, month, codes)), ["F.X1/07.10.2026"])[1])
    monkeypatch.chdir(tmp_path)
    request = invoice_request(job, reverse_charge=True, lines=[
        {"article": "188", "unit": "T", "quantity": "1", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "0", "notice": 940}])
    state, result = execute_docimp(invoice_context(tmp_path), request)
    assert (state, result["code"], result["invoices"]) == ("failed", "NOTICE_ALREADY_INVOICED", ["F.X1/07.10.2026"])
    assert doc.import_calls == 0 and asked == [(2026, 10, [7])]


def test_an_invoice_on_a_note_deleted_and_entered_again_is_not_written(job, monkeypatch, tmp_path):
    doc = PartnerDoc()
    install_fake_com(monkeypatch, doc)
    note_months(tmp_path, "2026_10", "2026_09")
    monkeypatch.setattr("winmentor_connector.paradox.supplier_invoices", lambda *args: [])
    monkeypatch.setattr("winmentor_connector.paradox.live_notices",
                        lambda data, company, year, month, partner, numbers: {940: [7]} if month == 10 else {941: [8]})
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on", lambda *args: [])
    asked = []
    monkeypatch.setattr("winmentor_connector.paradox.reentered_notices",
                        lambda data, company, notes, months: (asked.append((notes, months)), [941])[1])
    monkeypatch.chdir(tmp_path)
    request = invoice_request(job, reverse_charge=True, lines=[
        {"article": "188", "unit": "T", "quantity": "1", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "0", "notice": 940},
        {"article": "188", "unit": "T", "quantity": "2", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "0", "notice": 941}])
    state, result = execute_docimp(invoice_context(tmp_path), request)
    assert (state, result["code"], result["notice"], result["write_attempted"]) == ("failed", "NOTICE_REENTERED", 941, False)
    # The log of every month read, the notes with their months.
    assert doc.import_calls == 0 and asked == [({(2026, 10): [7], (2026, 9): [8]}, [(2026, 10), (2026, 9)])]


def test_unreadable_tables_of_the_reentered_check_refuse_before_the_write(job, monkeypatch, tmp_path):
    doc = PartnerDoc()
    install_fake_com(monkeypatch, doc)
    note_months(tmp_path, "2026_10")
    monkeypatch.setattr("winmentor_connector.paradox.supplier_invoices", lambda *args: [])
    monkeypatch.setattr("winmentor_connector.paradox.live_notices", lambda *args: {940: [7]})
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on", lambda *args: [])
    # The real reader, on a month folder without INTRARI or LOG1 (a missing LOG1 alone: test_paradox).
    monkeypatch.chdir(tmp_path)
    request = invoice_request(job, reverse_charge=True, lines=[
        {"article": "188", "unit": "T", "quantity": "1", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "0", "notice": 940}])
    with pytest.raises(ConnectorError, match="PARADOX_TABLE_UNAVAILABLE"):
        execute_docimp(invoice_context(tmp_path), request)
    assert doc.import_calls == 0


def test_another_invoice_put_on_the_note_during_the_write_is_uncertain(job, monkeypatch, tmp_path):
    doc = PartnerDoc()
    install_fake_com(monkeypatch, doc)
    note_months(tmp_path, "2026_10")
    monkeypatch.setattr("winmentor_connector.paradox.live_notices", lambda *args: {940: [7]})
    monkeypatch.setattr("winmentor_connector.paradox.invoices_on", lambda *args: [])
    monkeypatch.setattr("winmentor_connector.paradox.reentered_notices", lambda *args: [])
    # Another invoice whose label is the same as this one's: told apart by its CodDoc.
    monkeypatch.setattr("winmentor_connector.paradox.invoice_documents_on",
                        lambda *args: [] if doc.import_calls == 0 else [(2026, 10, 9, "F.OTSAF1375/06.10.2026"), (2026, 10, 12, "F.OTSAF1375/06.10.2026")])
    calls = []
    after = [{"code": 9, "type": 9, "annulled": False, "operated": True, "value": 100.0, "vat": 0.0, "lines": [(1.0, 100.0, 7)]}]
    monkeypatch.setattr("winmentor_connector.paradox.supplier_invoices", lambda *args: (calls.append(args), [] if len(calls) == 1 else after)[1])
    monkeypatch.chdir(tmp_path)
    request = invoice_request(job, reverse_charge=True, lines=[
        {"article": "188", "unit": "T", "quantity": "1", "price": "100", "warehouse": "TST", "accounting_type": "", "vat": "0", "notice": 940}])
    state, result = execute_docimp(invoice_context(tmp_path), request)
    assert (state, result["code"], result["invoices"]) == ("unknown", "INVOICE_APPEARED_ON_NOTICE", ["F.OTSAF1375/06.10.2026"])
