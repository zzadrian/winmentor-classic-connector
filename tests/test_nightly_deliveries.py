from copy import deepcopy
from datetime import date

import pytest

from winmentor_connector.adapter import operate
from winmentor_connector.config import Config
from winmentor_connector.errors import ConnectorError
from winmentor_connector.journal import Journal
from winmentor_connector.models import Request


def other_supplier(data, *, partner="2", request_id="same-number-other-supplier", receipt=931002):
    other = deepcopy(data)
    other["request_id"] = request_id
    other["payload"]["partner"] = partner
    other["payload"]["receipt_number"] = receipt
    return other


def test_two_suppliers_may_use_the_same_notice_number(config, request_data):
    journal = Journal(config)
    try:
        first = journal.submit("erp-demo", Request.parse(request_data))
        second = journal.submit("erp-demo", Request.parse(other_supplier(request_data)))
        assert first != second
    finally:
        journal.close()


def test_the_same_supplier_cannot_reuse_a_notice_number_with_a_new_nir(config, request_data):
    journal = Journal(config)
    try:
        journal.submit("erp-demo", Request.parse(request_data))
        again = other_supplier(request_data, partner=request_data["payload"]["partner"])
        again["payload"]["lines"][0]["quantity"] = "9"
        with pytest.raises(ConnectorError, match="DOCUMENT_CONFLICT_OR_UNCONFIRMED"):
            journal.submit("erp-demo", Request.parse(again))
    finally:
        journal.close()


def test_the_nir_stays_unique_between_suppliers(config, request_data):
    journal = Journal(config)
    try:
        journal.submit("erp-demo", Request.parse(request_data))
        clash = other_supplier(request_data, receipt=request_data["payload"]["receipt_number"])
        with pytest.raises(ConnectorError, match="DOCUMENT_NUMBER_ALREADY_RESERVED"):
            journal.submit("erp-demo", Request.parse(clash))
    finally:
        journal.close()


def run(journal, jid, state, result):
    assert journal.claim() == jid
    journal.finish(jid, state, result)


def test_a_rejected_document_can_be_sent_again_with_a_new_id(config, job, request_data):
    journal = Journal(config)
    try:
        jid = journal.submit("erp-demo", job)
        run(journal, jid, "failed", {"code": "DOCIMP_VALIDATION_REJECTED", "write_attempted": False})
        # Same content: the supplier was added in WinMENTOR, the document did not change.
        retry = deepcopy(request_data)
        retry["request_id"] = "retry-after-supplier-added"
        new = journal.submit("erp-demo", Request.parse(retry))
        assert new != jid
        assert journal.summary()["states"] == {"failed": 1, "queued": 1}
    finally:
        journal.close()


def test_a_rejected_document_keeps_its_old_id_answer(config, job):
    journal = Journal(config)
    try:
        jid = journal.submit("erp-demo", job)
        run(journal, jid, "failed", {"code": "DOCIMP_VALIDATION_REJECTED", "write_attempted": False})
        assert journal.submit("erp-demo", job) == jid
    finally:
        journal.close()


def test_a_rejected_document_keeps_its_nir_reserved(config, job, request_data):
    journal = Journal(config)
    try:
        jid = journal.submit("erp-demo", job)
        run(journal, jid, "failed", {"code": "DOCIMP_VALIDATION_REJECTED", "write_attempted": False})
        corrected = other_supplier(request_data, receipt=request_data["payload"]["receipt_number"])
        with pytest.raises(ConnectorError, match="DOCUMENT_NUMBER_ALREADY_RESERVED"):
            journal.submit("erp-demo", Request.parse(corrected))
    finally:
        journal.close()


def test_a_refused_replacement_is_not_retried(fiscal_config, job, request_data):
    journal = Journal(fiscal_config)
    try:
        first = journal.submit("erp-demo", job)
        run(journal, first, "succeeded", {"verification": "local_operator"})
        replacement = deepcopy(request_data)
        replacement.update(request_id="replacement", revision=2, replaces=request_data["request_id"])
        replacement["payload"]["lines"][0]["quantity"] = "9"
        second = journal.submit("erp-demo", Request.parse(replacement))
        run(journal, second, "failed", {"code": "DOCIMP_VALIDATION_REJECTED", "write_attempted": False})
        retry = deepcopy(replacement)
        retry["request_id"] = "replacement-again"
        assert journal.submit("erp-demo", Request.parse(retry)) == second
    finally:
        journal.close()


