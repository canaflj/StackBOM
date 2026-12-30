"""Running a project's own tests: what is copied, what is started, how it is stopped and how results are read."""
import sys
import threading
import time
from pathlib import Path

import pytest

from stackbom.files import Project
from stackbom.lookups import Lookups
from stackbom.store import Store
from stackbom.trial import Cancelled, CannotTest, Outcome, Session, Update, suite, try_update
from stackbom.trial.python import Plan
from stackbom.trial.run import clean, environment, run, temporary_folder


@pytest.fixture
def session(tmp_path):
    return Session(Lookups(Store(tmp_path / "data")))


def write(folder, files):
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)


@pytest.mark.parametrize("stopped", [False, True])
def test_a_temporary_folder_goes_even_if_a_file_is_in_use_for_a_moment(stopped):
    try:
        with temporary_folder() as folder:
            file = open(f"{folder}/busy", "w")  # Windows does not delete a file that is open
            threading.Timer(0.5, file.close).start()
            if stopped:
                raise Cancelled
    except Cancelled:
        pass
    assert not Path(folder).exists()


def test_everything_a_program_started_is_ended(session, tmp_path):
    marker = tmp_path / "late"
    child = f"import time; time.sleep(2); open({str(marker)!r}, 'w')"
    parent = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); print('up', flush=True); time.sleep(60)"
    threading.Timer(1, session.cancel.set).start()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        run(session, [sys.executable, "-c", parent], tmp_path, environment(tmp_path), tmp_path / "out")
    assert time.monotonic() - started < 10 and (tmp_path / "out").read_text().strip() == "up"
    time.sleep(2)
    assert not marker.exists()


def test_a_child_left_behind_is_ended_too(session, tmp_path):
    marker = tmp_path / "late"
    child = f"import time; time.sleep(1.5); open({str(marker)!r}, 'w')"
    run(session, [sys.executable, "-c", f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}])"], tmp_path, environment(tmp_path), tmp_path / "out")
    time.sleep(2)
    assert not marker.exists()


