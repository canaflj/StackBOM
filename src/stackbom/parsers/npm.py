"""npm projects: package-lock.json, pnpm-lock.yaml, yarn.lock and package.json.

Every lockfile is turned into the same small graph of nodes, so the rules for direct
packages, scopes and warnings exist only once.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from stackbom.files import Project, UnreadableFile, host_of, items, join, scrub, table, text_or_none
from stackbom.models import Component, Key, Result, ScanInput, Source

PUBLIC_HOSTS = {"registry.npmjs.org", "registry.yarnpkg.com"}
GIT_HOSTS = {"github.com", "codeload.github.com", "gitlab.com", "bitbucket.org"}
LOCKFILES = ("npm-shrinkwrap.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock")
NOT_SUPPORTED = ("bun.lock", "bun.lockb")
SECTIONS = (("dependencies", "runtime"), ("optionalDependencies", "optional"),
            ("devDependencies", "dev"), ("peerDependencies", "runtime"))
EXACT = re.compile(r"=?\s*v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)")


@dataclass
class Declared:
    name: str
    spec: str
    scope: str
    file: str
    line: int
    optional: bool = False


@dataclass
class Graph:
    """What a lockfile says. `roots` are packages the project itself asks for."""
    result: Result
    roots: dict[str, set[Key]] = field(default_factory=dict)
    names: set[str] = field(default_factory=set)   # names the project's own files may ask for
    fallback: dict[Key, str] = field(default_factory=dict)
    members: set[str] = field(default_factory=set)  # folders covered by this lockfile
    local: set[Key] = field(default_factory=set)    # the project's own folders, used as packages

    def root(self, scope: str, key: Key) -> None:
        self.roots.setdefault(scope, set()).add(key)

    def finish(self) -> Result:
        """Work out direct packages and scopes, then drop the project's own code from the list."""
        result = self.result
        result.set_scopes(self.roots, self.fallback)
        result.drop_own(self.local)
        return result


class Registries:
    """Which registry a package comes from when the lockfile does not say."""

    def __init__(self, project: Project, folder: str):
        self.default = "public"
        self.scopes: dict[str, str] = {}
        self.catalogs: dict[str, dict[str, Any]] = {}  # Yarn can keep version ranges in its settings
        for place in dict.fromkeys(("", folder)):
            self._read_npmrc(project, join(place, ".npmrc"))
            self._read_yarnrc(project, join(place, ".yarnrc.yml"))

    def _set(self, scope: Optional[str], url: str) -> None:
        kind = "public" if host_of(url) in PUBLIC_HOSTS else "private"
        if scope:
            self.scopes[scope] = kind
        else:
            self.default = kind

    def _read_npmrc(self, project: Project, path: str) -> None:
        if not project.exists(path):
            return
        try:
            text = project.text(path)
        except UnreadableFile:
            return
        # Only the registry address is used. Tokens in this file are never kept.
        for match in re.finditer(r"(?m)^\s*(?:(@[^:\s=]+):)?registry\s*=\s*[\"']?([^\s\"']+)", text):
            self._set(match[1], match[2])

    def _read_yarnrc(self, project: Project, path: str) -> None:
        if not project.exists(path):
            return
        try:
            data = project.yaml(path)
        except UnreadableFile:
            return
        self.catalogs = {"": table(data.get("catalog")),
                         **{name: table(value) for name, value in table(data.get("catalogs")).items()}}
        if text_or_none(data.get("npmRegistryServer")):
            self._set(None, data["npmRegistryServer"])
        for scope, settings in table(data.get("npmScopes")).items():
            url = text_or_none(table(settings).get("npmRegistryServer"))
            if url:
                self._set(f"@{scope}", url)

    def origin(self, name: str, url: Optional[str] = None) -> str:
        if url:
            if re.match(r"(git[+:@]|ssh:|github:|gitlab:|bitbucket:)", url) or host_of(url) in GIT_HOSTS:
                return "git"
            if re.match(r"(file|link|portal):|\.{0,2}/", url):
                return "path"
            if url.startswith(("http:", "https:")):
                if host_of(url) in PUBLIC_HOSTS:
                    return "registry"
                return "private" if "/-/" in url or "/npm/" in url else "url"
        kind = self.scopes.get(name.split("/")[0], self.default)
        return "registry" if kind == "public" else "private"


