from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from conftest import change

from winmentor_connector.config import Config
from winmentor_connector.errors import ConnectorError
from winmentor_connector.journal import Journal
from winmentor_connector.models import Request


def test_same_request_and_new_id_do_not_duplicate(config, job):
    journal = Journal(config)
    try:
        jid = journal.submit("erp-demo", job)
        assert journal.submit("erp-demo", job) == jid
        assert journal.submit("erp-demo", change(job, request_id="another-id")) == jid
        assert journal.summary()["states"] == {"queued": 1}
        assert len(journal.outbox("erp-demo")) == 2
    finally:
        journal.close()


def test_reused_id_with_different_content_is_rejected(config, request_data):
    journal = Journal(config)
    try:
        journal.submit("erp-demo", Request.parse(request_data))
        request_data["payload"]["lines"][0]["quantity"] = "4"
        with pytest.raises(ConnectorError, match="IDEMPOTENCY_CONFLICT"):
            journal.submit("erp-demo", Request.parse(request_data))
    finally:
        journal.close()


def test_concurrent_submissions_reserve_once(config, job):
    Journal(config).close()

    def submit(index):
        journal = Journal(config)
        try:
            return journal.submit("erp-demo", change(job, request_id=f"parallel-{index}"))
        finally:
            journal.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(submit, range(16)))
    assert len(set(ids)) == 1
    journal = Journal(config)
    assert journal.summary()["states"] == {"queued": 1}
    journal.close()


def test_restart_never_replays_ambiguous_job(config, job):
    journal = Journal(config)
    jid = journal.submit("erp-demo", job)
    assert journal.claim() == jid
    journal.close()
    restarted = Journal(config)
    try:
        assert restarted.recover() == 1
        assert restarted.view(jid)["state"] == "unknown"
        assert restarted.submit("erp-demo", change(job, request_id="retry-new-id")) == jid
        with pytest.raises(ConnectorError, match="INSTALLATION_QUARANTINED"):
            restarted.claim()
        with pytest.raises(ConnectorError, match="UNRESOLVED_OPERATIONS"):
            restarted.clear_quarantine()
    finally:
        restarted.close()


def test_revision_requires_verified_previous_and_explicit_reference(fiscal_config, job):
    journal = Journal(fiscal_config)
    try:
        jid = journal.submit("erp-demo", job)
        revision = change(job, request_id="revision-2", revision=2, replaces=job.request_id)
        with pytest.raises(ConnectorError, match="UNCONFIRMED"):
            journal.submit("erp-demo", revision)
        journal.claim()
        journal.finish(jid, "needs_review", {"accounting_verified": False})
        with pytest.raises(ConnectorError, match="UNCONFIRMED"):
            journal.submit("erp-demo", revision)
        journal.resolve(
            "erp-demo",
            job.company,
            job.request_id,
            job.fingerprint,
            "applied",
            "Fictional test accounting checked",
        )
        assert journal.submit("erp-demo", revision) != jid
        assert journal.submit("erp-demo", job) == jid
        with pytest.raises(ConnectorError, match="INVALID_RECONCILIATION"):
            journal.resolve(
                "erp-demo",
                job.company,
                job.request_id,
                job.fingerprint,
                "applied",
                "Fictional checked again",
            )
    finally:
        journal.close()


def test_failed_resolution_does_not_put_job_back_in_queue(config, job):
    journal = Journal(config)
    try:
        jid = journal.submit("erp-demo", job)
        journal.claim()
        journal.finish(jid, "unknown", {})
        journal.resolve(
            "erp-demo",
            job.company,
            job.request_id,
            job.fingerprint,
            "not_applied",
            "Fictional document absent in UI",
        )
        assert journal.submit("erp-demo", change(job, request_id="fresh-id")) == jid
        assert journal.claim() is None
    finally:
        journal.close()


def test_separate_company_and_integration_scope(config_data, job):
    second = deepcopy(config_data["companies"][0])
    second.update(id="second", directory="SECOND")
    config_data["companies"].append(second)
    other = deepcopy(config_data["integrations"][0])
    other.update(id="other", companies=["second"])
    config_data["integrations"].append(other)
    config = Config.parse(config_data)
    journal = Journal(config)
    try:
        first = journal.submit("erp-demo", job)
        second_id = journal.submit("other", change(job, company="second"))
        assert first != second_id
        with pytest.raises(ConnectorError, match="FORBIDDEN"):
            journal.submit("other", job)
        with pytest.raises(ConnectorError, match="NOT_FOUND"):
            journal.lookup("other", "testdev", job.request_id)
        assert all(v["company"] == "second" for v in journal.outbox("other"))
    finally:
        journal.close()


def test_same_business_document_across_integrations_is_reserved(config_data, job):
    other = deepcopy(config_data["integrations"][0])
    other["id"] = "other"
    config_data["integrations"].append(other)
    journal = Journal(Config.parse(config_data))
    try:
        journal.submit("erp-demo", job)
        with pytest.raises(ConnectorError, match="DOCUMENT_ALREADY_RESERVED"):
            journal.submit("other", job)
    finally:
        journal.close()


