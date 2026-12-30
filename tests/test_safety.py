"""The scanned folder is untrusted: it must not be able to hide, leak or break anything."""
import json
import os
import sys

import pytest

from stackbom import cli


def write(folder, files):
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())


def names(result):
    return {c.name for c in result.components.values()}


def test_guard_really_blocks(read_only, tmp_path):
    import socket
    import subprocess
    for action in (lambda: socket.create_connection(("127.0.0.1", 9)), lambda: subprocess.run([sys.executable, "-V"]),
                   lambda: open(tmp_path / "x", "w")):
        with pytest.raises(AssertionError), read_only():
            action()


@pytest.mark.parametrize("name", ["package-lock.json", "package.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock", "poetry.lock",
                                  "Pipfile.lock", "Pipfile", "pyproject.toml"])
@pytest.mark.parametrize("content", [b"", b"{", b"[]", b"[[[", b"\x00\xff\xfe", b"[" * 200_000, b'{"packages": [1], "dependencies": 3}',
                                     b"package = 3", b'[[package]]\nname = 3\nsource = "x"\ndependencies = [1]'],
                         ids=["empty", "cut", "list", "bad", "binary", "deep", "types", "number", "odd-package"])
def test_damaged_files_do_not_stop_the_scan(tmp_path, scan, name, content):
    write(tmp_path, {name: content, "other/requirements.txt": "good==1.0\n"})
    assert "good" in names(scan(tmp_path))


def test_unreadable_lockfile_is_reported_and_manifest_still_used(tmp_path, scan):
    write(tmp_path, {"package-lock.json": "{", "package.json": '{"dependencies": {"web": "^1.0.0"}}'})
    result = scan(tmp_path)
    assert names(result) == {"web"}
    assert {w.message for w in result.warnings} == {"Not valid JSON, so it was not read.",
                                                    "No lockfile could be read, so only package.json was used."}


def test_utf16_requirements_from_powershell(tmp_path, scan):
    write(tmp_path, {"requirements.txt": "web==1.0\r\n".encode("utf-16")})
    assert names(scan(tmp_path)) == {"web"}


def test_secrets_are_not_kept(tmp_path, scan, capsys):
    secret = "s3cr3t-value"
    write(tmp_path, {
        "a/requirements.txt": f"--index-url https://u:{secret}@pypi.example.com/simple\nfork @ git+https://u:{secret}@example.com/f.git\n"
                              f"zip @ https://example.com/z.zip?token={secret}\n{secret} not valid\n",
        "b/package.json": json.dumps({"dependencies": {"t": f"https://u:{secret}@example.com/t.tgz?k={secret}"}}),
        "b/.npmrc": f"//registry.npmjs.org/:_authToken={secret}\n",
        "c/package-lock.json": json.dumps({"lockfileVersion": 1, "dependencies": {"g": {"version": f"git+https://u:{secret}@example.com/g.git"}}}),
        "d/pyproject.toml": f'[tool.poetry.dependencies]\ng = {{git = "https://u:{secret}@example.com/g.git"}}\n'})
    result = scan(tmp_path)
    assert {"fork", "zip", "t", "g"} <= names(result)
    assert secret not in repr(result)
    cli.main(["scan", str(tmp_path), "--list"])
    assert secret not in capsys.readouterr().out


def test_names_cannot_control_the_terminal(tmp_path, capsys):
    write(tmp_path, {"package.json": json.dumps({"dependencies": {"bad\x1b[2Jname\n": "1.0.0"}})})
    assert cli.main(["scan", str(tmp_path), "--list"]) == 0
    output = capsys.readouterr().out
    assert "\x1b" not in output and "bad?[2Jname?" in output


def _link(target, link):
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))  # needs no special rights, unlike a symlink
    else:
        os.symlink(target, link)


def test_linked_folders_are_not_followed(tmp_path, scan):
    write(tmp_path, {"outside/requirements.txt": "outside==1.0\n", "project/requirements.txt": "inside==1.0\n"})
    _link(tmp_path / "outside", tmp_path / "project" / "link")
    result = scan(tmp_path / "project")
    assert names(result) == {"inside"}
    assert "Linked folder, not followed." in {w.message for w in result.warnings}


def test_linked_virtual_environment_is_not_followed(tmp_path, scan):
    write(tmp_path, {"outside/pyvenv.cfg": "version = 3.12.0\n",
                     "outside/Lib/site-packages/x-1.dist-info/METADATA": "Name: x\nVersion: 1\n", "project/requirements.txt": "inside==1.0\n"})
    _link(tmp_path / "outside", tmp_path / "project" / ".venv")
    assert names(scan(tmp_path / "project")) == {"inside"}


def test_linked_file_outside_is_not_read(tmp_path, scan):
    write(tmp_path, {"secret.txt": "outside==1.0\n", "project/other.txt": ""})
    try:
        os.symlink(tmp_path / "secret.txt", tmp_path / "project" / "requirements.txt")
    except OSError:
        pytest.skip("creating file links needs extra rights on this computer")
    result = scan(tmp_path / "project")
    assert not names(result) and result.warnings


def test_exclude_and_installed_folders_are_skipped(tmp_path, scan):
    write(tmp_path, {"requirements.txt": "a==1\n", "examples/requirements.txt": "b==1\n",
                     "node_modules/c/package.json": '{"dependencies": {"c": "1.0.0"}}'})
    assert names(scan(tmp_path, exclude=["Examples"])) == {"a"}


def test_same_package_in_two_places_is_listed_once(tmp_path, scan):
    write(tmp_path, {"a/requirements.txt": "web==1.0\n", "b/requirements-dev.txt": "web==1.0\n"})
    (component,) = scan(tmp_path).components.values()
    assert component.scope == "runtime" and len(component.sources) == 2


def test_command_line_exit_codes(tmp_path, capsys):
    assert cli.main(["scan", str(tmp_path / "missing")]) == 2
    assert cli.main(["scan", str(tmp_path)]) == 0
    assert "No supported dependency files found" in capsys.readouterr().out
