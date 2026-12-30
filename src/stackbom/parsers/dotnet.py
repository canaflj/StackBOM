""".NET projects: packages.lock.json, obj/project.assets.json, project files, Directory.*.props and packages.config."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ElementTree
from fnmatch import fnmatch
from typing import Any, Optional

from stackbom.files import DOTNET_PROJECTS, host_of, join, table, text_or_none
from stackbom.models import Component, Key, Result, ScanInput, Source
from stackbom.parsers.base import Reader, line_of

EXACT = re.compile(r"\d+(?:\.\d+){0,3}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
# When a private source is in use too, and nothing says which package comes from where, only these are sure to be public.
WELL_KNOWN = ("microsoft.", "system.", "runtime.", "netstandard.", "newtonsoft.", "xunit", "nunit", "mstest.", "serilog", "automapper", "fluentvalidation",
              "fluentassertions", "moq", "castle.", "dapper", "polly", "nlog", "log4net", "swashbuckle.", "mediatr", "npgsql", "mysqlconnector", "mongodb.",
              "stackexchange.", "awssdk.", "azure.", "google.", "grpc.", "autofac", "coverlet.", "bogus", "humanizer", "hangfire", "masstransit", "rabbitmq.",
              "restsharp", "sixlabors.", "opentelemetry", "identitymodel", "jetbrains.", "stylecop.", "sonaranalyzer.", "entityframework", "jquery", "bootstrap")


class DotnetParser(Reader):
    ecosystem = "nuget"
    label = ".NET"

    def __init__(self, project: Any):
        super().__init__(project)
        self.names: dict[str, str] = {}  # NuGet ignores capitals, so every package keeps the first spelling

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        projects = sorted(f for f in files if f.lower().endswith(DOTNET_PROJECTS))
        for name in projects:
            one = Result()
            self._project(one, folder, name, len(projects) == 1)
            result.merge(one)
        if old := self.file_like(folder, "packages.config"):
            self._packages_config(result, folder, old)
        if folder.rpartition("/")[2] == ".config" and "dotnet-tools.json" in files:
            self._tools(result, folder)
        return result

    # -- one project ------------------------------------------------------------

    def _project(self, result: Result, folder: str, name: str, alone: bool) -> None:
        path = join(folder, name)
        root = self.read(result, self.project.xml, path)
        if root is None:
            return
        declared = self._declared(result, folder, path, root)
        is_test = any(c.name.lower() == "microsoft.net.test.sdk" for c, _ in declared) or any(
            (e.text or "").strip().lower() == "true" for e in root.iter() if _local(e) == "istestproject")
        if is_test:
            for component, _ in declared:
                component.scope = "dev"
        sources = self._sources(folder)
        usual = "dev" if is_test else "runtime"
        keys = self._lockfile(result, folder, name, alone, usual, sources) or self._restored(result, folder, name, usual, sources)
        if keys is None:
            for component, _ in declared:
                component.origin = _origin(sources, component.name)
                result.add(component)
            if declared:
                result.inputs.add(ScanInput(path, "nuget", "Project file", False))
                result.warn(path, "No packages.lock.json, and the project was not built here, so only the packages named in the project files are listed. "
                                  "The ones they bring in are missing. Run \"dotnet restore\", then scan again.")
            return
        for component, _ in declared:
            for key in keys.get(component.name.lower(), ()):
                found = result.components.get(key)
                if found:
                    found.sources |= component.sources
        missing = [c for c, _ in declared if c.name.lower() not in keys]
        for component in missing:
            component.origin = _origin(sources, component.name)
            result.add(component)
        if missing:
            result.warn(path, "Asks for packages that are not in the last restored list, so that list is out of date. Run \"dotnet restore\", then scan again.")

    def _declared(self, result: Result, folder: str, path: str, root: ElementTree.Element) -> list[tuple[Component, bool]]:
        """The packages the project asks for, also through files that apply to every project below them."""
        shared: list[tuple[str, ElementTree.Element]] = []
        for wanted in ("Directory.Build.props", "Directory.Build.targets", "Directory.Packages.props"):
            for place in self.above(folder):  # only the nearest one counts
                if found := self.file_like(place, wanted):
                    element = self.read(result, self.project.xml, join(place, found))
                    if element is not None:
                        shared.append((join(place, found), element))
                    break
        values: dict[str, str] = {}
        central: dict[str, str] = {}
        everything = [*shared, (path, root)]
        for _, element in everything:
            for group in element.iter():
                if _local(group) == "propertygroup":
                    values |= {_local(p): (p.text or "").strip() for p in group}
        for _, element in everything:
            for one in element.iter():
                if _local(one) == "packageversion" and (name := _attribute(one, "include") or _attribute(one, "update")):
                    central[name.lower()] = _fill(_attribute(one, "version") or _child(one, "version"), values)
        found: dict[tuple[str, str], tuple[Component, bool]] = {}
        updates: dict[str, tuple[str, bool]] = {}
        for file, element in everything:
            text = self.project.text(file)
            for one in element.iter():
                kind = _local(one)
                if kind not in ("packagereference", "globalpackagereference"):
                    continue
                version = _fill(_attribute(one, "versionoverride") or _attribute(one, "version") or _child(one, "versionoverride") or _child(one, "version"), values)
                private = "all" in (_attribute(one, "privateassets") or _child(one, "privateassets")).lower() or kind == "globalpackagereference"
                for name in (_attribute(one, "update") or "").split(";"):
                    if name.strip():
                        updates[name.strip().lower()] = (version, private)
                for name in _fill(_attribute(one, "include"), values).split(";"):
                    name = name.strip()
                    if not name or not re.fullmatch(r"\w[\w.-]*", name):
                        continue
                    wanted_version = version or central.get(name.lower(), "")
                    position = re.search(rf"(?i)[\"']{re.escape(name)}[\"']", text)
                    component = self._component(name, wanted_version, "dev" if private else "runtime", Source(file, line_of(text, position.start()) if position else 0))
                    found.setdefault((name.lower(), wanted_version), (component, private))
        for (name, _), (component, private) in list(found.items()):
            version, more = updates.get(name, ("", False))
            if version and not component.version and not component.specs:
                component.version, component.confidence, component.specs = _wanted(version)
            if more:
                component.scope = "dev"
        return list(found.values())

    def _component(self, name: str, version: str, scope: str, source: Source) -> Component:
        exact, confidence, specs = _wanted(version)
        return Component("nuget", self._spelled(name), exact, True, scope, confidence, specs=specs, sources={source})

    def _spelled(self, name: str) -> str:
        return self.names.setdefault(name.lower(), name)

    # -- packages.lock.json -------------------------------------------------------

    def _lockfile(self, result: Result, folder: str, name: str, alone: bool, usual: str, sources: "Sources") -> Optional[dict[str, set[Key]]]:
        file = self.file_like(folder, f"packages.{name.rpartition('.')[0]}.lock.json") or (self.file_like(folder, "packages.lock.json") if alone else None)
        lock = self.read(result, self.project.json, join(folder, file)) if file else None
        if lock is None or not file:
            return None
        path = join(folder, file)
        lines: dict[str, int] = {}
        for number, line in enumerate(self.project.text(path).splitlines(), 1):
            if match := re.match(r"\s*\"([\w.-]+)\":\s*\{", line):
                lines.setdefault(match[1].lower(), number)
        rows = []
        for packages in table(lock.get("dependencies")).values():
            rows.append([(n, text_or_none(table(p).get("resolved")), str(table(p).get("type")).lower(), list(table(table(p).get("dependencies"))))
                         for n, p in table(packages).items()])
        return self._add_all(result, path, "packages.lock.json", rows, usual, sources, lines)

    # -- obj/project.assets.json ----------------------------------------------------

    def _restored(self, result: Result, folder: str, name: str, usual: str, sources: "Sources") -> Optional[dict[str, set[Key]]]:
        """What "dotnet restore" or a build worked out on this computer."""
        path = join(folder, "obj/project.assets.json")
        assets = self.read(result, self.project.json, path) if self.project.exists(path) else None
        about = table(table(assets or {}).get("project"))
        made_for = text_or_none(table(about.get("restore")).get("projectPath")) or ""
        if not assets or made_for and re.split(r"[/\\]", made_for)[-1].lower() != name.lower():
            return None
        sources = sources.with_addresses(table(table(about.get("restore")).get("sources")))
        wanted: dict[str, str] = {}
        for framework in table(about.get("frameworks")).values():
            for package, how in table(table(framework).get("dependencies")).items():
                if table(how).get("target", "Package") == "Package":
                    wanted[package.lower()] = "dev" if str(table(how).get("suppressParent")).lower() == "all" else ""
        rows = []
        for packages in table(assets.get("targets")).values():
            row = []
            for full, package in table(packages).items():
                package_name, _, version = full.partition("/")
                kind = "project" if table(package).get("type") == "project" else "direct" if package_name.lower() in wanted else "transitive"
                row.append((package_name, version or None, kind, list(table(table(package).get("dependencies")))))
            rows.append(row)
        return self._add_all(result, path, "project.assets.json", rows, usual, sources, {}, {n for n, scope in wanted.items() if scope == "dev"})

    def _add_all(self, result: Result, path: str, kind: str, rows: list[list[tuple[str, Optional[str], str, list[str]]]], usual: str, sources: "Sources",
                 lines: dict[str, int], tools: set[str] = frozenset()) -> dict[str, set[Key]]:  # type: ignore[assignment]
        """Every package of every framework the project is built for, with what needs what."""
        all_keys: dict[str, set[Key]] = {}
        roots: dict[str, set[Key]] = {"runtime": set(), "dev": set()}
        own: set[Key] = set()
        for row in rows:
            keys: dict[str, Key] = {}
            for name, version, how, _ in row:
                key = result.add(Component("nuget", self._spelled(name), version, confidence="high" if version else "unknown",
                                           origin="path" if how == "project" else _origin(sources, name), sources={Source(path, lines.get(name.lower(), 0))}))
                keys[name.lower()] = key
                all_keys.setdefault(name.lower(), set()).add(key)
                if how == "project":
                    own.add(key)
                elif how == "direct":
                    roots["dev" if name.lower() in tools else usual].add(key)
            for name, _, _, needs in row:
                result.edges |= {(keys[name.lower()], keys[n.lower()]) for n in needs if n.lower() in keys and n.lower() != name.lower()}
        roots[usual] |= {child for parent, child in result.edges if parent in own and child not in own}
        result.set_scopes(roots, {key: usual for keys in all_keys.values() for key in keys})
        direct = set().union(*roots.values())
        result.drop_own(own)
        for key, component in result.components.items():  # what another part of the project uses is direct there, not here
            component.direct = key in direct
        result.inputs.add(ScanInput(path, "nuget", kind, True))
        return all_keys

    # -- older projects and tools -----------------------------------------------------

    def _packages_config(self, result: Result, folder: str, name: str) -> None:
        path = join(folder, name)
        root = self.read(result, self.project.xml, path)
        if root is None:
            return
        text, sources = self.project.text(path), self._sources(folder)
        for one in root.iter():
            package, version = _attribute(one, "id"), _attribute(one, "version")
            if _local(one) != "package" or not package:
                continue
            position = re.search(rf"(?i)[\"']{re.escape(package)}[\"']", text)
            exact = EXACT.fullmatch(version)
            result.add(Component("nuget", self._spelled(package), version if exact else None, True, "dev" if _attribute(one, "developmentdependency").lower() == "true" else "runtime",
                                 "high" if exact else "unknown", origin=_origin(sources, package), specs=set() if exact or not version else {version},
                                 sources={Source(path, line_of(text, position.start()) if position else 0)}))
        result.inputs.add(ScanInput(path, "nuget", "packages.config", False))

    def _tools(self, result: Result, folder: str) -> None:
        path = join(folder, "dotnet-tools.json")
        data = self.read(result, self.project.json, path) or {}
        for name, tool in table(data.get("tools")).items():
            version = text_or_none(table(tool).get("version")) or ""
            result.add(self._component(name, version, "dev", Source(path)))
        if data.get("tools"):
            result.inputs.add(ScanInput(path, "nuget", "dotnet-tools.json", False))

    # -- where packages come from -------------------------------------------------------

    def _sources(self, folder: str) -> "Sources":
        """From every nuget.config that applies. Addresses are only compared, never kept."""
        places: dict[str, bool] = {}
        patterns: list[tuple[str, str]] = []
        for place in reversed(self.above(folder)):
            name = self.file_like(place, "nuget.config")
            root = self.quietly(self.project.xml, join(place, name)) if name else None
            if root is None:
                continue
            for section in root:
                if _local(section) == "packagesources":
                    for one in section:
                        if _local(one) == "clear":
                            places = {}
                        elif _local(one) == "add":
                            places[_attribute(one, "key").lower()] = _is_public(_attribute(one, "value"))
                elif _local(section) == "disabledpackagesources":
                    for one in section:
                        places.pop(_attribute(one, "key").lower(), None)
                elif _local(section) == "packagesourcemapping":
                    for source in section:
                        if _local(source) == "clear":
                            patterns = []
                        patterns += [(_attribute(p, "pattern").lower(), _attribute(source, "key").lower()) for p in source if _local(p) == "package"]
        return Sources(places, patterns)


class Sources:
    def __init__(self, places: dict[str, bool], patterns: list[tuple[str, str]]):
        self.places, self.patterns = places, patterns
        self.private = not all(places.values())

    def with_addresses(self, addresses: dict[str, Any]) -> "Sources":
        """The restored list also names sources from settings elsewhere on this computer."""
        found = Sources(self.places, self.patterns)
        found.private = self.private or any(not _is_public(a) for a in addresses if a.lower().startswith(("http://", "https://")))
        return found


def _origin(sources: Sources, name: str) -> str:
    name = name.lower()
    fitting = [(p, s) for p, s in sources.patterns if fnmatch(name, p)]
    if fitting:
        best = max(len(p) for p, _ in fitting)
        kinds = {sources.places.get(s, s in ("nuget.org", "nuget")) for p, s in fitting if len(p) == best}
        if len(kinds) == 1:
            return "registry" if kinds == {True} else "private"
    return "private" if sources.private and not name.startswith(WELL_KNOWN) else "registry"


def _is_public(address: str) -> bool:
    host = host_of(address)
    return host == "nuget.org" or host.endswith(".nuget.org")


def _wanted(version: str) -> tuple[Optional[str], str, set[str]]:
    """(exact version, how sure, what was asked for). 1.2.3 means "at least", and NuGet then takes exactly that one if it exists."""
    version = version.strip()
    exact = EXACT.fullmatch(version.strip("[]")) if not version.startswith("(") and "," not in version else None
    if exact:
        return exact[0], "medium", set()
    return None, "low" if version and "$(" not in version else "unknown", {version} if version else set()


def _fill(text: str, values: dict[str, str]) -> str:
    for _ in range(10):
        new = re.sub(r"\$\(([\w.-]+)\)", lambda m: values.get(m[1].lower(), m[0]), text[:2000])
        if new == text:
            break
        text = new
    return text.strip()


def _local(element: ElementTree.Element) -> str:
    return element.tag.rpartition("}")[2].lower() if isinstance(element.tag, str) else ""


def _attribute(element: ElementTree.Element, name: str) -> str:
    return next((v.strip() for k, v in element.attrib.items() if k.lower() == name), "")


def _child(element: ElementTree.Element, name: str) -> str:
    return next(((c.text or "").strip() for c in element if _local(c) == name), "")
