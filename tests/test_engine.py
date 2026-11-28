import subprocess
import sys
import time

import pytest

from winmentor_connector.engine import Engine, ProcessRunner
from winmentor_connector.errors import ConnectorError
from winmentor_connector.journal import Journal
from winmentor_connector.local import execution_lock


class LostResponse:
    def __init__(self):
        self.calls = 0

    def run(self, context, job, timeout):
        self.calls += 1
        raise TimeoutError("PRIVATE VENDOR ERROR SHOULD NOT LEAK")


def test_lost_response_and_new_id_cannot_repeat_write(config, job):
    journal = Journal(config)
    jid = journal.submit("erp-demo", job)
    journal.close()
    runner = LostResponse()
    result = Engine(config, runner).once()
    assert result["state"] == "unknown"
    assert "PRIVATE" not in str(result)
    with pytest.raises(ConnectorError, match="INSTALLATION_QUARANTINED"):
        Engine(config, runner).once()
    assert runner.calls == 1
    journal = Journal(config)
    assert journal.view(jid)["state"] == "unknown"
    journal.close()


def test_actual_subprocess_mock_uses_durable_queue(config, job):
    journal = Journal(config)
    journal.submit("erp-demo", job)
    journal.close()
    result = Engine(config).once()
    assert result["state"] == "needs_review"
    assert result["result"]["simulated"] is True
    assert Engine(config).once() is None


def test_execution_lock_prevents_second_owner(config):
    # Windows mutexes are recursive on the same thread, so contend in another process.
    command = [
        sys.executable,
        "-c",
        "from pathlib import Path; from winmentor_connector.local import execution_lock; import sys;\nwith execution_lock(Path(sys.argv[1])): print('ACQUIRED')",
        str(config.state_dir),
    ]
    with execution_lock(config.state_dir):
        response = subprocess.run(command, capture_output=True, text=True, timeout=5)
        assert response.returncode != 0
        assert "ACQUIRED" not in response.stdout
    response = subprocess.run(command, capture_output=True, text=True, timeout=5)
    assert response.returncode == 0