def test_config_rebinding_and_revocation(config_data, job):
    config = Config.parse(config_data)
    journal = Journal(config)
    jid = journal.submit("erp-demo", job)
    journal.close()
    config_data["companies"][0]["directory"] = "OTHER"
    with pytest.raises(ConnectorError, match="JOURNAL_BINDING_MISMATCH"):
        Journal(Config.parse(config_data))
    config_data["companies"][0]["directory"] = "TESTDEV"
    config_data["integrations"][0]["operations"] = ["catalogs.read"]
    journal = Journal(Config.parse(config_data))
    try:
        assert journal.claim() is None
        assert journal.view(jid)["state"] == "failed"
        assert journal.outbox("erp-demo") == []
    finally:
        journal.close()


def test_result_outbox_retries_without_reexecuting(config, job):
    journal = Journal(config)
    try:
        jid = journal.submit("erp-demo", job)
        initial = journal.outbox("erp-demo")[0]
        journal.claim()
        journal.finish(jid, "needs_review", {"partial": True})
        journal.acknowledge(initial)
        new = journal.outbox("erp-demo")[0]
        assert new["result_version"] > initial["result_version"]
        assert new == journal.outbox("erp-demo")[0]
        journal.acknowledge(new)
        journal.acknowledge(initial)
        assert journal.outbox("erp-demo") == []
        assert journal.claim() is None
    finally:
        journal.close()


def test_missing_journal_cannot_silently_forget_imports(config, job):
    journal = Journal(config)
    journal.submit("erp-demo", job)
    journal.close()
    (config.state_dir / "journal.sqlite3").unlink()
    for initialize in (False, True):
        with pytest.raises(ConnectorError, match="JOURNAL_MISSING"):
            Journal(config, initialize=initialize)


@pytest.mark.parametrize("change_field", ["partner", "operation", "number"])
def test_document_and_receipt_collision_cannot_bypass_identity(config, request_data, change_field):
    journal = Journal(config)
    try:
        journal.submit("erp-demo", Request.parse(request_data))
        other = deepcopy(request_data)
        other["request_id"] = "another-document"
        if change_field == "operation":
            other["operation"] = "incoming.invoice.import"
        elif change_field == "number":
            other["payload"]["number"] += 1
        else:
            other["payload"]["partner"] = "another-partner"
        with pytest.raises(ConnectorError, match="DOCUMENT_NUMBER_ALREADY_RESERVED"):
            journal.submit("erp-demo", Request.parse(other))
    finally:
        journal.close()


def test_the_partner_identifier_cannot_change_under_a_journal(config_data):
    config_data["companies"][0]["partner_id"] = "CodFiscal"
    with pytest.raises(ConnectorError, match="JOURNAL_BINDING_MISMATCH"):
        Journal(Config.parse(config_data))


def as_before_the_binding(journal):
    """A journal written by 0.1.6, which had no partner binding."""
    journal.db.execute("DELETE FROM metadata WHERE key LIKE 'partner_id:%'")


def test_a_journal_from_before_the_binding_keeps_codextern_for_waiting_jobs(config_data, job):
    journal = Journal(Config.parse(config_data))
    journal.submit("erp-demo", job)
    as_before_the_binding(journal)
    journal.close()
    config_data["companies"][0]["partner_id"] = "CodFiscal"
    with pytest.raises(ConnectorError, match="JOURNAL_BINDING_MISMATCH"):
        Journal(Config.parse(config_data))


def test_a_journal_from_before_the_binding_with_nothing_waiting_takes_the_config(config_data):
    journal = Journal(Config.parse(config_data))
    as_before_the_binding(journal)
    journal.close()
    config_data["companies"][0]["partner_id"] = "CodFiscal"
    Journal(Config.parse(config_data)).close()


def test_a_notice_read_back_as_sent_may_be_replaced_and_the_replacement_finds_it(fiscal_config, job):
    journal = Journal(fiscal_config)
    try:
        jid = journal.submit("erp-demo", job)
        journal.claim()
        journal.finish(jid, "needs_review", {"accounting_verified": False, "persisted_readback_matches": True})
        revision = change(job, request_id="revision-2", revision=2, replaces=job.request_id,
                          payload={**job.payload, "notes": "corectat"})
        second = journal.submit("erp-demo", revision)
        assert second != jid
        assert journal.previous("erp-demo", revision) == job.payload
        assert journal.previous("erp-demo", job) is None
    finally:
        journal.close()


def test_a_notice_not_read_back_cannot_be_replaced(fiscal_config, job):
    journal = Journal(fiscal_config)
    try:
        jid = journal.submit("erp-demo", job)
        journal.claim()
        journal.finish(jid, "needs_review", {"accounting_verified": False, "persisted_readback_matches": False})
        revision = change(job, request_id="revision-2", revision=2, replaces=job.request_id,
                          payload={**job.payload, "notes": "corectat"})
        with pytest.raises(ConnectorError, match="UNCONFIRMED"):
            journal.submit("erp-demo", revision)
    finally:
        journal.close()


def test_an_invoice_revision_saved_by_an_earlier_release_still_reads_but_a_new_one_is_refused(fiscal_config, config, job):
    invoice = change(job, operation="incoming.invoice.import", revision=2, replaces=job.request_id)
    assert invoice.revision == 2
    with pytest.raises(ConnectorError, match="REPLACEMENT_NOT_AUTHORIZED"):
        fiscal_config.authorize("erp-demo", invoice)
    fiscal_config.authorize("erp-demo", invoice, saved=True)
    # A delivery note under a company that names suppliers by external code is not replaced either.
    with pytest.raises(ConnectorError, match="REPLACEMENT_NOT_AUTHORIZED"):
        config.authorize("erp-demo", change(job, revision=2, replaces=job.request_id))
