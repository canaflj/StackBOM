"""Python projects: lockfiles, manifests, requirements files and virtual environments.

Exact versions come from one source: uv.lock, else poetry.lock, else Pipfile.lock, else a
virtual environment inside the folder. The project's own files then say which of those
packages it asked for. Anything asked for but not found there is still listed.
"""
from __future__ import annotations

import configparser
import os
import re
import sys
from dataclasses import dataclass, field
from email.parser import HeaderParser
from typing import Any, Callable, Iterable, Optional

from packaging.markers import InvalidMarker, Marker, UndefinedComparison, UndefinedEnvironmentName
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion

from stackbom.files import Project, UnreadableFile, host_of, items, join, scrub, table, text_or_none
from stackbom.models import Component, Key, Result, ScanInput, Source

PUBLIC_HOSTS = {"pypi.org", "pypi.python.org", "files.pythonhosted.org"}
LOCKFILES = ("uv.lock", "poetry.lock", "Pipfile.lock")
NOT_SUPPORTED = ("pdm.lock", "pylock.toml", "environment.yml", "environment.yaml", "conda-lock.yml")
DEV_WORDS = re.compile(r"(^|[-_./])(dev|develop|development|test|tests|testing|lint|docs?|ci|typing)([-_./]|$)", re.I)

Extras = frozenset[str]
# (package, extras asked for)
Wanted = tuple[Key, Extras]


@dataclass
class Declared:
    name: str
    spec: str
    scope: str
    source: Source
    pin: Optional[str] = None
    origin: str = "registry"
    extras: Extras = frozenset()
    from_requirements: bool = False


@dataclass
class Declarations:
    items: list[Declared] = field(default_factory=list)
    private_index: bool = False  # a package may come from somewhere other than PyPI
    project_name: str = ""


@dataclass
class Resolved:
    """Exact versions, plus a way to ask what a package brings in (with one extra, or None)."""
    result: Result
    by_name: dict[str, list[Key]] = field(default_factory=dict)
    children: Callable[[Key, Optional[str]], Iterable[Wanted]] = lambda key, extra: ()
    roots: list[tuple[str, Wanted]] = field(default_factory=list)
    fallback: dict[Key, str] = field(default_factory=dict)
    local: set[str] = field(default_factory=set)
    is_lock: bool = True
    manifest: str = ""  # the file the lockfile was made from

    def add(self, component: Component) -> Key:
        key = self.result.add(component)
        known = self.by_name.setdefault(component.name, [])
        if key not in known:
            known.append(key)
        return key

    def matching(self, name: str, spec: str = "") -> list[Key]:
        keys = self.by_name.get(name, [])
        if len(keys) < 2 or not spec:
            return keys
        try:
            allowed = SpecifierSet(spec, prereleases=True)
            return [key for key in keys if allowed.contains(key[2])] or keys
        except InvalidSpecifier:
            return keys

    def link(self, roots: Iterable[Wanted]) -> None:
        """Follow what each package needs. Extras only count where something asks for them."""
        pending: list[tuple[Key, Optional[str]]] = [(key, None) for key in self.result.components]
        pending += [(key, extra) for key, extras in roots for extra in extras]
        done = set()
        while pending:
            state = pending.pop()
            if state in done:
                continue
            done.add(state)
            for child, extras in self.children(*state):
                if child != state[0]:
                    self.result.edges.add((state[0], child))
                pending += [(child, extra) for extra in extras]


