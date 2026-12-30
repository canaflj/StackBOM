"""Python: pip, in the project's own virtual environment."""
from __future__ import annotations

import os
import re
import sys
from importlib import metadata
from pathlib import Path
from typing import Any, Optional

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from stackbom.change import CannotChange, write
from stackbom.change.edits import Edits, Wanted, python_edits
from stackbom.files import Project
from stackbom.models import Result
from stackbom.parsers.python import PythonParser, host_environment
from stackbom.trial import Session
from stackbom.trial.python import NAME, _python
from stackbom.trial.run import clean, environment, run
from stackbom.trial.suite import _last

OTHERS = {"uv.lock": "uv", "poetry.lock": "Poetry", "Pipfile.lock": "Pipenv"}


def _new(trial: dict[str, Any]) -> dict[str, str]:
    """What to install. These go on a command line, so nothing but a plain name and version is accepted."""
    found = {canonicalize_name(trial["name"]): trial["to"], **{c["name"]: c["to"] for c in trial["changes"]}}
    try:
        found = {name: str(Version(version)) for name, version in found.items()}
    except InvalidVersion:
        found = {}
    if not found or not all(NAME.fullmatch(name) for name in found):
        raise CannotChange("The result of this test cannot be used. Test again.")
    return found


def _edits(project: Project, place: str, found: Result, new: dict[str, str], main: str) -> Edits:
    python = _python(project, place, found)
    there = {**host_environment(), "python_version": "%d.%d" % python[:2], "python_full_version": "%d.%d.%d" % python}
    return python_edits(project, place, {name: Wanted(Version(version), name == main) for name, version in new.items()}, there)


def _same(have: Optional[set[str]], version: Optional[str]) -> bool:
    """Is exactly this version installed (or, for None, none at all)?"""
    try:
        return {Version(v) for v in have or ()} == ({Version(version)} if version else set())
    except InvalidVersion:
        return have == {version}


def steps(project: Project, trial: dict[str, Any], guide: dict[str, Any]) -> None:
    place, new = trial["place"], _new(trial)
    found = PythonParser(project).parse(place, project.folders[place])
    kinds = {i.kind: i.file for i in found.inputs}
    main = canonicalize_name(trial["name"])
    have = {c.name: c.version for c in found.components.values() if c.name in new and c.version and c.confidence == "high"}
    guide["packages"] = [{"name": name, "from": have.get(name) or next((c["from"] for c in trial["changes"] if c["name"] == name), None), "to": version} for name, version in new.items()]
    edits = _edits(project, place, found, new, main)
    lock = next((name for name in OTHERS if name in kinds), None)
    if lock:
        from stackbom.change import lockfiles
        _commands(lock, new, guide)
        lockfiles.steps(project, trial, guide, lock, found, new)
        return
    guide["tool"] = "pip"
    guide["edits"] = [vars(e) for e in edits.lines]
    guide["files"] = sorted(edits.files)
    guide["notes"] += edits.by_hand
    wanted = [f"{name}=={version}" for name, version in new.items()]
    venv = kinds.get("virtual environment")
    program = _program(project, venv) if venv else None
    if program is None:
        guide["commands"] = [f"python -m pip install {' '.join(map(quote, wanted))}"]
        guide["notes"].append("Run this with the Python your project uses.")
        guide["problem"] = "No virtual environment for this computer was found in this folder, so StackBOM cannot tell where your packages are installed."
        return
    installed = _installed(project, venv)
    there_already = all(_same(installed.get(name), version) for name, version in new.items())
    guide["done"] = there_already and not edits.lines
    inside = os.path.relpath(program, project.root / place)
    if sys.platform == "win32":
        inside = inside.removesuffix(".exe")
        command = inside if re.fullmatch(r"[\w.\\-]+", inside) else f"& {quote(inside)}"
    else:
        command = quote(inside)
    guide["commands"] = [f"{command} -m pip install {' '.join(map(quote, wanted))}"]
    if guide["done"]:
        return
    if os.path.realpath(sys.prefix) == os.path.realpath(project.root / venv):
        raise CannotChange("StackBOM itself runs in this virtual environment, so it cannot change it. Stop StackBOM and use the steps instead.")
    if edits.by_hand:
        raise CannotChange("One of your project files must be changed by hand, so StackBOM cannot install this for you.")
    if not any((folder / "pip" / "__main__.py").is_file() for folder in _packages(project, venv)):
        raise CannotChange("This virtual environment has no pip, so StackBOM cannot install in it.")
    if there_already:
        raise CannotChange("The new version is installed already. Only your project files still have to change.")
    if not _same(installed.get(main), trial["from"]):
        raise CannotChange(f"Your project does not have {trial['name']} {trial['from']} any more, so this test is out of date. Scan again, then test again.")


def tool(session: Session, project: Project, trial: dict[str, Any], backup: Path, work: Path) -> Any:
    from stackbom.change.lockfiles import LockTool
    return (LockTool if set(OTHERS) & project.folders.get(trial["place"], set()) else Pip)(session, project, trial, backup, work)


def _commands(lock: str, new: dict[str, str], guide: dict[str, Any]) -> None:
    pairs = [f"{name}=={version}" for name, version in new.items()]
    if lock == "uv.lock":
        guide["commands"] = ["uv lock " + " ".join(f"--upgrade-package {quote(p)}" for p in pairs), "uv sync"]
    elif lock == "Pipfile.lock":
        guide["commands"] = [f"pipenv upgrade {' '.join(map(quote, pairs))}", "pipenv sync --dev"]
    else:
        guide["commands"] = [f"poetry update {' '.join(new)}", "poetry install"]
        guide["notes"].append("If you do it yourself, Poetry takes the newest version that pyproject.toml allows. That can be newer than the one that was tested.")


