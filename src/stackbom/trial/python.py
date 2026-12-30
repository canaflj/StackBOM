"""Python updates. The same search as pip's, on the details PyPI publishes about each file; no file is installed or run."""
from __future__ import annotations

import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from email.parser import HeaderParser
from typing import Any, Iterable, Iterator, Mapping, Optional
from urllib.parse import quote

from packaging import tags
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import InvalidSdistFilename, InvalidWheelFilename, canonicalize_name, parse_sdist_filename, parse_wheel_filename
from packaging.version import InvalidVersion, Version
from resolvelib import AbstractProvider, BaseReporter, ResolutionImpossible, Resolver
from resolvelib.resolvers import ResolutionTooDeep

from stackbom.files import Project, UnreadableFile, host_of, items, join, table
from stackbom.lookups import skip_reason
from stackbom.models import Component, Result
from stackbom.parsers.python import PUBLIC_HOSTS, PythonParser, applies, host_environment
from stackbom.trial import KINDS, CannotTest, Outcome, Session, Update

NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,200}[a-z0-9])?")
SYSTEMS = {"win32": "Windows", "darwin": "macOS", "linux": "Linux"}
ANY = SpecifierSet()
GLIBC = 36  # the Python images are Debian 12 or later (3.7 and up), which can use files made for glibc 2.36 and older
Id = tuple[str, str]  # package, and one extra or ""


@dataclass(frozen=True)
class File:
    url: str
    sha256: str
    published: bool  # its details can be read without downloading it


@dataclass(frozen=True)
class Need:
    name: str
    extra: str
    spec: SpecifierSet
    by: str = ""  # "flask 3.0.3", or "" for the project itself

    def __str__(self) -> str:
        return f"{self.by or 'Your project'} needs {self.name}{f' {self.spec}' if str(self.spec) else ''}"


@dataclass(frozen=True)
class Choice:
    name: str
    extra: str
    version: Optional[Version]  # None = not known


@dataclass
class Release:
    wheels: list[tuple[int, File]]  # that fit this computer, best first
    source_only: bool = True
    wrong_python: str = ""  # the versions of Python it does ask for
    withdrawn: bool = False