class PythonParser:
    ecosystem = "python"
    label = "Python"

    def __init__(self, project: Project):
        self.project = project
        self.covered: set[str] = set()

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        for name in NOT_SUPPORTED:
            if name in files:
                result.warn(join(folder, name), "This file type is not supported yet, so it was not read.")
        venvs = self.project.venvs.get(folder, [])
        locks = [name for name in LOCKFILES if name in files]

        declared = Declarations()
        if "pyproject.toml" in files:
            self._pyproject(result, declared, folder)
        if "Pipfile" in files:
            self._pipfile(result, declared, folder)
        self._setup_files(result, folder, files)
        for name in sorted(files):
            if _is_requirements(folder, name):
                self._requirements(result, declared, join(folder, name))

        resolved = None
        for name in locks:
            path = join(folder, name)
            if resolved is not None:
                result.warn(path, "Not used, because another lockfile in the same folder was read first.")
                continue
            resolved = self._lockfile(result, declared, folder, name, path)
        for path in venvs:
            if resolved is not None:
                result.warn(path, "Virtual environment not read, because exact versions came from "
                                  + ("the lockfile." if resolved.is_lock else "another one."))
                continue
            resolved = self._venv(result, declared, path)

        if resolved is None:
            if folder in self.covered:  # a workspace member: the lockfile above already has these
                declared.items = [d for d in declared.items if d.from_requirements or d.scope == "build"]
            for item in declared.items:
                result.add(self._component(item, declared))
            return result
        self._combine(resolved, declared)
        result.merge(resolved.result)
        return result

    def _read(self, result: Result, reader: Any, path: str) -> Any:
        try:
            return reader(path)
        except UnreadableFile as error:
            result.warn(path, str(error))
            return None

    # -- putting it together --------------------------------------------------

    def _component(self, item: Declared, declared: Declarations) -> Component:
        origin = "private" if item.origin == "registry" and declared.private_index else item.origin
        confidence = "medium" if item.pin else "low" if item.spec and origin in ("registry", "private") else "unknown"
        return Component("python", item.name, item.pin, direct=True, scope=item.scope, confidence=confidence,
                         origin=origin, specs={item.spec} if item.spec else set(), extras=set(item.extras), sources={item.source})

    def _combine(self, resolved: Resolved, declared: Declarations) -> None:
        result = resolved.result
        roots = list(resolved.roots)
        for item in declared.items:
            keys = resolved.matching(item.name, item.spec)
            if item.pin:
                same = [key for key in keys if _same_version(key[2], item.pin)]
                if keys and not same:
                    where = "the lockfile has" if resolved.is_lock else "installed is"
                    result.warn(item.source.file, f"{item.name} is pinned to {item.pin}, but {where} "
                                                  f"{', '.join(sorted(key[2] for key in keys))}. Both are listed.")
                keys = same
            if not keys:
                if item.name in resolved.local or (item.name == declared.project_name and item.name):
                    continue
                if resolved.is_lock and item.source.file == resolved.manifest and item.scope != "build":
                    result.warn(item.source.file, f"{item.name} is not in the lockfile. The lockfile may be out of date.")
                elif not resolved.is_lock and item.scope == "runtime" and not keys and not item.pin:
                    result.warn(item.source.file, f"{item.name} is not installed.")
                result.add(self._component(item, declared))
                continue
            for key in keys:
                component = result.components[key]
                component.sources.add(item.source)
                component.extras |= item.extras
                if item.spec:
                    component.specs.add(item.spec)
                # An exported requirements.txt lists everything, so it does not make a locked package direct.
                if not (resolved.is_lock and item.from_requirements):
                    roots.append((item.scope, (key, item.extras)))

        resolved.link(wanted for _, wanted in roots)
        by_scope: dict[str, set[Key]] = {}
        for scope, (key, _) in roots:
            by_scope.setdefault(scope, set()).add(key)
        if not roots:
            by_scope["unknown"] = result.without_parent(result.components)
        kept = {key: c.scope for key, c in result.components.items() if c.confidence != "high"}
        result.set_scopes(by_scope, {**resolved.fallback, **kept})

    # -- pyproject.toml, Pipfile, setup files -----------------------------------

    def _pep508(self, text: str, scope: str, source: Source) -> Optional[Declared]:
        try:
            requirement = Requirement(text)
        except InvalidRequirement:
            return None
        spec = scrub(requirement.url) if requirement.url else str(requirement.specifier)
        origin = _url_origin(requirement.url) if requirement.url else "registry"
        return Declared(canonicalize_name(requirement.name), spec, scope, source, _pin(requirement.specifier), origin,
                        frozenset(canonicalize_name(extra) for extra in requirement.extras))

    def _pyproject(self, result: Result, declared: Declarations, folder: str) -> None:
        path = join(folder, "pyproject.toml")
        data = self._read(result, self.project.toml, path)
        if data is None:
            return
        text = self.project.text(path)
        project, tool = table(data.get("project")), table(data.get("tool"))
        poetry, uv = table(tool.get("poetry")), table(tool.get("uv"))
        name = text_or_none(project.get("name")) or text_or_none(poetry.get("name")) or ""
        declared.project_name = canonicalize_name(name)
        before = len(declared.items)

        def add_all(values: Any, scope: str) -> None:
            for value in items(values):
                if not isinstance(value, str):
                    continue
                item = self._pep508(value, scope, Source(path, _line_with(text, value)))
                if item:
                    declared.items.append(item)
                else:
                    result.warn(path, "A dependency entry could not be understood and was skipped.")

        add_all(project.get("dependencies"), "runtime")
        for values in table(project.get("optional-dependencies")).values():
            add_all(values, "optional")
        for values in table(data.get("dependency-groups")).values():
            add_all(values, "dev")
        add_all(uv.get("dev-dependencies"), "dev")
        add_all(table(data.get("build-system")).get("requires"), "build")

        # Poetry has its own way to write these.
        def add_poetry(section: Any, scope: str) -> None:
            for name, value in table(section).items():
                if name.lower() == "python":
                    continue
                for entry in value if isinstance(value, list) else [value]:
                    declared.items.append(_poetry_dependency(name, entry, scope, Source(path, _line_starting(text, name))))

        add_poetry(poetry.get("dependencies"), "runtime")
        add_poetry(poetry.get("dev-dependencies"), "dev")
        for group, settings in table(poetry.get("group")).items():
            add_poetry(table(settings).get("dependencies"), "runtime" if group == "main" else "dev")

        # Where packages come from.
        for source_name, value in table(uv.get("sources")).items():
            for entry in value if isinstance(value, list) else [value]:
                entry = table(entry)
                origin = "git" if "git" in entry else "url" if "url" in entry else "private" if "index" in entry else "path"
                for item in declared.items:
                    if item.name == canonicalize_name(source_name):
                        item.origin = origin
        urls = [table(entry).get("url") for entry in [*items(uv.get("index")), *items(poetry.get("source"))]]
        urls += [uv.get("index-url"), *items(uv.get("extra-index-url"))]
        if any(isinstance(url, str) and host_of(url) not in PUBLIC_HOSTS for url in urls):
            declared.private_index = True

        if "dependencies" in items(project.get("dynamic")):
            result.warn(path, "Dependencies are worked out when the project is built, so this list may be incomplete.")
        if len(declared.items) > before:
            result.inputs.add(ScanInput(path, "python", "pyproject.toml", False))

    def _pipfile(self, result: Result, declared: Declarations, folder: str) -> None:
        path = join(folder, "Pipfile")
        data = self._read(result, self.project.toml, path)
        if data is None:
            return
        text = self.project.text(path)
        for section, values in data.items():
            if section in ("source", "requires", "scripts", "pipenv") or not isinstance(values, dict):
                continue
            for name, value in values.items():
                item = _poetry_dependency(name, value, "runtime" if section == "packages" else "dev",
                                          Source(path, _line_starting(text, name)))
                declared.items.append(item)
        if any(host_of(str(table(s).get("url", ""))) not in PUBLIC_HOSTS for s in items(data.get("source"))):
            declared.private_index = True
        result.inputs.add(ScanInput(path, "python", "Pipfile", False))

    def _setup_files(self, result: Result, folder: str, files: set[str]) -> None:
        if "setup.py" in files:
            path = join(folder, "setup.py")
            text = self._read(result, self.project.text, path) or ""
            if re.search(r"install_requires|setup_requires|extras_require", text):
                result.warn(path, "This file is code, so the dependencies inside it were not read.")
        if "setup.cfg" in files:
            path = join(folder, "setup.cfg")
            config = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                config.read_string(self.project.text(path))
            except (UnreadableFile, configparser.Error):
                result.warn(path, "Could not be read.")
                return
            if config.has_option("options", "install_requires") or config.has_section("options.extras_require"):
                result.warn(path, "Dependencies in this file type are not read yet.")

    # -- requirements files -------------------------------------------------

    def _requirements(self, result: Result, declared: Declarations, path: str) -> None:
        found: list[Declared] = []
        pins: dict[str, str] = {}
        scope = "dev" if DEV_WORDS.search(path.rpartition("/")[2].removesuffix(".txt")) else "runtime"
        self._requirements_file(result, declared, path, scope, found, pins, set(), False)
        for item in found:
            if item.pin is None and item.origin == "registry" and item.name in pins:
                item.pin = pins[item.name]
        declared.items += found
        result.inputs.add(ScanInput(path, "python", "requirements", False))

    def _requirements_file(self, result: Result, declared: Declarations, path: str, scope: str, found: list[Declared],
                           pins: dict[str, str], seen: set[str], constraints: bool) -> None:
        if path in seen:
            return
        seen.add(path)
        if path.startswith("..") or re.match(r"/|[A-Za-z]:", path):
            result.warn(path.rpartition("/")[2], "A requirements file outside the project folder was not read.")
            return
        text = self._read(result, self.project.text, path)
        if text is None:
            return
        not_understood = []
        for number, line in _logical_lines(text):
            option = re.match(r"(-r|--requirement|-c|--constraint)(?:\s*=\s*|\s+|(?=[^\s-]))(.+)", line)
            if option:
                target = option[2].strip().strip("\"'")
                if "://" in target:
                    result.warn(path, "It includes a file from a web address, which was not read.")
                else:
                    self._requirements_file(result, declared, join(path.rpartition("/")[0], target), scope, found, pins,
                                            seen, constraints or option[1] in ("-c", "--constraint"))
                continue
            index = re.match(r"(-i|--index-url|--extra-index-url|-f|--find-links)(?:\s*=\s*|\s+)(\S+)", line)
            if index:
                if host_of(index[2]) not in PUBLIC_HOSTS:
                    declared.private_index = True
                continue
            editable = re.match(r"(?:-e|--editable)(?:\s*=\s*|\s+)(.+)", line)
            if not editable and line.startswith("-"):
                if line.startswith("--no-index"):
                    declared.private_index = True
                continue
            source = Source(path, number)
            value = editable[1].strip() if editable else re.split(r"\s+--?[a-z]", line)[0].strip()
            item = self._pep508(value, scope, source)
            if item is None:
                named = re.search(r"[#&]egg=([A-Za-z0-9._-]+)", value)
                if named:
                    item = Declared(canonicalize_name(named[1]), scrub(value), scope, source, origin=_url_origin(value))
                elif re.match(r"\.{0,2}[/\\]|\.$|file:", value) or editable:
                    if "://" in value and not value.startswith("file:"):
                        not_understood.append(number)
                    continue  # the project's own code
                else:
                    not_understood.append(number)
                    continue
            if constraints:
                if item.pin:
                    pins[item.name] = item.pin
                continue
            item.from_requirements = True
            found.append(item)
        if not_understood:
            numbers = ", ".join(map(str, not_understood[:10])) + (", ..." if len(not_understood) > 10 else "")
            result.warn(path, f"Not understood and skipped: line {numbers}.")

    # -- lockfiles ------------------------------------------------------------

    def _lockfile(self, result: Result, declared: Declarations, folder: str, name: str, path: str) -> Optional[Resolved]:
        manifest = "Pipfile" if name == "Pipfile.lock" else "pyproject.toml"
        resolved = Resolved(Result(), manifest=join(folder, manifest))
        try:
            if name == "uv.lock":
                self._uv(resolved, folder, path)
            elif name == "poetry.lock":
                self._poetry(resolved, path)
            else:
                self._pipfile_lock(resolved, path)
        except UnreadableFile as error:
            result.warn(path, str(error))
            return None
        resolved.result.inputs.add(ScanInput(path, "python", name, name != "Pipfile.lock"))
        return resolved

    def _uv(self, resolved: Resolved, folder: str, path: str) -> None:
        packages = [table(p) for p in items(self.project.toml(path).get("package"))]
        lines = _package_lines(self.project.text(path))
        by_key: dict[Key, dict[str, Any]] = {}
        own = []
        for index, package in enumerate(packages):
            name = canonicalize_name(str(package.get("name", "")))
            source = table(package.get("source"))
            local = next((source[k] for k in ("editable", "virtual", "directory") if isinstance(source.get(k), str)), None)
            if local is not None:
                own.append(package)
                resolved.local.add(name)
                inside = join(folder, local)
                if inside != folder and not inside.startswith(".."):
                    self.covered.add(inside)
                continue
            if "registry" in source:
                origin = "registry" if host_of(str(source["registry"])) in PUBLIC_HOSTS else "private"
            else:
                origin = "git" if "git" in source else "path" if "path" in source else "url"
            version = text_or_none(package.get("version"))
            key = resolved.add(Component("python", name, version, confidence="high" if version else "unknown",
                                         origin=origin, sources={Source(path, _at(lines, index))}))
            by_key[key] = package

        def wanted(entries: Any) -> Iterable[Wanted]:
            for entry in map(table, items(entries)):
                version = text_or_none(entry.get("version"))
                for key in resolved.by_name.get(canonicalize_name(str(entry.get("name", ""))), []):
                    if version is None or key[2] == version:
                        yield key, frozenset(canonicalize_name(str(e)) for e in items(entry.get("extra")))

        def children(key: Key, extra: Optional[str]) -> Iterable[Wanted]:
            package = by_key.get(key, {})
            if extra is None:
                return wanted(package.get("dependencies"))
            optional = {canonicalize_name(k): v for k, v in table(package.get("optional-dependencies")).items()}
            return wanted(optional.get(extra))

        resolved.children = children
        for package in own:
            for scope, groups in (("runtime", [package.get("dependencies")]),
                                  ("optional", table(package.get("optional-dependencies")).values()),
                                  ("dev", table(package.get("dev-dependencies")).values())):
                resolved.roots += [(scope, want) for group in groups for want in wanted(group)]

    def _poetry(self, resolved: Resolved, path: str) -> None:
        packages = [table(p) for p in items(self.project.toml(path).get("package"))]
        lines = _package_lines(self.project.text(path))
        by_key: dict[Key, dict[str, Any]] = {}
        for index, package in enumerate(packages):
            source = table(package.get("source"))
            kind = source.get("type")
            url = str(source.get("url", ""))
            if kind in ("git", "url"):
                origin = str(kind)
            elif kind in ("file", "directory"):
                origin = "path"
            else:
                origin = "registry" if not url or host_of(url) in PUBLIC_HOSTS else "private"
            version = text_or_none(package.get("version"))
            key = resolved.add(Component("python", canonicalize_name(str(package.get("name", ""))), version,
                                         confidence="high" if version else "unknown", origin=origin,
                                         sources={Source(path, _at(lines, index))}))
            by_key[key] = package
            groups = items(package.get("groups")) or [package.get("category")]
            is_main = "main" in groups
            resolved.fallback[key] = ("optional" if package.get("optional") else "runtime") if is_main else (
                "dev" if any(groups) else "unknown")

        def children(key: Key, extra: Optional[str]) -> Iterable[Wanted]:
            package = by_key.get(key, {})
            in_extra: set[str] = set()
            if extra is not None:
                extras = {canonicalize_name(k): v for k, v in table(package.get("extras")).items()}
                in_extra = {canonicalize_name(re.split(r"[\s\[(<>=!~;]", str(v))[0]) for v in items(extras.get(extra))}
            for name, value in table(package.get("dependencies")).items():
                name = canonicalize_name(name)
                for entry in value if isinstance(value, list) else [value]:
                    details = table(entry)
                    if (name in in_extra) if extra is not None else not details.get("optional"):
                        spec = str(details.get("version", "")) if details else str(entry)
                        for child in resolved.matching(name, "" if spec == "*" else spec):
                            yield child, frozenset(canonicalize_name(str(e)) for e in items(details.get("extras")))

        resolved.children = children

    def _pipfile_lock(self, resolved: Resolved, path: str) -> None:
        data = self.project.json(path)
        text = self.project.text(path)
        meta = items(table(data.get("_meta")).get("sources"))
        public = {table(s).get("name") for s in meta if host_of(str(table(s).get("url", ""))) in PUBLIC_HOSTS}
        only_public = len(public) == len(meta)
        for section, values in data.items():
            if section == "_meta":
                continue
            for name, entry in table(values).items():
                entry = table(entry)
                version = text_or_none(entry.get("version"))
                version = version.lstrip("=") if version else None
                if "git" in entry:
                    origin = "git"
                elif "path" in entry or "file" in entry:
                    origin = "path" if "path" in entry else "url"
                else:
                    origin = "registry" if only_public or entry.get("index") in public else "private"
                if origin == "path" and entry.get("editable") and not version:
                    continue  # the project itself
                key = resolved.add(Component("python", canonicalize_name(name), version,
                                             confidence="high" if version else "unknown", origin=origin,
                                             sources={Source(path, _line_with(text, name))}))
                scope = "runtime" if section == "default" else "dev"
                if resolved.fallback.get(key) != "runtime":
                    resolved.fallback[key] = scope

    # -- virtual environments -------------------------------------------------

    def _venv(self, result: Result, declared: Declarations, path: str) -> Optional[Resolved]:
        folders = [join(path, "Lib/site-packages")]
        folders += [join(path, f"lib/{name}/site-packages") for name in self.project.list(join(path, "lib"))
                    if name.startswith("python")]
        environment = host_environment()
        config = self._read(result, self.project.text, join(path, "pyvenv.cfg")) or ""
        version = re.search(r"(?m)^version(?:_info)?\s*=\s*(\d+)\.(\d+)(?:\.(\d+))?", config)
        if version:
            environment["python_version"] = f"{version[1]}.{version[2]}"
            environment["python_full_version"] = f"{version[1]}.{version[2]}.{version[3] or 0}"
        for name in ("pip.ini", "pip.conf"):
            if self.project.exists(join(path, name)):
                text = self._read(result, self.project.text, join(path, name)) or ""
                urls = re.findall(r"(?m)^\s*(?:extra-)?index-url\s*=\s*(\S+)", text)
                declared.private_index |= any(host_of(url) not in PUBLIC_HOSTS for url in urls)

        resolved = Resolved(Result(), is_lock=False)
        requires: dict[Key, list[Requirement]] = {}
        own: list[list[Requirement]] = []
        damaged = 0
        for folder in dict.fromkeys(folders):
            for entry in self.project.list(folder):
                if not entry.endswith((".dist-info", ".egg-info")):
                    continue
                info = join(folder, entry)
                metadata = next((p for p in (join(info, "METADATA"), join(info, "PKG-INFO"), info)
                                 if self.project.exists(p)), None)
                if metadata is None:
                    damaged += 1
                    continue
                try:
                    headers = HeaderParser().parsestr(self.project.text(metadata))
                except UnreadableFile:
                    damaged += 1
                    continue
                if not headers["Name"] or not headers["Version"]:
                    damaged += 1
                    continue
                needs = []
                for value in headers.get_all("Requires-Dist") or []:
                    try:
                        needs.append(Requirement(value))
                    except InvalidRequirement:
                        continue
                name = canonicalize_name(str(headers["Name"]))
                direct_url: dict[str, Any] = {}
                if self.project.exists(join(info, "direct_url.json")):
                    direct_url = self._read(result, self.project.json, join(info, "direct_url.json")) or {}
                if name == declared.project_name or table(direct_url.get("dir_info")).get("editable"):
                    resolved.local.add(name)
                    own.append(needs)
                    continue
                origin = ("git" if "vcs_info" in direct_url else "path" if "dir_info" in direct_url
                          else "url" if direct_url else "private" if declared.private_index else "registry")
                key = resolved.add(Component("python", name, str(headers["Version"]).strip(), confidence="high",
                                             origin=origin, licence=_licence(headers), sources={Source(metadata)}))
                requires[key] = needs

        if damaged:
            result.warn(path, f"{damaged} installed package(s) had no readable details, so they are missing from the list.")
        if not requires:
            result.warn(path, "No installed packages were found in this virtual environment.")
            return None

        def wanted(needs: list[Requirement], extra: Optional[str]) -> Iterable[Wanted]:
            for need in needs:
                if need.marker:
                    # With an extra, only what that extra adds.
                    if not applies(need.marker, environment, extra or "") or (
                            extra and applies(need.marker, environment, "")):
                        continue
                elif extra:
                    continue
                for key in resolved.by_name.get(canonicalize_name(need.name), []):
                    yield key, frozenset(canonicalize_name(e) for e in need.extras)

        resolved.children = lambda key, extra: wanted(requires.get(key, []), extra)
        # A new environment comes with these; nobody asked for them.
        resolved.fallback = {key: "build" for name in ("pip", "setuptools", "wheel") for key in resolved.by_name.get(name, [])}
        for needs in own:
            resolved.roots += [("runtime", want) for want in wanted(needs, None)]
        resolved.result.inputs.add(ScanInput(path, "python", "virtual environment", True))
        return resolved