class NpmParser:
    ecosystem = "npm"
    label = "npm"

    def __init__(self, project: Project):
        self.project = project
        self.covered: set[str] = set()

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        for name in NOT_SUPPORTED:
            if name in files:
                result.warn(join(folder, name), "This lockfile type is not supported yet, so it was not read.")
        locks = [name for name in LOCKFILES if name in files]
        if not locks and ("package.json" not in files or folder in self.covered):
            return result

        manifest: dict[str, Any] = {}
        if "package.json" in files:
            manifest = self._read(result, self.project.json, join(folder, "package.json")) or {}
        registries = Registries(self.project, folder)

        graph = None
        for name in locks:
            path = join(folder, name)
            if graph is not None:
                result.warn(path, "Not used, because another lockfile in the same folder was read first.")
                continue
            graph = self._lockfile(result, folder, name, path, manifest, registries)
        if graph is None:
            if locks:
                result.warn(folder or ".", "No lockfile could be read, so only package.json was used.")
            elif "node_modules" in files and self._declared(folder, manifest):
                result.warn(join(folder, "package.json"),
                            "Packages are installed but there is no lockfile, so exact versions are not known.")
            self._manifest_only(result, folder, manifest, registries)
            if "package.json" in files:
                result.inputs.add(ScanInput(join(folder, "package.json"), "npm", "package.json", False))
            return result

        self._check_up_to_date(graph, folder, manifest, registries)
        self.covered |= graph.members
        result.merge(graph.finish())
        return result

    def _read(self, result: Result, reader: Any, path: str) -> Optional[dict[str, Any]]:
        try:
            return reader(path)
        except UnreadableFile as error:
            result.warn(path, str(error))
            return None

    # -- package.json -------------------------------------------------------

    def _declared(self, folder: str, manifest: dict[str, Any]) -> list[Declared]:
        path = join(folder, "package.json")
        lines = None
        found: dict[str, Declared] = {}
        for section, scope in SECTIONS:
            for name, spec in table(manifest.get(section)).items():
                # A package listed twice keeps its first (stronger) section.
                if not name or not isinstance(spec, str) or name in found:
                    continue
                if lines is None:
                    lines = _section_lines(self.project.text(path))
                optional = section == "optionalDependencies" or (
                    section == "peerDependencies"
                    and str(table(table(manifest.get("peerDependenciesMeta")).get(name)).get("optional")).lower() == "true")
                found[name] = Declared(name, spec, scope, path, lines.get((section, name), 0), optional)
        return list(found.values())

    def _component(self, declared: Declared, registries: Registries) -> Optional[Component]:
        """A component known only from package.json."""
        name, spec = declared.name, declared.spec.strip()
        alias = re.fullmatch(r"npm:(@?[^@]+)(?:@(.*))?", spec)
        if alias:
            name, spec = alias[1], alias[2] or ""
        if spec.startswith("workspace:"):
            return None
        is_url = bool(re.match(r"[a-z+]+:|\.{0,2}/|git@", spec)) or bool(re.fullmatch(r"[\w.-]+/[\w.-]+(#.*)?", spec))
        origin = registries.origin(name, spec if is_url else None)
        if is_url and origin in ("registry", "private"):
            origin = "url" if spec.startswith(("http:", "https:")) else "git"
        if spec.startswith("catalog:"):
            origin = registries.origin(name)
        exact = None if is_url else EXACT.fullmatch(spec)
        known_range = spec not in ("", "*", "latest", "x") and not is_url
        return Component("npm", name, exact[1] if exact else None, direct=True, scope=declared.scope,
                         confidence="medium" if exact else "low" if known_range else "unknown",
                         origin=origin, specs={scrub(declared.spec)}, sources={Source(declared.file, declared.line)})

    def _manifest_only(self, result: Result, folder: str, manifest: dict[str, Any], registries: Registries) -> None:
        for declared in self._declared(folder, manifest):
            component = self._component(declared, registries)
            if component:
                result.add(component)

    def _check_up_to_date(self, graph: Graph, folder: str, manifest: dict[str, Any], registries: Registries) -> None:
        """package.json entries the lockfile does not know are still listed, with a warning."""
        for declared in self._declared(folder, manifest):
            if declared.name in graph.names or declared.optional:
                continue
            component = self._component(declared, registries)
            if component:
                graph.result.warn(declared.file, f"{declared.name} is not in the lockfile. The lockfile may be out of date.")
                graph.root(declared.scope, graph.result.add(component))

    # -- lockfiles ----------------------------------------------------------

    def _lockfile(self, result: Result, folder: str, name: str, path: str, manifest: dict[str, Any],
                  registries: Registries) -> Optional[Graph]:
        graph = Graph(Result())
        try:
            if name == "pnpm-lock.yaml":
                self._pnpm(graph, folder, path, registries)
            elif name == "yarn.lock":
                self._yarn(graph, folder, path, manifest, registries)
            else:
                self._package_lock(graph, folder, path, manifest, registries)
        except UnreadableFile as error:
            result.warn(path, str(error))
            return None
        graph.result.inputs.add(ScanInput(path, "npm", name, True))
        return graph

    def _add(self, graph: Graph, path: str, line: int, name: str, version: Optional[str], origin: str,
             licence: Any = None) -> Key:
        return graph.result.add(Component(
            "npm", name, version, confidence="high" if version else "unknown", origin=origin,
            licence=text_or_none(licence), sources={Source(path, line)}))

    def _package_lock(self, graph: Graph, folder: str, path: str, manifest: dict[str, Any],
                      registries: Registries) -> None:
        data = self.project.json(path)
        packages = table(data.get("packages"))
        if not packages:  # lockfileVersion 1
            packages = {"": manifest}
            _flatten_v1(data, "", packages)
        lines = _first_lines(self.project.text(path), r'^\s*"((?:[^"\\]|\\.)*)"\s*:\s*\{')

        keys: dict[str, Key] = {}
        local: list[str] = []
        for place, entry in packages.items():
            entry = table(entry)
            if "node_modules/" not in place:  # the project itself, or one of its workspaces
                local.append(place)
                inside = join(folder, place)
                if place and not inside.startswith(".."):
                    graph.members.add(inside)
                continue
            if entry.get("link"):
                continue
            name = text_or_none(entry.get("name")) or place.rpartition("node_modules/")[2]
            origin = registries.origin(name, text_or_none(entry.get("resolved")))
            key = self._add(graph, path, lines.get(place, 0), name, text_or_none(entry.get("version")), origin,
                            entry.get("license"))
            keys[place] = key
            graph.fallback[key] = "dev" if entry.get("dev") else "optional" if entry.get("optional") else "unknown"

        def find(start: str, name: str) -> Optional[str]:
            """Node's own rule: look in node_modules here, then in each folder above."""
            here = start
            while True:
                if not here.endswith("node_modules"):
                    place = f"{here}/node_modules/{name}" if here else f"node_modules/{name}"
                    if place in packages:
                        return place
                if not here:
                    return None
                here = here.rpartition("/")[0]

        for place, key in keys.items():
            entry = table(packages[place])
            skip = {name for name, meta in table(entry.get("peerDependenciesMeta")).items() if table(meta).get("optional")}
            for section in ("dependencies", "optionalDependencies", "peerDependencies"):
                for name in table(entry.get(section)):
                    if section == "peerDependencies" and name in skip:
                        continue
                    target = find(place, name)
                    if target in keys:
                        graph.result.edges.add((key, keys[target]))
        for place in local:
            entry = table(packages[place])
            for section, scope in SECTIONS:
                for name in table(entry.get(section)):
                    target = find(place, name)
                    if target is None:
                        continue
                    if not place:
                        graph.names.add(name)
                    if target in keys and not (section == "peerDependencies" and name in table(entry.get("devDependencies"))):
                        graph.root(scope, keys[target])

    def _pnpm(self, graph: Graph, folder: str, path: str, registries: Registries) -> None:
        # Newer versions put the package manager itself in a separate first document.
        for data in self.project.yaml_documents(path):
            self._pnpm_document(graph, folder, path, registries, data)

    def _pnpm_document(self, graph: Graph, folder: str, path: str, registries: Registries, data: dict[str, Any]) -> None:
        info = table(data.get("packages"))
        nodes = table(data.get("snapshots")) or info  # split in two since lockfileVersion 9
        lines = _first_lines(self.project.text(path), r"^  '?([^\s'].*?)'?:(?:\s*\{.*\})?\s*$")
        slash_format = str(data.get("lockfileVersion", "")).startswith("5")

        keys: dict[str, Key] = {}
        for node, entry in nodes.items():
            base = node.partition("(")[0]
            details = {**table(info.get(base)), **table(info.get(node)), **table(entry)}
            name, version = _pnpm_name(base, slash_format)
            name = text_or_none(details.get("name")) or name
            version = text_or_none(details.get("version")) or version
            resolution = table(details.get("resolution"))
            url = text_or_none(resolution.get("tarball"))
            if resolution.get("type") == "git" or "repo" in resolution:
                origin = "git"
            elif resolution.get("type") == "directory" or "directory" in resolution:
                origin = "path"
            else:
                origin = registries.origin(name, url)
            keys[node] = self._add(graph, path, lines.get(base, lines.get(node, 0)), name, scrub(version), origin)
            if resolution.get("type") == "directory" or "directory" in resolution:
                graph.local.add(keys[node])

        def find(name: str, reference: str) -> Optional[Key]:
            for node in (reference, f"/{name}/{reference}", f"/{name}@{reference}", f"{name}@{reference}"):
                if node in keys:
                    return keys[node]
            return None

        for node, entry in nodes.items():
            for section in ("dependencies", "optionalDependencies"):
                for name, reference in table(table(entry).get(section)).items():
                    target = find(name, str(reference))
                    if target:
                        graph.result.edges.add((keys[node], target))

        importers = table(data.get("importers")) or {".": data}
        for place, importer in importers.items():
            inside = join(folder, place)
            if inside != folder and not inside.startswith(".."):
                graph.members.add(inside)
            for section, scope in (*SECTIONS, ("packageManagerDependencies", "build"), ("configDependencies", "build")):
                for name, value in table(table(importer).get(section)).items():
                    reference = str(table(value).get("version", "")) if isinstance(value, dict) else str(value)
                    if inside == folder:
                        graph.names.add(name)
                    target = find(name, reference)
                    if target:
                        graph.root(scope, target)
                    elif not reference.startswith(("link:", "file:", "workspace:")):
                        graph.result.warn(path, f"{name} is listed but its details are missing from the lockfile.")

    def _yarn(self, graph: Graph, folder: str, path: str, manifest: dict[str, Any], registries: Registries) -> None:
        text = self.project.text(path)
        berry = re.search(r"(?m)^__metadata:", text) is not None
        entries = _yarn_berry(self.project.yaml(path), text) if berry else _yarn_classic(text)

        by_descriptor: dict[str, Optional[Key]] = {}  # None = one of the project's own packages
        by_name: dict[str, set[Optional[Key]]] = {}
        keys: list[Optional[Key]] = []
        for entry in entries:
            key = None
            if entry.workspace is not None:
                inside = join(folder, entry.workspace)
                if inside != folder and not inside.startswith(".."):
                    graph.members.add(inside)
            else:
                key = self._add(graph, path, entry.line, entry.name, entry.version,
                                registries.origin(entry.name, entry.url))
                if entry.url and entry.url.startswith(("link:", "portal:")):
                    graph.local.add(key)
            keys.append(key)
            for descriptor in entry.descriptors:
                by_descriptor[descriptor] = key
                by_name.setdefault(_split_descriptor(descriptor)[0], set()).add(key)

        def find(name: str, spec: str) -> tuple[bool, Optional[Key]]:
            if spec.startswith("catalog:"):
                spec = str(registries.catalogs.get(spec.removeprefix("catalog:"), {}).get(name, spec))
            for descriptor in (f"{name}@{spec}", f"{name}@npm:{spec}"):
                if descriptor in by_descriptor:
                    return True, by_descriptor[descriptor]
            # "resolutions" can replace the range that was asked for.
            candidates = by_name.get(name, set())
            return (True, next(iter(candidates))) if len(candidates) == 1 else (False, None)

        for key, entry in zip(keys, entries):
            if key is None:
                continue
            for name, spec in entry.dependencies:
                target = find(name, spec)[1]
                if target:
                    graph.result.edges.add((key, target))

        graph.members |= self._workspace_members(folder, manifest)
        own = {folder: manifest}
        for member in graph.members:
            if self.project.exists(join(member, "package.json")):
                data = self._read(graph.result, self.project.json, join(member, "package.json"))
                own[member] = data or {}
        if not any(self._declared(place, data) for place, data in own.items()):
            graph.roots["unknown"] = graph.result.without_parent(graph.result.components)
        for place, data in own.items():
            for declared in self._declared(place, data):
                found, target = find(declared.name, declared.spec)
                if found and place == folder:
                    graph.names.add(declared.name)
                if target:
                    graph.root(declared.scope, target)

    def _workspace_members(self, folder: str, manifest: dict[str, Any]) -> set[str]:
        patterns = manifest.get("workspaces")
        if isinstance(patterns, dict):
            patterns = patterns.get("packages")
        members: set[str] = set()
        for pattern in items(patterns):
            if not isinstance(pattern, str):
                continue
            exclude = pattern.startswith("!")
            regex = _glob(join(folder, pattern.lstrip("!")))
            matched = {place for place, files in self.project.folders.items()
                       if "package.json" in files and place != folder and regex.fullmatch(place)}
            members = members - matched if exclude else members | matched
        return members