class Index:
    """What PyPI has. Only names that may be sent are ever asked for."""

    def __init__(self, session: Session, python: tuple[int, ...], linux: Optional[str] = None):
        self.session = session
        self.python = ".".join(map(str, python))
        short = python[:2]
        platforms = linux_platforms(linux) if linux else list(tags.platform_tags())
        order = [*tags.cpython_tags(short, platforms=platforms), *tags.compatible_tags(short, f"cp{short[0]}{short[1]}", platforms)]
        self.order = {tag: place for place, tag in reversed(list(enumerate(order)))}
        self._releases: dict[str, Optional[dict[Version, Release]]] = {}
        self._needs: dict[tuple[str, Version], Optional[list[Requirement]]] = {}

    def releases(self, name: str) -> dict[Version, Release]:
        """Every version. Empty when PyPI does not have the package."""
        if name not in self._releases:
            answer = self.session.get(f"https://pypi.org/simple/{quote(name, safe='')}/", read=lambda r: r.json(),
                                      headers={"Accept": "application/vnd.pypi.simple.v1+json"})
            self._releases[name] = self._read(name, table(answer))
        return self._releases[name] or {}

    def _read(self, name: str, answer: dict[str, Any]) -> dict[Version, Release]:
        found: dict[Version, Release] = {}
        for entry in map(table, items(answer.get("files"))):
            filename, url = str(entry.get("filename", "")), str(entry.get("url", ""))
            sha256 = str(table(entry.get("hashes")).get("sha256", ""))
            try:
                if filename.endswith(".whl"):
                    owner, version, _, file_tags = parse_wheel_filename(filename)
                else:
                    owner, version = parse_sdist_filename(filename)
                    file_tags = None
            except (InvalidWheelFilename, InvalidSdistFilename, InvalidVersion):
                continue
            if owner != name or host_of(url) not in PUBLIC_HOSTS or not url.startswith("https://") or not re.fullmatch(r"[0-9a-f]{64}", sha256):
                continue
            release = found.setdefault(version, Release([]))
            release.withdrawn |= bool(entry.get("yanked"))
            if file_tags is None:
                continue
            release.source_only = False
            places = [self.order[tag] for tag in file_tags if tag in self.order]
            wanted = str(entry.get("requires-python") or "")
            if wanted and not self._python_fits(wanted):
                release.wrong_python = wanted
            elif places:
                release.wheels.append((min(places), File(url, sha256, bool(entry.get("core-metadata") or entry.get("data-dist-info-metadata")))))
        for release in found.values():
            release.wheels.sort(key=lambda wheel: wheel[0])
        return found

    def _python_fits(self, wanted: str) -> bool:
        try:
            return SpecifierSet(wanted).contains(self.python, prereleases=True)
        except InvalidSpecifier:
            return True

    def elsewhere(self, name: str, versions: Iterable[Version] = ()) -> bool:
        """Is it only made for another kind of computer?"""
        releases = self.releases(name)
        found = [releases[v] for v in versions if v in releases] if versions else list(releases.values())
        return bool(found) and not any(r.wheels or r.source_only or r.wrong_python for r in found)

    def file(self, name: str, version: Version) -> Optional[File]:
        release = self.releases(name).get(version)
        return release.wheels[0][1] if release and release.wheels else None

    def needs(self, name: str, version: Version) -> Optional[list[Requirement]]:
        """What this version asks for; None when that cannot be known without running its code."""
        key = (name, version)
        if key not in self._needs:
            file = self.file(name, version)
            self._needs[key] = None if file is None else self._published(name, version, file)
        return self._needs[key]

    def _published(self, name: str, version: Version, file: File) -> Optional[list[Requirement]]:
        cache, key = self.session.lookups.cache, f"needs:{file.sha256}"
        known = cache.cached(key, None)  # a published file never changes
        if known is None:
            texts: Any = None
            if file.published:
                text = self.session.get(f"{file.url}.metadata", read=lambda r: r.text)
                texts = HeaderParser().parsestr(text).get_all("Requires-Dist") or [] if text is not None else None
            if texts is None:
                answer = self.session.get(f"https://pypi.org/pypi/{quote(name, safe='')}/{quote(str(version), safe='')}/json", read=lambda r: r.json())
                if answer is None:
                    return None
                texts = items(table(table(answer).get("info")).get("requires_dist"))
            known = {"needs": [str(text) for text in texts]}
            cache.remember(key, known)
        found = []
        for text in known["needs"]:
            try:
                found.append(Requirement(text))
            except InvalidRequirement:
                continue
        return found


@dataclass
class Plan:
    """What to install, today and after the update."""
    python: tuple[int, int, int]
    before: list[str]
    after: list[str]
    exact: bool            # every package is named, so nothing else is needed
    direct: list[str]      # packages the project asks for itself