# -- helpers ------------------------------------------------------------------

def host_environment() -> dict[str, str]:
    """Values for conditions such as `sys_platform == "win32"`.

    packaging works these out itself in Marker.evaluate(), but on Windows that can start a program to
    find the system version, and a scan must only read files. evaluate_prepared() does not.
    """
    system = {"win32": "Windows", "darwin": "Darwin", "linux": "Linux"}.get(sys.platform, "")
    machine = os.environ.get("PROCESSOR_ARCHITECTURE", "") if sys.platform == "win32" else os.uname().machine
    version = "%d.%d.%d" % sys.version_info[:3]
    return {"os_name": os.name, "sys_platform": sys.platform, "platform_system": system, "platform_machine": machine,
            "platform_release": "", "platform_version": "", "implementation_name": sys.implementation.name,
            "implementation_version": version, "platform_python_implementation": "CPython",
            "python_version": "%d.%d" % sys.version_info[:2], "python_full_version": version}


def applies(marker: Marker, environment: dict[str, str], extra: str) -> bool:
    try:
        return marker.evaluate_prepared({**environment, "extra": extra})
    except (InvalidMarker, InvalidVersion, UndefinedComparison, UndefinedEnvironmentName):
        return True  # cannot tell, so keep the link: only installed packages are linked anyway