# -- lockfile details ---------------------------------------------------------

def _flatten_v1(data: dict[str, Any], place: str, packages: dict[str, Any]) -> None:
    """Rewrite the nested version 1 layout as the "packages" layout of later versions."""
    for name, entry in table(data.get("dependencies")).items():
        entry = table(entry)
        here = f"{place}/node_modules/{name}" if place else f"node_modules/{name}"
        flat = {k: entry[k] for k in ("resolved", "dev", "optional") if k in entry}
        version = text_or_none(entry.get("version")) or ""
        alias = re.fullmatch(r"npm:(@?[^@]+)@(.+)", version)
        if alias:
            flat["name"], version = alias[1], alias[2]
        elif not EXACT.fullmatch(version):  # a git or file address stands in for the version
            flat["resolved"], version = version, scrub(version)
        flat["version"] = version
        flat["dependencies"] = table(entry.get("requires"))
        packages[here] = flat
        _flatten_v1(entry, here, packages)


def _pnpm_name(node: str, slash_format: bool) -> tuple[str, str]:
    node = node.removeprefix("/")
    if slash_format:
        name, _, version = node.rpartition("/")
        return name, version.partition("_")[0]
    at = node.find("@", 1)
    return (node[:at], node[at + 1:]) if at > 0 else (node, "")


