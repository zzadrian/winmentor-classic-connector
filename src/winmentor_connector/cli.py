import argparse
import base64
import getpass
import json
import signal
import sys
import threading
from pathlib import Path

from . import __version__
from .config import Config
from .engine import Engine
from .errors import ConnectorError
from .journal import Journal
from .local import Vault, execution_lock
from .models import OPERATIONS, Request
from .timesheets import export
from .transport import sync_once
from .validation import MAX_MESSAGE, loads


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False, sort_keys=True))


def request_file(path):
    with Path(path).open("rb") as stream:
        return Request.parse(loads(stream.read(MAX_MESSAGE + 1)))


def serve(path, interval):
    stop = threading.Event()
    wake = threading.Event()
    # Set by the worker after a job, so its result is published without waiting a full interval.
    publish = threading.Event()

    def halt(*_):
        stop.set()
        wake.set()
        publish.set()

    signal.signal(signal.SIGINT, halt)
    signal.signal(signal.SIGTERM, halt)

    def work():
        while not stop.is_set():
            try:
                # Re-read grants before every operation, including queued work after revocation.
                result = Engine(Config.load(path)).once()
                if result:
                    emit(
                        {
                            "event": "job",
                            "request_id": result["request_id"],
                            "state": result["state"],
                        }
                    )
                    publish.set()
                    continue
            except ConnectorError as error:
                emit({"event": "worker", "code": error.code})
            except Exception:
                emit({"event": "worker", "code": "LOCAL_STATE_FAILURE"})
            wake.wait(interval)
            wake.clear()

    worker = threading.Thread(target=work, name="connector-worker")
    worker.start()
    try:
        while not stop.is_set():
            try:
                config = Config.load(path)
                journal = Journal(config)
                try:
                    emit({"event": "sync", "integrations": sync_once(config, journal)})
                finally:
                    journal.close()
                wake.set()
            except ConnectorError as error:
                emit({"event": "sync", "code": error.code})
            except Exception:
                emit({"event": "sync", "code": "LOCAL_STATE_FAILURE"})
            publish.wait(interval)
            publish.clear()
    finally:
        halt()
        # A running COM operation gets its bounded deadline; do not silently abandon it.
        worker.join()


def parser():
    p = argparse.ArgumentParser(description="WinMENTOR local connector")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--config", required=True, type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("check-config")
    sub.add_parser("init")
    sub.add_parser("doctor")
    sub.add_parser("status")
    secret = sub.add_parser("secret-set")
    secret.add_argument("name")
    submit = sub.add_parser("submit")
    submit.add_argument("--integration", required=True)
    submit.add_argument("request", type=Path)
    sub.add_parser("work-once")
    sub.add_parser("sync-once")
    daemon = sub.add_parser("serve")
    daemon.add_argument("--interval", type=int, default=10, choices=range(1, 301))
    show = sub.add_parser("show")
    show.add_argument("--integration", required=True)
    show.add_argument("--company", required=True)
    show.add_argument("request_id")
    show.add_argument("--include-result", action="store_true")
    reconcile = sub.add_parser("resolve")
    reconcile.add_argument("--integration", required=True)
    reconcile.add_argument("--company", required=True)
    reconcile.add_argument("request_id")
    reconcile.add_argument("--fingerprint", required=True)
    reconcile.add_argument("--decision", choices=["applied", "not_applied"], required=True)
    reconcile.add_argument("--evidence", required=True)
    clear = sub.add_parser("clear-quarantine")
    clear.add_argument("--confirm-provider-closed", required=True, action="store_true")
    resume = sub.add_parser("resume-integration")
    resume.add_argument("integration")
    resume.add_argument("--confirm-access-restored", required=True, action="store_true")
    xls = sub.add_parser("export-timesheet")
    xls.add_argument("--integration", required=True)
    xls.add_argument("request", type=Path)
    xls.add_argument("--output", required=True, type=Path)
    return p


def run(args):
    config = Config.load(args.config)
    if args.command == "check-config":
        return {
            "valid": True,
            "mode": config.mode,
            "companies": sorted(config.companies),
            "operations": sorted(OPERATIONS),
        }
    if args.command == "doctor":
        checks = {"version": __version__, "mode": config.mode, "python": sys.version.split()[0]}
        if config.mode == "docimp":
            from .windows import preflight

            checks.update(preflight(config.winmentor_dir, config.vendor_sha256))
        return checks
    if args.command == "secret-set":
        Vault(config).set(args.name, getpass.getpass("Secret: "))
        return {"stored": True}
    if args.command == "export-timesheet":
        request = request_file(args.request)
        config.authorize(args.integration, request)
        result = export(request)
        # Never overwrite a file the operator already has.
        with args.output.open("xb") as output:
            output.write(base64.b64decode(result.pop("content_base64"), validate=True))
        return result
    if args.command == "serve":
        serve(args.config, args.interval)
        return {"stopped": True}
    if args.command == "work-once":
        return Engine(config).once() or {"idle": True}
    journal = Journal(config, initialize=args.command == "init")
    try:
        if args.command == "init":
            return {"initialized": True, "mode": config.mode}
        if args.command == "submit":
            request = request_file(args.request)
            jid = journal.submit(args.integration, request)
            return journal.view(jid, request.request_id)
        if args.command == "status":
            return journal.summary()
        if args.command == "sync-once":
            return sync_once(config, journal)
        if args.command == "show":
            view = journal.lookup(args.integration, args.company, args.request_id)
            if not args.include_result:
                view.pop("result")
            return view
        if args.command == "resolve":
            with execution_lock(config.state_dir), execution_lock(config.state_dir, worker=True):
                journal.recover()
                return journal.resolve(
                    args.integration,
                    args.company,
                    args.request_id,
                    args.fingerprint,
                    args.decision,
                    args.evidence,
                )
        if args.command == "resume-integration":
            with execution_lock(config.state_dir):
                journal.resume_integration(args.integration)
            return {"resumed": args.integration}
        if args.command == "clear-quarantine":
            with execution_lock(config.state_dir), execution_lock(config.state_dir, worker=True):
                journal.recover()
                if config.mode == "docimp":
                    from .windows import vendor_processes

                    if vendor_processes():
                        raise ConnectorError("VENDOR_ALREADY_RUNNING")
                journal.clear_quarantine()
            return {"quarantine_cleared": True}
    finally:
        journal.close()


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        emit(run(args))
        return 0
    except ConnectorError as error:
        emit({"error": {"code": error.code}})
        return 2
    except (OSError, ValueError, KeyError, TypeError):
        emit({"error": {"code": "LOCAL_INPUT_OR_STATE_ERROR"}})
        return 2
    except Exception:
        emit({"error": {"code": "LOCAL_FAILURE"}})
        return 3
