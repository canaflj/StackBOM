"""uv, Poetry and Pipenv: their own program updates the lockfile, and pip changes the packages, exactly as in a project without one.

So the versions that are installed are the tested ones, and going back needs neither the program nor the internet.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Optional

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from stackbom.change import CannotChange, write
from stackbom.change.edits import Edits, Wanted, python_edits
from stackbom.change.python import OTHERS, Pip, _installed, _new, _program, _same
from stackbom.files import Project, join, table
from stackbom.models import Result
from stackbom.parsers.python import PythonParser, host_environment
from stackbom.trial import Session
from stackbom.trial.python import _python
from stackbom.trial.run import clean, find, run
from stackbom.trial.suite import _last

SOURCES = {"uv.lock": "pyproject.toml", "poetry.lock": "pyproject.toml", "Pipfile.lock": "Pipfile"}


def _versions(lock: str, data: bytes) -> dict[str, set[str]]:
    """Every package in the lockfile, also those for other systems."""
    import tomllib
    found: dict[str, set[str]] = {}
    try:
        text = data.decode("utf-8-sig")
        if lock == "Pipfile.lock":
            pairs = [(n, str(table(e).get("version", "")).removeprefix("==")) for section, entries in json.loads(text).items() if section != "_meta" for n, e in table(entries).items()]
        else:
            pairs = [(str(p.get("name")), str(p.get("version", ""))) for p in tomllib.loads(text).get("package", [])]
        for name, version in pairs:
            if version:
                found.setdefault(canonicalize_name(name), set()).add(str(Version(version)))
    except (ValueError, InvalidVersion) as error:
        raise CannotChange(f"{lock} could not be read.") from error
    return found


def _wanted_edits(project: Project, place: str, lock: str, found: Result, new: dict[str, str], main: str, exact: bool = False) -> Edits:
    python = _python(project, place, found)
    there = {**host_environment(), "python_version": "%d.%d" % python[:2], "python_full_version": "%d.%d.%d" % python}
    wanted = {name: Wanted(Version(version), name == main) for name, version in new.items()}
    return python_edits(project, place, {n: replace(w, exact=True) for n, w in wanted.items()} if exact else wanted, there, only=SOURCES[lock])


def steps(project: Project, trial: dict[str, Any], guide: dict[str, Any], lock: str, found: Result, new: dict[str, str]) -> None:
    """Called after the commands were filled in. Says whether StackBOM can do it."""
    place, main, title = trial["place"], canonicalize_name(trial["name"]), OTHERS[lock]
    guide["tool"] = title
    edits = _wanted_edits(project, place, lock, found, new, main)
    guide["edits"], guide["files"] = [vars(e) for e in edits.lines], [*sorted(edits.files), join(place, lock)]
    guide["notes"] += edits.by_hand
    have = _versions(lock, project._locate(join(place, lock)).read_bytes())
    if all(have.get(name) == {version} for name, version in new.items()):
        guide["done"] = not edits.lines and not edits.by_hand
        if not guide["done"]:
            raise CannotChange("The new version is in the lockfile already. Only your project files still have to change.")
        return
    if edits.by_hand:
        raise CannotChange("One of your project files must be changed by hand, so StackBOM cannot install this for you.")
    if not _same(have.get(main), trial["from"]):
        raise CannotChange(f"{lock} has more than one version of {trial['name']}, so StackBOM cannot install this for you." if len(have.get(main, ())) > 1 else
                           f"Your project does not have {trial['name']} {trial['from']} any more, so this test is out of date. Scan again, then test again.")
    if any(os.path.realpath(sys.prefix) == os.path.realpath(project.root / venv) for venv in project.venvs.get(place, [])):
        raise CannotChange("StackBOM itself runs in this virtual environment, so it cannot change it. Stop StackBOM and use the steps instead.")
    _tool(title)
    guide["notes"].append(f"{title} updates {lock}. The packages are installed with pip, so that you get exactly the versions that were tested.")


def _tool(title: str) -> Path:
    found = find(title.lower())
    if found is None:
        raise CannotChange(f"This project uses {title}, and it was not found on this computer. Make sure that \"{title.lower()}\" works in a terminal, then restart StackBOM.")
    return found


class LockTool(Pip):
    def __init__(self, session: Session, project: Project, trial: dict[str, Any], backup: Path, work: Path):
        self.session, self.project, self.backup, self.work, self.place = session, project, backup, work, trial["place"]
        found = PythonParser(project).parse(self.place, project.folders.get(self.place, set()))
        self.lock_name = next((name for name in OTHERS if name in project.folders.get(self.place, set())), "")
        if not self.lock_name:
            raise CannotChange("The lockfile is not there any more.")
        self.title, self.lock, self.folder = OTHERS[self.lock_name], join(self.place, self.lock_name), project.root / self.place
        self.tool, self.main, self.wanted = _tool(self.title), canonicalize_name(trial["name"]), _new(trial)
        self.files: dict[str, tuple[bytes, Optional[bytes]]] = dict(_wanted_edits(project, self.place, self.lock_name, found, self.wanted, self.main).files)
        self.pinned = _wanted_edits(project, self.place, self.lock_name, found, self.wanted, self.main, exact=True)
        self.source = join(self.place, SOURCES[self.lock_name])
        self.files.setdefault(self.source, (project._locate(self.source).read_bytes(),) * 2)  # changed for a moment
        self.files[self.lock] = (project._locate(self.lock).read_bytes(), None)
        (work / "home").mkdir(exist_ok=True)
        self.venv = self._environment()
        program = _program(project, self.venv) if self.venv else None
        if program is None:
            self.venv = ""
        else:
            self.program = program
        self.have = _installed(project, self.venv) if self.venv else {}
        before = {self.main: trial["from"], **{c["name"]: c["from"] for c in trial["changes"]}}
        saved = backup / "packages.json"
        if saved.is_file():
            kept = json.loads(saved.read_text("utf-8"))
            self.old, self.new = kept["old"], kept["new"]
        else:  # packages of a group that is not installed here only change in the lockfile
            self.new = {n: v for n, v in self.wanted.items() if n == self.main or n in self.have or before.get(n) is None} if self.venv else {}
            self.old = {n: before.get(n) for n in self.new}

    def _call(self, *arguments: str) -> tuple[int, str]:
        # In the project itself with the user's own settings, for example for a private package server.
        variables = {name: value for name, value in os.environ.items() if name.upper() not in ("VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONHOME", "PYTHONPATH")}
        variables |= {"NO_COLOR": "1", "PIPENV_VERBOSITY": "-1", "PIPENV_YES": "1", "PIPENV_NOSPIN": "1", "PIPENV_IGNORE_VIRTUALENVS": "1", "PYTHONUTF8": "1", "UV_NO_PROGRESS": "1"}
        code, text = run(self.session, [str(self.tool), *arguments], self.folder, variables, self.work / "out")
        return code, clean(text)

    def _environment(self) -> str:
        """The virtual environment: in the project, or in a folder that Poetry or Pipenv chose."""
        inside = [venv for venv in self.project.venvs.get(self.place, []) if _program(self.project, venv)]
        if inside:
            return next((venv for venv in inside if venv.endswith(".venv")), inside[0])
        if self.title == "uv":
            return ""
        code, text = self._call(*(("env", "info", "--path", "--no-ansi") if self.title == "Poetry" else ("--venv",)))
        lines = [line.strip() for line in text.splitlines() if os.path.isabs(line.strip()) and os.path.isdir(line.strip())]
        return lines[-1] if code == 0 and lines else ""

    def _pip(self, *arguments: str) -> tuple[int, str]:
        if any((folder / "pip/__main__.py").is_file() for folder in _site(self.project, self.venv)):
            return super()._pip(*arguments)
        if find_spec("pip") is None:  # uv and Poetry make environments without pip, and then StackBOM's own can do it
            raise CannotChange("This virtual environment has no pip, and StackBOM has none either.")
        command = [sys.executable, "-I", "-X", "utf8", "-m", "pip", "--python", str(self.program), "--disable-pip-version-check", "--no-input", *arguments]
        from stackbom.trial.run import environment
        code, text = run(self.session, command, self.work, environment(self.work / "home", PIP_CONFIG_FILE=os.devnull, PYTHONUTF8="1"), self.work / "out")
        return code, clean(text)

    def save(self) -> None:
        if self.venv:
            if self.main not in self.have:
                raise CannotChange(f"{self.main} is not installed on this computer. Install your project with {self.title} first.")
            (self.backup / "packages.json").write_text(json.dumps({"old": self.old, "new": self.new}), "utf-8")
            super().save()
        elif self.title == "Pipenv":
            raise CannotChange("The packages of this project are not installed on this computer. Run pipenv sync first.")

    def apply(self) -> None:
        self._lock()
        super().apply() if self.venv else self._write_new()
        self._compare()

    def _write_new(self) -> None:
        for path, (_, after) in self.files.items():
            if after is not None:
                write(self.project.root / path, after)

    def restore(self) -> None:
        if self.venv:
            super().restore()
        for path, (before, _) in self.files.items():
            write(self.project.root / path, before)

    def changed_since(self) -> Optional[str]:
        if not _same(self._now().get(self.main), self.wanted[self.main]):
            return f"{self.main} was changed in {self.lock_name} after this update."
        return super().changed_since() if self.venv else None

    # -- the lockfile --------------------------------------------------------------------------

    def _now(self) -> dict[str, set[str]]:
        return _versions(self.lock_name, (self.project.root / self.lock).read_bytes())

    def _must(self, *arguments: str) -> None:
        code, text = self._call(*arguments)
        if code:
            raise CannotChange(f"{self.title} could not update {self.lock_name}: {_last(text, 'error', 'Error', 'ERROR', 'Because')}")

    def _lock(self) -> None:
        """First with exactly the tested versions, then with the project's own ranges, which keep what is in the lockfile."""
        pins = [f"{name}=={version}" for name, version in self.wanted.items()]
        if self.title == "uv":
            self._write_new()
            self._must("lock", *(part for pin in pins for part in ("--upgrade-package", pin)))
            return
        before, root = self.files[self.lock][0], self.project.root
        write(root / self.source, self._pinned(before))
        if self.title == "Poetry":
            code, text = self._call("--version", "--no-ansi")
            old = re.search(r"\b1\.\d+\.\d+", text) if not code else None
            self._must("update", *self.wanted, "--lock", "--no-interaction", "--no-ansi")
            self._write_new()
            self._must("lock", *(["--no-update"] if old else []), "--no-interaction", "--no-ansi")
            return
        lock = json.loads(before.decode("utf-8-sig"))
        if table(table(lock.get("_meta")).get("hash")).get("sha256") != pipfile_hash(self.files[self.source][0]):
            raise CannotChange("Pipfile.lock does not belong to your Pipfile as it is now. Run pipenv lock first, then test again.")
        develop = [pin for pin in pins if self._section(lock, pin.partition("==")[0]) == "develop"]
        for more, chosen in ((["--dev"], develop), ([], [pin for pin in pins if pin not in develop])):
            if chosen:
                self._must("upgrade", "--lock-only", *more, *chosen)
        self._write_new()
        # Pipenv also renews the packages around it. Only what was tested is taken over.
        made = json.loads((root / self.lock).read_text("utf-8"))
        known = {canonicalize_name(name) for section, entries in lock.items() if section != "_meta" for name in table(entries)}
        for section, entries in made.items():
            for name, entry in table(entries).items() if section != "_meta" else ():
                here = name in table(lock.get(section))
                if canonicalize_name(name) in known and not (here and canonicalize_name(name) in self.wanted):
                    continue
                if canonicalize_name(name) not in self.pinned.names and "index" not in table(table(lock.get(section)).get(name)):
                    entry.pop("index", None)  # only there because of the moment before
                lock.setdefault(section, {})[name] = entry
        lock["_meta"]["hash"] = {"sha256": pipfile_hash((root / self.source).read_bytes())}
        write(root / self.lock, (json.dumps(lock, indent=4, separators=(",", ": "), sort_keys=True) + "\n").encode())

    @staticmethod
    def _section(lock: dict[str, Any], name: str) -> str:
        return "develop" if name in table(lock.get("develop")) and name not in table(lock.get("default")) else "default"

    def _pinned(self, before: bytes) -> bytes:
        """The project file for a moment: every tested version exactly, also of packages that the project does not ask for itself."""
        text = (self.pinned.files.get(self.source, (b"", self.files[self.source][0]))[1]).decode("utf-8-sig").replace("\r\n", "\n")
        more = {name: version for name, version in self.wanted.items() if name not in self.pinned.names}
        lock = json.loads(before.decode("utf-8-sig")) if self.title == "Pipenv" else {}
        for name, version in more.items():
            if self.title == "Poetry":
                text = _insert(text, r"(?m)^\[tool\.poetry\.dependencies\]", f'{name} = "{version}"', "[tool.poetry.dependencies]") if not re.search(r"(?m)^dependencies\s*=\s*\[", text) else \
                    re.sub(r"(?m)^dependencies\s*=\s*\[", lambda m: f'{m[0]}"{name}=={version}", ', text, count=1)
            else:
                header = "[dev-packages]" if self._section(lock, name) == "develop" else "[packages]"
                text = _insert(text, rf"(?m)^{re.escape(header)}", f'{name} = "=={version}"', header)
        return text.encode()

    def _compare(self) -> None:
        old, now = _versions(self.lock_name, self.files[self.lock][0]), self._now()
        come = {(name, version) for name, versions in now.items() for version in versions - old.get(name, set())}
        tested = {(name, str(Version(version))) for name, version in self.wanted.items()}
        if missing := tested - come:
            raise CannotChange(f"{self.title} did not choose {_list(missing)}.")
        # A lockfile is also for other systems. What is not used here cannot have been tested here.
        if more := {(name, version) for name, version in come - tested if name in (self.have if self.venv else old)}:
            raise CannotChange(f"{self.title} also wanted to change packages that were not part of the test ({_list(more)}).")


