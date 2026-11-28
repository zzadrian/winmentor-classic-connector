import os
import subprocess
import sys
import threading

from .errors import ConnectorError
from .journal import FINAL, Journal
from .local import Vault, execution_lock
from .models import READS
from .validation import MAX_MESSAGE, canonical, fields, loads


class ProcessRunner:
    def run(self, context, request, timeout):
        message = canonical({"context": context, "request": request.wire()}).encode()
        if len(message) > MAX_MESSAGE:
            raise ConnectorError("MESSAGE_TOO_LARGE")
        # Isolated Python: no PYTHONPATH, current directory import or user site packages.
        process = subprocess.Popen(
            [sys.executable, "-I", "-m", "winmentor_connector.worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={
                k: v
                for k, v in os.environ.items()
                if k not in {"SSLKEYLOGFILE", "PYTHONPATH", "PYTHONSTARTUP"}
            },
            close_fds=True,
        )
        chunks = []
        overflow = threading.Event()

        def read_output():
            total = 0
            while block := process.stdout.read(65536):
                total += len(block)
                if total > MAX_MESSAGE:
                    overflow.set()
                    process.kill()
                    return
                chunks.append(block)

        reader = threading.Thread(target=read_output, daemon=True)
        reader.start()

        def send_input():
            try:
                process.stdin.write(message)
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass

        writer = threading.Thread(target=send_input, daemon=True)
        writer.start()
        try:
            process.wait(timeout=timeout)
            reader.join(timeout=2)
            if process.returncode != 0 or overflow.is_set() or reader.is_alive():
                raise ConnectorError("WORKER_FAILURE")
            answer = loads(b"".join(chunks))
            fields(answer, {"state", "result"})
            if answer["state"] not in FINAL or not isinstance(answer["result"], dict):
                raise ConnectorError("INVALID_WORKER_RESULT")
            return answer["state"], answer["result"]
        except (subprocess.TimeoutExpired, BrokenPipeError):
            raise ConnectorError("WORKER_TIMEOUT_OR_DISCONNECTED") from None
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            reader.join(timeout=2)
            writer.join(timeout=2)
            process.stdout.close()
            if not process.stdin.closed:
                process.stdin.close()


class Engine:
    def __init__(self, config, runner=None, vendor_left=None):
        self.config = config
        self.runner = runner or ProcessRunner()
        if vendor_left is not None:
            self.vendor_left = vendor_left

    def vendor_left(self):
        """Whether a DocImpServer still runs after a failed read, once one that is closing had
        time to go; unknown counts as yes."""
        if self.config.mode != "docimp":
            return False
        try:
            from .windows import vendor_gone

            return not vendor_gone()
        except Exception:
            return True

    def once(self):
        with execution_lock(self.config.state_dir):
            journal = Journal(self.config)
            try:
                journal.recover()
                jid = journal.claim()
                if jid is None:
                    return None
                integration, request = journal.request(jid)
                company = self.config.authorize(integration, request, saved=True)
                try:
                    context = {
                        "mode": self.config.mode,
                        "state_dir": str(self.config.state_dir),
                        "directory": company.directory,
                        "operator": company.operator,
                        "partner_id": company.partner_id,
                        "winmentor_dir": str(self.config.winmentor_dir)
                        if self.config.winmentor_dir
                        else None,
                        "vendor_sha256": self.config.vendor_sha256,
                        "timeout_seconds": self.config.timeout_seconds,
                        "data_dir": str(self.config.data_dir) if self.config.data_dir else None,
                        # A replacement first checks WinMENTOR still holds the revision it replaces.
                        "previous_payload": journal.previous(integration, request)
                        if request.revision > 1
                        else None,
                        "password": Vault(self.config).get(company.password_secret)
                        if request.operation != "timesheet.export"
                        else "",
                    }
                    if request.revision > 1 and context["previous_payload"] is None:
                        raise ConnectorError("PREVIOUS_REVISION_NOT_FOUND")
                    # The ticket's other notes as WinMENTOR should hold them, checked before this write.
                    group = []
                    for member in request.payload.get("group", ()):
                        sent = journal.request_of(integration, request.company, member["replaces"])
                        # A delivery note of the same supplier and period, with the member's number.
                        held = sent["payload"] if sent else None
                        if (
                            not sent
                            or sent.get("operation") != request.operation
                            or (sent.get("year"), sent.get("month")) != (request.year, request.month)
                            or not isinstance(held, dict)
                            or held.get("number") != member["number"]
                            or held.get("partner") != request.payload["partner"]
                            or not isinstance(held.get("lines"), list)
                        ):
                            raise ConnectorError("GROUP_PREVIOUS_REVISION_NOT_FOUND")
                        group.append(held)
                    context["group_previous"] = group
                    # Too large for the worker: refused here, before anything runs, not left uncertain.
                    if len(canonical({"context": context, "request": request.wire()}).encode()) > MAX_MESSAGE:
                        raise ConnectorError("MESSAGE_TOO_LARGE")
                except ConnectorError as error:
                    journal.finish(jid, "failed", {"code": error.code, "write_attempted": False})
                    return journal.view(jid)
                # A read writes nothing: its failure is final. The queue keeps going only
                # once no DocImpServer is left running, so the next job starts clean.
                read = request.operation in READS
                try:
                    state, result = self.runner.run(context, request, self.config.timeout_seconds)
                    if read and state == "unknown":
                        state = "failed"
                    # A worker that admits an ambiguous COM failure stops further COM work.
                    quarantine = state == "unknown" or (
                        read and state != "succeeded" and self.vendor_left()
                    )
                    journal.finish(jid, state, result, quarantine=quarantine)
                except Exception:
                    journal.finish(
                        jid,
                        "failed" if read else "unknown",
                        {"code": "WORKER_RESULT_LOST", "verification": "none"},
                        quarantine=not read or self.vendor_left(),
                    )
                return journal.view(jid)
            finally:
                journal.close()