def quote(text: str) -> str:
    """For PowerShell on Windows, and for a normal shell elsewhere."""
    if re.fullmatch(r"[\w./\\-]+", text):
        return text
    return "'" + text.replace("'", "''" if sys.platform == "win32" else "'\\''") + "'"


def _program(project: Project, venv: str) -> Optional[Path]:
    path = project.root / venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    return path if path.is_file() else None


def _packages(project: Project, venv: str) -> list[Path]:
    root = project.root / venv
    return [f for f in ([root / "Lib/site-packages"] if sys.platform == "win32" else sorted(root.glob("lib/python*/site-packages"))) if f.is_dir()]


def _installed(project: Project, venv: str) -> dict[str, set[str]]:
    """Read from the packages' own details; nothing is started."""
    found: dict[str, set[str]] = {}
    for package in metadata.distributions(path=[str(f) for f in _packages(project, venv)]):
        name = package.metadata["Name"] if package.metadata else None
        if name:
            found.setdefault(canonicalize_name(name), set()).add(str(package.version))
    return found


class Pip:
    def __init__(self, session: Session, project: Project, trial: dict[str, Any], backup: Path, work: Path):
        self.session, self.project, self.backup, self.work = session, project, backup, work
        place = trial["place"]
        found = PythonParser(project).parse(place, project.folders.get(place, set()))
        venv = next((i.file for i in found.inputs if i.kind == "virtual environment"), None)
        program = _program(project, venv) if venv else None
        if venv is None or program is None:
            raise CannotChange("The virtual environment is not there any more.")
        self.venv, self.program = venv, program
        self.new = _new(trial)
        have = _installed(project, venv)
        self.main = canonicalize_name(trial["name"])
        before = {self.main: trial["from"], **{c["name"]: c["from"] for c in trial["changes"]}}
        self.old = {name: before.get(name) for name in self.new}
        self.have = have
        self.files: dict[str, tuple[bytes, Optional[bytes]]] = dict(_edits(project, place, found, self.new, self.main).files)
        (work / "home").mkdir(exist_ok=True)

    def _pip(self, *arguments: str) -> tuple[int, str]:
        # -I: nothing in the current folder or the user's settings can take pip's place.
        command = [str(self.program), "-I", "-X", "utf8", "-m", "pip", "--disable-pip-version-check", "--no-input", *arguments]
        code, text = run(self.session, command, self.work, environment(self.work / "home", PIP_CONFIG_FILE=os.devnull), self.work / "out")
        return code, clean(text)

    def _why(self, text: str) -> str:
        if re.search(r"WinError (5|32)\b|Permission denied|Access is denied", text):
            return "A file of the package is in use. Close your app, then try again."
        return _last(text, "ERROR")

    def save(self) -> None:
        """Both the old and the new files, so that installing and going back need no internet."""
        for name, version in self.old.items():
            if not _same(self.have.get(name), version):
                raise CannotChange(f"The installed version of {name} is not the one that was tested. Scan again, then test again.")
        for folder, wanted in (("old", self.old), ("new", self.new)):
            pairs = [f"{name}=={version}" for name, version in wanted.items() if version]
            if not pairs:
                continue
            (self.backup / folder).mkdir()
            code, text = self._pip("download", "--no-deps", "--only-binary", ":all:", "--index-url", "https://pypi.org/simple", "--quiet", "--progress-bar", "off",
                                   "--dest", str(self.backup / folder), *pairs)
            if code:
                raise CannotChange((f"The versions you have now could not be saved, so there would be no way back: {_last(text, 'ERROR')}" if folder == "old" else
                                    f"The new files could not be downloaded: {_last(text, 'ERROR')}").rstrip(".") + ".")

    def _install(self, folder: str, wanted: dict[str, str], *more: str) -> None:
        if wanted:
            code, text = self._pip("install", "--no-index", "--find-links", str(self.backup / folder), "--no-deps", "--quiet", *more,
                                   *(f"{name}=={version}" for name, version in wanted.items()))
            if code:
                raise CannotChange(self._why(text))

    def _check(self, wanted: dict[str, Optional[str]]) -> None:
        have = _installed(self.project, self.venv)
        wrong = [name for name, version in wanted.items() if not _same(have.get(name), version)]
        if wrong:
            raise CannotChange(f"pip did not leave the right version of {', '.join(wrong[:5])}.")

    def apply(self) -> None:
        self._install("new", self.new)
        self._check(dict(self.new))
        for path, (_, after) in self.files.items():
            if after is not None:
                write(self.project.root / path, after)

    def restore(self) -> None:
        for path, (before, _) in self.files.items():
            write(self.project.root / path, before)
        have = _installed(self.project, self.venv)
        added = [name for name, version in self.old.items() if version is None and name in have]
        if added:
            code, text = self._pip("uninstall", "--yes", "--quiet", *added)
            if code:
                raise CannotChange(self._why(text))
        back = {name: version for name, version in self.old.items() if version and not _same(have.get(name), version)}
        self._install("old", back, "--force-reinstall")
        self._check(self.old)

    def changed_since(self) -> Optional[str]:
        for name, version in self.new.items():
            if not _same(self.have.get(name), version):
                now = ", ".join(sorted(self.have.get(name, set())))
                return f"{name} was changed after this update: {f'you now have {now}' if now else 'it is not installed any more'}."
        return None
