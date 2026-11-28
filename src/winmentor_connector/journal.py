"""Durable jobs and result outbox in a private SQLite file, never a vendor DB."""

import contextlib
import sqlite3
import uuid
from datetime import datetime, timezone

from .errors import ConnectorError
from .local import Codec, private_directory
from .models import Request
from .validation import canonical, digest

FINAL = {"succeeded", "failed", "needs_review", "unknown"}


def now():
    return datetime.now(timezone.utc).isoformat()


class Journal:
    def __init__(self, config, *, initialize=False):
        self.config = config
        private_directory(config.state_dir)
        path = config.state_dir / "journal.sqlite3"
        if path.is_symlink():
            raise ConnectorError("UNSAFE_STATE_DIRECTORY")
        exists = path.exists()
        marker = config.state_dir / "journal.initialized"
        if not exists and (not initialize or marker.exists()):
            raise ConnectorError("JOURNAL_MISSING_OR_NOT_INITIALIZED")
        self.codec = Codec(config.mode, config.installation)
        self.db = sqlite3.connect(path, timeout=15, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA synchronous=FULL")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version != 1 and (exists or version != 0):
            self.close()
            raise ConnectorError("UNSUPPORTED_JOURNAL_VERSION")
        # Initial schema only; no upgrades of an existing version or business database.
        if not exists:
            self.db.executescript("""
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, integration TEXT NOT NULL, company TEXT NOT NULL,
                fingerprint TEXT NOT NULL, business_key TEXT, revision INTEGER NOT NULL,
                request BLOB NOT NULL, state TEXT NOT NULL, result BLOB,
                version INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL, updated TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS requests (
                integration TEXT NOT NULL, company TEXT NOT NULL, request_id TEXT NOT NULL,
                job_id TEXT NOT NULL REFERENCES jobs(id), published_version INTEGER NOT NULL DEFAULT -1,
                PRIMARY KEY(integration, company, request_id));
            CREATE TABLE IF NOT EXISTS documents (
                company TEXT NOT NULL, business_key TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES jobs(id),
                PRIMARY KEY(company, business_key));
            CREATE TABLE IF NOT EXISTS reservations (
                company TEXT NOT NULL, reservation_key TEXT NOT NULL, business_key TEXT NOT NULL,
                PRIMARY KEY(company, reservation_key));
            CREATE TABLE IF NOT EXISTS events (
                sequence INTEGER PRIMARY KEY, job_id TEXT REFERENCES jobs(id),
                occurred TEXT NOT NULL, event TEXT NOT NULL);
            PRAGMA user_version=1;
            """)
        try:
            with self.transaction():
                self._bind(
                    "identity", canonical([config.installation, config.customer, config.mode])
                )
                for company in config.companies.values():
                    self._bind("company:" + company.id, company.directory.casefold())
                    # A queued request keeps only the supplier's code: changing how it is read
                    # (CodExtern or CodFiscal) would point an accepted job at another partner.
                    self._bind("partner_id:" + company.id, self._partner_id(company))
                    self._bind("partner_id:" + company.id, company.partner_id)
            if not marker.exists():
                with marker.open("xb") as output:
                    output.write(b"v1\n")
                    output.flush()
                    import os

                    os.fsync(output.fileno())
        except BaseException:
            self.close()
            raise

    def _partner_id(self, company):
        """The partner field to bind. A journal from before 0.1.7 has no binding: its jobs still
        waiting were accepted under CodExtern, the only field then, so those keep it; with none
        waiting, nothing can be reinterpreted and the configured field is bound."""
        key = "partner_id:" + company.id
        if self.db.execute("SELECT 1 FROM metadata WHERE key=?", (key,)).fetchone():
            return company.partner_id
        waiting = self.db.execute(
            # Only imports carry a business key and a supplier; reads and exports do not.
            "SELECT 1 FROM jobs WHERE company=? AND state IN ('queued','running')"
            " AND business_key IS NOT NULL",
            (company.id,),
        ).fetchone()
        return "CodExtern" if waiting else company.partner_id

    def _bind(self, key, value):
        row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        if row and row[0] != value:
            raise ConnectorError("JOURNAL_BINDING_MISMATCH")
        self.db.execute("INSERT OR IGNORE INTO metadata VALUES (?,?)", (key, value))

    def close(self):
        self.db.close()

    @contextlib.contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def _event(self, jid, event):
        self.db.execute(
            "INSERT INTO events(job_id,occurred,event) VALUES (?,?,?)", (jid, now(), event)
        )

    def _job(self, jid):
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        if row is None:
            raise ConnectorError("NOT_FOUND")
        return row

    def submit(self, integration, request):
        self.config.authorize(integration, request)
        with self.transaction():
            if self.revoked(integration):
                raise ConnectorError("REMOTE_ACCESS_REVOKED")
            old = self.db.execute(
                "SELECT j.* FROM requests r JOIN jobs j ON j.id=r.job_id WHERE r.integration=? AND r.company=? AND r.request_id=?",
                (integration, request.company, request.request_id),
            ).fetchone()
            if old:
                if old["fingerprint"] != request.fingerprint:
                    raise ConnectorError("IDEMPOTENCY_CONFLICT")
                return old["id"]
            current = None
            if request.business_key:
                current = self.db.execute(
                    "SELECT j.* FROM documents d JOIN jobs j ON j.id=d.job_id WHERE d.company=? AND d.business_key=?",
                    (request.company, request.business_key),
                ).fetchone()
            if current and current["integration"] != integration:
                raise ConnectorError("DOCUMENT_ALREADY_RESERVED")
            if current and self._write_not_attempted(current):
                # Nothing reached WinMENTOR, so a new request ID may try again once the
                # cause (a missing supplier, a wrong line) is fixed.
                current = None
            if current:
                if current["fingerprint"] == request.fingerprint:
                    jid = current["id"]
                    self.db.execute(
                        "INSERT INTO requests(integration,company,request_id,job_id) VALUES (?,?,?,?)",
                        (integration, request.company, request.request_id, jid),
                    )
                    self._event(jid, "duplicate_alias")
                    return jid
                previous = self.codec.decode(current["request"])
                if (
                    not self._confirmed(current)
                    or request.revision != current["revision"] + 1
                    or request.replaces != previous["request_id"]
                ):
                    raise ConnectorError("DOCUMENT_CONFLICT_OR_UNCONFIRMED")
            elif request.revision != 1:
                raise ConnectorError("PREVIOUS_REVISION_NOT_FOUND")
            for key in request.reservation_keys:
                reserved = self.db.execute(
                    "SELECT business_key FROM reservations WHERE company=? AND reservation_key=?",
                    (request.company, key),
                ).fetchone()
                if reserved and reserved[0] != request.business_key:
                    raise ConnectorError("DOCUMENT_NUMBER_ALREADY_RESERVED")
                self.db.execute(
                    "INSERT OR IGNORE INTO reservations VALUES (?,?,?)",
                    (request.company, key, request.business_key),
                )
            if (
                self.db.execute("SELECT COUNT(*) FROM jobs WHERE state='queued'").fetchone()[0]
                >= 1000
            ):
                raise ConnectorError("QUEUE_FULL")
            jid = str(uuid.uuid4())
            self.db.execute(
                "INSERT INTO jobs(id,integration,company,fingerprint,business_key,revision,request,state,created,updated) VALUES (?,?,?,?,?,?,?,'queued',?,?)",
                (
                    jid,
                    integration,
                    request.company,
                    request.fingerprint,
                    request.business_key,
                    request.revision,
                    self.codec.encode(request.wire()),
                    now(),
                    now(),
                ),
            )
            self.db.execute(
                "INSERT INTO requests(integration,company,request_id,job_id) VALUES (?,?,?,?)",
                (integration, request.company, request.request_id, jid),
            )
            if request.business_key:
                self.db.execute(
                    "INSERT INTO documents VALUES (?,?,?) ON CONFLICT(company,business_key) DO UPDATE SET job_id=excluded.job_id",
                    (request.company, request.business_key, jid),
                )
            self._event(jid, "accepted")
            return jid

    def lookup(self, integration, company, request_id):
        row = self.db.execute(
            "SELECT job_id FROM requests WHERE integration=? AND company=? AND request_id=?",
            (integration, company, request_id),
        ).fetchone()
        if not row:
            raise ConnectorError("NOT_FOUND")
        request = Request.parse(self.codec.decode(self._job(row[0])["request"]))
        self.config.authorize(integration, request, saved=True)
        return self.view(row[0], request_id)

    def view(self, jid, request_id=None):
        row = self._job(jid)
        req = self.codec.decode(row["request"])
        return {
            "version": 1,
            "installation": self.config.installation,
            "customer": self.config.customer,
            "integration": row["integration"],
            "company": row["company"],
            "request_id": request_id or req["request_id"],
            "operation": req["operation"],
            "fingerprint": row["fingerprint"],
            "state": row["state"],
            "revision": row["revision"],
            "result_version": row["version"],
            "updated": row["updated"],
            "result": self.codec.decode(row["result"]) if row["result"] else None,
        }

    def request(self, jid):
        row = self._job(jid)
        return row["integration"], Request.parse(self.codec.decode(row["request"]))

    def previous(self, integration, request):
        """The payload of the revision a replacement replaces, as it was sent; None when unknown."""
        if request.replaces is None:
            return None
        return self.payload_of(integration, request.company, request.replaces)

    def payload_of(self, integration, company, request_id):
        """The payload a request carried, as it was sent; None when unknown."""
        sent = self.request_of(integration, company, request_id)
        return sent["payload"] if sent else None

    def request_of(self, integration, company, request_id):
        """A request as it was sent (its wire form); None when unknown."""
        row = self.db.execute(
            "SELECT jobs.request FROM requests JOIN jobs ON jobs.id = requests.job_id "
            "WHERE requests.integration=? AND requests.company=? AND requests.request_id=?",
            (integration, company, request_id),
        ).fetchone()
        return self.codec.decode(row[0]) if row else None

    def quarantine(self, code):
        self.db.execute(
            "INSERT INTO metadata VALUES ('quarantine',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (code,),
        )

    def quarantined(self):
        row = self.db.execute("SELECT value FROM metadata WHERE key='quarantine'").fetchone()
        return row[0] if row else None

    def recover(self):
        """Only call while owning execution_lock; reads can also leave COM alive."""
        with self.transaction():
            rows = self.db.execute("SELECT id FROM jobs WHERE state='running'").fetchall()
            for row in rows:
                self._finish(row[0], "unknown", {"code": "INTERRUPTED", "verification": "none"})
            if rows:
                self.quarantine("INTERRUPTED_WORKER")
            return len(rows)

    def claim(self):
        with self.transaction():
            if self.quarantined():
                raise ConnectorError("INSTALLATION_QUARANTINED")
            if self.db.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone():
                raise ConnectorError("WORKER_BUSY")
            for row in self.db.execute(
                "SELECT * FROM jobs WHERE state='queued' ORDER BY created,id"
            ).fetchall():
                request = Request.parse(self.codec.decode(row["request"]))
                try:
                    self.config.authorize(row["integration"], request, saved=True)
                    if self.revoked(row["integration"]):
                        raise ConnectorError("REMOTE_ACCESS_REVOKED")
                except ConnectorError:
                    self._finish(row["id"], "failed", {"code": "AUTHORIZATION_REVOKED"})
                    continue
                self.db.execute(
                    "UPDATE jobs SET state='running',version=version+1,updated=? WHERE id=?",
                    (now(), row["id"]),
                )
                self._event(row["id"], "started")
                return row["id"]
            return None

    def _confirmed(self, job):
        """In WinMENTOR as sent: attested, or written and read back as sent by a new DocImpServer process
        (the night import's delivery notes, 0.1.11). Only such a revision may be replaced."""
        if job["state"] == "succeeded":
            return True
        if job["state"] != "needs_review" or not job["result"]:
            return False
        return self.codec.decode(job["result"]).get("persisted_readback_matches") is True

    def _write_not_attempted(self, job):
        # A refused replacement still has an earlier revision in WinMENTOR: it is not retried here.
        if job["state"] != "failed" or job["revision"] != 1 or not job["result"]:
            return False
        # Not a resolve(not_applied): that attestation deliberately never requeues a document.
        return self.codec.decode(job["result"]).get("write_attempted") is False

    def _finish(self, jid, state, result):
        self.db.execute(
            "UPDATE jobs SET state=?,result=?,version=version+1,updated=? WHERE id=?",
            (state, self.codec.encode(result), now(), jid),
        )
        self._event(jid, state)

    def finish(self, jid, state, result, quarantine=False):
        if state not in FINAL:
            raise ConnectorError("INVALID_RESULT_STATE")
        with self.transaction():
            if self._job(jid)["state"] != "running":
                raise ConnectorError("INVALID_TRANSITION")
            self._finish(jid, state, result)
            if quarantine:
                self.quarantine("WORKER_NOT_CONFIRMED_CLOSED")

    def resolve(self, integration, company, request_id, fingerprint, decision, evidence):
        """Local operator attestation only. Never puts a job back in the queue."""
        view = self.lookup(integration, company, request_id)
        if (
            decision not in {"applied", "not_applied"}
            or not isinstance(evidence, str)
            or not 10 <= len(evidence) <= 1000
        ):
            raise ConnectorError("RECONCILIATION_EVIDENCE_REQUIRED")
        with self.transaction():
            row = self.db.execute(
                "SELECT job_id FROM requests WHERE integration=? AND company=? AND request_id=?",
                (integration, company, request_id),
            ).fetchone()
            current = self._job(row[0])
            if current["fingerprint"] != fingerprint or current["state"] not in {
                "unknown",
                "needs_review",
            }:
                raise ConnectorError("INVALID_RECONCILIATION")
            self._finish(
                row[0],
                "succeeded" if decision == "applied" else "failed",
                {
                    "verification": "local_operator",
                    "decision": decision,
                    "evidence": evidence,
                    "prior_result_digest": digest(view["result"]),
                },
            )
        return self.view(row[0], request_id)

    def clear_quarantine(self):
        # CLI verifies vendor shutdown before entering this local-only method.
        with self.transaction():
            if self.db.execute(
                "SELECT 1 FROM jobs WHERE state IN ('running','unknown')"
            ).fetchone():
                raise ConnectorError("UNRESOLVED_OPERATIONS")
            self.db.execute("DELETE FROM metadata WHERE key='quarantine'")
            self._event(None, "provider_shutdown_confirmed")

    def outbox(self, integration, limit=50):
        if self.revoked(integration):
            return []
        rows = self.db.execute(
            "SELECT r.request_id,j.* FROM requests r JOIN jobs j ON j.id=r.job_id WHERE r.integration=? AND r.published_version<j.version ORDER BY j.updated",
            (integration,),
        )
        output = []
        for row in rows:
            try:
                self.config.authorize(
                    integration, Request.parse(self.codec.decode(row["request"])), saved=True
                )
            except ConnectorError:
                continue
            output.append(self.view(row["id"], row["request_id"]))
            if len(output) >= limit:
                break
        return output

    def acknowledge(self, view):
        self.db.execute(
            "UPDATE requests SET published_version=MAX(published_version,?) WHERE integration=? AND company=? AND request_id=?",
            (view["result_version"], view["integration"], view["company"], view["request_id"]),
        )

    def summary(self):
        return {
            "quarantine": self.quarantined(),
            "states": {
                r[0]: r[1]
                for r in self.db.execute("SELECT state,COUNT(*) FROM jobs GROUP BY state")
            },
        }

    def revoked(self, integration):
        return (
            self.db.execute(
                "SELECT 1 FROM metadata WHERE key=?", ("revoked:" + integration,)
            ).fetchone()
            is not None
        )

    def revoke(self, integration):
        with self.transaction():
            self.db.execute(
                "INSERT OR REPLACE INTO metadata VALUES (?, 'true')", ("revoked:" + integration,)
            )
            self._event(None, "integration_revoked:" + integration)

    def resume_integration(self, integration):
        if integration not in self.config.integrations:
            raise ConnectorError("FORBIDDEN")
        with self.transaction():
            self.db.execute("DELETE FROM metadata WHERE key=?", ("revoked:" + integration,))
            self._event(None, "integration_resumed_locally:" + integration)