@dataclass
class YarnEntry:
    descriptors: list[str]
    line: int
    name: str = ""
    version: Optional[str] = None
    url: Optional[str] = None
    workspace: Optional[str] = None
    dependencies: list[tuple[str, str]] = field(default_factory=list)


def _split_descriptor(descriptor: str) -> tuple[str, str]:
    at = descriptor.find("@", 1)
    return (descriptor[:at], descriptor[at + 1:]) if at > 0 else (descriptor, "")


def _unquote(value: str) -> str:
    value = value.strip()
    return value[1:-1] if len(value) > 1 and value[0] == value[-1] == '"' else value


def _yarn_classic(text: str) -> list[YarnEntry]:
    entries: list[YarnEntry] = []
    in_dependencies = False
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if not line or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        line = line.strip()
        if indent == 0:
            if not line.endswith(":"):
                raise UnreadableFile("Not a valid yarn.lock, so it was not read.")
            descriptors = [_unquote(part) for part in re.findall(r'"[^"]*"|[^,\s][^,]*', line[:-1])]
            name, spec = _split_descriptor(descriptors[0]) if descriptors else ("", "")
            if spec.startswith("npm:"):
                name = _split_descriptor(spec[4:])[0]
            entries.append(YarnEntry(descriptors, number, name))
            in_dependencies = False
        elif not entries:
            raise UnreadableFile("Not a valid yarn.lock, so it was not read.")
        elif indent == 2:
            in_dependencies = line in ("dependencies:", "optionalDependencies:")
            field_name, _, value = line.partition(" ")
            if field_name == "version":
                entries[-1].version = _unquote(value)
            elif field_name == "resolved":
                entries[-1].url = _unquote(value)
        elif in_dependencies:
            match = re.fullmatch(r'("[^"]*"|\S+)\s+(.+)', line)
            if match:
                entries[-1].dependencies.append((_unquote(match[1]), _unquote(match[2])))
    return entries