def test_programs_do_not_get_the_users_settings(session, tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s3cr3t")
    monkeypatch.setenv("NPM_TOKEN", "s3cr3t")
    code, text = run(session, [sys.executable, "-c", "import os; print(dict(os.environ))"], tmp_path, environment(tmp_path / "home"), tmp_path / "out")
    assert code == 0 and "s3cr3t" not in text and "home" in text


def test_password_files_and_packages_are_not_copied(session, tmp_path):
    folder = tmp_path / "project"
    write(folder, {name: "x" for name in ("app.py", ".env", ".env.local", "api/.env.production", ".env.example", "keys/server.pem", "id_rsa", "id_rsa.pub", ".npmrc", "api/credentials.json",
                                          "secrets.yaml", "data/service-account-1.json", "environment.py", "node_modules/a/index.js", ".git/config", "src/key.py")})
    outcome = Outcome()
    suite._copy(Project(folder), "", tmp_path / "copy", outcome, session)
    assert {p.relative_to(tmp_path / "copy").as_posix() for p in (tmp_path / "copy").rglob("*") if p.is_file()} == {"app.py", ".env.example", "id_rsa.pub", "environment.py", "src/key.py"}
    assert "were not copied" in outcome.notes[0]


def test_too_large_or_no_room(session, tmp_path, monkeypatch):
    folder = tmp_path / "project"
    write(folder, {"big": "x" * 1000, "api/app.py": "x"})
    monkeypatch.setattr(suite, "MAX_COPY", 500)
    suite._copy(Project(folder), "api", tmp_path / "copy", Outcome(), session)  # only the part that is tested
    assert [p.name for p in (tmp_path / "copy").rglob("*") if p.is_file()] == ["app.py"]
    with pytest.raises(CannotTest, match="too large"):
        suite._copy(Project(folder), "", tmp_path / "copy2", Outcome(), session)
    monkeypatch.setattr(suite, "ROOM", 10 ** 18)
    with pytest.raises(CannotTest, match="not enough free space"):
        suite._copy(Project(folder), "api", tmp_path / "copy3", Outcome(), session)


@pytest.mark.parametrize("code, text, expected, names", [
    (1, "FAIL src/a.test.js\n  \u25cf cart \u203a adds\n\n    expected 1\n\nTests:       1 failed, 2 skipped, 41 passed, 44 total\n", (41, 1, 2), ["cart \u203a adds"]),
    (0, "Tests:       3 passed, 3 total\nTime: 1 s", (3, 0, 0), []),
    (1, " FAIL  src/a.test.ts > cart > adds\nAssertionError\n      Tests  1 failed | 4 passed (5)\n", (4, 1, 0), ["src/a.test.ts > cart > adds"]),
    (0, "\n  12 passing (20ms)\n  1 pending\n", (12, 0, 1), []),
    (2, "  12 passing (20ms)\n  1 failing\n\n  1) cart adds:\n     Error", (12, 1, 0), ["cart adds:"]),
    (1, "\u2139 pass 5\n\u2139 fail 1\n\u2139 skipped 0\n\u2716 failing tests:\n\u2716 adds (1.2ms)\n  Error", (5, 1, 0), ["adds"]),
    (1, "TAP version 13\nnot ok 2 - adds\n# pass 1\n# fail 1\n", (1, 1, 0), ["adds"]),
    (1, "FAIL: test_a (x.T)\nTrace\nRan 5 tests in 0.1s\n\nFAILED (failures=1, errors=1, skipped=1)", (2, 2, 1), ["test_a (x.T)"]),
    (0, "Ran 5 tests in 0.1s\n\nOK", (5, 0, 0), []),
    (3, "something else", (0, 0, 0), [])])
def test_reading_the_output_of_test_programs(code, text, expected, names):
    found = suite.read_output(code, text)
    assert (found.passed, found.failed, found.skipped) == expected and found.good == (code == 0) and list(found.messages) == names


def test_reading_pytests_report():
    report = """<testsuites><testsuite><testcase classname="tests.a" name="ok"/><testcase classname="tests.a" name="bad"><failure message="assert 1 == 2">x</failure></testcase>
      <testcase classname="tests.a" name="later"><skipped/></testcase><testcase classname="" name="tests.b"><error message="collection failure">ImportError</error></testcase></testsuite></testsuites>"""
    found = suite.read_junit(report, False, "")
    assert found.names == {"tests.a::ok": "passed", "tests.a::bad": "failed", "tests.a::later": "skipped", "tests.b": "failed"}
    assert suite._message(found, "tests.b::gone") == "It did not run. collection failure" and suite._message(found, "tests.a::bad") == "assert 1 == 2"
    for bad in (None, "", "<a", '<!DOCTYPE x [<!ENTITY a "b">]><a/>'):
        assert suite.read_junit(bad, True, "") is None


class Pretend:
    hint, only_loads = "", False

    def __init__(self, *runs):
        self.runs, self.steps = list(runs), []

    def install(self, updated):
        self.steps.append(updated)

    def run(self):
        return self.runs.pop(0)


def named(**results):
    values = list(results.values())
    return suite.Run("failed" not in values, "output", values.count("passed"), values.count("failed"), values.count("skipped"), results, {n: "why" for n, r in results.items() if r == "failed"})


def total(passed, failed, *names):
    return suite.Run(not failed, "output", passed, failed, 0, None, {n: "why" for n in names})


@pytest.mark.parametrize("runs, status, broken", [
    ([named(a="passed"), named(a="passed")], "passes", []),
    ([named(a="passed", b="failed"), named(a="passed", b="failed")], "passes", []),
    ([named(a="passed", b="passed"), named(a="passed", b="failed"), named(a="passed", b="failed")], "breaks", ["b"]),
    ([named(a="passed", b="passed"), named(a="passed", b="failed"), named(a="passed", b="passed")], "passes", []),  # by chance
    ([named(a="passed", b="passed"), named(a="passed"), named(a="passed")], "breaks", ["b"]),
    ([named(a="passed", b="passed"), named(a="passed", b="skipped")], "passes", []),
    ([total(3, 0), total(3, 0)], "passes", []),
    ([total(3, 0), total(2, 1, "x")], "breaks", ["x"]),
    ([total(3, 1, "x"), total(3, 1, "x")], "passes", []),
    ([total(3, 1, "x"), total(2, 2, "x", "y")], "breaks", ["y"]),
    ([total(0, 0), suite.Run(False, "crash")], "breaks", [])])
def test_comparing_before_and_after(session, runs, status, broken):
    outcome, pretend = Outcome(), Pretend(*runs)
    suite._compare(session, pretend, Update("npm", "web", "1.0.0", "2.0.0"), outcome)
    assert (outcome.status, [b["name"] for b in outcome.broken]) == (status, broken) and pretend.steps == [False, True]
    assert (outcome.output != "") == (status == "breaks")


def test_more_failures_without_new_names_are_still_a_failure(session):
    outcome = Outcome()
    suite._compare(session, Pretend(total(3, 1, "x"), total(0, 4, "x")), Update("npm", "web", "1.0.0", "2.0.0"), outcome)
    assert outcome.status == "breaks"


def test_nothing_passes_today_is_not_an_answer(session):
    for runs in ([named(a="failed"), named(a="failed")], [suite.Run(False, "crash"), suite.Run(False, "crash")]):
        with pytest.raises(CannotTest, match="do not pass with today's versions either"):
            suite._compare(session, Pretend(*runs), Update("npm", "web", "1.0.0", "2.0.0"), Outcome())


def test_python_project_from_start_to_end(session, tmp_path, monkeypatch):
    folder = tmp_path / "project"
    write(folder, {"requirements.txt": "pytest\n", ".env": "x", "app/__init__.py": "version = 1\n",
                   "tests/test_app.py": "import app, os\ndef test_version(): assert app.version == 1\ndef test_other(): assert not os.path.exists('.env')\n"})
    boxes = []

    def install(self, updated):  # stands in for pip: the "update" changes what app says
        boxes.append(self.box)
        self.program = sys.executable
        if updated:
            (tmp_path / self.box.root / "app/__init__.py").write_text("version = 2\n")
    monkeypatch.setattr(suite.PythonSuite, "install", install)
    outcome = Outcome()
    suite.run_tests(session, Project(folder), Update("python", "web", "1.0", "2.0"), [], outcome, Plan(sys.version_info[:3], ["pytest"], ["pytest"], False, ["pytest"]), "here")
    assert (outcome.status, outcome.before, outcome.after) == ("breaks", {"passed": 2, "failed": 0, "skipped": 0}, {"passed": 1, "failed": 1, "skipped": 0})
    assert [b["name"] for b in outcome.broken] == ["tests.test_app::test_version"] and "assert 2 == 1" in outcome.broken[0]["message"]
    assert not boxes[0].work.exists() and (folder / "app/__init__.py").read_text() == "version = 1\n" and str(tmp_path) not in outcome.output


def test_packages_are_loaded_when_there_are_no_tests():
    import subprocess
    out = subprocess.run([sys.executable, "-c", suite.LOAD_PYTHON, "packaging", "not-there"], capture_output=True, text=True).stdout
    assert suite.read_loads(0, out).names == {"Load packaging": "passed"}
    with pytest.raises(CannotTest):
        suite.read_loads(1, "crash")


class Docker:
    """Stands in for the docker program and remembers what it was asked."""

    def __init__(self, fail=""):
        self.asked, self.fail = [], fail

    def __call__(self, session, command, folder, variables, out, errors=True):
        session.check()
        self.asked.append(command[1:])
        return (1, "it went wrong") if self.fail and self.fail in command else (0, "")


def test_docker_shares_nothing_and_is_offline_during_the_tests(session, tmp_path, monkeypatch):
    docker = Docker()
    monkeypatch.setattr(suite, "run", docker)
    monkeypatch.setattr(suite, "find", lambda name: tmp_path / name)
    folder = tmp_path / "project"
    write(folder, {"requirements.txt": "web==1.0\npytest\n", "tests/test_a.py": ""})
    monkeypatch.setattr(suite, "read_junit", lambda *_: named(a="passed"))
    outcome = Outcome()
    plan = Plan((3, 11, 2), ["web==1.0", "pytest"], ["web==2.0", "pytest"], False, ["web"])
    suite.run_tests(session, Project(folder), Update("python", "web", "1.0", "2.0"), [], outcome, plan, "docker")
    assert outcome.status == "passes" and outcome.ran == "docker"
    (create,) = [a for a in docker.asked if a[0] == "create"]
    assert "python:3.11-slim" in create and create[create.index("--cap-drop") + 1] == "ALL" and "no-new-privileges" in create
    assert not {"-v", "--volume", "--mount", "--privileged", "--env-file", "host", "-p", "--publish"} & {part for a in docker.asked if a[0] != "exec" for part in a}
    online = True
    for a in docker.asked:
        online = {"connect": True, "disconnect": False}.get(a[1], online) if a[0] == "network" else online
        if "pytest" in a and "-m" in a and "pip" not in a:
            assert not online
        if "pip" in a:
            assert online
    name = create[create.index("--name") + 1]
    assert docker.asked[-1] == ["rm", "--force", "--volumes", name]


@pytest.mark.parametrize("fail", ["create", "start", "cp"])
def test_a_container_is_always_removed(session, tmp_path, monkeypatch, fail):
    docker = Docker(fail)
    monkeypatch.setattr(suite, "run", docker)
    (tmp_path / "copy").mkdir()
    monkeypatch.setattr(suite, "find", lambda name: tmp_path / name)
    write(tmp_path / "project", {"requirements.txt": "web==1.0\n"})
    with pytest.raises(CannotTest, match="it went wrong"):
        suite.run_tests(session, Project(tmp_path / "project"), Update("python", "web", "1.0", "2.0"), [], Outcome(), Plan((3, 12, 1), [], [], True, []), "docker")
    assert docker.asked[-1][0] == "rm"


def test_docker_must_be_running(tmp_path, monkeypatch, session):
    monkeypatch.setattr(suite, "find", lambda name: None)
    assert "not found" in suite.docker_problem()
    result = try_update(tmp_path, Update("python", "web", "1.0", "2.0"), session.lookups, run="docker")
    assert result["status"] == "untested" and "Docker was not found" in result["reasons"][0]
    monkeypatch.setattr(suite, "find", lambda name: tmp_path / name)
    for answer, text in (((1, "cannot connect"), "not running"), ((0, "windows"), "Linux containers"), ((0, "linux\n"), None)):
        monkeypatch.setattr(suite, "run", lambda *_, **__: answer)
        assert (suite.docker_problem() or "") == "" if text is None else text in suite.docker_problem()


def test_output_is_cleaned():
    assert clean("\x1b[31mred\x1b[0m\r\nnext\x07\x1b]0;title\x07!") == "red\nnext!"


def test_a_test_file_that_cannot_be_loaded_says_why():
    report = """<testsuites><testsuite><testcase classname="" name="tests.test_web"><error message="collection failure">tests/test_web.py:1: in &lt;module&gt;
    from flask import Flask
E   ImportError: cannot import name 'url_quote' from 'werkzeug.urls'</error></testcase></testsuite></testsuites>"""
    assert suite.read_junit(report, False, "").messages == {"tests.test_web": "ImportError: cannot import name 'url_quote' from 'werkzeug.urls'"}
