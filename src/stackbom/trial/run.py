"""Starting other programs, and being sure they are gone afterwards. Only this file starts one."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Optional

if TYPE_CHECKING:
    from stackbom.trial import Session

# What a started program may see of the user's own settings: enough to run and to get online, no passwords or tokens.
KEEP = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "LANG", "LC_ALL", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS"}
MAX_OUTPUT = 100 * 1024 * 1024
PATIENCE = 10  # seconds


@contextmanager
def temporary_folder(prefix: str = "stackbom-", inside: Optional[Path] = None) -> Iterator[str]:
    """Is gone afterwards. Windows can keep files of a program that was just ended in use for a moment, so this tries again."""
    folder = tempfile.TemporaryDirectory(prefix=prefix, dir=inside, ignore_cleanup_errors=True)
    try:
        yield folder.name
    finally:
        folder.cleanup()
        end = time.monotonic() + PATIENCE
        while os.path.exists(folder.name) and time.monotonic() < end:
            time.sleep(0.1)
            folder.cleanup()


def environment(home: Path, **more: str) -> dict[str, str]:
    """`home` stands in for the user's own folder and settings."""
    kept = {name: value for name, value in os.environ.items() if name.upper() in KEEP}
    return kept | {name: str(home) for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR")} | more


def find(*names: str) -> Optional[Path]:
    """The first of these programs on the PATH. Never one in the current folder, as Windows itself would choose."""
    folders = [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p and os.path.isabs(p)]
    if sys.platform == "win32":
        names = tuple(f"{name}.exe" for name in names)
    return next((folder / name for name in names for folder in folders if _is_file(folder / name)), None)


def _is_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0  # Windows has empty stand-ins that open the Store
    except OSError:
        return False


def run(session: "Session", command: list[str], folder: Path, variables: dict[str, str], out: Path, errors: bool = True) -> tuple[int, str]:
    """Waits for a program, and ends it with everything it started when the user stops the test or time is up."""
    options: dict[str, Any] = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
    with out.open("wb") as target:
        process = subprocess.Popen(command, cwd=folder, env=variables, stdin=subprocess.DEVNULL, stdout=target,
                                   stderr=subprocess.STDOUT if errors else subprocess.DEVNULL, **options)
        group = _Group(process)
        try:
            while process.poll() is None:
                session.check()
                if out.stat().st_size > MAX_OUTPUT:
                    break
                time.sleep(0.05)
        finally:
            group.end()
            process.wait(15)
    with out.open("rb") as result:
        return process.returncode, result.read(MAX_OUTPUT).decode("utf-8", errors="replace")


class _Group:
    """A program and all it starts: a job on Windows, a process group elsewhere."""

    def __init__(self, process: subprocess.Popen):
        self.process = process
        self.job: Any = None
        if sys.platform == "win32":
            self.job = _windows_job(int(process._handle))

    def end(self) -> None:
        if sys.platform == "win32":
            if self.job:
                import ctypes
                ctypes.WinDLL("kernel32").CloseHandle(self.job)  # closing it ends everything in it
        else:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        if self.process.poll() is None:
            self.process.kill()


def _windows_job(process: int) -> Any:
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("LimitFlags", wintypes.DWORD), ("sizes", ctypes.c_size_t * 2), ("processes", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    limits = Extended()
    limits.Basic.LimitFlags = 0x2000  # end everything when the job is closed
    if job and kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) and kernel.AssignProcessToJobObject(job, process):
        return wintypes.HANDLE(job)
    return None


def clean(text: str) -> str:
    """Program output without colours and control characters."""
    text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", text)
    return "".join(c for c in text.replace("\r\n", "\n") if c in "\n\t" or c.isprintable())
