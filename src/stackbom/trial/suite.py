"""Running the project's own tests, once as it is now and once with the update. This runs code: the project's and its packages'.

It happens in a copy in a temporary folder, only after the user agreed to it for this one test. With Docker the
copy is put in a container that cannot see the user's files, and that is offline while the tests run.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from stackbom.files import Project, UnreadableFile, join, table
from stackbom.trial import CannotTest, Outcome, Session, Update, dart, gradle, managers
from stackbom.trial.npm import Copy, Npm
from stackbom.trial.python import Plan
from stackbom.trial.run import clean, environment, find, run

PLACES = ("here", "docker")
MAX_COPY = 1024 ** 3
ROOM = 2 * 1024 ** 3  # free space needed next to the copy, for the packages
# Files that often hold passwords or keys. The code that is run must not get them.
SECRET = (".env", ".env.*", "*.env", ".npmrc", ".yarnrc*", ".pypirc", ".netrc", "_netrc", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
          "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "credentials*.json", "*service-account*.json", "*serviceaccount*.json", "secrets.*", "pip.ini", "pip.conf")
NOT_SECRET = re.compile(r"\.(example|sample|template|dist|pub)$", re.I)
TEST_FILES = ("test_*.py", "*_test.py", "tests.py")
TOO_LONG = 12_000  # characters of output that are kept


def check(where: str) -> Optional[str]:
    """Can the tests run there? For Docker, also the kind of processor its containers have."""
    if where not in PLACES:
        raise CannotTest("Choose whether to run the tests in Docker or on this computer.")
    problem = docker_problem() if where == "docker" else None
    if problem:
        raise CannotTest(problem)
    if where == "here":
        return None
    machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(_ask_docker("{{.Server.Arch}}")[1].strip())
    if machine is None:
        raise CannotTest("Docker runs on a kind of processor that is not supported yet.")
    return machine


def docker_problem() -> Optional[str]:
    """Why Docker cannot be used now, or None."""
    if find("docker") is None:
        return "Docker was not found on this computer."
    try:
        code, text = _ask_docker("{{.Server.Os}}")
    except CannotTest:
        return "Docker did not answer. Start Docker, then try again."
    if code or "linux" not in text:
        return "Docker is installed but not running. Start it, then try again." if code else "Docker is set to Windows containers. This test needs Linux containers."
    return None


def _ask_docker(question: str) -> tuple[int, str]:
    with tempfile.TemporaryDirectory(prefix="stackbom-", ignore_cleanup_errors=True) as folder:
        return run(_Quick(), [str(find("docker")), "version", "--format", question], Path(folder), _docker_settings(), Path(folder) / "out")


class _Quick(Session):
    """For a question that should be answered at once."""

    def __init__(self) -> None:
        super().__init__(None, limit=15)  # type: ignore[arg-type]


def _docker_settings() -> dict[str, str]:
    return dict(os.environ)  # Docker's own program finds its running service through the user's settings


# -- where it runs --------------------------------------------------------------------

class Here:
    """On this computer, with the user's own rights."""

    def __init__(self, session: Session, work: Path):
        self.session, self.work = session, work
        self.root = str(work / "copy")
        self.tools = str(work / "tools")
        (work / "home").mkdir()
        (work / "tools").mkdir()
        self.windows = sys.platform == "win32"

    def run(self, command: list[str], place: str, **more: str) -> tuple[int, str]:
        settings = environment(self.work / "home", **more)
        if "FIRST" in settings:
            name = next((n for n in settings if n.upper() == "PATH"), "PATH")
            settings[name] = settings.pop("FIRST") + os.pathsep + settings.get(name, "")
        code, text = run(self.session, command, Path(self.root) / place, settings, self.work / "out")
        return code, clean(text)

    def read(self, name: str) -> Optional[str]:
        try:
            return (Path(self.tools) / name).read_text("utf-8", errors="replace")
        except OSError:
            return None

    def python(self, version: tuple[int, int, int]) -> str:
        wanted = version[:2]
        if wanted == sys.version_info[:2]:
            return getattr(sys, "_base_executable", None) or sys.executable
        name = f"{wanted[0]}.{wanted[1]}"
        found = find(f"python{name}")
        launcher = find("py") if self.windows and not found else None
        if launcher:
            code, text = self.run([str(launcher), f"-{name}", "-c", "import sys; print(sys.executable)"], "")
            if code == 0 and os.path.isabs(text.strip()):
                return text.strip()
        if found is None:
            raise CannotTest(f"Your project uses Python {name}, which was not found on this computer. Install it, or run the tests in Docker.")
        return str(found)

    def node(self) -> tuple[list[str], list[str]]:
        npm = Npm.find()
        return [str(npm.node), str(npm.script)], [str(npm.node)]

    def renew(self, paths: list[str]) -> None:
        pass  # it runs in the copy itself

    def online(self, on: bool) -> None:
        pass  # cannot be controlled here; the user was told