def test_timeout_includes_worker_that_never_reads_stdin(config, job, monkeypatch):
    original = subprocess.Popen

    def blocked(*args, **kwargs):
        return original([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)

    monkeypatch.setattr("winmentor_connector.engine.subprocess.Popen", blocked)
    start = time.monotonic()
    with pytest.raises(ConnectorError, match="WORKER_TIMEOUT"):
        ProcessRunner().run({"state_dir": str(config.state_dir), "padding": "x" * 200000}, job, 1)
    assert time.monotonic() - start < 6


def test_unexpected_worker_stdout_is_bounded(config, job, monkeypatch):
    original = subprocess.Popen

    def flooding(*args, **kwargs):
        return original(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x'*3000000)"], **kwargs
        )

    monkeypatch.setattr("winmentor_connector.engine.subprocess.Popen", flooding)
    with pytest.raises(ConnectorError, match="WORKER_FAILURE"):
        ProcessRunner().run({"state_dir": str(config.state_dir)}, job, 5)


def test_queue_revocation_prevents_com(config, job):
    journal = Journal(config)
    jid = journal.submit("erp-demo", job)
    journal.revoke("erp-demo")
    journal.close()
    runner = LostResponse()
    assert Engine(config, runner).once() is None
    assert runner.calls == 0
    journal = Journal(config)
    try:
        assert journal.view(jid)["state"] == "failed"
        assert journal.outbox("erp-demo") == []
        with pytest.raises(ConnectorError, match="REMOTE_ACCESS_REVOKED"):
            journal.submit("erp-demo", job)
    finally:
        journal.close()


class Recording:
    def __init__(self):
        self.contexts = []

    def run(self, context, job, timeout):
        self.contexts.append(context)
        return "needs_review", {"code": "ACCOUNTING_REVIEW_REQUIRED", "write_attempted": True, "persisted_readback_matches": True}


def test_a_group_brings_the_notes_as_sent_and_an_unknown_one_writes_nothing(fiscal_config, job):
    from copy import deepcopy

    from winmentor_connector.models import Request

    journal = Journal(fiscal_config)
    sibling_data = deepcopy(job.wire())
    sibling_data.update(request_id="demo-aviz-1-p2", payload={**job.payload, "number": 9110010, "receipt_number": 931002})
    sibling = Request.parse(sibling_data)
    for request in (job, sibling):
        jid = journal.submit("erp-demo", request)
        journal.claim()
        journal.finish(jid, "needs_review", {"accounting_verified": False, "persisted_readback_matches": True})
    first = deepcopy(job.wire())
    first.update(request_id="demo-aviz-1-r2", revision=2, replaces=job.request_id,
                 payload={**job.payload, "lines": [{**job.payload["lines"][0], "quantity": "0.75"}],
                          "group": [{"number": 9110010, "replaces": "demo-aviz-1-p2"}]})
    journal.submit("erp-demo", Request.parse(first))
    journal.close()
    runner = Recording()
    result = Engine(fiscal_config, runner).once()
    assert result["state"] == "needs_review"
    assert runner.contexts[0]["group_previous"] == [sibling.payload]

    # A member the journal does not know: refused before the worker runs.
    journal = Journal(fiscal_config)
    other = deepcopy(sibling.wire())
    other.update(request_id="demo-aviz-1-p2-r2", revision=2, replaces="demo-aviz-1-p2",
                 payload={**sibling.payload, "lines": [{**sibling.payload["lines"][0], "quantity": "0.3"}],
                          "group": [{"number": 911001, "replaces": "missing-1"}]})
    jid = journal.submit("erp-demo", Request.parse(other))
    journal.close()
    result = Engine(fiscal_config, runner).once()
    assert (result["state"], result["result"]["code"], result["result"]["write_attempted"]) == (
        "failed", "GROUP_PREVIOUS_REVISION_NOT_FOUND", False)
    assert len(runner.contexts) == 1


def test_a_group_naming_another_kind_of_request_or_too_large_writes_nothing(fiscal_config, job, monkeypatch):
    from copy import deepcopy

    from winmentor_connector.models import Request

    journal = Journal(fiscal_config)
    jid = journal.submit("erp-demo", job)
    journal.claim()
    journal.finish(jid, "needs_review", {"accounting_verified": False, "persisted_readback_matches": True})
    read = Request.parse(deepcopy(job.wire()) | {"request_id": "a-read-1", "operation": "incoming.read", "payload": {}})
    rid = journal.submit("erp-demo", read)
    journal.claim()
    journal.finish(rid, "succeeded", {"tables": {}})
    first = deepcopy(job.wire())
    first.update(request_id="demo-aviz-1-r2", revision=2, replaces=job.request_id,
                 payload={**job.payload, "lines": [{**job.payload["lines"][0], "quantity": "0.75"}],
                          "group": [{"number": 9110010, "replaces": "a-read-1"}]})
    journal.submit("erp-demo", Request.parse(first))
    journal.close()
    runner = Recording()
    result = Engine(fiscal_config, runner).once()
    assert (result["state"], result["result"]["code"]) == ("failed", "GROUP_PREVIOUS_REVISION_NOT_FOUND")
    assert not runner.contexts
    assert Journal(fiscal_config).quarantined() is None


def test_a_context_too_large_for_the_worker_is_refused_before_it_runs(fiscal_config, job, monkeypatch):
    monkeypatch.setattr("winmentor_connector.engine.MAX_MESSAGE", 200)
    journal = Journal(fiscal_config)
    journal.submit("erp-demo", job)
    journal.close()
    runner = Recording()
    result = Engine(fiscal_config, runner).once()
    assert (result["state"], result["result"]["code"], result["result"]["write_attempted"]) == ("failed", "MESSAGE_TOO_LARGE", False)
    assert not runner.contexts
