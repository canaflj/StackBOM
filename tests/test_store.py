import subprocess
import sys

import pytest

from stackbom import cli
from stackbom.store import Store


@pytest.mark.skipif(sys.platform != "win32", reason="Windows permissions")
def test_data_folder_keeps_the_permissions_of_the_folder_around_it(tmp_path):
    """Otherwise a folder first made from an administrator window is closed to normal windows."""
    plain = tmp_path / "plain"
    plain.mkdir()
    Store(tmp_path / "data")

    def rights(folder):
        lines = subprocess.run(["icacls", str(folder)], capture_output=True, text=True).stdout.replace(str(folder), "").splitlines()
        return sorted(line.strip() for line in lines if ":(" in line)
    assert rights(tmp_path / "data") == rights(plain)
    assert all("(I)" in right for right in rights(tmp_path / "data"))


@pytest.mark.skipif(sys.platform == "win32", reason="Unix permissions")
def test_data_folder_is_private(tmp_path):
    Store(tmp_path / "data")
    assert (tmp_path / "data").stat().st_mode & 0o077 == 0


def test_unusable_data_folder_is_explained(tmp_path, monkeypatch, capsys):
    (tmp_path / "blocked").write_text("a file, not a folder")
    monkeypatch.setenv("STACKBOM_DATA", str(tmp_path / "blocked"))
    (tmp_path / "project").mkdir()
    assert cli.main(["scan", str(tmp_path / "project"), "--online"]) == 2
    assert "data folder could not be opened" in capsys.readouterr().err
