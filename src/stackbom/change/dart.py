"""Flutter and Dart: the project's own pubspec files, changed by us, and its lockfile, changed by pub."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

from stackbom.change import CannotChange, write
from stackbom.change.edits import Edit, Edits, Text
from stackbom.files import Project, join, table, text_or_none
from stackbom.trial import Outcome, Session
from stackbom.trial.dart import EXACT, NAME, Copy, Tools, allows, problem, versions
from stackbom.trial.run import clean, run

OVERRIDES = "pubspec_overrides.yaml"  # pub reads this file next to a pubspec.yaml. Ours is only there for a moment


def new_range(spec: str, target: str) -> str:
    """Written the way the project does it."""
    spec = spec.strip()
    if spec in ("", "any"):
        return spec
    if EXACT.fullmatch(spec):
        return target
    lower = re.search(r"(>=\s*)(\d[^\s<>=^]*)", spec)
    if lower and allows(spec, target):
        return f"{spec[:lower.start(2)]}{target}{spec[lower.end(2):]}"
    return f"^{target}"


def pubspec_edits(copy: Copy, name: str, target: str) -> Edits:
    edits = Edits()
    for folder, section, wanted in copy.asks(name):
        path = join(folder, "pubspec.yaml")
        spec = wanted if isinstance(wanted, str) else text_or_none(table(wanted).get("version")) or ""
        new = new_range(spec, target)
        if new == spec.strip():
            continue
        before = edits.files[path][0] if path in edits.files else copy.project._locate(path).read_bytes()
        file = Text(edits.files[path][1] if path in edits.files else before)
        inside, changed = "", False
        for number, line in enumerate(file.lines):
            if top := re.match(r"([\w]+)\s*:", line):
                inside = top[1]
            match = re.match(rf"(\s+[\"']?{re.escape(name)}[\"']?\s*:\s*)([\"']?){re.escape(spec)}\2(\s*(?:#.*)?)$", line.rstrip("\r\n"))
            if inside == section and match and isinstance(wanted, str):
                text = f"{match[1]}{match[2]}{new}{match[2]}{match[3]}"
                edits.lines.append(Edit(path, number + 1, line.strip(), text.strip()))
                file.lines[number] = text + line[len(line.rstrip("\r\n")):]
                changed = True
                break
        if changed:
            edits.files[path] = (before, file.bytes())
        else:
            edits.by_hand.append(f"{path} asks for {name} {spec}. Change it to {new} by hand.")
    return edits


def steps(project: Project, trial: dict[str, Any], guide: dict[str, Any]) -> None:
    name, target, place = trial["name"], trial["to"], trial["place"]
    if not NAME.fullmatch(name) or not EXACT.fullmatch(target):
        raise CannotChange("The result of this test cannot be used. Test again.")
    guide["packages"] = [{"name": name, "from": trial["from"], "to": target}, *({k: c[k] for k in ("name", "from", "to")} for c in trial["changes"])]
    copy = Copy(project, place, [], Outcome())
    edits, asked = pubspec_edits(copy, name, target), copy.asks(name)
    tool = "flutter" if copy.flutter else "dart"
    guide["tool"] = "pub"
    guide["edits"], guide["notes"] = [vars(e) for e in edits.lines], list(edits.by_hand)
    guide["commands"] = [f"{tool} pub get" if edits.lines or edits.by_hand else f"{tool} pub upgrade {name}"]
    guide["notes"].append("If you do it yourself, pub takes the newest version that fits. That can be newer than the one that was tested.")
    if copy.locked is None:
        raise CannotChange(f"There is no pubspec.lock, so StackBOM cannot tell which versions to go back to. Run {tool} pub get once to make one.")
    have = _locked(project, place)
    if have.get(name) == target:
        guide["done"] = not edits.lines and not edits.by_hand
        if not guide["done"]:
            raise CannotChange("The new version is installed already. Only pubspec.yaml still has to change.")
        return
    if any(section == "dependency_overrides" for _, section, _ in asked) or project.exists(join(place, OVERRIDES)):
        raise CannotChange("This project overrides versions by a rule of its own, so StackBOM cannot install this for you.")
    if edits.by_hand:
        raise CannotChange("One of your project files must be changed by hand, so StackBOM cannot install this for you.")
    if have.get(name) != trial["from"]:
        raise CannotChange(f"Your project does not have {name} {trial['from']} any more, so this test is out of date. Scan again, then test again.")
    Tools.find(copy.flutter)
    guide["files"] = [*sorted(edits.files), join(place, "pubspec.lock")]


def _locked(project: Project, place: str) -> dict[str, str]:
    return versions(project._locate(join(place, "pubspec.lock")))


class PubTool:
    def __init__(self, session: Session, project: Project, trial: dict[str, Any], backup: Path, work: Path):
        self.session, self.project, self.trial, self.work = session, project, trial, work
        self.place, self.name, self.target = trial["place"], trial["name"], trial["to"]
        copy = Copy(project, self.place, [], Outcome())
        if copy.locked is None:
            raise CannotChange("The project's pubspec.lock is not there any more.")
        self.tools, self.folder, self.lock = Tools.find(copy.flutter), project.root / self.place, join(self.place, "pubspec.lock")
        self.files: dict[str, tuple[bytes, Optional[bytes]]] = {**pubspec_edits(copy, self.name, self.target).files, self.lock: (project._locate(self.lock).read_bytes(), None)}
        self.wanted = {self.name: self.target, **{c["name"]: c["to"] for c in trial["changes"]}}

    def _get(self, *arguments: str) -> tuple[int, str]:
        # In the real project with the user's own settings, for example for a private package server.
        command = self.tools.tool("pub", "get", *arguments) if self.tools.flutter else self.tools.pub("get", *arguments)
        code, text = run(self.session, command, self.folder, {**os.environ, **({"FLUTTER_ROOT": str(self.tools.flutter)} if self.tools.flutter else {})}, self.work / "out")
        return code, clean(text)

    def _must(self, *arguments: str) -> None:
        code, text = self._get(*arguments)
        if code:
            raise CannotChange("A file is in use. Close your app and your editor, then try again." if re.search(r"(?i)being used by another process|access is denied|errno = (5|32)\b", text) else problem(text))

    def save(self) -> None:
        pass  # the files are enough: pub keeps every version it has downloaded

    def apply(self) -> None:
        """First exactly the tested versions, then the project's own ranges, which leave a version alone when it fits."""
        before = _locked(self.project, self.place)
        extra = self.folder / OVERRIDES
        if extra.exists():
            raise CannotChange(f"There is a {OVERRIDES} now, with rules of its own.")
        try:
            extra.write_text("# Made by StackBOM for a moment, while it installs an update.\ndependency_overrides:\n" + "".join(f"  {n}: {v}\n" for n, v in self.wanted.items() if NAME.fullmatch(n) and EXACT.fullmatch(v)), "utf-8")
            self._must()
        finally:
            extra.unlink(missing_ok=True)
        for path, (_, after) in self.files.items():
            if after is not None:
                write(self.project.root / path, after)
        self._must()
        now = _locked(self.project, self.place)
        come = {(n, v) for n, v in now.items() if before.get(n) != v}
        tested = set(self.wanted.items())
        if come != tested:
            wrong = ", ".join(f"{n} {v}" for n, v in sorted(come ^ tested)[:5])
            raise CannotChange(f"pub did not install the same versions as in the test ({wrong}).")

    def restore(self) -> None:
        extra = self.folder / OVERRIDES
        if extra.is_file() and extra.read_bytes().startswith(b"# Made by StackBOM"):
            extra.unlink()
        for path, (before, _) in self.files.items():
            write(self.project.root / path, before)
        if self._get("--offline")[0]:  # the old versions are normally still there
            self._must()
        for path, (before, _) in self.files.items():
            write(self.project.root / path, before)
        if _locked(self.project, self.place).get(self.name) != self.trial["from"]:
            raise CannotChange(f"pub did not leave the right version of {self.name}.")

    def changed_since(self) -> Optional[str]:
        now = _locked(self.project, self.place).get(self.name)
        return None if now == self.target else f"{self.name} was changed after this update: {f'you now have {now}' if now else 'it is not used any more'}."
