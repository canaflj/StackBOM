"""Testing Python updates, against a pretend PyPI that records everything it is asked."""
import hashlib
import json
import sys

import httpx
import pytest

from stackbom.lookups import Lookups
from stackbom.parsers.python import host_environment
from stackbom.store import Store
from stackbom.trial import Update, places, try_update
from stackbom.trial import python as trial_python


class PyPI:
    def __init__(self):
        self.asked, self.files, self.texts, self.broken = [], {}, {}, False

    def add(self, name, version, *needs, tag="py3-none-any", python="", yanked=False, source=False, spoiled=False):
        file = f"{name.replace('-', '_')}-{version}" + (".tar.gz" if source else f"-{tag}.whl")
        content = file.encode()
        url = f"https://files.pythonhosted.org/{file}"
        self.files.setdefault(name, []).append({"filename": file, "url": url, "requires-python": python, "yanked": yanked, "core-metadata": not source,
                                                "hashes": {"sha256": hashlib.sha256(b"other" if spoiled else content).hexdigest()}})
        self.texts[url] = content
        self.texts[url + ".metadata"] = "\n".join([f"Name: {name}", f"Version: {version}", *(f"Requires-Dist: {n}" for n in needs), "", "Text"]).encode()

    def __call__(self, request):
        self.asked.append(str(request.url))
        if self.broken:
            raise httpx.ConnectError("offline")
        if request.url.path.startswith("/simple/"):
            found = self.files.get(request.url.path.split("/")[2])
            return httpx.Response(200, json={"files": found}) if found else httpx.Response(404)
        found = self.texts.get(str(request.url))
        return httpx.Response(200, content=found) if found is not None else httpx.Response(404)


@pytest.fixture
def pypi():
    return PyPI()


@pytest.fixture
def attempt(pypi, tmp_path, read_only):
    store = Store(tmp_path / "data")
    folder = tmp_path / "project"
    folder.mkdir()

    def run(name, current, target, place="", exclude=(), run_in="", **files):
        for path, text in files.pop("files", {}).items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(text)
        before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        lookups = Lookups(store, httpx.Client(transport=httpx.MockTransport(pypi)), retry_wait=0)
        result = try_update(folder, Update("python", name, current, target, place), lookups, exclude, run=run_in)
        assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before
        json.dumps(result)
        return result
    return run


def venv(**packages):
    """name=("1.0", "need>=1", ...); underscores stand for hyphens."""
    files = {".venv/pyvenv.cfg": "version = 3.12.4\n"}
    for name, (version, *needs) in packages.items():
        name = name.replace("_", "-")
        files[f".venv/Lib/site-packages/{name}-{version}.dist-info/METADATA"] = "\n".join(
            [f"Name: {name}", f"Version: {version}", *(f"Requires-Dist: {n}" for n in needs)])
    return files


def web_and_lib(pypi):
    pypi.add("web", "1.0", "lib<2")
    pypi.add("web", "2.0", "lib>=2")
    pypi.add("web", "1.1", "lib<2")
    for version in ("1.0", "1.5", "2.0", "2.1", "3.0rc1"):
        pypi.add("lib", version)


def test_fits_without_other_changes(pypi, attempt):
    web_and_lib(pypi)
    result = attempt("web", "1.0", "1.1", files={**venv(web=("1.0", "lib<2"), lib=("1.0",)), "requirements.txt": "web==1.0\n"})
    assert (result["status"], result["changes"], result["reasons"]) == ("fits", [], [])  # lib 1.5 exists, but nothing asks for it
    assert "https://files.pythonhosted.org/web-1.1-py3-none-any.whl" in pypi.asked  # really downloaded
    assert any("web ==1.0" in note for note in result["notes"]) and any("Python 3.12" in note for note in result["notes"])


def test_packages_in_between_change_by_themselves(pypi, attempt):
    web_and_lib(pypi)
    result = attempt("web", "1.0", "2.0", files={**venv(web=("1.0", "lib<2"), lib=("1.0",)), "requirements.txt": "web>=1\n"})
    assert result["status"] == "fits"
    assert result["changes"] == [{"name": "lib", "from": "1.0", "to": "2.1", "why": "web 2.0 needs lib >=2"}]  # not the preview 3.0rc1


