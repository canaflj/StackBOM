"""Maven projects: pom.xml. Maven has no lockfile, so only what the files name can be listed."""
from __future__ import annotations

import re
from typing import Any, Optional

from stackbom.files import host_of, join
from stackbom.models import Component, Platform, Result, ScanInput, Source
from stackbom.parsers.base import Reader, line_of
from stackbom.parsers.gradle import PUBLIC_HOSTS, WELL_KNOWN
from stackbom.poms import NAME, details, fill, own_values, read

SCOPES = {"test": "dev", "system": "runtime", "provided": "runtime", "compile": "runtime", "runtime": "runtime"}
EXACT = re.compile(r"\w[\w.+-]*", re.A)


class MavenParser(Reader):
    ecosystem = "maven"
    label = "Maven"
    poms: Optional[dict[str, dict[str, Any]]] = None

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        if "pom.xml" not in files:
            return result
        path = join(folder, "pom.xml")
        element = self.read(result, self.project.xml, path)
        if element is None or path not in self._all():
            return result
        own = {f"{p['group']}:{p['artifact']}" for p in self._all().values()}
        chain, outside = self._chain(path)
        values: dict[str, str] = {}
        for pom in chain:
            values = pom["properties"] | values
        values = own_values(chain[0]) | values
        managed, boms = self._managed(chain, values, set())
        plugins: dict[str, str] = {}
        for pom in chain:
            plugins = pom["managed_plugins"] | plugins
        sources = [fill(s, values) for pom in chain for s in pom["sources"]]
        private = any(host_of(s) not in PUBLIC_HOSTS for s in sources)
        text = self.project.text(path)
        platform = Platform(outside, tuple(boms), tuple(sorted(values.items())))
        for one in chain[0]["dependencies"]:
            name, scope = fill(one["name"], values), fill(one["scope"], values)
            if name in own or not NAME.fullmatch(name):
                if name not in own:
                    result.warn(path, "The name of a package here is worked out in a way that could not be followed, so it is not listed.")
                continue
            version = fill(one["version"], values) or managed.get(name, "")
            scope = "optional" if one["optional"] and scope != "test" else SCOPES.get(scope, "runtime")
            self._add(result, path, text, name, version, scope, _origin(name, version, private) if one["scope"] != "system" else "path", platform)
        for one in chain[0]["plugins"]:
            name = fill(one["name"], values)
            version = fill(one["version"], values) or fill(plugins.get(name, ""), values)
            if version and "${" not in version and NAME.fullmatch(name) and name not in own:  # without a version, Maven's own choice applies
                self._add(result, path, text, name, version, "build", _origin(name, version, private), None)
        if result.components:
            result.inputs.add(ScanInput(path, "maven", "pom.xml", False))
            result.warn(path, "Maven has no lockfile, so only the packages named in pom.xml are listed. The ones they bring in are missing.")
        return result

    def _add(self, result: Result, path: str, text: str, name: str, version: str, scope: str, origin: str, platform: Optional[Platform]) -> None:
        artifact = re.escape(name.partition(":")[2])
        found = re.search(rf"<artifactId>\s*{artifact}\s*</artifactId>", re.sub(r"<!--.*?-->|<parent>.*?</parent>", lambda m: re.sub(r"[^\n]", " ", m[0]), text, flags=re.S))
        version = version.strip()
        if match := re.fullmatch(r"\[([^,\[\]()]+)\]", version):  # [1.0] means exactly 1.0
            version = match[1].strip()
        exact = EXACT.fullmatch(version) is not None and any(c.isdigit() for c in version)
        spec, where = version, None
        if not exact and platform and (not version or "${" in version):
            where = Platform(platform.parent, platform.boms, platform.properties, version)
            places = [f"{n.partition(':')[2]} {v}" for n, v in ([platform.parent] if platform.parent else []) + list(platform.boms)]
            spec = f"version set by {' or '.join(places[:3])}" if places else version or "no version found"
        result.add(Component("maven", name, version if exact else None, True, scope, "medium" if exact else "low" if version and not where else "unknown", origin=origin,
                             specs=set() if exact else {spec}, sources={Source(path, line_of(text, found.start()) if found else 0)}, platform=where))

    # -- parents and BOMs in the project ------------------------------------------

    def _all(self) -> dict[str, dict[str, Any]]:
        if self.poms is None:
            self.poms = {}
            for folder, files in self.project.folders.items():
                path = join(folder, "pom.xml")
                element = self.quietly(self.project.xml, path) if "pom.xml" in files else None
                if element is not None:
                    self.poms[path] = read(element) | details(element)
        return self.poms

    def _chain(self, path: str) -> tuple[list[dict[str, Any]], Optional[tuple[str, str]]]:
        """This file, then its parents inside the project, and the first parent that is outside it."""
        chain: list[dict[str, Any]] = []
        used: set[str] = set()
        while path not in used:
            used.add(path)
            pom = self._all()[path]
            chain.append(pom)
            parent = pom["parent"]
            if not parent:
                return chain, None
            place = join(path.rpartition("/")[0], parent["path"]) if parent["path"] else ""
            near = [p for p in (place, join(place, "pom.xml")) if p in self._all() and _is(self._all()[p], parent["name"])]
            inside = near or [p for p, other in self._all().items() if _is(other, parent["name"])]
            if not inside:
                values = pom["properties"]
                version = fill(parent["version"], values)
                return chain, (parent["name"], version) if NAME.fullmatch(parent["name"]) and self._is_public(chain, parent["name"], version) else None
            path = inside[0]
        return chain, None

    def _is_public(self, chain: list[dict[str, Any]], name: str, version: str) -> bool:
        return _origin(name, version, any(host_of(s) not in PUBLIC_HOSTS for pom in chain for s in pom["sources"])) == "registry"

    def _managed(self, chain: list[dict[str, Any]], values: dict[str, str], seen: set[str]) -> tuple[dict[str, str], list[tuple[str, str]]]:
        """Versions that apply to packages without one, and the public BOMs that may set others."""
        managed: dict[str, str] = {}
        for pom in chain:
            managed = {fill(n, values): fill(v, values) for n, v in pom["managed"].items()} | managed
        boms: list[tuple[str, str]] = []
        for pom in chain:
            for raw_name, raw_version in pom["boms"]:
                name, version = fill(raw_name, values), fill(raw_version, values)
                inside = next((p for p, other in self._all().items() if _is(other, name)), None)
                if inside is None:
                    if NAME.fullmatch(name) and self._is_public(chain, name, version):
                        boms.append((name, version))
                elif inside not in seen:
                    seen.add(inside)
                    inner, _ = self._chain(inside)
                    theirs: dict[str, str] = {}
                    for one in inner:
                        theirs = one["properties"] | theirs
                    more, others = self._managed(inner, own_values(inner[0]) | theirs, seen)
                    managed = more | managed
                    boms += others
        return managed, boms


def _is(pom: dict[str, Any], name: str) -> bool:
    return f"{pom['group']}:{pom['artifact']}" == name


def _origin(name: str, version: str, private: bool) -> str:
    if version.upper().endswith("SNAPSHOT"):  # the public registry has none
        return "private"
    return "registry" if (name.partition(":")[0] + ".").startswith(WELL_KNOWN) or not private else "private"