class Fitting(AbstractProvider):
    """Tells resolvelib (which pip uses too) what there is to choose from. The versions in use now are always tried first."""

    def __init__(self, session: Session, index: Index, exclude: list[str], environment: dict[str, str], current: dict[str, list[Version]],
                 fixed: dict[str, Optional[Version]], target: tuple[str, Version], outcome: Outcome):
        self.session, self.index, self.exclude, self.environment = session, index, exclude, environment
        self.current, self.fixed, self.target, self.outcome = current, fixed, target, outcome
        self.ignore: set[tuple[str, Version, str]] = set()  # (package, version, need) that already do not fit today

    # -- what a version needs ---------------------------------------------------

    def needs(self, name: str, version: Version, extra: str = "") -> Iterator[Need]:
        for need in self.index.needs(name, version) or []:
            if need.marker and (not applies(need.marker, self.environment, extra) or extra and applies(need.marker, self.environment, "")):
                continue
            if extra and not need.marker:
                continue
            if need.url:
                continue
            by, needed = f"{name} {version}", canonicalize_name(need.name)
            if (name, version, str(need)) in self.ignore:
                continue
            yield Need(needed, "", need.specifier, by)
            for wanted in need.extras:
                yield Need(needed, canonicalize_name(wanted), need.specifier, by)

    def get_dependencies(self, candidate: Choice) -> list[Need]:
        self.session.check()
        name, version = candidate.name, candidate.version
        found = [Need(name, "", SpecifierSet(f"=={version}"), f"{name}[{candidate.extra}]")] if candidate.extra and version else []
        if version is None or name in self.fixed:
            return found
        return found + list(self.needs(name, version, candidate.extra))

    # -- choosing -----------------------------------------------------------------

    def identify(self, requirement_or_candidate: Any) -> Id:
        return requirement_or_candidate.name, requirement_or_candidate.extra

    def get_preference(self, identifier: Id, resolutions: Any, candidates: Any, information: Any, backtrack_causes: Any) -> Any:
        causes = {cause.requirement.name for cause in backtrack_causes} | {cause.parent.name for cause in backtrack_causes if cause.parent}
        return (identifier[0] != self.target[0], identifier[0] not in causes, identifier[0] not in self.current, identifier)

    def is_satisfied_by(self, requirement: Need, candidate: Choice) -> bool:
        return candidate.version is None or requirement.spec.contains(candidate.version, prereleases=True)

    def find_matches(self, identifier: Id, requirements: Mapping[Id, Iterator[Need]], incompatibilities: Mapping[Id, Iterator[Choice]]) -> list[Choice]:
        self.session.check()
        name, extra = identifier
        needs = list(requirements[identifier])
        refused = {choice.version for choice in incompatibilities[identifier]}
        choices = [Choice(name, extra, version) for version in self.versions(name, needs) if version not in refused]
        return [choice for choice in choices if all(self.is_satisfied_by(need, choice) for need in needs)]

    def versions(self, name: str, needs: Iterable[Need] = ()) -> list[Optional[Version]]:
        """Every version that may be chosen, in the order to try them."""
        if name == self.target[0]:
            return [self.target[1]]
        if name in self.fixed:
            return [self.fixed[name]]
        if name not in self.current:
            reason = "Not a valid package name" if not NAME.fullmatch(name) else skip_reason(Component("python", name), self.exclude)
            if reason:
                self.fixed[name] = None
                self.outcome.leave_out(name, reason)
                return [None]
        kept: list[Optional[Version]] = list(self.current.get(name, []))
        others = sorted((v for v, release in self.index.releases(name).items() if release.wheels and not release.withdrawn and v not in kept), reverse=True)
        previews = any(need.spec.prereleases for need in needs)
        finished = [v for v in others if not v.is_prerelease and all(need.spec.contains(v) for need in needs)]
        return kept + ([v for v in others if not v.is_prerelease or previews] if finished or previews else others)


def linux_platforms(machine: str) -> list[str]:
    old = {17: "manylinux2014", 12: "manylinux2010", 5: "manylinux1"}
    found = []
    for minor in range(GLIBC, 4 if machine == "x86_64" else 16, -1):
        found += [f"manylinux_2_{minor}_{machine}", *([f"{old[minor]}_{machine}"] if minor in old else [])]
    return [*found, f"linux_{machine}"]