def _is_requirements(folder: str, name: str) -> bool:
    if not name.lower().endswith(".txt"):
        return False
    return "requirements" in name.lower() or folder.rpartition("/")[2].lower() == "requirements"


def _logical_lines(text: str) -> Iterable[tuple[int, str]]:
    """Lines without comments, with "\\" continuations joined; numbered by where each starts."""
    buffer, start = "", 0
    for number, raw in enumerate(text.splitlines(), 1):
        line = re.sub(r"(^|\s)#.*$", "", raw).rstrip()
        start = start or number
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        buffer += line
        if buffer.strip():
            yield start, buffer.strip()
        buffer, start = "", 0
    if buffer.strip():
        yield start, buffer.strip()


def _pin(specifier: SpecifierSet) -> Optional[str]:
    parts = list(specifier)
    if len(parts) == 1 and parts[0].operator in ("==", "===") and not parts[0].version.endswith(".*"):
        return parts[0].version
    return None


def _same_version(a: str, b: str) -> bool:
    try:
        return SpecifierSet(f"=={b}", prereleases=True).contains(a)
    except InvalidSpecifier:
        return a == b


def _url_origin(url: str) -> str:
    if re.match(r"(git|hg|svn|bzr)\+", url):
        return "git"
    return "path" if url.startswith("file:") or "://" not in url else "url"