def test_another_requested_package_must_change(pypi, attempt):
    web_and_lib(pypi)
    result = attempt("web", "1.0", "2.0", files={**venv(web=("1.0", "lib<2"), lib=("1.0",)), "requirements.txt": "web==1.0\nlib==1.0\n"})
    assert result["status"] == "moves" and [c["name"] for c in result["changes"]] == ["lib"]


def test_the_projects_own_limit_blocks_it(pypi, attempt):
    web_and_lib(pypi)
    result = attempt("web", "1.0", "2.0", files={**venv(web=("1.0", "lib<2"), lib=("1.0",)), "requirements.txt": "web==1.0\nlib<2\n"})
    assert result["status"] == "blocked" and result["changes"] == []
    assert result["reasons"] == ["Your project needs lib <2", "web 2.0 needs lib >=2"]


def test_another_package_does_not_accept_it(pypi, attempt):
    web_and_lib(pypi)
    pypi.add("plugin", "1.0", "web<2")
    files = {**venv(web=("1.0", "lib<2"), lib=("1.0",), plugin=("1.0", "web<2")), "requirements.txt": "web\nplugin\n"}
    result = attempt("web", "1.0", "2.0", files=files)
    assert result["status"] == "blocked" and "plugin 1.0 needs web <2" in result["reasons"]
    pypi.add("plugin", "1.2", "web>=2")
    result = attempt("web", "1.0", "2.0")
    assert result["status"] == "moves" and {"name": "plugin", "from": "1.0", "to": "1.2", "why": "plugin 1.0 needs web <2"} in result["changes"]


def test_problems_of_today_are_not_blamed_on_the_update(pypi, attempt):
    web_and_lib(pypi)
    pypi.add("old", "1.0", "lib>=9", "gone")
    result = attempt("web", "1.0", "1.1", files={**venv(web=("1.0", "lib<2"), lib=("1.0",), old=("1.0", "lib>=9", "gone")), "requirements.txt": "web\nold\n"})
    assert (result["status"], result["changes"]) == ("fits", [])
    (note,) = [n for n in result["notes"] if "already the case" in n]
    assert "old 1.0 needs lib >=9, you have 1.0" in note and "gone, which is not there" in note


def test_optional_parts_count(pypi, attempt):
    pypi.add("web", "1.0", 'extra-lib<2; extra == "fast"')
    pypi.add("web", "2.0", 'extra-lib>=2; extra == "fast"', 'never; sys_platform == "other"', 'never; python_version < "3.9"')
    pypi.add("extra-lib", "1.0")
    pypi.add("extra-lib", "2.0")
    files = {**venv(web=("1.0", 'extra-lib<2; extra == "fast"'), extra_lib=("1.0",)), "requirements.txt": "web[fast]==1.0\n"}
    result = attempt("web", "1.0", "2.0", files=files)
    assert [(c["name"], c["to"]) for c in result["changes"]] == [("extra-lib", "2.0")]
    assert not any("never" in url for url in pypi.asked)


def test_private_and_excluded_names_are_never_sent(pypi, attempt):
    web_and_lib(pypi)
    pypi.add("web", "2.5", "lib", "hidden-new")
    lock = "".join(f'[[package]]\nname = "{n}"\nversion = "1.0"\nsource = {{ {s} }}\n' for n, s in (
        ("web", 'registry = "https://pypi.org/simple"'), ("lib", 'registry = "https://pypi.org/simple"'), ("corp", 'registry = "https://pypi.corp.example/simple"'),
        ("fork", 'git = "https://example.com/f.git"'), ("hidden-one", 'registry = "https://pypi.org/simple"')))
    result = attempt("web", "1.0", "2.5", exclude=["hidden-*"], files={"uv.lock": lock})
    assert result["status"] == "fits"
    assert {(e["name"], e["reason"]) for e in result["left_out"]} == {("corp", "Private source"), ("fork", "Comes from Git"), ("hidden-one", "Excluded in settings"),
                                                                     ("hidden-new", "Excluded in settings")}
    assert not any(name in url for url in pypi.asked for name in ("corp", "fork", "hidden", "example.com"))
    assert attempt("corp", "1.0", "2.0")["status"] == "untested" and attempt("hidden-one", "1.0", "2.0", exclude=["hidden-*"])["status"] == "untested"


