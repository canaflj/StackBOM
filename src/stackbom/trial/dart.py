"""Flutter and Dart updates, tested with pub itself: a cleaned copy of the pubspec files, in a temporary folder.

pub only works out versions and downloads packages, into the same cache that the user's own projects use. It compares
every file with pub.dev's checksum, and runs nothing of them. Private packages are left out, so their names are not sent.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

import yaml

from stackbom.files import Project, UnreadableFile, items, join, table, text_or_none
from stackbom.lookups import skip_reason
from stackbom.parsers.dart import DartParser
from stackbom.trial import CannotTest, Outcome, Session, Update
from stackbom.trial.run import clean, environment, find, run
from stackbom.versions import DartVersion, parse

NAME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,200}")
EXACT = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
SECTIONS = ("dependencies", "dev_dependencies", "dependency_overrides")
# The rest of a pubspec is only needed to run the project's own tests, such as its fonts and images.
VERSIONS_ONLY = ("name", "version", "environment", "workspace", "resolution", *SECTIONS)
# What Dart's own tools need to find a compiler, for packages with a part in C.
MORE = {name: value for name, value in os.environ.items() if name.upper() in ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA")}
OFFLINE = re.compile(r"(?i)socket|failed host lookup|connection|timed? ?out|could not (?:be )?reach|TLS|handshake|HTTP error 5|Got socket error")


def allows(spec: str, version: str) -> bool:
    """Dart's own rules: ^1.2.3, >=1.0.0 <2.0.0, an exact version, or any."""
    target = parse("dart", version)
    spec = spec.strip()
    if target is None or spec in ("", "any"):
        return True
    parts = re.findall(r"(\^|>=|<=|>|<|)\s*(\d[^\s<>=^]*)", spec)
    if not parts:
        return False
    for sign, text in parts:
        limit = parse("dart", text)
        if limit is None:
            return False
        if sign == "^":
            major, minor, patch = limit.release
            upper = DartVersion(f"{major + 1}.0.0" if major else f"0.{minor + 1}.0")
            if not limit <= target < upper:
                return False
        elif not {">=": target >= limit, "<=": target <= limit, ">": target > limit, "<": target < limit, "": target == limit}[sign]:
            return False
    return True


@dataclass
class Tools:
    """Dart, and Flutter if it is there. Started directly, never through a shell."""
    dart: Path
    flutter: Optional[Path]  # its folder

    @classmethod
    def find(cls, needs_flutter: bool) -> "Tools":
        program = "dart.exe" if sys.platform == "win32" else "dart"
        folders = [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p and os.path.isabs(p)]
        scripts = [(f / ("flutter.bat" if sys.platform == "win32" else "flutter")) for f in folders]
        roots = [s.resolve().parents[1] for s in scripts if s.is_file()]
        flutter = next((r for r in roots if (r / "bin/cache/dart-sdk/bin" / program).is_file() and (r / "bin/cache/flutter_tools.snapshot").is_file()), None)
        if needs_flutter:
            if flutter is None:
                raise CannotTest("Flutter was never started on this computer. Run \"flutter --version\" once, then try again." if roots else
                                 "Flutter is needed for this, and it was not found on this computer. Install it, make sure that \"flutter\" works in a terminal, then restart StackBOM.")
            return cls(flutter / "bin/cache/dart-sdk/bin" / program, flutter)
        dart = find("dart") or (flutter / "bin/cache/dart-sdk/bin" / program if flutter else None)
        if dart is None:
            raise CannotTest("Dart is needed for this, and it was not found on this computer. Install it, make sure that \"dart\" works in a terminal, then restart StackBOM.")
        return cls(dart, None)

    def settings(self) -> dict[str, str]:
        return {**MORE, "PUB_CACHE": str(cache()), "CI": "true", "NO_COLOR": "1", **({"FLUTTER_ROOT": str(self.flutter)} if self.flutter else {})}

    def pub(self, *arguments: str) -> list[str]:
        return [str(self.dart), "--suppress-analytics", "pub", *arguments]

    def tool(self, *arguments: str) -> list[str]:
        assert self.flutter is not None
        return [str(self.dart), f"--packages={self.flutter / 'packages/flutter_tools/.dart_tool/package_config.json'}", str(self.flutter / "bin/cache/flutter_tools.snapshot"),
                "--suppress-analytics", "--no-version-check", *arguments]

    def name(self) -> str:
        try:
            if self.flutter:
                return f"Flutter {json.loads((self.flutter / 'bin/cache/flutter.version.json').read_text('utf-8'))['frameworkVersion']}"
            return f"Dart {(self.dart.resolve().parents[1] / 'version').read_text('utf-8').strip()[:40]}"
        except (OSError, ValueError, KeyError):
            return "Flutter" if self.flutter else "Dart"


def cache() -> Path:
    """Where pub keeps downloaded packages, for all projects of this user."""
    if os.environ.get("PUB_CACHE"):
        return Path(os.environ["PUB_CACHE"])
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "Pub" / "Cache"
    return Path.home() / ".pub-cache"