@pytest.mark.parametrize(
    "state,result",
    [
        ("unknown", {"code": "WRITE_RESULT_UNKNOWN", "write_attempted": True}),
        ("needs_review", {"code": "ACCOUNTING_REVIEW_REQUIRED", "write_attempted": True}),
        ("failed", {"code": "SOMETHING_ELSE"}),
    ],
)
def test_nothing_ambiguous_can_be_sent_again(config, job, request_data, state, result):
    journal = Journal(config)
    try:
        jid = journal.submit("erp-demo", job)
        run(journal, jid, state, result)
        retry = deepcopy(request_data)
        retry["request_id"] = "retry-of-ambiguous"
        # The same content resolves to the existing job, never to a second import.
        assert journal.submit("erp-demo", Request.parse(retry)) == jid
        assert sum(journal.summary()["states"].values()) == 1
    finally:
        journal.close()


def test_a_delivery_is_blocked_only_by_the_same_supplier(job):
    p = job.payload
    row = ";".join([p["partner"], "06.10.2026", str(p["number"]), "A", "1", "T", "1", "W", ""])
    other = ";".join(["99", "06.10.2026", str(p["number"]), "A", "1", "T", "1", "W", ""])

    class Stop(Exception):
        """Reached the step after the existence check."""

    state, result = operate(RowsDoc([row], Stop), job, "OP")
    assert (state, result["code"]) == ("failed", "EXISTING_DOCUMENT_REQUIRES_REVIEW")
    with pytest.raises(Stop):
        operate(RowsDoc([other], Stop), job, "OP")


class RowsDoc:
    """Answers GetIntrari as DocImpServer does; the next step raises `stop`."""

    def __init__(self, table, stop):
        self.table = table
        self.stop = stop

    def GetIntrari(self, _):
        return tuple(self.table), None

    def SetDocsData(self, _):
        raise self.stop


def test_rolling_months_follow_the_calendar(config_data):
    company = config_data["companies"][0]
    company["periods"] = ["2026-01"]
    company["rolling_months"] = 2
    parsed = Config.parse(config_data).companies[company["id"]]
    today = date(2026, 11, 2)
    assert parsed.period_allowed(2026, 11, today)
    assert parsed.period_allowed(2026, 10, today)
    assert not parsed.period_allowed(2026, 9, today)
    assert not parsed.period_allowed(2026, 12, today)
    assert parsed.period_allowed(2026, 1, today)
    # December to January crosses the year.
    assert parsed.period_allowed(2025, 12, date(2026, 1, 3))


def test_rolling_months_default_to_fixed_periods_only(config_data):
    company = config_data["companies"][0]
    parsed = Config.parse(config_data).companies[company["id"]]
    assert not parsed.period_allowed(2026, 11, date(2026, 11, 2))
    assert parsed.period_allowed(2026, 10, date(2026, 11, 2))


@pytest.mark.parametrize("value", [4, -1, "2", True])
def test_rolling_months_are_bounded(config_data, value):
    config_data["companies"][0]["rolling_months"] = value
    with pytest.raises(ConnectorError):
        Config.parse(config_data)


def test_a_saved_job_stays_reachable_after_the_window_moves(config_data, request_data):
    company = config_data["companies"][0]
    company["periods"] = ["2020-01"]
    company["rolling_months"] = 1
    today = date.today()
    request_data["year"], request_data["month"] = today.year, today.month
    first = f"{today.year:04}-{today.month:02}-01"
    request_data["payload"]["date"] = request_data["payload"]["receipt_date"] = first
    config = Config.parse(config_data)
    stale = Request.parse(
        {
            **request_data,
            "year": 2019,
            "month": 12,
            "payload": {**request_data["payload"], "date": "2019-12-01", "receipt_date": "2019-12-01"},
        }
    )
    with pytest.raises(ConnectorError, match="PERIOD_NOT_AUTHORIZED"):
        config.authorize("erp-demo", stale)
    assert config.authorize("erp-demo", stale, saved=True)
