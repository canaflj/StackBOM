"""While a scan runs, anything beyond reading files is an error."""
import sys
from contextlib import contextmanager

import pytest

_guard = {"on": False}


def _audit(event, arguments):
    if not _guard["on"]:
        return
    if event.startswith(("socket.", "subprocess.", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile",
                         "os.remove", "os.rename", "os.mkdir", "os.rmdir", "shutil.")):
        raise AssertionError(f"not allowed during a scan: {event}")
    if event == "open" and isinstance(arguments[1], str) and set(arguments[1]) & set("wax+"):
        raise AssertionError(f"wrote a file during a scan: {arguments[0]}")


sys.addaudithook(_audit)


@contextmanager
def _read_only():
    _guard["on"] = True
    try:
        yield
    finally:
        _guard["on"] = False


@pytest.fixture
def read_only():
    return _read_only


@pytest.fixture
def scan(read_only):
    from stackbom.scanner import scan as real_scan

    def run(folder, **options):
        with read_only():
            result = real_scan(folder, **options)
        failed = [w for w in result.warnings if "could not be processed" in w.message]
        assert not failed, failed
        return result
    return run