class Box:
    """In a Docker container of its own. Nothing of this computer is shared with it: the copy is sent in, and only results are read back."""

    root, tools, windows = "/work/copy", "/work/tools", False

    def __init__(self, session: Session, work: Path, docker: Path, image: str):
        self.session, self.work, self.docker, self.image = session, work, docker, image
        self.name = f"stackbom-{secrets.token_hex(6)}"
        self.connected = True

    def start(self) -> None:
        if self._docker("image", "inspect", "--format", "ok", self.image)[0]:
            self.session.progress(f"Downloading the Docker image {self.image}", 0, 0)
            code, text = self._docker("pull", "--quiet", self.image)
            if code:
                raise CannotTest(f"The Docker image {self.image} could not be downloaded: {_last(text)}")
        code, text = self._docker("create", "--name", self.name, "--label", "stackbom=test", "--network", "bridge", "--cap-drop", "ALL", "--security-opt",
                                  "no-new-privileges", "--memory", "4g", "--pids-limit", "2048", "--init", "--entrypoint", "sleep", self.image, "7200")
        if code:
            raise CannotTest(f"Docker could not start a container: {_last(text)}")
        for command in (["start", self.name], ["exec", self.name, "mkdir", "-p", "/work/tools", "/work/home"], ["cp", str(self.work / "copy"), f"{self.name}:/work/copy"]):
            code, text = self._docker(*command)
            if code:
                raise CannotTest(f"The copy could not be put in the container: {_last(text)}")

    def stop(self) -> None:
        # Also after the user stopped the test, so with a time limit of its own.
        try:
            run(_Quick(), [str(self.docker), "rm", "--force", "--volumes", self.name], self.work, _docker_settings(), self.work / "removed")
        except CannotTest:
            pass

    def _docker(self, *arguments: str) -> tuple[int, str]:
        code, text = run(self.session, [str(self.docker), *arguments], self.work, _docker_settings(), self.work / "out")
        return code, clean(text)

    def run(self, command: list[str], place: str, **more: str) -> tuple[int, str]:
        first = more.pop("FIRST", None)
        if first:
            more["PATH"] = f"{first}:/usr/local/bin:/usr/bin:/bin"
        settings = [part for name, value in {"HOME": "/work/home", **more}.items() for part in ("--env", f"{name}={value}")]
        return self._docker("exec", "--workdir", f"{self.root}/{place}".rstrip("/"), *settings, self.name, *command)

    def read(self, name: str) -> Optional[str]:
        target = self.work / "result"
        target.unlink(missing_ok=True)
        if self._docker("cp", f"{self.name}:{self.tools}/{name}", str(target))[0] or target.is_symlink() or not target.is_file():
            return None
        return target.read_text("utf-8", errors="replace")

    def python(self, version: tuple[int, int, int]) -> str:
        return "python"

    def node(self) -> tuple[list[str], list[str]]:
        return ["npm"], ["node"]

    def renew(self, paths: list[str]) -> None:
        """Send files of the copy again, after they were changed."""
        for path in paths:
            code, text = self._docker("cp", str(self.work / "copy" / path), f"{self.name}:{self.root}/{path}")
            if code:
                raise CannotTest(f"The new version could not be put in the container: {_last(text)}")

    def online(self, on: bool) -> None:
        if on != self.connected:
            code, text = self._docker("network", "connect" if on else "disconnect", "bridge", self.name)
            if code:
                raise CannotTest(f"The container's network could not be switched {'on' if on else 'off'}: {_last(text)}")
            self.connected = on


# -- the steps ---------------------------------------------------------------------------

