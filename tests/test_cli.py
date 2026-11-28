import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT

from winmentor_connector.cli import main
from winmentor_connector.local import Codec, Vault


def test_cli_end_to_end_in_temporary_state(config_data, tmp_path):
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config_data))
    base = [sys.executable, "-m", "winmentor_connector", "--config", str(config_file)]

    def run(*args):
        result = subprocess.run([*base, *args], capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    assert run("check-config")["valid"]
    assert run("init")["initialized"]
    assert (
        run("submit", "--integration", "erp-demo", str(ROOT / "examples/catalogs.json"))["state"]
        == "queued"
    )
    completed = run("work-once")
    assert completed["state"] == "succeeded"
    assert completed["result"]["verification"] == "simulation"
    assert run("work-once")["idle"]
    exported = tmp_path / "pontaj.xls"
    result = run(
        "export-timesheet",
        "--integration",
        "erp-demo",
        str(ROOT / "examples/timesheet.json"),
        "--output",
        str(exported),
    )
    assert exported.read_bytes().startswith(b"\xd0\xcf\x11\xe0")
    assert "content_base64" not in result
    assert "result" not in run(
        "show", "--integration", "erp-demo", "--company", "testdev", "demo-catalogs-1"
    )


def test_errors_do_not_echo_input(tmp_path, capsys):
    file = tmp_path / "config.json"
    file.write_text('{"password": "DO-NOT-EXPOSE"}')
    assert main(["--config", str(file), "check-config"]) == 2
    assert "DO-NOT-EXPOSE" not in capsys.readouterr().out


@pytest.mark.skipif(sys.platform != "win32", reason="Real Windows DPAPI and ACL test")
def test_windows_dpapi_secrets_and_payloads(config):
    from dataclasses import replace

    windows = replace(config, mode="docimp")
    codec = Codec("docimp", config.installation)
    payload = {"confidential": "FICTIONAL SECRET DATA"}
    encrypted = codec.encode(payload)
    assert b"FICTIONAL SECRET DATA" not in encrypted
    assert codec.decode(encrypted) == payload
    vault = Vault(windows)
    vault.set("test-password", "FICTIONAL-PASSWORD")
    assert vault.get("test-password") == "FICTIONAL-PASSWORD"
    assert (
        b"FICTIONAL-PASSWORD"
        not in (Path(windows.state_dir) / "secrets/test-password.dpapi").read_bytes()
    )


def test_resolve_refuses_orphan_worker(config_data, config, job, tmp_path, capsys):
    from winmentor_connector.journal import Journal

    journal = Journal(config)
    jid = journal.submit("erp-demo", job)
    assert journal.claim() == jid
    config_path = tmp_path / "operator-config.json"
    config_path.write_text(json.dumps(config_data))
    script = "from pathlib import Path; import sys; from winmentor_connector.local import execution_lock;\nwith execution_lock(Path(sys.argv[1]), worker=True):\n print('READY', flush=True); sys.stdin.read(1)"
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(config.state_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "READY"
        args = [
            "--config",
            str(config_path),
            "resolve",
            "--integration",
            "erp-demo",
            "--company",
            "testdev",
            job.request_id,
            "--fingerprint",
            job.fingerprint,
            "--decision",
            "applied",
            "--evidence",
            "Fictional accounting verification",
        ]
        assert main(args) == 2
        assert "WORKER_BUSY" in capsys.readouterr().out
        assert journal.view(jid)["state"] == "running"
    finally:
        child.communicate("x", timeout=5)
        journal.close()