def test(session: Session, project: Project, update: Update, exclude: list[str], outcome: Outcome, linux: Optional[str] = None) -> Optional[Plan]:
    """`linux`: the processor of the Linux container that the tests will run in, when it is not for this computer itself."""
    name = canonicalize_name(update.name)
    target = _version(update.target)
    if target is None or not NAME.fullmatch(name):
        raise CannotTest("That is not a valid package name or version.")
    found = PythonParser(project).parse(update.place, project.folders[update.place])
    kinds = {i.kind for i in found.inputs}
    if not kinds:
        raise CannotTest("No Python dependency files were found in that folder. Scan again, then retry.")
    whole = bool(kinds & set(KINDS["python"][:4]))  # does it list everything that is installed, with exact versions?

    python = _python(project, update.place, found)
    environment = {**host_environment(), "python_version": "%d.%d" % python[:2], "python_full_version": "%d.%d.%d" % python,
                   "implementation_version": "%d.%d.%d" % python}
    here = environment
    if linux:
        environment = {**here, "os_name": "posix", "sys_platform": "linux", "platform_system": "Linux", "platform_machine": linux}
    index = Index(session, python, linux)
    components, current, fixed = _known(found, exclude, outcome)
    mine = [c for c in components if c.name == name]
    if not mine:
        raise CannotTest(f"{name} is not in the project files in that folder any more. Scan again, then retry.")
    if name in fixed:
        raise CannotTest(f"{name} does not come from the public registry, or is on your list of packages never to send, so it cannot be tested.")
    outcome.note(f"Checked for Python {python[0]}.{python[1]} on {'Linux, in Docker' if linux else SYSTEMS.get(sys.platform, 'this system')}. Another system can need other files.")

    _check_target(index, name, target, python)
    session.each("Reading package details", [n for n in current if n != name], lambda n: _read_details(index, n, current[n]))
    if linux and whole:
        added = _only_there(index, components, current, fixed, environment, here, exclude, outcome)
        if added:
            outcome.note(f"Packages that only Linux needs were added for this test: {_names(added)}.")
    provider = Fitting(session, index, exclude, environment, current, fixed, (name, target), outcome)
    roots = [Need(name, "", ANY)] + [Need(name, extra, ANY) for c in mine for extra in sorted(c.extras)]
    unreadable, elsewhere = [], set()
    for other in sorted(current):
        if other == name:
            continue
        versions = current[other]
        if not any(index.file(other, v) for v in versions):
            releases = index.releases(other)
            if all(v in releases and not releases[v].source_only for v in versions):
                elsewhere.add(other)  # made for another system or Python: a lockfile lists those too
                continue
            unreadable.append(other)
        own = [_own_range(c, versions) for c in components if c.name == other and c.direct]
        spec = own[0] if own else ANY
        roots.append(Need(other, "", spec))
        roots += [Need(other, extra, spec) for c in components if c.name == other for extra in sorted(c.extras)]
    if not whole:
        named = {need.name for need in roots} | elsewhere
        elsewhere |= {c.name for c in components if c.name not in named and c.name not in fixed and index.elsewhere(c.name)}
        named |= elsewhere
        roots += [Need(c.name, extra, _own_range(c, [])) for c in components if c.name not in named and c.name not in fixed for extra in ("", *sorted(c.extras))]
        outcome.note("There is no lockfile or virtual environment, so the versions you really have are not known. "
                     "The test used the versions and ranges in your project files, and the newest versions of everything else.")
    if linux and (windows := sorted(n for n in elsewhere if index.elsewhere(n, current.get(n, ())))):
        outcome.note(f"Packages that are not made for Linux were left out of this test: {_names(windows)}.")
    for other in unreadable:
        outcome.leave_out(other, "No ready-built file, so what it needs could not be read" if index.releases(other) else "Not found on PyPI")
    outcome.compared = len({need.name for need in roots}) - 1

    if whole:
        _already(provider, current, name, outcome)
    session.progress("Comparing versions", 0, 0)
    try:
        chosen = Resolver(provider, _Watch(session)).resolve(roots, max_rounds=100_000).mapping
    except ResolutionImpossible as error:
        outcome.status = "blocked"
        outcome.reasons = _explain(error, name, target)
        return None
    except ResolutionTooDeep:
        raise CannotTest("There are too many possible combinations to compare.") from None

    result = {identifier[0]: choice.version for identifier, choice in chosen.items() if choice.version is not None}
    needs = [need for (n, extra), choice in chosen.items() if choice.version is not None and n not in fixed for need in provider.needs(n, choice.version, extra)]
    pinned = []
    for other, version in sorted(result.items()):
        if other in fixed or other == name:
            continue
        before = current.get(other)
        if before and version in before:
            continue
        why = sorted({str(n) for n in needs if n.name == other and (not before or not any(n.spec.contains(v, prereleases=True) for v in before))})
        if before is None and not whole:
            continue  # it may well be there already
        if before and not why:  # it is the old version that does not accept something else
            why = sorted({str(n) for n in provider.needs(other, before[0]) if result.get(n.name) and not n.spec.contains(result[n.name], prereleases=True)})
        outcome.changes.append({"name": other, "from": str(before[0]) if before else None, "to": str(version), "why": "; ".join(why[:3])})
        if before and any(c.name == other and c.direct for c in components):
            pinned.append(other)
    outcome.status = "moves" if pinned else "fits"
    ranges = sorted({s for c in mine for s in c.specs if c.direct and not _allows(s, target)})
    if ranges:
        outcome.note(f"Your project files ask for {name} {' and '.join(ranges)}, so change that as well.")
    if pinned:
        outcome.note(f"Your project asks for {', '.join(pinned)} itself, so change the version in your project files as well.")
    if index.releases(name)[target].withdrawn:
        outcome.note(f"The authors have withdrawn version {target}. Choose another one if you can.")
    new = [(name, target), *((c["name"], Version(c["to"])) for c in outcome.changes)]
    files = [(n, index.file(n, v)) for n, v in new]
    session.verify([(n, f.url, "sha256", bytes.fromhex(f.sha256)) for n, f in files if f], outcome)
    return _plan(python, whole, index, components, current, fixed, update, dict(new), elsewhere)


