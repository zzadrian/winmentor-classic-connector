"""Private local storage, DPAPI and single-owner execution."""

import contextlib
import os
from pathlib import Path

from .errors import ConnectorError
from .validation import canonical, identifier, loads


def private_directory(path):
    path = Path(path)
    if path.is_symlink():
        raise ConnectorError("UNSAFE_STATE_DIRECTORY")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "nt":
        import ntsecuritycon
        import win32api
        import win32security

        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32security.TOKEN_QUERY
        )
        try:
            sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        finally:
            token.Close()
        dacl = win32security.ACL()
        dacl.AddAccessAllowedAceEx(
            win32security.ACL_REVISION, 3, ntsecuritycon.FILE_ALL_ACCESS, sid
        )
        win32security.SetNamedSecurityInfo(
            str(path),
            win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION
            | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
            None,
            None,
            dacl,
            None,
        )
    else:
        if path.stat().st_uid != os.getuid():
            raise ConnectorError("UNSAFE_STATE_DIRECTORY")
        path.chmod(0o700)
    return path


class Codec:
    def __init__(self, mode, installation):
        if mode == "docimp" and os.name != "nt":
            raise ConnectorError("WINDOWS_REQUIRED")
        self.secure = mode == "docimp"
        self.entropy = ("winmentor-connector/v1/" + installation).encode()

    def encode(self, obj):
        raw = canonical(obj).encode()
        if not self.secure:
            return raw
        import win32crypt

        return win32crypt.CryptProtectData(raw, "WinMENTOR connector", self.entropy, None, None, 1)

    def decode(self, data):
        if self.secure:
            import win32crypt

            data = win32crypt.CryptUnprotectData(bytes(data), self.entropy, None, None, 1)[1]
        return loads(data)


class Vault:
    def __init__(self, config):
        self.directory = private_directory(config.state_dir / "secrets")
        self.codec = Codec(config.mode, config.installation)
        self.mock = config.mode == "mock"

    def set(self, name, value):
        if self.mock:
            raise ConnectorError("SECRETS_REQUIRE_WINDOWS_MODE")
        identifier(name)
        if (
            not isinstance(value, str)
            or not value
            or len(value) > 4096
            or any(ord(c) < 32 for c in value)
        ):
            raise ConnectorError("INVALID_SECRET")
        data = self.codec.encode({"value": value})
        target = self.directory / (name + ".dpapi")
        temporary = target.with_suffix(".new")
        with temporary.open("xb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)

    def get(self, name):
        if self.mock:
            return "MOCK-ONLY"
        identifier(name)
        try:
            return self.codec.decode((self.directory / (name + ".dpapi")).read_bytes())["value"]
        except Exception:
            raise ConnectorError("SECRET_UNAVAILABLE") from None


@contextlib.contextmanager
def execution_lock(state_dir, *, worker=False):
    """Held across recovery, preparation, COM calls and result persistence."""
    private_directory(state_dir)
    if os.name == "nt":
        import win32event

        name = "Worker" if worker else "Supervisor"
        handle = win32event.CreateMutex(None, False, "Global\\WinMENTORConnector." + name + ".v1")
        acquired = False
        try:
            result = win32event.WaitForSingleObject(handle, 0)
            acquired = result in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED)
            if not acquired:
                raise ConnectorError("WORKER_BUSY")
            yield
        finally:
            if acquired:
                win32event.ReleaseMutex(handle)
            handle.Close()
    else:
        import fcntl

        with (Path(state_dir) / ("worker.lock" if worker else "execution.lock")).open(
            "a+b"
        ) as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ConnectorError("WORKER_BUSY") from None
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
