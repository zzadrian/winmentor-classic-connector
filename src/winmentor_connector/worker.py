"""One operation, one process. Invoked internally with a bounded JSON stdin message."""

import sys

from .adapter import execute_docimp
from .errors import ConnectorError
from .local import execution_lock
from .models import CATALOG_WRITES, READS, WRITES, Request
from .timesheets import export
from .validation import MAX_MESSAGE, canonical, fields, loads


def dispatch(message):
    fields(message, {"context", "request"})
    context = message["context"]
    request = Request.parse(message["request"])
    if request.operation == "timesheet.export":
        return "succeeded", export(request)
    if context["mode"] == "mock":
        if request.operation in CATALOG_WRITES:
            return "succeeded", {"code": "ARTICLE_CREATED", "verification": "simulation", "simulated": True}
        if request.operation in WRITES:
            return "needs_review", {
                "verification": "simulation",
                "simulated": True,
                "accounting_verified": False,
            }
        return "succeeded", {"verification": "simulation", "simulated": True, "tables": {}}
    if context["mode"] != "docimp":
        raise ConnectorError("INVALID_MODE")
    return execute_docimp(context, request)


def main():
    message = loads(sys.stdin.buffer.read(MAX_MESSAGE + 1))
    # A second lock protects against an orphan worker after its supervisor dies.
    # A read changes nothing in WinMENTOR: its failure is final and never quarantines the queue.
    read = isinstance(message.get("request"), dict) and message["request"].get("operation") in READS
    with execution_lock(message["context"]["state_dir"], worker=True):
        try:
            state, result = dispatch(message)
            answer = {"state": state, "result": result}
        except ConnectorError as error:
            answer = {"state": "failed", "result": {"code": error.code, "write_attempted": False}}
        except Exception:
            # Exceptions not classified by the adapter cannot certify non-execution.
            answer = {
                "state": "failed" if read else "unknown",
                "result": {"code": "WORKER_FAILURE", "verification": "none"},
            }
        output = canonical(answer).encode()
        if len(output) > MAX_MESSAGE - 8192:
            output = canonical(
                {"state": "failed" if read else "unknown", "result": {"code": "RESULT_TOO_LARGE"}}
            ).encode()
        sys.stdout.buffer.write(output)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