def _plan(python: tuple[int, int, int], whole: bool, index: Index, components: list[Component], current: dict[str, list[Version]],
          fixed: dict[str, Optional[Version]], update: Update, new: dict[str, Version], elsewhere: set[str]) -> Plan:
    before: dict[str, str] = {}
    if whole:
        for name, versions in current.items():
            usable = [v for v in versions if index.file(name, v) or getattr(index.releases(name).get(v), "source_only", False)]
            if usable and name != "pip":
                before[name] = f"{name}=={update.current if name == canonicalize_name(update.name) and update.current else usable[0]}"
    else:
        for c in components:
            if c.name not in fixed and c.name not in elsewhere:
                extras = f"[{','.join(sorted(c.extras))}]" if c.extras else ""
                before[c.name] = f"{c.name}{extras}{'==' + c.version if c.version else _own_range(c, [])}"
    after = {**before, **{name: f"{re.split('[=<>!~]', before.get(name, name))[0]}=={version}" for name, version in new.items() if whole or name in before}}
    return Plan(python, sorted(before.values()), sorted(after.values()), whole, sorted({c.name for c in components if c.direct and c.name not in fixed and c.name not in elsewhere}))


def _names(names: list[str]) -> str:
    return ", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else "")


# -- the project as it is now ---------------------------------------------------

def _known(found: Result, exclude: list[str], outcome: Outcome) -> tuple[list[Component], dict[str, list[Version]], dict[str, Optional[Version]]]:
    """The packages, the versions in use, and the packages that must not be looked up."""
    components = [c for c in found.components.values() if c.ecosystem == "python" and c.name]
    fixed: dict[str, Optional[Version]] = {}
    for c in components:
        reason = skip_reason(c, exclude) or (None if NAME.fullmatch(c.name) else "Not a valid package name")
        if reason:
            fixed[c.name] = _version(c.version)
            outcome.leave_out(c.name, reason)
    current: dict[str, list[Version]] = defaultdict(list)
    for c in components:
        version = _version(c.version)
        if version is not None and c.name not in fixed and version not in current[c.name]:
            current[c.name].append(version)
        elif c.version and version is None and c.name not in fixed:
            fixed[c.name] = None
            outcome.leave_out(c.name, "Its version could not be read")
    return components, {n: sorted(v, reverse=True) for n, v in current.items() if v and n not in fixed}, fixed


