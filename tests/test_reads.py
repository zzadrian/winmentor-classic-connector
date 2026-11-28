"""Reads for reports: table subsets, pages, partner id field, partner filter, final failures."""
import sys
from types import SimpleNamespace

import pytest

from winmentor_connector import __version__, windows
from winmentor_connector.adapter import read_tables
from winmentor_connector.engine import Engine
from winmentor_connector.errors import ConnectorError
from winmentor_connector.journal import Journal
from winmentor_connector.models import Request, fiscal_key


def read(job, operation, payload, request_id=None):
    return Request.parse(job.wire() | {
        "operation": operation, "payload": payload, "request_id": request_id or job.request_id,
    })


class PartnerDoc:
    def GetListaParteneri(self, _):
        return [
            ";ALFA SRL;RO10000001;ORAS_A",
            ";BETA SRL;10000002;ORAS_B",
            ";GAMMA SRL;RO111;BUCURESTI",
            "malformed",
        ], 0

    def GetListaGestiuni(self, _):
        return ["PORT;Port", "B1;Bucatarie", "P6;Scule"], 0


@pytest.mark.parametrize("payload", [
    {"tables": ["GetSolduri"]},
    {"partner_id": "Denumire"},
    {"offset": 0, "limit": 20001},
    {"limit": 0},
    {"tables": []},
    {"unknown": 1},
    {"fiscal_codes": ["10000001"]},
    {"tables": [{}]},
    {"tables": [["GetListaParteneri"]]},
])
def test_invalid_read_payload_is_refused(job, payload):
    with pytest.raises(ConnectorError):
        read(job, "catalogs.read", payload)


def test_fiscal_codes_only_filter_the_partner_list(job):
    with pytest.raises(ConnectorError):
        read(job, "catalogs.read", {"tables": ["GetListaGestiuni"], "fiscal_codes": ["1"]})
    with pytest.raises(ConnectorError):
        read(job, "customers.balance.read", {"fiscal_codes": ["1"]})
    with pytest.raises(ConnectorError):
        read(job, "catalogs.read", {"tables": ["GetListaParteneri"], "fiscal_codes": ["R;1"]})
    request = read(job, "catalogs.read", {"tables": ["GetListaParteneri"], "fiscal_codes": ["1"]})
    assert request.payload["fiscal_codes"] == ["1"]


def test_partner_filter_ignores_the_ro_prefix():
    result = read_tables(PartnerDoc(), "catalogs.read", {
        "tables": ["GetListaParteneri"], "fiscal_codes": ["10000001", "RO10000002"],
    })
    assert [r.split(";")[1] for r in result["tables"]["GetListaParteneri"]] == ["ALFA SRL", "BETA SRL"]
    assert result["totals"] == {"GetListaParteneri": 2}
    assert fiscal_key(" ro10000001 ") == "10000001"


def test_page_cuts_each_table_and_reports_totals():
    result = read_tables(PartnerDoc(), "catalogs.read", {
        "tables": ["GetListaGestiuni"], "offset": 1, "limit": 1,
    })
    assert result["tables"] == {"GetListaGestiuni": ["B1;Bucatarie"]}
    assert result["totals"] == {"GetListaGestiuni": 3} and result["offset"] == 1


def test_whole_read_keeps_every_table_by_default(job):
    request = read(job, "customers.balance.read", {})
    result = read_tables(SimpleNamespace(GetSolduri=lambda _: (["a", "b"], 0)), request.operation, {})
    assert result["tables"] == {"GetSolduri": ["a", "b"]} and result["totals"] == {"GetSolduri": 2}


class StockDoc:
    def GetStocArticoleExt4(self, _):
        return ["832;DESEU FIER;T;0;2;...;PORT;Port"], 0

    def GetStocuriPeGestiuni(self, _):
        return ["Port;PORT;DESEU FIER;832;3713;T;2;1000;1000,5;21", "Port;PORT;COMBUSTIBIL;;3022;L;5;8;8;21"], 0


def test_stock_read_has_the_stock_accounts_alone_or_with_the_articles(job):
    request = read(job, "stock.read", {"tables": ["GetStocuriPeGestiuni"]})
    result = read_tables(StockDoc(), request.operation, request.payload)
    assert list(result["tables"]) == ["GetStocuriPeGestiuni"] and result["totals"] == {"GetStocuriPeGestiuni": 2}
    request = read(job, "stock.read", {"tables": ["GetStocArticoleExt4", "GetStocuriPeGestiuni"]})
    assert list(read_tables(StockDoc(), request.operation, request.payload)["tables"]) == ["GetStocArticoleExt4", "GetStocuriPeGestiuni"]
    # A server before 0.1.9 asks {}: only its table, as before, so the answer stays as large as it was.
    result = read_tables(StockDoc(), "stock.read", read(job, "stock.read", {}).payload)
    assert list(result["tables"]) == ["GetStocArticoleExt4"]
    with pytest.raises(ConnectorError):
        read(job, "customers.balance.read", {"tables": ["GetStocuriPeGestiuni"]})