def _yarn_berry(data: dict[str, Any], text: str) -> list[YarnEntry]:
    lines = _first_lines(text, r'^"?([^\s"].*?)"?:\s*$')
    entries = []
    for header, value in data.items():
        value = table(value)
        resolution = text_or_none(value.get("resolution"))
        if header == "__metadata" or not resolution:
            continue
        name, reference = _split_descriptor(resolution)
        entry = YarnEntry([part.strip() for part in header.split(",")], lines.get(header, 0), name,
                          text_or_none(value.get("version")))
        if reference.startswith("workspace:"):
            entry.workspace = reference.removeprefix("workspace:")
        elif reference.startswith("npm:"):
            archive = re.search(r"__archiveUrl=([^&]+)", reference)
            entry.url = archive[1].replace("%3A", ":").replace("%2F", "/") if archive else None
        elif not reference.startswith("patch:"):
            entry.url = reference
        entry.dependencies = [(n, str(s)) for n, s in table(value.get("dependencies")).items()]
        entries.append(entry)
    return entries


def _glob(pattern: str) -> re.Pattern[str]:
    parts = re.split(r"(\*\*/?|\*)", pattern.rstrip("/"))
    return re.compile("".join("[^/]*" if p == "*" else ".*" if p.startswith("**") else re.escape(p) for p in parts))


# -- line numbers -------------------------------------------------------------

def _first_lines(text: str, pattern: str) -> dict[str, int]:
    found: dict[str, int] = {}
    regex = re.compile(pattern)
    for number, line in enumerate(text.splitlines(), 1):
        match = regex.match(line)
        if match:
            found.setdefault(match[1], number)
    return found


def _section_lines(text: str) -> dict[tuple[str, str], int]:
    found: dict[tuple[str, str], int] = {}
    section = None
    for number, line in enumerate(text.splitlines(), 1):
        header = re.match(r'\s*"(\w+)"\s*:\s*\{', line)
        if header:
            section = header[1]
            continue
        entry = re.match(r'\s*"([^"]+)"\s*:\s*"', line)
        if entry and section:
            found.setdefault((section, entry[1]), number)
        if "}" in line:
            section = None
    return found