class Copy:
    """The pubspec files of one folder and of the project's own packages that it uses, without anything private."""

    def __init__(self, project: Project, place: str, exclude: list[str], outcome: Outcome):
        self.project, self.place = project, place
        self.complete = False  # keep the rest of the pubspec files too: only for running the project's own tests
        self.manifests: dict[str, dict[str, Any]] = {}
        parser = DartParser(project)
        try:
            pending = [place]
            while pending:
                folder = pending.pop()
                if folder in self.manifests or "pubspec.yaml" not in project.folders.get(folder, ()):
                    continue
                manifest = project.yaml(join(folder, "pubspec.yaml"))
                self.manifests[folder] = manifest
                paths = [table(w).get("path") for s in SECTIONS for w in table(manifest.get(s)).values()] + items(manifest.get("workspace"))
                pending += [join(folder, p) for p in paths if isinstance(p, str) and (p in items(manifest.get("workspace")) or parser._own(folder, p))]
            self.locked = yaml.safe_load(project.text(join(place, "pubspec.lock"))) if "pubspec.lock" in project.folders[place] else None
        except (UnreadableFile, yaml.YAMLError, RecursionError) as error:
            raise CannotTest("The project's pubspec files could not be read.") from error
        if place not in self.manifests:
            raise CannotTest("No pubspec.yaml was found in that folder. Scan again, then retry.")
        found = list(DartParser(project).parse(place, project.folders[place]).components.values())
        for folder, manifest in self.manifests.items():
            found += parser._declared(folder, manifest)
        self.names_out: set[str] = set()
        for component in found:
            reason = None if component.origin == "sdk" else skip_reason(component, exclude) or (None if NAME.fullmatch(component.name) else "Not a valid package name")
            if reason:
                self.names_out.add(component.name)
                outcome.leave_out(component.name, reason)
        self.flutter = any(table(w).get("sdk") == "flutter" for m in self.manifests.values() for s in SECTIONS for w in table(m.get(s)).values()) or \
            any("flutter" in table(m.get("environment")) for m in self.manifests.values())

    def asks(self, name: str) -> list[tuple[str, str, Any]]:
        """Where the project asks for a package itself: folder, section and what it says."""
        return [(folder, section, table(manifest.get(section))[name]) for folder, manifest in self.manifests.items() for section in SECTIONS if name in table(manifest.get(section))]

    def write(self, root: Path, name: str = "", target: str = "") -> None:
        """JSON is YAML too, so no text has to be put together."""
        direct = self.asks(name)
        for folder, manifest in self.manifests.items():
            clean_one: dict[str, Any] = {key: manifest[key] for key in VERSIONS_ONLY if key in manifest and key not in SECTIONS} | {"publish_to": "none"}
            if self.complete:
                clean_one = {**self._rest(folder), **clean_one}
            for section in SECTIONS:
                clean_one[section] = {n: (w if w != "" else None) for n, w in table(manifest.get(section)).items() if n not in self.names_out}
            for where, section, wanted in direct:
                if where == folder:
                    clean_one[section][name] = {**wanted, "version": target} if isinstance(wanted, dict) else target
            if name and not direct and folder == self.place:
                clean_one["dependencies"][name] = target
            path = root / folder / "pubspec.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(clean_one), "utf-8")
        if self.locked is not None and not name:
            lock = {**table(self.locked), "packages": {n: p for n, p in table(table(self.locked).get("packages")).items() if n not in self.names_out}}
            _limit(lock)
            (root / self.place / "pubspec.lock").write_text(json.dumps(lock, default=str), "utf-8")

    def _rest(self, folder: str) -> dict[str, Any]:
        try:
            data = table(yaml.safe_load(self.project.text(join(folder, "pubspec.yaml"))))
        except (yaml.YAMLError, RecursionError):
            return {}
        _limit(data)
        return json.loads(json.dumps(data, default=str))


def _limit(value: Any) -> None:
    """A small YAML file can stand for an endless amount of text."""
    left, pending = 500_000, [value]
    while pending:
        one = pending.pop()
        left -= 1
        if left < 0:
            raise CannotTest("The project's pubspec files are too large.")
        pending += one.values() if isinstance(one, dict) else one if isinstance(one, list) else ()


def versions(path: Path) -> dict[str, str]:
    """Package and version, from a lockfile that pub wrote."""
    try:
        data = yaml.safe_load(path.read_text("utf-8"))
    except (OSError, yaml.YAMLError):
        raise CannotTest("pub did not write a result.") from None
    return {str(n): str(p.get("version")) for n, p in table(table(data).get("packages")).items() if isinstance(p, dict) and p.get("source") != "sdk"}