@pytest.mark.parametrize("target, reason", [
    ("9.0", "was not found on PyPI"), ("3.0", "only published as source code"), ("4.0", "needs Python >=3.99"), ("5.0", "no ready-built file"),
    ("../x", "not a valid"), ("1.0; rm", "not a valid")])
def test_versions_that_cannot_be_tested(pypi, attempt, target, reason):
    web_and_lib(pypi)
    pypi.add("web", "3.0", source=True)
    pypi.add("web", "4.0", python=">=3.99")
    pypi.add("web", "5.0", tag="cp312-cp312-other_system")
    result = attempt("web", "1.0", target, files={**venv(web=("1.0",)), "requirements.txt": "web==1.0\n"})
    assert result["status"] == "untested" and reason in result["reasons"][0]


def test_packages_without_a_ready_built_file_are_named(pypi, attempt):
    web_and_lib(pypi)
    pypi.add("compiled", "1.0", source=True)
    pypi.add("elsewhere", "1.0", tag="cp312-cp312-other_system")
    lock = "".join(f'[[package]]\nname = "{n}"\nversion = "1.0"\nsource = {{ registry = "https://pypi.org/simple" }}\n' for n in ("web", "lib", "compiled", "elsewhere", "lost"))
    result = attempt("web", "1.0", "1.1", files={"uv.lock": lock})
    assert result["status"] == "fits"
    assert {e["name"] for e in result["left_out"]} == {"compiled", "lost"}  # "elsewhere" is for another system, as lockfiles often list


def test_no_internet_is_not_an_answer(pypi, attempt):
    web_and_lib(pypi)
    pypi.broken = True
    result = attempt("web", "1.0", "1.1", files=venv(web=("1.0",)))
    assert result["status"] == "untested" and "could not be reached" in result["reasons"][0]


def test_a_spoiled_file_is_reported(pypi, attempt):
    web_and_lib(pypi)
    pypi.add("web", "1.2", spoiled=True)
    result = attempt("web", "1.0", "1.2", files=venv(web=("1.0",)))
    assert result["status"] == "blocked" and "does not match the checksum" in result["reasons"][0]


def test_without_exact_versions_the_ranges_are_used(pypi, attempt):
    web_and_lib(pypi)
    pypi.add("plugin", "1.0", "web<2")
    result = attempt("web", None, "2.0", files={"requirements.txt": "web>=1\nplugin\n"})
    assert result["status"] == "blocked"
    result = attempt("web", None, "1.1")
    assert result["status"] == "fits" and any("no lockfile or virtual environment" in n for n in result["notes"])


def test_poetry_ranges_are_limits(pypi, attempt):
    web_and_lib(pypi)
    files = {"pyproject.toml": '[tool.poetry]\nname = "x"\n[tool.poetry.dependencies]\npython = "^3.11"\nweb = "^1.0"\nlib = "^1.0"\n',
             "poetry.lock": '[[package]]\nname = "web"\nversion = "1.0"\n[[package]]\nname = "lib"\nversion = "1.0"\n'}
    result = attempt("web", "1.0", "2.0", files=files)
    assert result["status"] == "blocked" and "Your project needs lib <2,>=1.0" in result["reasons"]


def test_the_python_version_of_the_project_is_used(pypi, attempt):
    pypi.add("web", "1.0")
    pypi.add("web", "2.0", tag="cp39-none-any")
    pypi.add("web", "3.0", python=">=3.10")
    files = {"requirements.txt": "web==1.0\n", ".python-version": "3.9\n"}
    assert attempt("web", "1.0", "2.0", files=files)["status"] == "fits"
    assert "needs Python >=3.10" in attempt("web", "1.0", "3.0")["reasons"][0]


def test_no_program_is_started(pypi, attempt, monkeypatch):
    import subprocess
    if sys.platform == "darwin":
        pytest.skip("macOS is asked for its own version")
    monkeypatch.setattr(subprocess, "Popen", lambda *_, **__: pytest.fail("started a program"))
    web_and_lib(pypi)
    assert attempt("web", "1.0", "1.1", files=venv(web=("1.0",), lib=("1.0",)))["status"] == "fits"