def _insert(text: str, pattern: str, line: str, header: str) -> str:
    found = re.search(pattern + r"[^\n]*\n", text)
    return f"{text[:found.end()]}{line}\n{text[found.end():]}" if found else f"{text.rstrip()}\n\n{header}\n{line}\n"


def _list(found: set[tuple[str, str]]) -> str:
    return ", ".join(f"{name} {version}" for name, version in sorted(found)[:5])


def _site(project: Project, venv: str) -> list[Path]:
    from stackbom.change.python import _packages
    return _packages(project, venv)


def pipfile_hash(data: bytes) -> str:
    """How Pipenv sees whether Pipfile.lock belongs to the Pipfile."""
    import tomllib
    pipfile = tomllib.loads(data.decode("utf-8-sig"))
    content = {"_meta": {"sources": pipfile.get("source") or [{"url": "https://pypi.org/simple", "verify_ssl": True, "name": "pypi"}], "requires": pipfile.get("requires", {})},
               "default": pipfile.get("packages", {}), "develop": pipfile.get("dev-packages", {}),
               **{name: value for name, value in pipfile.items() if name not in NOT_IN_HASH}}
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


NOT_IN_HASH = {"source", "packages", "dev-packages", "requires", "scripts", "pipfile", "pipenv", "default", "develop"}