def _python(project: Project, place: str, found: Result) -> tuple[int, int, int]:
    """The Python the project uses: its virtual environment's, the one it names, or else ours if that is allowed."""
    texts = [(join(i.file, "pyvenv.cfg"), r"(?m)^version(?:_info)?\s*=\s*(\d+)\.(\d+)(?:\.(\d+))?") for i in found.inputs if i.kind == "virtual environment"]
    texts += [(join(folder, ".python-version"), r"(?m)^\s*(?:cpython-?|python-?)?(3)\.(\d+)(?:\.(\d+))?") for folder in dict.fromkeys((place, ""))]
    for path, pattern in texts:
        try:
            match = re.search(pattern, project.head(path, 4000)) if project.exists(path) else None
        except UnreadableFile:
            match = None
        if match:
            return int(match[1]), int(match[2]), int(match[3] or 99)
    own = (sys.version_info[0], sys.version_info[1], sys.version_info[2])
    wanted = None
    try:
        data = project.toml(join(place, "pyproject.toml")) if project.exists(join(place, "pyproject.toml")) else {}
        text = table(data.get("project")).get("requires-python") or table(table(table(data.get("tool")).get("poetry")).get("dependencies")).get("python")
        wanted = _range(str(text)) if text else None
    except UnreadableFile:
        pass
    if wanted is None or wanted.contains("%d.%d.%d" % own, prereleases=True):
        return own
    minors = sorted(range(6, 40), key=lambda minor: abs(minor - own[1]))
    return next(((3, minor, 99) for minor in minors if wanted.contains(f"3.{minor}.99")), own)


def _version(text: Optional[str]) -> Optional[Version]:
    try:
        return Version(text) if text else None
    except InvalidVersion:
        return None


def _range(spec: str) -> Optional[SpecifierSet]:
    """Also understands Poetry's "^1.2" and "~1.2"."""
    parts = []
    for part in filter(None, (p.strip() for p in spec.split(","))):
        short = re.fullmatch(r"([\^~])\s*(\d+(?:\.\d+)*)\S*", part)
        if short:
            numbers = [int(n) for n in short[2].split(".")]
            if short[1] == "~":
                keep = min(2, len(numbers))
            else:  # everything up to the first number that is not 0 stays the same
                keep = next((i for i, n in enumerate(numbers, 1) if n), len(numbers))
            upper = [*numbers[:keep - 1], numbers[keep - 1] + 1]
            parts += [f">={part[1:].strip()}", f"<{'.'.join(map(str, upper))}"]
        else:
            parts.append(f"=={part}" if part[0].isdigit() else part)
    try:
        return SpecifierSet(",".join(parts))
    except InvalidSpecifier:
        return None


def _allows(spec: str, version: Version) -> bool:
    allowed = _range(spec)
    return allowed is None or allowed.contains(version, prereleases=True)


def _own_range(component: Component, versions: list[Version]) -> SpecifierSet:
    """The project's own limits. An exact version is not a limit, only the version in use: it is easily changed."""
    limit = ANY
    for spec in component.specs:
        allowed = _range(spec)
        if allowed is None or versions and (len(allowed) == 1 and next(iter(allowed)).operator in ("==", "===") and "*" not in str(allowed)
                                            or not any(allowed.contains(v, prereleases=True) for v in versions)):
            continue
        limit &= allowed
    return limit


