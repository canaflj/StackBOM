"""npm: the project's own package.json, lockfile and node_modules, changed by npm itself."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from stackbom.change import CannotChange, write
from stackbom.change.python import quote
from stackbom.files import Project, join, table
from stackbom.parsers.npm import EXACT
from stackbom.trial import Outcome, Session
from stackbom.trial.managers import rule_name
from stackbom.trial.npm import LOCKS, NAME, SECTIONS, Copy, Npm, Tree, other_manager
from stackbom.trial.run import clean, run
from stackbom.trial.suite import _last


def _sections(manifest: dict[str, Any], name: str) -> list[str]:
    return [section for section in SECTIONS if name in table(manifest.get(section))]


def _prefix(spec: str) -> str:
    """Written the way the project does it: exact, "~" or "^"."""
    return "" if EXACT.fullmatch(spec) else "~" if spec.startswith("~") else "^"


def _flags(prefix: str) -> list[str]:
    return ["--save-exact"] if not prefix else [f"--save-prefix={prefix}"] if prefix != "^" else []


def steps(project: Project, trial: dict[str, Any], guide: dict[str, Any]) -> None:
    name, target, place = trial["name"], trial["to"], trial["place"]
    if not NAME.fullmatch(name) or not EXACT.fullmatch(target) or not target[0].isdigit():
        raise CannotChange("The result of this test cannot be used. Test again.")
    guide["packages"] = [{"name": name, "from": trial["from"], "to": target}, *({k: c[k] for k in ("name", "from", "to")} for c in trial["changes"])]
    if other_manager(project.folders[place]):
        from stackbom.change import managers
        managers.steps(project, trial, guide)
        return
    guide["tool"] = "npm"
    copy = Copy(project, place, [], Outcome())
    root, wanted = copy.originals[""], quote(f"{name}@{target}")
    members = [m for m, manifest in copy.originals.items() if m and _sections(manifest, name)]
    sections = _sections(root, name)
    lock = next((n for n in LOCKS if n in project.folders[place]), None)
    tree = Tree(copy.locked)
    if not sections and not members:
        guide["commands"] = [f"npm update {quote(name)}"]
        guide["notes"].append(f"Your project does not ask for {name} itself. If you do it yourself, npm takes the newest version that the packages in between accept, which can be another one than the one that was tested.")
    spec = str(table(root.get(sections[0]))[name]) if sections else ""
    if sections:
        guide["commands"] = [" ".join(["npm install", wanted, *_flags(_prefix(spec))])]
    guide["commands"] = [*(guide["commands"] if sections or not members else []), *(" ".join(["npm install", wanted, "--workspace", quote(m),
                                    *_flags(_prefix(str(table(copy.originals[m].get(_sections(copy.originals[m], name)[0]))[name])))]) for m in members)]
    if lock and tree.versions(name) == {target}:
        guide["done"] = True
        return
    if members or len(sections) > 1 or sections == ["peerDependencies"]:
        raise CannotChange(f"{name} is asked for in more than one place, so StackBOM cannot install this for you yet.")
    if spec.startswith("npm:") or any(rule_name(key) == name for key in _rules(root.get("overrides"))):
        raise CannotChange(f"Your package.json has a special rule for {name}, so StackBOM cannot install this for you.")
    if not lock:
        raise CannotChange("There is no lockfile, so StackBOM cannot tell which versions to go back to. Run npm install once to make one.")
    if not tree.packages:
        raise CannotChange(f"{lock} is of an old kind. Run npm install once to renew it, then test again.")
    if trial["from"] not in tree.versions(name):
        raise CannotChange(f"Your project does not have {name} {trial['from']} any more, so this test is out of date. Scan again, then test again.")
    path = join(place, "package.json")
    guide["files"] = [path, join(place, lock)] if sections else [join(place, lock)]
    if not sections:
        guide["notes"].append("npm changes the lockfile itself.")
        return
    for number, line in enumerate(project.text(path).splitlines(), 1):
        new = re.sub(rf'("{re.escape(name)}"\s*:\s*"){re.escape(spec)}"', lambda m: f'{m[1]}{_prefix(spec)}{target}"', line)
        if new != line:
            guide["edits"] = [{"file": path, "line": number, "old": line.strip(), "new": new.strip()}]
            break
    guide["notes"].append("npm changes package.json and the lockfile itself.")


def tool(session: Session, project: Project, trial: dict[str, Any], backup: Path, work: Path) -> Any:
    from stackbom.change.managers import ManagerTool
    return (ManagerTool if other_manager(project.folders.get(trial["place"], set())) else NpmTool)(session, project, trial, backup, work)


def _without_empty(manifest: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in manifest.items() if value != {} or key not in SECTIONS}  # npm leaves these out when it writes the file


def _rules(overrides: Any) -> list[str]:
    """Every package that "overrides" is about, also inside other rules."""
    return [name for key, value in table(overrides).items() for name in (key, *_rules(value))]


class NpmTool:
    def __init__(self, session: Session, project: Project, trial: dict[str, Any], backup: Path, work: Path):
        self.session, self.project, self.trial, self.work = session, project, trial, work
        self.place, self.name, self.target = trial["place"], trial["name"], trial["to"]
        lock = next((n for n in LOCKS if n in project.folders.get(self.place, set())), None)
        if lock is None or "package.json" not in project.folders[self.place]:
            raise CannotChange("The project's npm files are not there any more.")
        self.manifest, self.lock = join(self.place, "package.json"), join(self.place, lock)
        self.files: dict[str, tuple[bytes, Optional[bytes]]] = {p: (project._locate(p).read_bytes(), None) for p in (self.manifest, self.lock)}
        self.npm = Npm.find()
        self.folder = project.root / self.place
        self.only_lock = not (self.folder / "node_modules").is_dir()  # nothing is installed, so only the files change

    def _npm(self, *arguments: str) -> None:
        # The project's real packages can need the user's own npm settings, for example for a private registry.
        command = [str(self.npm.node), str(self.npm.script), *arguments, "--no-audit", "--no-fund", "--no-update-notifier", "--loglevel", "error",
                   *(["--package-lock-only"] if self.only_lock else [])]
        code, text = run(self.session, command, self.folder, dict(os.environ), self.work / "out")
        if code:
            text = clean(text)
            raise CannotChange("A file of the package is in use. Close your app, then try again." if re.search(r"\b(EPERM|EBUSY|EACCES)\b", text) else
                               "npm says that your packages do not go together." if "ERESOLVE" in text else _last(text, "npm error", "npm ERR!"))

    def save(self) -> None:
        pass  # the files are enough: npm installs exactly what the lockfile says

    def _read(self, path: str) -> dict[str, Any]:
        return table(json.loads((self.project.root / path).read_text("utf-8-sig")))

    def apply(self) -> None:
        old = json.loads(self.files[self.manifest][0].decode("utf-8-sig"))
        sections = _sections(old, self.name)
        if sections:
            prefix = _prefix(str(old[sections[0]][self.name]))
            self._npm("install", f"{self.name}@{self.target}", *(["--save-exact"] if not prefix else ["--save-exact=false", f"--save-prefix={prefix}"]))
            old[sections[0]][self.name] = f"{prefix}{self.target}"
        else:  # it comes in through others: ask for it for a moment, as in the test. npm then keeps what is in the lockfile
            moment = {**old, "dependencies": {**table(old.get("dependencies")), self.name: self.target}}
            write(self.project.root / self.manifest, json.dumps(moment, indent=2).encode())
            self._npm("install")
            write(self.project.root / self.manifest, self.files[self.manifest][0])
            self._npm("install")
        if _without_empty(self._read(self.manifest)) != _without_empty(old):
            raise CannotChange("npm changed more in package.json than the version.")
        before, after = Tree(table(json.loads(self.files[self.lock][0].decode("utf-8-sig")))).by_name(), Tree(self._read(self.lock)).by_name()
        come = {(name, version) for name, versions in after.items() for version in versions - before.get(name, set())}
        tested = {(self.name, self.target)} | {(c["name"], c["to"]) for c in self.trial["changes"]}
        if missing := tested - come:
            raise CannotChange(f"npm did not install {', '.join(f'{n} {v}' for n, v in sorted(missing)[:5])}.")
        if more := come - tested:
            raise CannotChange(f"npm also wanted to change packages that were not part of the test ({', '.join(f'{n} {v}' for n, v in sorted(more)[:5])}). "
                               "Run npm install in your project first, then test again.")
        self._check(self.target)

    def _check(self, version: str) -> None:
        if not (self.folder / "node_modules" / self.name / "package.json").is_file() and not _sections(self._read(self.manifest), self.name):
            return  # inside another package; the lockfile was compared
        if not self.only_lock and self._read(join(self.place, f"node_modules/{self.name}/package.json")).get("version") != version:
            raise CannotChange(f"npm did not leave the right version of {self.name}.")

    def restore(self) -> None:
        for path, (before, _) in self.files.items():
            write(self.project.root / path, before)
        self._npm("install")
        for path, (before, _) in self.files.items():  # npm may write them again in its own style
            write(self.project.root / path, before)
        self._check(self.trial["from"])

    def changed_since(self) -> Optional[str]:
        if self.target not in Tree(self._read(self.lock)).versions(self.name):
            return f"{self.name} was changed after this update."
        return None