def problem(text: str) -> str:
    """pub explains well why versions do not go together. Only that part."""
    lines = [line.strip() for line in text.splitlines() if line.strip() and not re.match(r"Resolving dependencies|Downloading packages|\(This may|You can try|\* Try", line.strip())]
    if "version solving failed" in text:
        end = next(i for i, line in enumerate(lines) if "version solving failed" in line)
        return " ".join(lines[:end + 1])[:900]
    return (lines[-1] if lines else "no reason was given")[:300]


def test(session: Session, project: Project, update: Update, exclude: list[str], outcome: Outcome) -> "Plan":
    name, target = update.name, update.target
    if not NAME.fullmatch(name) or not EXACT.fullmatch(target):
        raise CannotTest("That is not a valid package name or version.")
    if not project.folders[update.place] & {"pubspec.yaml", "pubspec.lock"}:
        raise CannotTest("No pubspec.yaml was found in that folder. Scan again, then retry.")
    copy = Copy(project, update.place, exclude, outcome)
    if name in copy.names_out:
        raise CannotTest(f"{name} does not come from pub.dev, or is on your list of packages never to send, so it cannot be tested.")
    tools = Tools.find(copy.flutter)
    session.progress("Preparing a copy", 0, 0)
    with tempfile.TemporaryDirectory(prefix="stackbom-", ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        (work / "home").mkdir()
        copy.write(work / "project")
        place = work / "project" / update.place

        def get() -> tuple[int, str]:
            code, text = run(session, tools.pub("get", "--no-example"), place, environment(work / "home", **tools.settings()), work / "out")
            text = clean(text)
            if code and "version solving failed" not in text and OFFLINE.search(text):
                raise CannotTest("pub.dev could not be reached. Check your internet connection and try again.")
            return code, text

        # First without the update, so that only what the update changes is reported.
        session.progress("Reading the current versions", 0, 0)
        code, text = get()
        if code:
            raise CannotTest(f"pub could not read this project as it is now: {problem(text)}")
        before = versions(place / "pubspec.lock")
        outcome.compared = len(before)
        copy.write(work / "project", name, target)
        session.progress("Working out the new versions", 0, 0)
        code, text = get()
        if code and re.search(rf"{re.escape(name)} {re.escape(target)} which doesn't match any versions|could not find package {re.escape(name)}\b", text):
            raise CannotTest(f"{name} {target} was not found on pub.dev. Check the version number.")
        if code and "version solving failed" in text:
            outcome.status, outcome.reasons = "blocked", [problem(text)]
            return Plan(copy, tools)
        if code:
            raise CannotTest(f"pub could not work out this update: {problem(text)}")
        after = versions(place / "pubspec.lock")
    if after.get(name) != target:
        raise CannotTest("pub did not use the new version, so there is no result.")
    outcome.status = "fits"
    outcome.changes = [{"name": n, "from": before.get(n), "to": v, "why": ""} for n, v in sorted(after.items()) if n != name and before.get(n) != v]
    outcome.note(f"Checked with {tools.name()}, as installed on this computer.")
    asked = [w if isinstance(w, str) else text_or_none(table(w).get("version")) or "" for _, _, w in copy.asks(name)]
    limits = sorted({spec for spec in asked if not allows(spec, target)})
    if limits:
        outcome.note(f"Your pubspec.yaml asks for {name} {' and '.join(limits)}, so change that as well.")
    if not asked:
        outcome.note(f"Your project does not ask for {name} itself. It comes in through other packages.")
    if copy.locked is None:
        outcome.note("There is no pubspec.lock, so the versions you really have are not known. The test used the newest versions your pubspec.yaml allows.")
    return Plan(copy, tools)


@dataclass
class Plan:
    copy: Copy
    tools: Tools


def results(text: str, root: str) -> Iterator[tuple[str, str, str]]:
    """(name, passed / failed / skipped, message) from the machine-readable report of `flutter test` and `dart test`."""
    files: dict[int, str] = {}
    tests: dict[int, tuple[str, bool]] = {}
    errors: dict[int, str] = {}

    def short(path: str) -> str:
        path = path.replace("\\", "/")
        return path[path.find("/test/") + 1:] if "/test/" in path else path.rpartition("/")[2]
    for line in text.splitlines():
        try:
            event = json.loads(line) if line.startswith('{"') else {}
        except ValueError:
            continue
        kind, number = event.get("type"), event.get("testID")
        if kind == "suite":
            files[event["suite"]["id"]] = short(str(event["suite"].get("path")))
        elif kind == "testStart":
            one = event["test"]
            loading = str(one.get("name")).startswith("loading ")
            file = files.get(one.get("suiteID"), "")
            tests[one["id"]] = (file if loading else f"{file}::{one.get('name')}", loading)
        elif kind == "error" and number in tests:
            errors.setdefault(number, str(event.get("error")))
        elif kind == "testDone" and number in tests:
            name, loading = tests[number]
            failed = event.get("result") != "success"
            if failed or not loading and not event.get("hidden"):
                yield name, "failed" if failed else "skipped" if event.get("skipped") else "passed", errors.get(number, "")
