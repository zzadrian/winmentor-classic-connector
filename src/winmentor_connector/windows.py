"""Windows preflight with no database access or process termination."""

import ctypes
import hashlib
import os
import re
import subprocess
import time
from pathlib import Path

from .errors import ConnectorError


def vendor_processes():
    if os.name != "nt":
        raise ConnectorError("WINDOWS_REQUIRED")
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("usage", wintypes.DWORD),
            ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t),
            ("module", wintypes.DWORD),
            ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD),
            ("priority", wintypes.LONG),
            ("flags", wintypes.DWORD),
            ("exe", wintypes.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise ConnectorError("PROCESS_INSPECTION_FAILED")
    found = []
    try:
        item = Entry()
        item.size = ctypes.sizeof(item)
        more = kernel.Process32FirstW(handle, ctypes.byref(item))
        if not more:
            raise ConnectorError("PROCESS_INSPECTION_FAILED")
        while more:
            # Operators may keep Mentor.exe open: the 2026-10-07 TESTDEV probe read,
            # imported and re-read next to it without locks. Only a DocImpServer
            # instance would be shared, so only that one is refused.
            if item.exe.casefold() == "docimpserver.exe":
                found.append({"name": item.exe, "pid": item.pid})
            more = kernel.Process32NextW(handle, ctypes.byref(item))
    finally:
        kernel.CloseHandle(handle)
    return found


# A server that has just exited may still be listed for a few seconds, e.g. while Windows Error
# Reporting handles the 216/217 finalization crash. The next session waits for it, then refuses.
VENDOR_EXIT_WAIT_SECONDS = 15
VENDOR_EXIT_POLL_SECONDS = 0.5


def vendor_gone():
    deadline = time.monotonic() + VENDOR_EXIT_WAIT_SECONDS
    while vendor_processes():
        if time.monotonic() >= deadline:
            return False
        time.sleep(VENDOR_EXIT_POLL_SECONDS)
    return True


def preflight(directory, expected_hash):
    if os.name != "nt":
        raise ConnectorError("WINDOWS_REQUIRED")
    import winreg

    executable = Path(directory) / "DocImpServer.exe"
    try:
        with executable.open("rb") as source:
            actual_hash = hashlib.file_digest(source, "sha256").hexdigest()
        # Classic BDE registers its out-of-process server in the 32-bit view,
        # including when this client runs under 64-bit Python.
        access = winreg.KEY_READ | winreg.KEY_WOW64_32KEY
        with winreg.OpenKey(
            winreg.HKEY_CLASSES_ROOT, "DocImpServer.DocImpObject\\CLSID", 0, access
        ) as key:
            clsid = winreg.QueryValueEx(key, "")[0]
        with winreg.OpenKey(
            winreg.HKEY_CLASSES_ROOT, "CLSID\\" + clsid + "\\LocalServer32", 0, access
        ) as key:
            registered = winreg.QueryValueEx(key, "")[0].strip()
        # Accept only an exact executable path, optionally quoted. No arguments.
        registered = (
            registered[1:-1]
            if registered.startswith('"') and registered.endswith('"')
            else registered
        )
        if Path(registered).resolve() != executable.resolve() or actual_hash != expected_hash:
            raise ConnectorError("VENDOR_PIN_MISMATCH")
    except (OSError, ValueError):
        raise ConnectorError("DOCIMP_NOT_READY") from None
    if not vendor_gone():
        raise ConnectorError("VENDOR_ALREADY_RUNNING")
    return {"vendor_sha256": actual_hash, "platform": "windows", "com_architecture": "x86"}


def start_vendor(directory):
    """Start the checked local server with a writable BDE working directory.

    Call only after preflight, under the worker mutex. SCM activation otherwise
    starts this legacy server in System32, where its temporary BDE tables fail.
    An ambiguous startup leaves the process intact for operator inspection.
    """
    import win32event
    import win32process

    executable = str(Path(directory) / "DocImpServer.exe")
    process, thread, pid, _ = win32process.CreateProcess(
        executable, subprocess.list2cmdline([executable, "-Embedding"]),
        None, None, False, 0, None, str(directory), win32process.STARTUPINFO(),
    )
    thread.Close()
    try:
        if win32event.WaitForInputIdle(process, 10000) != 0:
            raise RuntimeError("Vendor startup did not become ready")
        if win32process.GetExitCodeProcess(process) != 259:
            raise RuntimeError("Vendor exited during startup")
        running = vendor_processes()
        if len(running) != 1 or running[0]["pid"] != pid:
            raise RuntimeError("Unexpected concurrent vendor process")
        return process
    except BaseException:
        process.Close()
        raise


# Delphi RTL message shown by DocImpServer 26.071 when its unit finalization
# fails after an import (EInvalidPointer in TFDRefCounter). The import has
# already committed by then; OK lets the RTL finish ExitProcess(code).
RUNTIME_ERROR_TEXT = re.compile(r"Runtime error (216|217) at [0-9A-F]{8}")
SHUTDOWN_POLL_MS = 250
# In session 0 the box appeared about 9 s after COM release (1.5 s on a desktop).
SHUTDOWN_POLLS = 120
TERMINATE_POLLS = 40


def window_text(user, hwnd):
    # WM_GETTEXT is marshalled across processes; SMTO_ABORTIFHUNG avoids a hang.
    buffer = ctypes.create_unicode_buffer(256)
    result = ctypes.c_size_t()
    if not user.SendMessageTimeoutW(
        hwnd, 0x000D, len(buffer), buffer, 0x0002, 1000, ctypes.byref(result)
    ):
        return None
    return buffer.value


def runtime_error_dialog(pid):
    """Return (dialog, button, code) for the vendor RTL error box of pid, else None.

    Matches only a top-level #32770 "Error" box owned by pid whose children are
    exactly one OK button and the RTL runtime-error text.
    """
    from ctypes import wintypes

    user = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user.EnumChildWindows.argtypes = [wintypes.HWND, callback, wintypes.LPARAM]
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.SendMessageTimeoutW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPWSTR,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
    ]

    def class_name(hwnd):
        buffer = ctypes.create_unicode_buffer(64)
        user.GetClassNameW(hwnd, buffer, len(buffer))
        return buffer.value

    dialogs = []

    def collect(hwnd, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        # Without an interactive desktop (scheduled task in session 0) the box
        # exists but is never shown, so visibility is not required.
        if owner.value == pid and class_name(hwnd) == "#32770":
            dialogs.append(hwnd)
        return True

    user.EnumWindows(callback(collect), 0)
    for dialog in dialogs:
        if window_text(user, dialog) != "Error":
            continue
        children = []
        user.EnumChildWindows(
            dialog, callback(lambda hwnd, _: children.append(hwnd) or True), 0
        )
        buttons, texts = [], []
        for child in children:
            kind = class_name(child)
            if kind == "Button":
                buttons.append((child, window_text(user, child)))
            elif kind == "Static":
                texts.append(window_text(user, child) or "")
        matched = [m for m in map(RUNTIME_ERROR_TEXT.fullmatch, texts) if m]
        if len(buttons) == 1 and buttons[0][1] == "OK" and len(matched) == 1:
            return dialog, buttons[0][0], int(matched[0].group(1))
    return None


def acknowledge_dialog(dialog, button):
    """Press OK as an operator would: WM_COMMAND(BN_CLICKED) to the dialog."""
    from ctypes import wintypes

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetDlgCtrlID.argtypes = [wintypes.HWND]
    user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    control = user.GetDlgCtrlID(button)
    if not control or not user.PostMessageW(dialog, 0x0111, control & 0xFFFF, button):
        raise RuntimeError("Could not acknowledge vendor runtime error dialog")


def finish_vendor(process, acknowledge_runtime_error=False, terminate_read=False):
    """Observe COM shutdown; never terminate the vendor application after a write.

    With acknowledge_runtime_error, the known Delphi 216/217 box raised during
    DocImpServer finalization is confirmed with OK and the process must then
    exit with that same code. Any other dialog, code or delay stays ambiguous.
    Returns "clean" or "runtime_error_<code>_acknowledged". With terminate_read, a server
    left by a read is stopped ("read_server_terminated"): a read has nothing to flush, and an
    invisible session 0 dialog would otherwise block every later job until a restart.
    """
    import win32event
    import win32process

    try:
        pid = win32process.GetProcessId(process)
        acknowledged = None
        for _ in range(SHUTDOWN_POLLS):
            if win32event.WaitForSingleObject(process, SHUTDOWN_POLL_MS) == win32event.WAIT_OBJECT_0:
                code = win32process.GetExitCodeProcess(process)
                if acknowledged is not None:
                    if code != acknowledged:
                        raise RuntimeError("Vendor exit code differs from acknowledged error")
                    return f"runtime_error_{code}_acknowledged"
                if code == 0:
                    return "clean"
                raise RuntimeError("Vendor exited abnormally")
            if acknowledge_runtime_error and acknowledged is None:
                found = runtime_error_dialog(pid)
                if found is not None:
                    dialog, button, acknowledged = found
                    acknowledge_dialog(dialog, button)
        if terminate_read:
            # Termination is asynchronous: report it only once the process has ended.
            win32process.TerminateProcess(process, 1)
            for _ in range(TERMINATE_POLLS):
                if win32event.WaitForSingleObject(process, SHUTDOWN_POLL_MS) == win32event.WAIT_OBJECT_0:
                    return "read_server_terminated"
            raise RuntimeError("Vendor did not end after termination")
        raise RuntimeError("Vendor did not exit after releasing COM")
    finally:
        process.Close()