def _only_there(index: Index, components: list[Component], current: dict[str, list[Version]], fixed: dict[str, Optional[Version]], there: dict[str, str],
                here: dict[str, str], exclude: list[str], outcome: Outcome) -> list[str]:
    """Adds what the packages need on Linux but not on this computer, such as uvloop. What is missing here as well stays missing."""
    added: list[str] = []
    waiting = [(name, "") for name in sorted(current)] + [(c.name, extra) for c in components for extra in sorted(c.extras)]
    done = set()
    while waiting:
        step = waiting.pop(0)
        name, extra = step
        if step in done or name not in current:
            continue
        done.add(step)
        for need in index.needs(name, current[name][0]) or []:
            other = canonicalize_name(need.name)
            if need.url or need.marker and not applies(need.marker, there, extra):
                continue
            if other not in current:
                only_there = name in added or need.marker is not None and not applies(need.marker, here, extra)
                if not only_there or other in fixed or not NAME.fullmatch(other):
                    continue
                if reason := skip_reason(Component("python", other), exclude):
                    outcome.leave_out(other, reason)
                    continue
                fitting = [v for v, r in index.releases(other).items() if r.wheels and not r.withdrawn and need.specifier.contains(v)]
                if not fitting:
                    continue
                current[other] = [max(fitting)]
                added.append(other)
                waiting.append((other, ""))
            waiting += [(other, canonicalize_name(wanted)) for wanted in need.extras]
    return sorted(added)


# -- steps ------------------------------------------------------------------------

def _read_details(index: Index, name: str, versions: list[Version]) -> None:
    for version in versions:
        index.needs(name, version)


def _check_target(index: Index, name: str, target: Version, python: tuple[int, ...]) -> None:
    releases = index.releases(name)
    release = releases.get(target)
    if release is None:
        raise CannotTest(f"{name} {target} was not found on PyPI. Check the version number." if releases else f"{name} was not found on PyPI.")
    if release.wheels:
        return
    if release.source_only:
        raise CannotTest(f"{name} {target} is only published as source code. Installing it would run its code, which this test never does.")
    if release.wrong_python:
        raise CannotTest(f"{name} {target} needs Python {release.wrong_python}. This project was tested with Python {python[0]}.{python[1]}.")
    raise CannotTest(f"{name} {target} has no ready-built file for this kind of computer with Python {python[0]}.{python[1]}.")


def _already(provider: Fitting, current: dict[str, list[Version]], target: str, outcome: Outcome) -> None:
    """Problems the project has today are not caused by the update, so they are named once and then left alone."""
    problems = []
    for name, versions in sorted(current.items()):
        if len(versions) != 1:
            continue
        for requirement in provider.index.needs(name, versions[0]) or []:
            needed = canonicalize_name(requirement.name)
            if requirement.marker and not applies(requirement.marker, provider.environment, ""):
                continue
            have = provider.fixed.get(needed) if needed in provider.fixed else None
            known = current.get(needed) or ([have] if have else [])
            if needed in provider.fixed and not known:
                continue
            if not any(requirement.specifier.contains(v, prereleases=True) for v in known):
                provider.ignore.add((name, versions[0], str(requirement)))
                if name != target:
                    problems.append(f"{name} {versions[0]} needs {needed}{f' {requirement.specifier}' if str(requirement.specifier) else ''}"
                                    + (f", you have {known[0]}" if known else ", which is not there"))
    if problems:
        more = f", and {len(problems) - 5} more" if len(problems) > 5 else ""
        outcome.note(f"Not caused by this update, but already the case today: {'; '.join(problems[:5])}{more}.")


def _explain(error: ResolutionImpossible, name: str, target: Version) -> list[str]:
    reasons = {f"You asked to test {name} {target}" if cause.requirement.name == name and not cause.requirement.by else str(cause.requirement)
               for cause in error.causes if not cause.requirement.by.endswith("]")}
    return sorted(reasons, key=lambda r: (r.startswith("You asked"), r))


class _Watch(BaseReporter):
    def __init__(self, session: Session):
        self.session = session

    def starting_round(self, index: int) -> None:
        self.session.check()
