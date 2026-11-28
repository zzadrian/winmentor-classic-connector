import contextlib
import hashlib
import sys
from types import SimpleNamespace

import pytest

from winmentor_connector import windows
from winmentor_connector.errors import ConnectorError


@pytest.fixture
def registry(monkeypatch, tmp_path):
    executable = tmp_path / "DocImpServer.exe"
    executable.write_bytes(b"fictitious vendor executable")
    expected_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
    values = {
        "DocImpServer.DocImpObject\\CLSID": "{TEST-32-BIT-CLASS}",
        "CLSID\\{TEST-32-BIT-CLASS}\\LocalServer32": str(executable),
    }
    opened = []

    @contextlib.contextmanager
    def open_key(root, path, reserved=0, access=0x20019):
        opened.append(path)
        # On the affected x64 PC the default registry view lacks LocalServer32.
        if access != 0x20219 or path not in values:
            raise FileNotFoundError(path)
        yield path

    fake = SimpleNamespace(
        HKEY_CLASSES_ROOT=object(), KEY_READ=0x20019, KEY_WOW64_32KEY=0x200,
        OpenKey=open_key, QueryValueEx=lambda key, name: (values[key], 1),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(windows, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(windows, "vendor_processes", lambda: [])
    return tmp_path, expected_hash, values, opened


def test_x64_client_checks_registered_x86_server(registry):
    directory, expected_hash, _, opened = registry
    assert windows.preflight(directory, expected_hash) == {
        "vendor_sha256": expected_hash, "platform": "windows", "com_architecture": "x86"
    }
    assert len(opened) == 2


@pytest.mark.parametrize("change", ["path", "arguments", "hash", "missing"])
def test_x86_registry_view_preserves_vendor_pin(registry, change):
    directory, expected_hash, values, _ = registry
    server_key = "CLSID\\{TEST-32-BIT-CLASS}\\LocalServer32"
    if change == "path":
        values[server_key] = str(directory / "Other.exe")
    elif change == "arguments":
        values[server_key] += " /alternate"
    elif change == "hash":
        expected_hash = "0" * 64
    else:
        del values[server_key]
    with pytest.raises(ConnectorError, match="DOCIMP_NOT_READY|VENDOR_PIN_MISMATCH"):
        windows.preflight(directory, expected_hash)


def test_preflight_waits_for_a_server_that_is_still_closing(registry, monkeypatch):
    directory, expected_hash, _, _ = registry
    listed = [[{"pid": 1}], [{"pid": 1}], []]
    clock = [0.0]
    monkeypatch.setattr(windows, "vendor_processes", lambda: listed.pop(0))
    monkeypatch.setattr(windows, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    monkeypatch.setattr(windows, "VENDOR_EXIT_WAIT_SECONDS", 15)
    monkeypatch.setattr(windows, "VENDOR_EXIT_POLL_SECONDS", 0.5)
    assert windows.preflight(directory, expected_hash)["platform"] == "windows"
    assert listed == [] and clock[0] == 1.0
    # One that stays is refused once the wait is over, as before.
    monkeypatch.setattr(windows, "vendor_processes", lambda: [{"pid": 1}])
    with pytest.raises(ConnectorError, match="VENDOR_ALREADY_RUNNING"):
        windows.preflight(directory, expected_hash)
    assert 16.0 <= clock[0] <= 17.0


def test_x86_preflight_still_refuses_running_vendor(registry, monkeypatch):
    directory, expected_hash, _, _ = registry
    monkeypatch.setattr(windows, "vendor_processes", lambda: [{"pid": 1}])
    with pytest.raises(ConnectorError, match="VENDOR_ALREADY_RUNNING"):
        windows.preflight(directory, expected_hash)


@pytest.fixture
def process_api(monkeypatch):
    class Handle:
        closed = False

        def Close(self):
            self.closed = True

    process, thread = Handle(), Handle()
    state = {"idle": 0, "wait": 0, "exit": 259, "calls": []}

    def create(*args):
        state["calls"].append(args)
        return process, thread, 123, 456

    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(
        CreateProcess=create, STARTUPINFO=lambda: "startup",
        GetExitCodeProcess=lambda handle: state["exit"], GetProcessId=lambda handle: 123,
    ))
    monkeypatch.setitem(sys.modules, "win32event", SimpleNamespace(
        WaitForInputIdle=lambda handle, timeout: state["idle"],
        WaitForSingleObject=lambda handle, timeout: state["wait"], WAIT_OBJECT_0=0,
    ))
    monkeypatch.setattr(windows, "vendor_processes", lambda: [{"pid": 123}])
    return state, process, thread


def test_vendor_started_from_its_directory_without_inherited_handles(process_api, tmp_path):
    state, process, thread = process_api
    directory = tmp_path / "directory with spaces"
    assert windows.start_vendor(directory) is process
    call = state["calls"][0]
    assert call[0] == str(directory / "DocImpServer.exe")
    assert call[1] == '"' + call[0] + '" -Embedding'
    assert call[4] is False and call[7] == str(directory)
    assert thread.closed and not process.closed
    state["exit"] = 0
    assert windows.finish_vendor(process) == "clean"
    assert process.closed


@pytest.mark.parametrize("failure", ["timeout", "early_exit", "concurrent_vendor"])
def test_startup_failure_releases_handles_without_killing_processes(
    process_api, tmp_path, monkeypatch, failure
):
    state, process, thread = process_api
    if failure == "timeout":
        state["idle"] = 258
    elif failure == "early_exit":
        state["exit"] = 0
    else:
        monkeypatch.setattr(windows, "vendor_processes", lambda: [{"pid": 123}, {"pid": 999}])
    with pytest.raises(RuntimeError):
        windows.start_vendor(tmp_path)
    assert process.closed and thread.closed


@pytest.mark.parametrize("failure", ["timeout", "abnormal_exit"])
def test_shutdown_failure_is_ambiguous_and_never_kills(process_api, failure):
    state, process, _ = process_api
    state["exit"] = 0
    if failure == "timeout":
        state["wait"] = 258
    else:
        state["exit"] = 216
    with pytest.raises(RuntimeError):
        windows.finish_vendor(process)
    assert process.closed


@pytest.fixture
def runtime_dialog(process_api, monkeypatch):
    state, process, _ = process_api
    state.update(exit=259, wait=258, pressed=[], dialog=(11, 22, 217), exit_after_ok=217)

    def wait(handle, timeout):
        return 0 if state["exit"] != 259 else 258

    def press(dialog, button):
        state["pressed"].append((dialog, button))
        state["exit"] = state["exit_after_ok"]

    monkeypatch.setattr(sys.modules["win32event"], "WaitForSingleObject", wait)
    monkeypatch.setattr(windows, "runtime_error_dialog", lambda pid: state["dialog"])
    monkeypatch.setattr(windows, "acknowledge_dialog", press)
    return state, process


def test_known_runtime_error_dialog_is_acknowledged_once(runtime_dialog):
    state, process = runtime_dialog
    assert windows.finish_vendor(process, acknowledge_runtime_error=True) == (
        "runtime_error_217_acknowledged"
    )
    assert state["pressed"] == [(11, 22)]
    assert process.closed


def test_runtime_error_dialog_is_left_open_unless_outcome_settled(runtime_dialog):
    state, process = runtime_dialog
    with pytest.raises(RuntimeError, match="did not exit"):
        windows.finish_vendor(process)
    assert state["pressed"] == []


@pytest.mark.parametrize("case", ["other_exit_code", "clean_exit_code", "no_known_dialog"])
def test_acknowledgement_requires_matching_exit(runtime_dialog, case):
    state, process = runtime_dialog
    if case in ("other_exit_code", "clean_exit_code"):
        state["exit_after_ok"] = 1 if case == "other_exit_code" else 0
        message = "differs"
    else:
        state["dialog"] = None
        message = "did not exit"
    with pytest.raises(RuntimeError, match=message):
        windows.finish_vendor(process, acknowledge_runtime_error=True)
    assert process.closed


@pytest.mark.parametrize("text, code", [
    ("Runtime error 217 at 0E00AFA5", 217),
    ("Runtime error 216 at 00403F2C", 216),
    ("Runtime error 217 at 0E00AFA5 extra", None),
    ("Runtime error 200 at 0E00AFA5", None),
    ("Access violation at address 0E00AFA5", None),
])
def test_runtime_error_text_is_strict(text, code):
    match = windows.RUNTIME_ERROR_TEXT.fullmatch(text)
    assert (int(match.group(1)) if match else None) == code