def _poetry_dependency(name: str, value: Any, scope: str, source: Source) -> Declared:
    """Poetry and Pipfile entries: "^1.2", "1.2.3" (exact), or a table."""
    details = table(value)
    spec = str(details.get("version", "")) if details else str(value)
    origin = "registry"
    if "git" in details:
        origin, spec = "git", scrub(str(details["git"]))
    elif "path" in details:
        origin, spec = "path", ""
    elif "url" in details or "file" in details:
        origin, spec = "url", scrub(str(details.get("url", details.get("file"))))
    elif "source" in details or "index" in details:
        origin = "private" if str(details.get("source", details.get("index"))).lower() != "pypi" else "registry"
    pin = re.fullmatch(r"(?:={2,3})?\s*(\d[\w.+!-]*)", spec.strip()) if origin in ("registry", "private") else None
    if details.get("optional") and scope == "runtime":
        scope = "optional"
    return Declared(canonicalize_name(name), "" if spec == "*" else spec, scope, source, pin[1] if pin else None, origin,
                    frozenset(canonicalize_name(str(extra)) for extra in items(details.get("extras"))))


def _licence(headers: Any) -> Optional[str]:
    """A short licence name. Some packages paste the whole licence text; that is ignored."""
    if headers["License-Expression"]:
        return str(headers["License-Expression"]).strip()
    names = [c.rpartition(" :: ")[2] for c in headers.get_all("Classifier") or [] if c.startswith("License :: ")]
    names = [n for n in names if n != "OSI Approved"]
    if names:
        return " / ".join(names)
    value = str(headers["License"] or "").strip()
    return value if value and len(value) <= 60 and "\n" not in value and value.upper() != "UNKNOWN" else None


def _package_lines(text: str) -> list[int]:
    return [number for number, line in enumerate(text.splitlines(), 1) if line.strip() == "[[package]]"]


def _at(lines: list[int], index: int) -> int:
    return lines[index] if index < len(lines) else 0


def _line_with(text: str, value: str) -> int:
    quoted = (f'"{value}"', f"'{value}'")
    return next((n for n, line in enumerate(text.splitlines(), 1) if any(q in line for q in quoted)), 0)


def _line_starting(text: str, name: str) -> int:
    pattern = re.compile(rf"\s*[\"']?{re.escape(name)}[\"']?\s*=")
    return next((n for n, line in enumerate(text.splitlines(), 1) if pattern.match(line)), 0)