def run_tests(session: Session, project: Project, update: Update, exclude: list[str], outcome: Outcome, plan: Any, where: str) -> None:
    session.progress("Copying the project", 0, 0)
    with tempfile.TemporaryDirectory(prefix="stackbom-", ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        _copy(project, update.place, work / "copy", outcome, session)
        managed = plan if isinstance(plan, managers.Plan) else None
        if managed:
            outcome.notes = [note for note in outcome.notes if not re.search(r"were not copied: \.(?:yarnrc\.yml|npmrc)\.", note)]  # what matters in it is used
            managed.write(work / "copy" / update.place, False)
        packages = Copy(project, update.place, exclude, Outcome()) if update.ecosystem == "npm" and not managed else None
        if packages:
            packages.complete = True
            packages.write(work / "copy" / update.place)
        if update.ecosystem == "dart":
            plan.copy.complete = True
            plan.copy.write(work / "copy")
        with _place(session, work, where, plan, project, update) as box:
            outcome.ran = where
            if managed:
                suite: Any = ManagerSuite(session, update, box, managed, work, outcome)
            elif packages:
                suite = NodeSuite(session, project, update, box, packages, work, outcome)
            elif isinstance(plan, gradle.Plan):
                suite = GradleSuite(session, box, plan, work / "copy", outcome)
            elif update.ecosystem == "dart":
                suite = DartSuite(project, update, box, plan, work / "copy", outcome)
            else:
                assert plan is not None
                suite = PythonSuite(session, project, update, box, plan, outcome)
            _compare(session, suite, update, outcome)
            for place in (f"{box.root}{suite.slash}", f"{box.tools}{suite.slash}", f"{work}{os.sep}"):  # only the paths inside the copy say something
                outcome.output = outcome.output.replace(place, "")
                for entry in outcome.broken:
                    entry["message"] = entry["message"].replace(place, "")


@contextmanager
def _place(session: Session, work: Path, where: str, plan: Any, project: Project, update: Update) -> Iterator[Any]:
    if where == "here":
        yield Here(session, work)
        return
    docker = find("docker")
    if docker is None:
        raise CannotTest("Docker was not found on this computer.")
    image = "python:%d.%d-slim" % plan.python[:2] if isinstance(plan, Plan) else f"node:{_node_version(project, update.place)}-slim"
    box = Box(session, work, docker, image)
    try:
        box.start()
        yield box
    finally:
        box.stop()


def _node_version(project: Project, place: str) -> int:
    for folder in dict.fromkeys((place, "")):
        for name in (".nvmrc", ".node-version"):
            try:
                match = re.match(r"\s*v?(\d{2})\b", project.head(join(folder, name), 100)) if project.exists(join(folder, name)) else None
            except UnreadableFile:
                match = None
            if match:
                return int(match[1])
    return 24


def _compare(session: Session, suite: Any, update: Update, outcome: Outcome) -> None:
    session.progress("Installing today's versions", 0, 0)
    suite.install(False)
    session.progress("Running the tests with today's versions", 0, 0)
    before = suite.run()
    session.progress(f"Installing {update.name} {update.target}", 0, 0)
    suite.install(True)
    session.progress("Running the tests with the update", 0, 0)
    after = suite.run()
    if before.names is not None and after.names is not None:
        broken = _newly_broken(before, after)
        if broken:  # some tests fail now and then, whatever the versions
            session.progress("Running the failed tests a second time", 0, 0)
            again = suite.run()
            steady = _newly_broken(before, again) if again.names is not None else broken
            if len(steady) < len(broken):
                outcome.note(f"{_many(len(broken) - len(steady), 'test')} failed once with the update and passed the second time. This can happen by chance, so only steady failures count.")
                after, broken = again, steady
    else:
        broken = _maybe_broken(before, after)
    outcome.before, outcome.after = before.counts(), after.counts()
    outcome.broken = [{"name": name[:300], "message": _message(after, name)[:500]} for name in broken[:100]]
    already = before.failed
    word = "check" if suite.only_loads else "test"
    worse = after.names is None and not after.good and (before.good or after.failed > before.failed or after.passed < before.passed)
    if broken or worse:
        outcome.status, outcome.output = "breaks", after.output[-TOO_LONG:]
    elif not before.passed and not before.good:
        outcome.output = before.output[-TOO_LONG:]
        raise CannotTest("The tests do not pass with today's versions either, so they cannot show what the update does. "
                         + (suite.hint or "They may need something that is not in the copy, such as a database, a password file or a private package."))
    else:
        outcome.status = "loads" if suite.only_loads else "passes"
    if already:
        outcome.note(f"Not caused by this update: {_many(already, word)} already {'fails' if already == 1 else 'fail'} with today's versions.")
    if before.failed == after.failed == 0 and after.skipped > before.skipped:
        outcome.note(f"With the update, {_many(after.skipped - before.skipped, 'more test')} skipped.")
    if suite.hint:
        outcome.note(suite.hint)


class Run:
    """What one run of the tests said. `names` is None when only totals are known."""

    def __init__(self, good: bool, output: str, passed: int = 0, failed: int = 0, skipped: int = 0, names: Optional[dict[str, str]] = None,
                 messages: Optional[dict[str, str]] = None):
        self.good, self.output, self.passed, self.failed, self.skipped = good, output, passed, failed, skipped
        self.names, self.messages = names, messages or {}

    def counts(self) -> dict[str, int]:
        return {"passed": self.passed, "failed": self.failed, "skipped": self.skipped}


def _newly_broken(before: Run, after: Run) -> list[str]:
    now = after.names or {}
    return [name for name, result in (before.names or {}).items() if result == "passed" and now.get(name) not in ("passed", "skipped")]


def _message(after: Run, name: str) -> str:
    """A file that cannot be loaded at all explains why its tests did not run."""
    whole = next((text for other, text in after.messages.items() if name.startswith((f"{other}::", f"{other}."))), "")
    return after.messages.get(name) or f"It did not run. {whole}".strip()


def _maybe_broken(before: Run, after: Run) -> list[str]:
    """With totals only: the names of what fails now and did not fail before."""
    if after.good or not before.good and after.failed <= before.failed:
        return []
    return [name for name in after.messages if name not in before.messages]


class PythonSuite:
    def __init__(self, session: Session, project: Project, update: Update, box: Any, plan: Plan, outcome: Outcome):
        self.session, self.box, self.plan, self.place, self.outcome = session, box, plan, update.place, outcome
        self.hint = ""
        folders = [f for f in project.folders if not update.place or f == update.place or f.startswith(f"{update.place}/")]
        self.only_loads = not any(fnmatch.fnmatch(name, pattern) for f in folders for name in project.folders[f] for pattern in TEST_FILES)
        files = project.folders[update.place]
        names = {re.split(r"[\[=<>!~]", text)[0] for text in plan.before}
        self.django = "manage.py" in files and "pytest" not in names and not {"pytest.ini", "conftest.py"} & files
        self.pytest_missing = "pytest" not in names
        self.installable = "setup.py" in files or "pyproject.toml" in files and "build-system" in (settings := _toml(project, join(update.place, "pyproject.toml"))) \
            and table(table(settings.get("tool")).get("poetry")).get("package-mode") is not False
        self.slash = "\\" if box.windows else "/"
        self.bin = f"{box.tools}{self.slash}env{self.slash}{'Scripts' if box.windows else 'bin'}"
        self.program = f"{self.bin}{self.slash}{'python.exe' if box.windows else 'python'}"
        self.path = os.pathsep if box.windows else ":"

    def _call(self, arguments: list[str], **more: str) -> tuple[int, str]:
        own = f"{self.box.root}{self.slash}{self.place.replace('/', self.slash)}".rstrip(self.slash)
        return self.box.run([self.program, *arguments], self.place, FIRST=self.bin, CI="true", NO_COLOR="1", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                            PYTHONPATH=f"{own}{self.path}{own}{self.slash}src", SETUPTOOLS_SCM_PRETEND_VERSION="0.0.0", **more)

    def _pip(self, *arguments: str) -> tuple[int, str]:
        return self._call(["-m", "pip", "--isolated", "install", "--index-url", "https://pypi.org/simple", "--prefer-binary", "--no-input",
                           "--disable-pip-version-check", "--progress-bar", "off", "--quiet", "--retries", "2", *arguments])

    def install(self, updated: bool) -> None:
        self.box.online(True)
        if not updated:
            code, text = self.box.run([self.box.python(self.plan.python), "-m", "venv", self.bin.rpartition(self.slash)[0]], "")
            if code:
                raise CannotTest(f"A Python environment for the test could not be made: {_last(text)}")
        wanted = self.plan.after if updated else self.plan.before
        for start in range(0, len(wanted), 200):
            code, text = self._pip(*(["--no-deps"] if self.plan.exact else []), *wanted[start:start + 200])
            if code:
                raise CannotTest(f"pip could not install {'the update' if updated else 'the versions you have today'}: {_last(text, 'ERROR')}")
        if not updated and self.pytest_missing and not self.django and not self.only_loads:
            code, text = self._pip("pytest")
            if code:
                raise CannotTest(f"pytest, which runs the tests, could not be installed: {_last(text, 'ERROR')}")
        if not updated and self.installable:
            code, _ = self._pip("--no-deps", "--editable", ".")
            if code:
                self.hint = "Your project itself could not be installed in the copy, so tests that need that may fail."

    def run(self) -> Run:
        self.box.online(False)
        if self.only_loads:
            return self._loads()
        if self.django:
            return read_output(*self._call(["manage.py", "test", "--noinput"]))
        report = f"{self.box.tools}{self.slash}results.xml"
        self._call(["-c", "import os,sys; os.path.exists(sys.argv[1]) and os.remove(sys.argv[1])", report])
        code, text = self._call(["-m", "pytest", "--junitxml", report, "-p", "no:cacheprovider", "--continue-on-collection-errors", "--tb=short", "-q"])
        found = read_junit(self.box.read("results.xml"), code == 0, text)
        if found is None:
            raise CannotTest(f"pytest could not run the tests: {_last(text, 'ERROR', 'error:')}")
        if code == 5 or not found.names:
            raise CannotTest("pytest found no tests to run.")
        return found

    def _loads(self) -> Run:
        """No tests: at least see whether the packages the project asks for can still be loaded."""
        code, text = self._call(["-c", LOAD_PYTHON, *self.plan.direct])
        return read_loads(code, text)


class NodeSuite:
    def __init__(self, session: Session, project: Project, update: Update, box: Any, packages: Copy, work: Path, outcome: Outcome):
        self.session, self.box, self.packages, self.update, self.outcome, self.work = session, box, packages, update, outcome, work
        self.place, self.hint, self.relaxed = update.place, "", False
        script = str(table(packages.originals[""].get("scripts")).get("test") or "")
        self.only_loads = not script or "no test specified" in script
        self.npm, self.node = box.node()
        self.slash = "\\" if box.windows else "/"

    def _npm(self, *arguments: str) -> tuple[int, str]:
        tools = self.box.tools
        more = ["--legacy-peer-deps"] if self.relaxed else []
        return self.box.run([*self.npm, *arguments, *Npm.settings(f"{tools}{self.slash}cache", f"{tools}{self.slash}empty"), *more], self.place, CI="true", NO_COLOR="1", FORCE_COLOR="0")

    def install(self, updated: bool) -> None:
        self.box.online(True)
        if updated:
            if self.packages.set(self.update.name, self.update.target) is None:
                raise CannotTest("The new version could not be put in the copy.")
            self.box.renew([join(join(self.place, member), "package.json") for member in self.packages.manifests])
        what = "the update" if updated else "the versions you have today"
        code, text = self._npm("install", "--ignore-scripts")
        if code and "ERESOLVE" in text and not self.relaxed:
            self.relaxed = True
            code, text = self._npm("install", "--ignore-scripts")
        if code:
            raise CannotTest(f"npm could not install {what}: {_last(text, 'npm error')}")
        code, text = self._npm("rebuild")  # the install scripts of the packages, but not those of the project
        if code:
            self.hint = f"Some packages could not finish their own installation: {_last(text, 'npm error')}"

    def run(self) -> Run:
        self.box.online(False)
        if self.only_loads:
            names = sorted(self.packages.manifests[""]["dependencies"])
            code, text = self.box.run([*self.node, "--input-type=module", "-e", LOAD_NODE, "--", *names], self.place, CI="true", NO_COLOR="1")
            return read_loads(code, text)
        return read_output(*self._npm("run", "test"))


class ManagerSuite:
    """Yarn or pnpm: installs exactly what the first part of the test worked out, and runs the test script."""

    def __init__(self, session: Session, update: Update, box: Any, plan: managers.Plan, work: Path, outcome: Outcome):
        self.session, self.box, self.plan, self.work, self.place, self.hint = session, box, plan, work, update.place, ""
        script = str(table(plan.copy.originals[""].get("scripts")).get("test") or "")
        self.only_loads = not script or "no test specified" in script
        self.slash = "\\" if box.windows else "/"
        self.npm, self.node = box.node()
        self.program = str(plan.script)
        self.variables = plan.manager.variables(f"{box.tools}{self.slash}cache")

    def _run(self, *arguments: str) -> tuple[int, str]:
        # Test scripts often call Yarn or pnpm themselves, so it is made the first one that is found.
        start, _, _ = self.program.replace("\\", "/").rpartition("/node_modules/")
        return self.box.run([*self.node, self.program, *self.plan.manager.options(), *arguments], self.place, FIRST=f"{start}/node_modules/.bin".replace("/", self.slash), **self.variables)

    def install(self, updated: bool) -> None:
        manager, tools = self.plan.manager, self.box.tools
        self.box.online(True)
        if updated:
            self.plan.write(self.work / "copy" / self.place, True)
            self.box.renew([join(self.place, name) for name in self.plan.copy.files()])
        elif isinstance(self.box, Box):  # it can hold a program for one system only, so the container needs its own
            code, text = self.box.run([*self.npm, "install", "--prefix", f"{tools}/manager", manager.package, "--ignore-scripts", *Npm.settings(f"{tools}/cache", f"{tools}/empty")], "")
            if code:
                raise CannotTest(f"{manager.title} could not be put in the container: {_last(text, 'npm error')}")
            self.program = f"{tools}/manager/node_modules/{self.plan.script.as_posix().rpartition('/node_modules/')[2]}"
        code, text = self._run(*manager.install())
        if code:  # often a package that wants to build something; many tests do not need that
            reason = managers.why(text)
            code, text = self._run(*manager.install(scripts=False))
            self.hint = f"Some packages could not finish their own installation: {reason}"
        if code:
            raise CannotTest(f"{manager.title} could not install {'the update' if updated else 'the versions you have today'}: {managers.why(text)}")

    def run(self) -> Run:
        self.box.online(False)
        if self.only_loads:
            names = sorted(self.plan.copy.manifests[""]["dependencies"])
            if self.plan.manager.kind != "yarn":
                return read_loads(*self.box.run([*self.node, "--input-type=module", "-e", LOAD_NODE, "--", *names], self.place, **self.variables))
            # Yarn can keep packages in a way that only programs it starts can find, and those need a file.
            path = join(self.place, "stackbom-load.cjs")
            (self.work / "copy" / path).write_text(LOAD_YARN, "utf-8")
            self.box.renew([path])
            return read_loads(*self._run("node", "stackbom-load.cjs", *names))
        code, text = self._run("run", "test")
        return read_output(code, re.sub(r"(?m)^(?:\S+ [\w:-]+: |\[[^\]\n]+\]: )", "", text))  # with several folders, each line starts with the folder


class DartSuite:
    """`flutter test` or `dart test`. Dart is checked before it runs, so every file is also checked for errors: an app often has more code than tests."""

    def __init__(self, project: Project, update: Update, box: Any, plan: dart.Plan, copy: Path, outcome: Outcome):
        self.box, self.plan, self.update, self.copy, self.place, self.hint, self.slash = box, plan, update, copy, update.place, "", "\\" if box.windows else "/"
        start = join(self.place, "test")
        self.only_loads = not any(name.endswith("_test.dart") for folder, names in project.folders.items() if folder == start or folder.startswith(f"{start}/") for name in names)
        if self.only_loads:
            outcome.note("No tests were found, so only the code itself was checked: does it still fit with the new version?")
        self.settings = plan.tools.settings()

    def install(self, updated: bool) -> None:
        if updated:
            self.plan.copy.write(self.copy, self.update.name, self.update.target)
        code, text = self.box.run(self.plan.tools.pub("get", "--no-example"), self.place, **self.settings)
        if code:
            raise CannotTest(f"pub could not install {'the update' if updated else 'the versions you have today'}: {dart.problem(text)}")

    def run(self) -> Run:
        names, messages = self._check()
        checked = list(names.values())
        if self.only_loads:
            return Run("failed" not in checked, _list(messages), checked.count("passed"), checked.count("failed"), 0, names, messages)
        tools = self.plan.tools
        command = tools.tool("test", "--no-pub", "--machine") if tools.flutter else [str(tools.dart), "--suppress-analytics", "test", "--reporter", "json"]
        code, text = self.box.run(command, self.place, **self.settings)
        tests: dict[str, str] = {}
        for name, result, message in dart.results(text, self.box.root):
            if tests.get(name) != "failed":
                tests[name] = result
            if message:
                messages[name] = clean(message)
        if not tests:
            raise CannotTest(f"The tests could not be run: {_last(text)}")
        results = list(tests.values())
        return Run(code == 0 and "failed" not in checked, _list(messages), results.count("passed"), results.count("failed"), results.count("skipped"), {**names, **tests}, messages)

    def _check(self) -> tuple[dict[str, str], dict[str, str]]:
        code, text = self.box.run([str(self.plan.tools.dart), "--suppress-analytics", "analyze", "--format=json", "--no-fatal-warnings"], self.place, **self.settings)
        report = next((line for line in text.splitlines() if line.startswith('{"version"')), None)
        if report is None:
            raise CannotTest(f"The code could not be checked: {_last(text)}")
        root = Path(os.path.realpath(self.copy / self.place))
        names = {f"Check {path.relative_to(root).as_posix()}": "passed" for path in root.rglob("*.dart") if not any(part.startswith(".") for part in path.relative_to(root).parts)}
        messages: dict[str, str] = {}
        for found in map(table, json.loads(report).get("diagnostics") or []):
            if found.get("severity") != "ERROR":
                continue
            place = table(found.get("location"))
            path = os.path.relpath(os.path.realpath(str(place.get("file"))), root).replace("\\", "/")
            names[f"Check {path}"] = "failed"
            messages.setdefault(f"Check {path}", f"Line {table(table(place.get('range')).get('start')).get('line')}: {found.get('problemMessage')}")
        return names, messages


class GradleSuite:
    """Builds the app and runs its unit tests, with the project's own Gradle."""

    def __init__(self, session: Session, box: Any, plan: gradle.Plan, copy: Path, outcome: Outcome):
        self.session, self.box, self.plan, self.copy, self.hint, self.only_loads, self.slash = session, box, plan, copy, "", not plan.tests, "\\" if box.windows else "/"
        if gradle.only_folders(copy, plan.root):
            outcome.note("Only the folder of the Android SDK was copied from local.properties. A build that needs other settings in it, such as a key, can fail.")
        if self.only_loads:
            outcome.note("No unit tests were found, so only this was checked: does the app still build with the new version?")
        if any((copy / plan.root).glob("**/src/androidTest*/**/*.*")):
            outcome.note("Tests that need a phone or emulator (androidTest) were not run.")
        outcome.notes = [n for n in outcome.notes if not n.startswith("Only building the app shows")]
        self.command, self.variables = gradle.command(copy, plan)

    def install(self, updated: bool) -> None:
        if updated:
            self.plan.write(self.copy)

    def run(self) -> Run:
        for _, path in gradle.reports(self.copy, self.plan.root):
            path.unlink()
        code, text = self.box.run(self.command, self.plan.root, **self.variables)
        broken = bool(code) and gradle.build_failed(text)
        names, messages = {"Build the app": "failed" if broken else "passed"}, {}
        tests: dict[str, str] = {}
        for module, path in gradle.reports(self.copy, self.plan.root):
            found = read_junit(path.read_text("utf-8", errors="replace"), True, "")
            for name, result in (found.names or {}).items() if found else ():
                title = f"{module}: {name}" if module else name
                if tests.get(title) != "failed":  # the same test runs for each kind of build
                    tests[title] = result
                if name in found.messages:
                    messages[title] = found.messages[name]
        reasons = gradle.why(text) if broken else []
        if broken:
            messages["Build the app"] = " | ".join(reasons[:3]) or _last(text)
            self.hint = f"The app could not be built as it is now: {reasons[0] if reasons else _last(text)}" if not getattr(self, "built", False) else self.hint
            tests = {**dict.fromkeys(getattr(self, "known", {}), "skipped"), **tests}  # one cause, so it is named once
        else:
            self.built, self.known = True, tests
            if self.plan.tests and not tests:
                raise CannotTest("Gradle ran, but no test results were found.")
        results = list(({} if not self.only_loads else names).values()) + list(tests.values())
        return Run(code == 0, "\n".join([*reasons, "", text[-TOO_LONG // 2:]]) if broken else _list(messages), results.count("passed"), results.count("failed"), results.count("skipped"), {**names, **tests}, messages)


def _list(messages: dict[str, str]) -> str:
    return "\n\n".join(f"{name}\n{text}" for name, text in messages.items())


LOAD_PYTHON = """
import importlib, importlib.metadata as m, io, json, sys
found, out, sys.stdout = {}, sys.stdout, io.StringIO()
for name in sys.argv[1:]:
    try: files = m.distribution(name).files or []
    except Exception: continue
    tops = {f.parts[0] for f in files if len(f.parts) == 2 and f.parts[1] == "__init__.py"} | {f.parts[0][:-3] for f in files if len(f.parts) == 1 and f.suffix == ".py"}
    for top in sorted(t for t in tops if t.isidentifier() and not t.startswith("_") and t not in ("tests", "test", "docs", "examples")):
        try: importlib.import_module(top); found[name] = found.get(name, "")
        except BaseException as error: found[name] = f"{type(error).__name__}: {error}"[:400]
out.write("\\nSTACKBOM" + json.dumps(found) + "\\n"); out.flush()
import os; os._exit(0)
"""
LOAD_NODE = """
const found = {};
for (const name of process.argv.slice(1).filter(n => n !== '--')) {
  try { await import(name); found[name] = ''; } catch (error) { found[name] = `${error?.name}: ${error?.message}`.split('\\n')[0].slice(0, 400); }
}
process.stdout.write('\\nSTACKBOM' + JSON.stringify(found) + '\\n', () => process.exit(0));
"""
LOAD_YARN = """
(async () => {
  const found = {};
  for (const name of process.argv.slice(2)) {
    try { require(name); found[name] = ''; } catch (first) {
      try { if (!/ERR_REQUIRE|ERR_PACKAGE_PATH/.test(first?.code)) throw first; await import(name); found[name] = ''; }
      catch (error) { found[name] = `${error?.name}: ${error?.message}`.split('\\n')[0].slice(0, 400); }
    }
  }
  process.stdout.write('\\nSTACKBOM' + JSON.stringify(found) + '\\n', () => process.exit(0));
})();
"""


# -- reading the results ----------------------------------------------------------------

def read_junit(text: Optional[str], good: bool, output: str) -> Optional[Run]:
    if not text or "<!DOCTYPE" in text or "<!ENTITY" in text:
        return None
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None
    names, messages = {}, {}
    for case in root.iter("testcase"):
        name = "::".join(part for part in (case.get("classname"), case.get("name")) if part)
        problem = next((case.find(kind) for kind in ("failure", "error") if case.find(kind) is not None), None)
        if problem is not None:
            names[name] = "failed"
            text = problem.get("message") or ""
            causes = re.findall(r"(?m)^E\s+(\S.*)$", problem.text or "")
            if text in ("", "collection failure") and causes:  # a test file that could not be loaded; pytest only gives the cause below it
                text = causes[-1]
            messages[name] = clean(text or problem.text or "")
        elif names.get(name) != "failed":
            names[name] = "skipped" if case.find("skipped") is not None else "passed"
    results = list(names.values())
    return Run(good, output, results.count("passed"), results.count("failed"), results.count("skipped"), names, messages)


TOTALS = {  # the words of well-known test programs: Jest and Vitest, Mocha, Node's own and TAP, unittest
    "passed": (r"^\s*Tests:?\s.*?(\d+) passed", r"^\s*(\d+) passing\b", r"^[#\u2139]\s*pass (\d+)", r"^(\d+) passed\b"),
    "failed": (r"^\s*Tests:?\s.*?(\d+) failed", r"^\s*(\d+) failing\b", r"^[#\u2139]\s*fail (\d+)", r"^(\d+) failed\b"),
    "skipped": (r"^\s*Tests:?\s.*?(\d+) skipped", r"^\s*(\d+) pending\b", r"^[#\u2139]\s*skipped (\d+)", r"skipped=(\d+)")}
FAILURES = re.compile(r"^\s*(?:\u25cf (?!Console)(.+ \u203a .+)|FAIL\s+(\S+ > .+)|not ok \d+ -? ?(.+)|\u2716 (.+?) \([\d.]+ms\)|(?:FAIL|ERROR): (.+)|\d+\) (.+))$", re.M)


def read_output(code: int, output: str) -> Run:
    totals = {}
    for kind, patterns in TOTALS.items():
        found = next(filter(None, (re.findall(pattern, output, re.M) for pattern in patterns)), [])
        totals[kind] = sum(map(int, found))
    unittest = re.findall(r"^Ran (\d+) tests? in", output, re.M)
    if unittest and not totals["passed"]:
        totals["failed"] = sum(int(n) for n in re.findall(r"\b(?:failures|errors)=(\d+)", output))
        totals["passed"] = max(0, sum(map(int, unittest)) - totals["failed"] - totals["skipped"])
    messages = {}
    for match in FAILURES.finditer(output):
        name = next(g for g in match.groups() if g).strip()
        if code:  # when a failure is shown twice, the second one is usually the summary with the details
            messages[name] = " ".join(output[match.end():match.end() + 600].split())[:300]
    return Run(code == 0, output, **totals, messages=messages)


def read_loads(code: int, output: str) -> Run:
    match = re.search(r"^STACKBOM(\{.*\})$", output, re.M)
    if not match:
        raise CannotTest("The packages could not be loaded: " + _last(output))
    found = table(json.loads(match[1]))
    if not found:
        raise CannotTest("No tests were found, and there are no packages to load either.")
    names = {f"Load {name}": "failed" if problem else "passed" for name, problem in found.items()}
    results = list(names.values())
    return Run("failed" not in results, output[:match.start()], results.count("passed"), results.count("failed"), 0, names,
               {f"Load {name}": str(problem) for name, problem in found.items() if problem})


def _many(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def _last(text: str, *words: str) -> str:
    """The line that most likely says what went wrong."""
    lines = [line.strip() for line in text.splitlines() if line.strip() and not re.search(r"A complete log of this run", line)]
    chosen = [line for line in lines if any(word in line for word in words)] or lines
    return (chosen[0] if words and chosen and chosen is not lines else chosen[-1] if chosen else "no reason was given")[:300]


# -- the copy -----------------------------------------------------------------------------

def _toml(project: Project, path: str) -> dict[str, Any]:
    try:
        return project.toml(path)
    except UnreadableFile:
        return {}


def _copy(project: Project, place: str, target: Path, outcome: Outcome, session: Session) -> None:
    """The files of the project, without packages, links and password files."""
    files: list[tuple[Path, Path, int]] = []
    kept_out: list[str] = []
    # What Flutter and Gradle build is made again from the rest, and can be very large.
    built = {join(f, "build") for f, names in project.folders.items() if names & {"pubspec.yaml", "build.gradle", "build.gradle.kts"}} & set(project.folders)
    for base in dict.fromkeys(("", place)):  # too large as a whole? then only the folder that is tested
        files.clear()
        kept_out.clear()
        for folder, names in project.folders.items():
            if base and folder != base and not folder.startswith(f"{base}/") or any(folder == made or folder.startswith(f"{made}/") for made in built):
                continue
            for name in names:
                source = project.root / folder / name
                if any(fnmatch.fnmatch(name.lower(), pattern) for pattern in SECRET) and not NOT_SECRET.search(name):
                    kept_out.append(join(folder, name))
                elif not source.is_symlink() and source.is_file():
                    files.append((source, target / folder / name, source.stat().st_size))
        size = sum(f[2] for f in files)
        if size <= MAX_COPY and len(files) <= 100_000:
            break
    else:
        raise CannotTest("The project is too large to copy for a test (more than 1 GB).")
    free = shutil.disk_usage(target.parent).free
    if free < size + ROOM:
        raise CannotTest(f"There is not enough free space for a test: {free / 1024 ** 3:.1f} GB is free on the disk with temporary files, "
                         f"and about {(size + ROOM) / 1024 ** 3:.1f} GB is needed.")
    target.mkdir()
    for number, (source, copy, _) in enumerate(files):
        if number % 200 == 0:
            session.check()
        copy.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(source, copy)
            if os.name == "posix":
                copy.chmod(source.stat().st_mode & 0o777 | 0o600)
        except OSError:
            outcome.note("Some files could not be copied, so tests that need them may fail.")
    (target / place).mkdir(parents=True, exist_ok=True)
    if kept_out:
        outcome.note(f"Files that may hold passwords were not copied: {', '.join(sorted(kept_out)[:5])}{' and more' if len(kept_out) > 5 else ''}. Tests that need them can fail.")
