import shutil
import ssl
import subprocess
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from winmentor_connector.errors import ConnectorError
from winmentor_connector.journal import Journal
from winmentor_connector.transport import HTTPSChannel, sync_once
from winmentor_connector.validation import MAX_MESSAGE


@pytest.fixture
def remote_config(config):
    integration = replace(
        config.integrations["erp-demo"], endpoint="https://localhost", token_secret="token"
    )
    return replace(config, integrations={integration.id: integration})


def channel(config):
    return HTTPSChannel(replace(config, mode="docimp"), config.integrations["erp-demo"])


def test_strict_channel_checks_identity_before_job(remote_config, monkeypatch):
    c = channel(remote_config)
    reply = {
        "version": 1,
        "installation": "another-installation",
        "customer": remote_config.customer,
        "integration": "erp-demo",
        "delivery_id": None,
        "job": None,
    }
    monkeypatch.setattr(c, "exchange", lambda *args: reply)
    with pytest.raises(ConnectorError, match="REMOTE_IDENTITY_MISMATCH"):
        c.poll()


def test_ack_must_match_company_id_and_version(remote_config, monkeypatch):
    c = channel(remote_config)
    monkeypatch.setattr(
        c,
        "exchange",
        lambda *args: {
            "accepted": True,
            "request_id": "job-1",
            "company": "wrong",
            "result_version": 2,
        },
    )
    with pytest.raises(ConnectorError, match="INVALID_ACKNOWLEDGEMENT"):
        c.publish({"request_id": "job-1", "company": "testdev", "result_version": 2})


def test_network_loss_keeps_durable_outbox(remote_config, job):
    journal = Journal(remote_config)
    try:
        jid = journal.submit("erp-demo", job)

        class Down:
            def __init__(self, *_):
                pass

            def publish(self, _):
                raise ConnectorError("TRANSPORT_UNAVAILABLE")

        assert sync_once(remote_config, journal, Down) == {"erp-demo": "TRANSPORT_UNAVAILABLE"}
        assert journal.outbox("erp-demo")[0]["request_id"] == job.request_id
        assert journal.view(jid)["state"] == "queued"
    finally:
        journal.close()


def test_remote_revocation_is_persisted(remote_config, job):
    journal = Journal(remote_config)
    try:
        journal.submit("erp-demo", job)

        class Revoked:
            def __init__(self, *_):
                pass

            def publish(self, _):
                raise ConnectorError("REMOTE_ACCESS_REVOKED")

        sync_once(remote_config, journal, Revoked)
        assert journal.revoked("erp-demo")
        assert journal.claim() is None
    finally:
        journal.close()
    journal = Journal(remote_config)
    assert journal.revoked("erp-demo")
    journal.close()


def test_invalid_job_is_rejected_without_raw_payload_or_execution(remote_config):
    rejected = []

    class Remote:
        def __init__(self, *_):
            pass

        def poll(self):
            return "delivery-1", {"operation": "shell", "secret": "DO-NOT-LOG"}

        def reject(self, delivery, code):
            rejected.append((delivery, code))

    journal = Journal(remote_config)
    try:
        assert sync_once(remote_config, journal, Remote) == {"erp-demo": "INVALID_REQUEST"}
        assert rejected == [("delivery-1", "INVALID_REQUEST")]
        assert journal.summary()["states"] == {}
    finally:
        journal.close()


@pytest.fixture
def tls_server(tmp_path):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("OpenSSL CLI required to generate an ephemeral TLS test certificate")
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    state = {"status": 200, "body": b'{"ok":true}', "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            state["requests"].append(
                (self.path, self.headers.get("Authorization"), self.rfile.read(length))
            )
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(state["body"])))
            self.send_header("Location", "https://example.invalid/steal-token")
            self.end_headers()
            try:
                self.wfile.write(state["body"])
            except (BrokenPipeError, ssl.SSLError):
                pass

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, cert, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_real_tls_rejects_untrusted_and_never_follows_redirects(
    remote_config, tls_server, monkeypatch
):
    server, cert, state = tls_server
    integration = replace(
        remote_config.integrations["erp-demo"], endpoint=f"https://127.0.0.1:{server.server_port}"
    )
    c = HTTPSChannel(replace(remote_config, mode="docimp"), integration)
    monkeypatch.setattr(
        "winmentor_connector.transport.Vault",
        lambda _: SimpleNamespace(get=lambda name: "FICTIONAL-TOKEN"),
    )
    with pytest.raises(ConnectorError, match="TRANSPORT_UNAVAILABLE"):
        c.exchange("/poll", {})
    assert state["requests"] == []
    original = ssl.create_default_context
    contexts = []

    def trusted():
        context = original(cafile=str(cert))
        contexts.append(context)
        return context

    monkeypatch.setattr("winmentor_connector.transport.ssl.create_default_context", trusted)
    assert c.exchange("/poll", {}) == {"ok": True}
    assert contexts[-1].check_hostname and contexts[-1].verify_mode == ssl.CERT_REQUIRED
    assert contexts[-1].keylog_filename is None
    assert state["requests"][0][1] == "Bearer FICTIONAL-TOKEN"
    state["status"] = 302
    with pytest.raises(ConnectorError, match="REMOTE_HTTP_ERROR"):
        c.exchange("/poll", {})
    assert len(state["requests"]) == 2
    state["status"] = 200
    state["body"] = b'"' + b"x" * MAX_MESSAGE + b'"'
    with pytest.raises(ConnectorError, match="MESSAGE_TOO_LARGE"):
        c.exchange("/poll", {})


def test_revoked_channel_is_not_constructed_or_polled(remote_config):
    journal = Journal(remote_config)
    try:
        journal.revoke("erp-demo")
        before = journal.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

        def forbidden(*_):
            raise AssertionError("Revoked token must not be sent")

        for _ in range(3):
            assert sync_once(remote_config, journal, forbidden) == {
                "erp-demo": "REMOTE_ACCESS_REVOKED"
            }
        assert journal.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before
    finally:
        journal.close()