def test_where_an_update_can_be_tested():
    inputs = [("api/pyproject.toml", "python", "pyproject.toml"), ("api/uv.lock", "python", "uv.lock"), ("requirements.txt", "python", "requirements"),
              ("env", "python", "virtual environment"), ("web/yarn.lock", "npm", "yarn.lock"), ("web/index.html", "npm", "web page")]
    assert places("python", "registry", inputs, ["requirements.txt", "api/uv.lock"]) == ["api", ""]
    assert places("python", "registry", inputs, ["env/Lib/site-packages/x-1.dist-info/METADATA"]) == [""]
    assert places("python", "private", inputs, ["api/uv.lock"]) == [] and places("npm", "registry", inputs, ["web/yarn.lock", "web/index.html"]) == ["web"]
    assert places("maven", "registry", inputs, ["requirements.txt"]) == places("docker", "registry", inputs, ["requirements.txt"]) == []


# -- planning for a Linux container, whatever this computer is ----------------------

@pytest.fixture
def in_docker(attempt, monkeypatch):
    from stackbom.trial import suite
    plans = []
    monkeypatch.setattr(suite, "check", lambda where: "x86_64")
    monkeypatch.setattr(suite, "run_tests", lambda session, project, update, exclude, outcome, plan, where: plans.append(plan))

    def run(*arguments, **options):
        return attempt(*arguments, run_in="docker", **options), plans.pop() if plans else None
    return run


def test_packages_of_another_system_are_swapped_for_docker(pypi, in_docker, monkeypatch):
    monkeypatch.setattr(trial_python, "host_environment", lambda: {**host_environment(), "os_name": "nt", "sys_platform": "win32", "platform_system": "Windows"})
    needs = ("winthing; sys_platform == 'win32'", "loop[fast]>=1; sys_platform != 'win32'", "missing", "secret-loop; sys_platform == 'linux'")
    for version in ("1.0", "2.0"):
        pypi.add("web", version, *needs)
    pypi.add("winthing", "300", tag="cp312-cp312-win_amd64")
    pypi.add("loop", "1.5", "deep", 'turbo; extra == "fast"', tag="cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64")
    pypi.add("loop", "0.9", tag="cp312-cp312-manylinux1_x86_64")
    for name in ("deep", "turbo", "missing"):
        pypi.add(name, "1.0")
    files = {**venv(web=("1.0", *needs), winthing=("300",)), "requirements.txt": "web\n"}
    result, plan = in_docker("web", "1.0", "2.0", files=files, exclude=["secret-*"])
    assert result["status"] == "fits" and [c["name"] for c in result["changes"]] == ["missing"]  # what only Linux needs is not caused by the update
    assert plan.before == ["deep==1.0", "loop==1.5", "turbo==1.0", "web==1.0"] and plan.after == ["deep==1.0", "loop==1.5", "missing==1.0", "turbo==1.0", "web==2.0"]
    notes = " ".join(result["notes"])
    assert "on Linux, in Docker" in notes and "left out of this test: winthing" in notes and "added for this test: deep, loop, turbo" in notes
    assert not any("secret" in url for url in pypi.asked)


def test_named_packages_of_another_system_are_left_out(pypi, in_docker):
    pypi.add("web", "1.0")
    pypi.add("web", "2.0")
    pypi.add("winthing", "300", tag="cp312-cp312-win_amd64")
    pypi.add("winother", "1.0", tag="cp312-cp312-win_amd64")
    result, plan = in_docker("web", "1.0", "2.0", files={"requirements.txt": "web==1.0\nwinthing==300\nwinother\n"})
    assert result["status"] == "fits" and plan.before == ["web==1.0"] and plan.after == ["web==2.0"]
    assert any("left out of this test: winother, winthing" in n for n in result["notes"])


def test_an_update_only_made_for_another_system_cannot_be_tested_in_docker(pypi, in_docker):
    pypi.add("web", "1.0")
    pypi.add("web", "2.0", tag="cp312-cp312-win_amd64")
    result, plan = in_docker("web", "1.0", "2.0", files={"requirements.txt": "web==1.0\n"})
    assert result["status"] == "untested" and plan is None
