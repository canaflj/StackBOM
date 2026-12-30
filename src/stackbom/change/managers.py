"""Yarn and pnpm: the project's own package.json files, lockfile and packages, changed by the version of Yarn or pnpm that the project uses."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from stackbom.change import CannotChange, write
from stackbom.change.edits import Edit, Edits, Text
from stackbom.change.npm import _prefix
from stackbom.change.python import quote
from stackbom.files import Project, join, table
from stackbom.parsers.npm import EXACT, _section_lines
from stackbom.trial import Outcome, Session
from stackbom.trial.managers import Locked, Packages, Worker, fetch, indirect, move, rule_name, why
from stackbom.trial.npm import NAME, Npm
from stackbom.trial.run import clean


def _final(spec: str, target: str) -> str:
    return f"{'workspace:' if spec.startswith('workspace:') else ''}{_prefix(spec)}{target}"


def edits_for(copy: Packages, name: str, target: str) -> tuple[Edits, dict[str, bytes]]:
    """The lines to change, and the same files with exactly the tested version, which are used for a moment."""
    edits, exact = Edits(), {}
    project, files = copy.project, {}

    def replace(path: str, number: int, spec: str) -> None:
        if spec == _final(spec, target):
            return
        if path not in files:
            data = project._locate(path).read_bytes()
            files[path] = (data, Text(data), Text(data))
        _, final, moment = files[path]
        line = final.lines[number - 1] if 0 < number <= len(final.lines) else ""
        pattern = rf"^(\s*[\"']?{re.escape(name)}[\"']?\s*:\s*[\"']?){re.escape(spec)}(?=[\"',\s}}]|$)"
        new = re.sub(pattern, lambda m: m[1] + _final(spec, target), line)
        if new == line:
            edits.by_hand.append(f'{path} asks for {name} "{spec}". Change it to "{_final(spec, target)}" by hand.')
            return
        edits.lines.append(Edit(path, number, line.strip(), new.strip()))
        final.lines[number - 1] = new
        moment.lines[number - 1] = re.sub(pattern, lambda m: m[1] + target, line)

    for member, section, spec in copy.asked(name):
        if spec.startswith("catalog:"):
            catalog = spec.removeprefix("catalog:").removesuffix("default")
            path = join(copy.place, copy.rules_file)
            number = _catalog_line(project.text(path), catalog, name)
            if not any(e.file == path and e.line == number for e in edits.lines) and not any(path in text for text in edits.by_hand):
                replace(path, number, str(copy.catalogs[catalog].get(name)))
            continue
        path = join(join(copy.place, member), "package.json")
        replace(path, _section_lines(project.text(path)).get((section, name), 0), spec)
    for path, (before, final, moment) in files.items():
        edits.files[path], exact[path] = (before, final.bytes()), moment.bytes()
    return edits, exact


def _catalog_line(text: str, catalog: str, name: str) -> int:
    """Where "catalog:" or one of the named "catalogs:" gives the range of a package."""
    path: list[tuple[int, str]] = []
    wanted = ["catalog", name] if not catalog else ["catalogs", catalog, name]
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r"(\s*)[\"']?([^\s\"'#][^\"':]*)[\"']?\s*:", line)
        if match:
            path = [p for p in path if p[0] < len(match[1])] + [(len(match[1]), match[2])]
            if [p[1] for p in path] == wanted:
                return number
    return 0


def steps(project: Project, trial: dict[str, Any], guide: dict[str, Any]) -> None:
    name, target, place = trial["name"], trial["to"], trial["place"]
    if not NAME.fullmatch(name) or not EXACT.fullmatch(target) or not target[0].isdigit():
        raise CannotChange("The result of this test cannot be used. Test again.")
    guide["packages"] = [{"name": name, "from": trial["from"], "to": target}, *({k: c[k] for k in ("name", "from", "to")} for c in trial["changes"])]
    copy = Packages(project, place, [], Outcome())
    guide["tool"] = copy.manager.title
    tool, kind, asked = "pnpm" if copy.manager.kind == "pnpm" else "yarn", copy.manager.kind, copy.asked(name)
    edits, _ = edits_for(copy, name, target)
    guide["edits"], guide["notes"] = [vars(e) for e in edits.lines], list(edits.by_hand)
    if asked:
        guide["commands"] = [f"{tool} install"]
        guide["notes"].append(f"If you do it yourself, {tool} may take a newer version that fits instead of the one that was tested.")
    elif kind == "yarn1":
        guide["notes"].append(f"Your project does not ask for {name} itself. To do it yourself, remove the part about {name} from yarn.lock, then run the command. Yarn then takes the newest version that fits.")
        guide["commands"] = ["yarn install"]
    else:
        guide["commands"] = [f"pnpm update {quote(name)} --depth Infinity" if kind == "pnpm" else f"yarn up -R {quote(name)}"]
        guide["notes"].append(f"Your project does not ask for {name} itself. If you do it yourself, {tool} takes the newest version that the packages in between accept.")
    have = Locked(kind, project.text(join(place, copy.lock_name))).versions(name)
    if have == {target}:
        guide["done"] = not edits.lines and not edits.by_hand
        if not guide["done"]:
            raise CannotChange("The new version is installed already. Only your project files still have to change.")
        return
    if any(rule_name(key) == name for key in copy.rules) or any(spec.startswith("npm:") for _, _, spec in asked):
        raise CannotChange(f"Your project has a special rule for {name}, so StackBOM cannot install this for you.")
    if edits.by_hand:
        raise CannotChange("One of your project files must be changed by hand, so StackBOM cannot install this for you.")
    if trial["from"] not in have:
        raise CannotChange(f"Your project does not have {name} {trial['from']} any more, so this test is out of date. Scan again, then test again.")
    if kind == "yarn1" and not (project.root / place / "node_modules").is_dir():
        raise CannotChange("The packages of this project are not installed on this computer. Run yarn install once, then try again.")
    Npm.find()
    guide["files"] = [*sorted(edits.files), join(place, copy.lock_name)]
    guide["notes"].append(f"StackBOM uses {copy.manager.title} for this, as your project does.")


class ManagerTool:
    def __init__(self, session: Session, project: Project, trial: dict[str, Any], backup: Path, work: Path):
        self.session, self.project, self.trial, self.work = session, project, trial, work
        self.place, self.name, self.target = trial["place"], trial["name"], trial["to"]
        self.copy = Packages(project, self.place, [], Outcome())
        self.kind, self.folder = self.copy.manager.kind, project.root / self.place
        edits, self.exact = edits_for(self.copy, self.name, self.target)
        self.manifest, self.lock = join(self.place, "package.json"), join(self.place, self.copy.lock_name)
        self.rules = join(self.place, "pnpm-workspace.yaml") if self.kind == "pnpm" else ""
        self.files: dict[str, tuple[bytes, Optional[bytes]]] = dict(edits.files)
        for path in (self.manifest, self.rules):  # changed for a moment, or by pnpm itself
            if path and path not in self.files and project.exists(path):
                self.files[path] = (project._locate(path).read_bytes(),) * 2
        self.files[self.lock] = (project._locate(self.lock).read_bytes(), None)
        npm = Npm.find()
        # The project's real packages can need the user's own settings, for example for a private registry.
        variables = {**os.environ, "CI": "true", "NO_COLOR": "1", "YARN_IGNORE_PATH": "1", "YARN_ENABLE_IMMUTABLE_INSTALLS": "false", "COREPACK_ENABLE_STRICT": "0",
                     "npm_config_manage_package_manager_versions": "false", "pnpm_config_manage_package_manager_versions": "false"}
        self.worker = Worker(session, npm, self.copy.manager, fetch(session, npm, self.copy.manager), self.folder, self.copy.lock_name, work, variables, [])
        (work / "home").mkdir(exist_ok=True)
        self.installed = any((self.folder / name).exists() for name in ("node_modules", ".pnp.cjs", ".pnp.js"))  # otherwise only the files change

    def save(self) -> None:
        pass  # the files are enough: Yarn and pnpm install exactly what the lockfile says

    # -- what `indirect` changes for a moment ------------------------------------------------

    def set_extra(self, name: str, target: Optional[str]) -> None:
        before = self.files[self.manifest][0]
        if target is None:
            write(self.project.root / self.manifest, before)
            return
        manifest = json.loads(before.decode("utf-8-sig"))
        manifest.setdefault("dependencies", {})[name] = target
        write(self.project.root / self.manifest, json.dumps(manifest, indent=2).encode())

    def set_rules(self, rules: dict[str, str]) -> None:
        if self.copy._old_pnpm():
            before = self.files[self.manifest][0]
            manifest = json.loads(before.decode("utf-8-sig"))
            manifest.setdefault("pnpm", {})["overrides"] = {**table(table(manifest.get("pnpm")).get("overrides")), **rules}
            write(self.project.root / self.manifest, json.dumps(manifest, indent=2).encode() if rules else before)
            return
        path, before = self.project.root / self.rules, self.files.get(self.rules, (None, None))[0]
        if rules:
            settings = _settings(before)
            settings["overrides"] = {**self.copy.rules, **rules}
            write(path, json.dumps(settings, indent=2).encode())
        else:
            self._tidy()

    def _tidy(self) -> None:
        """The settings of pnpm, as they were: pnpm may add to them."""
        if self.rules:
            before = self.files.get(self.rules)
            if before:
                write(self.project.root / self.rules, before[1] or before[0])
            else:
                (self.project.root / self.rules).unlink(missing_ok=True)

    # -- the change --------------------------------------------------------------------------

    def _install(self, only_versions: bool) -> str:
        self.worker.session = self.session
        code, text = self.worker.install(scripts=True, only_versions=only_versions and self.kind != "yarn1" or not self.installed)
        if code:
            raise CannotChange(_why(text))
        return text

    def apply(self) -> None:
        before, root = Locked(self.kind, self.files[self.lock][0].decode("utf-8-sig")), self.project.root
        self.worker.session = self.session
        if self.exact:
            for path, data in self.exact.items():
                write(root / path, data)
            self._install(only_versions=True)
            for path, (_, after) in self.files.items():
                if after is not None and path in self.exact:
                    write(root / path, after)
            if self.kind != "pnpm":  # the lockfile knows the version by the range that was asked for
                lock = root / self.lock
                text = lock.read_text("utf-8")
                for spec in {_final(spec, self.target) for _, _, spec in self.copy.asked(self.name) if not spec.startswith("catalog:")} | \
                        {_final(str(c[self.name]), self.target) for c in self.copy.catalogs.values() if self.name in c}:
                    text = move(self.kind, text, self.name, [spec], None, self.target)
                write(lock, text.encode())
        else:
            problem = indirect(self.worker, self, before, self.name, self.trial["from"], self.target)
            if problem:
                raise CannotChange(f"{problem[1][0]}." if problem[1] else _why(problem[0]))
        self._install(only_versions=False)
        self._tidy()
        self._compare(before)

    def _compare(self, before: Locked) -> None:
        old, new = before.by_name(), self._now().by_name()
        come = {(name, version) for name, versions in new.items() for version in versions - old.get(name, set())}
        tested = {(self.name, self.target)} | {(c["name"], c["to"]) for c in self.trial["changes"]}
        tool = self.copy.manager.title
        if missing := tested - come:
            raise CannotChange(f"{tool} did not install {_list(missing)}.")
        if more := come - tested:
            raise CannotChange(f"{tool} also wanted to change packages that were not part of the test ({_list(more)}). Install your packages first, then test again.")
        for path, (_, after) in self.files.items():
            if after is not None and (self.project.root / path).read_bytes() != after:
                raise CannotChange(f"{tool} changed more in {path} than the version.")
        self._check(self.target)

    def _now(self) -> Locked:
        return Locked(self.kind, (self.project.root / self.lock).read_text("utf-8-sig"))

    def _check(self, version: str) -> None:
        """Is it really there? Only for a package that the project asks for itself, because others can be anywhere."""
        for member, _, _ in self.copy.asked(self.name):
            places = [self.folder / m / "node_modules" / self.name / "package.json" for m in dict.fromkeys((member, ""))]
            found = next((p for p in places if p.is_file()), None)
            if found and table(json.loads(found.read_text("utf-8-sig"))).get("version") != version:
                raise CannotChange(f"{self.copy.manager.title} did not leave the right version of {self.name}.")

    def restore(self) -> None:
        def put_back() -> None:
            for path, (before, _) in self.files.items():
                write(self.project.root / path, before)
            if self.rules and self.rules not in self.files:
                (self.project.root / self.rules).unlink(missing_ok=True)
        put_back()
        self._install(only_versions=False)
        put_back()  # it may write them again in its own style
        if self.trial["from"] not in self._now().versions(self.name):
            raise CannotChange(f"{self.name} {self.trial['from']} is not in the lockfile.")
        self._check(self.trial["from"])

    def changed_since(self) -> Optional[str]:
        return None if self.target in self._now().versions(self.name) else f"{self.name} was changed after this update."


def _settings(data: Optional[bytes]) -> dict[str, Any]:
    from stackbom.trial.managers import pnpm_document
    return pnpm_document(data.decode("utf-8-sig")) if data else {}


def _list(found: set[tuple[str, str]]) -> str:
    return ", ".join(f"{name} {version}" for name, version in sorted(found)[:5])


def _why(text: str) -> str:
    text = clean(text)
    if re.search(r"\b(EPERM|EBUSY|EACCES)\b|os error (5|32)\b", text):
        return "A file of the package is in use. Close your app, then try again."
    if "REMOVE_MODULES_DIR" in text:
        return "Your packages were installed in another way, so pnpm wants to install all of them again. Run pnpm install once yourself, then try again."
    return why(text)