class FailingRead:
    def __init__(self, state="unknown"):
        self.state = state

    def run(self, context, job, timeout):
        if self.state == "raise":
            raise TimeoutError("lost")
        return self.state, {"code": "WORKER_FAILURE", "verification": "none"}


@pytest.mark.parametrize("state", ["unknown", "raise"])
def test_a_failed_read_is_final_and_does_not_stop_the_queue(config, job, state):
    journal = Journal(config)
    journal.submit("erp-demo", read(job, "stock.read", {}))
    journal.close()
    result = Engine(config, FailingRead(state), vendor_left=lambda: False).once()
    assert result["state"] == "failed"
    journal = Journal(config)
    assert journal.quarantined() is None
    journal.close()
    journal = Journal(config)
    journal.submit("erp-demo", read(job, "stock.read", {}, "second-read"))
    journal.close()
    assert Engine(config, FailingRead(state), vendor_left=lambda: False).once()["state"] == "failed"


@pytest.mark.parametrize("state", ["unknown", "failed", "raise"])
def test_a_failed_read_that_leaves_docimpserver_running_stops_the_queue(config, job, state):
    journal = Journal(config)
    journal.submit("erp-demo", read(job, "stock.read", {}))
    journal.close()
    assert Engine(config, FailingRead(state), vendor_left=lambda: True).once()["state"] == "failed"
    journal = Journal(config)
    assert journal.quarantined() == "WORKER_NOT_CONFIRMED_CLOSED"
    journal.close()


def test_poll_tells_the_server_which_version_runs(config):
    from dataclasses import replace

    from winmentor_connector.transport import HTTPSChannel

    integration = replace(
        config.integrations["erp-demo"], endpoint="https://localhost", token_secret="token"
    )
    channel = HTTPSChannel(replace(config, mode="docimp", integrations={"erp-demo": integration}), integration)
    sent = {}

    def exchange(path, payload):
        sent[path] = payload
        return {"version": 1, "installation": config.installation, "customer": config.customer,
                "integration": "erp-demo", "delivery_id": None, "job": None}

    channel.exchange = exchange
    assert channel.poll() is None
    assert sent["/poll"]["connector"] == __version__


def test_a_server_left_by_a_read_is_stopped(monkeypatch):
    class Handle:
        closed = False

        def Close(self):
            self.closed = True

    process, killed = Handle(), []
    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(
        GetExitCodeProcess=lambda handle: 259, GetProcessId=lambda handle: 123,
        TerminateProcess=lambda handle, code: killed.append(code),
    ))
    monkeypatch.setitem(sys.modules, "win32event", SimpleNamespace(
        WaitForSingleObject=lambda handle, timeout: 258, WAIT_OBJECT_0=0,
    ))
    monkeypatch.setattr(windows, "SHUTDOWN_POLLS", 2)
    monkeypatch.setattr(windows, "TERMINATE_POLLS", 2)
    # Still running after the kill: not reported as stopped.
    with pytest.raises(RuntimeError):
        windows.finish_vendor(process, terminate_read=True)
    assert killed == [1] and process.closed
    waits = iter([258, 258, 0])
    monkeypatch.setattr(sys.modules["win32event"], "WaitForSingleObject", lambda handle, timeout: next(waits))
    assert windows.finish_vendor(Handle(), terminate_read=True) == "read_server_terminated"
    monkeypatch.setattr(sys.modules["win32event"], "WaitForSingleObject", lambda handle, timeout: 258)
    # After a write the server is never killed.
    with pytest.raises(RuntimeError):
        windows.finish_vendor(Handle())


class BalanceDoc(PartnerDoc):
    def GetSolduri(self, _):
        return ["10000001;Factura;1;01.11.2026;10;", "10000002;Factura;2;01.11.2026;5;"], 0


def test_balance_read_brings_only_its_partners_names(job):
    request = read(job, "customers.balance.read", {"partner_id": "CodFiscal", "partner_names": True})
    result = read_tables(BalanceDoc(), request.operation, request.payload)
    names = [r.split(";")[1] for r in result["tables"]["GetListaParteneri"]]
    assert names == ["ALFA SRL", "BETA SRL"]
    assert result["totals"]["GetSolduri"] == 2


@pytest.mark.parametrize("payload", [
    {"partner_names": True},
    {"partner_id": "CodFiscal", "partner_names": False},
])
def test_partner_names_need_fiscal_codes_on_a_balance(job, payload):
    with pytest.raises(ConnectorError):
        read(job, "customers.balance.read", payload)
    with pytest.raises(ConnectorError):
        read(job, "stock.read", {"partner_id": "CodFiscal", "partner_names": True})
