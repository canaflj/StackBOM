"""Maven's pom.xml: what one says, and, online, versions that it leaves to a parent or BOM from the public registry."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ElementTree
from fnmatch import fnmatch
from typing import TYPE_CHECKING, Any, Iterable, Optional

from stackbom.models import Platform, Result

if TYPE_CHECKING:
    from stackbom.lookups import Lookups, Progress

NAME = re.compile(r"\w[\w-]*(?:\.[\w-]+)*:\w[\w.-]*", re.A)
VERSION = re.compile(r"\w[\w.+-]*", re.A)
MONTH = 30 * 24 * 60 * 60
MAX_LEVELS = 8     # a parent of a parent, or a BOM inside a BOM
MAX_BOMS = 400     # for one project


def read(pom: ElementTree.Element) -> dict[str, Any]:
    """The parts that matter here, as plain values that can be saved."""
    parent = pom.find("{*}parent")
    above = None if parent is None else {"name": _name(parent), "version": _text(parent, "version"),
                                         "path": "../pom.xml" if parent.find("{*}relativePath") is None else _text(parent, "relativePath")}
    managed = [_dependency(d) for d in pom.findall("{*}dependencyManagement/{*}dependencies/{*}dependency")]
    return {
        "group": _text(pom, "groupId") or (above or {"name": ""})["name"].partition(":")[0], "artifact": _text(pom, "artifactId"),
        "version": _text(pom, "version") or (above or {"version": ""})["version"], "parent": above,
        "properties": {_local(p.tag): (p.text or "").strip() for p in pom.findall("{*}properties/*") if isinstance(p.tag, str)},
        "managed": {d["name"]: d["version"] for d in reversed(managed) if d["scope"] != "import"},
        "boms": [[d["name"], d["version"]] for d in managed if d["scope"] == "import"]}


def details(pom: ElementTree.Element) -> dict[str, Any]:
    """What only a project's own files are asked for."""
    places = ("{*}", "{*}profiles/{*}profile/{*}")
    return {"dependencies": [_dependency(d) for p in places for d in pom.findall(f"{p}dependencies/{{*}}dependency")],
            "plugins": [_dependency(d) for p in places for d in pom.findall(f"{p}build/{{*}}plugins/{{*}}plugin")],
            "managed_plugins": {d["name"]: d["version"] for d in map(_dependency, pom.findall("{*}build/{*}pluginManagement/{*}plugins/{*}plugin"))},
            "sources": [_text(r, "url") for p in places for kind in ("repositories/{*}repository", "pluginRepositories/{*}pluginRepository")
                        for r in pom.findall(f"{p}{kind}")]}


def fill(text: str, values: dict[str, str]) -> str:
    """Replaces ${names}. One that is not known stays as it is."""
    for _ in range(10):
        new = re.sub(r"\$\{([^${}]+)\}", lambda m: values.get(m[1].strip(), m[0]), text[:2000])
        if new == text:
            break
        text = new
    return text


def own_values(pom: dict[str, Any]) -> dict[str, str]:
    """The names Maven itself gives a value."""
    values = {"groupId": pom["group"], "artifactId": pom["artifact"], "version": pom["version"]}
    if pom["parent"]:
        values |= {"parent.version": pom["parent"]["version"], "parent.groupId": pom["parent"]["name"].partition(":")[0]}
    return {f"{start}{name}": value for name, value in values.items() if value and "${project." not in value for start in ("project.", "pom.")}


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def _text(element: ElementTree.Element, name: str) -> str:
    return (element.findtext(f"{{*}}{name}") or "").strip()


def _name(element: ElementTree.Element) -> str:
    group = _text(element, "groupId") or ("org.apache.maven.plugins" if _local(element.tag) == "plugin" else "")
    return f"{group}:{_text(element, 'artifactId')}"


def _dependency(element: ElementTree.Element) -> dict[str, Any]:
    return {"name": _name(element), "version": _text(element, "version"), "scope": _text(element, "scope").lower(), "optional": _text(element, "optional") == "true"}


# -- online -------------------------------------------------------------------

def fill_versions(lookups: "Lookups", result: Result, exclude: Iterable[str], progress: "Progress") -> None:
    """Only names of public parents and BOMs are sent, and none that the user excluded."""
    exclude = [pattern.lower() for pattern in exclude]
    online = _Online(lookups, exclude, progress)
    for key, component in list(result.components.items()):
        if component.platform and not component.version and component.origin == "registry":
            version = online.version(component.platform, component.name)
            if version:
                result.set_version(key, version, "medium")


class _Online:
    def __init__(self, lookups: "Lookups", exclude: list[str], progress: "Progress"):
        self.lookups, self.exclude, self.progress = lookups, exclude, progress
        self.known: dict[tuple[str, str], Optional[dict[str, Any]]] = {}
        self.models: dict[Any, tuple[dict[str, str], dict[str, str], list[tuple[str, str]]]] = {}

    def version(self, platform: Platform, name: str) -> Optional[str]:
        values, managed, boms = self._model(platform)
        found = fill(platform.wanted, values) if platform.wanted else managed.get(name) or self._in_boms(boms, name, 0, set())
        return found if found and VERSION.fullmatch(found) and any(c.isdigit() for c in found) else None

    def _model(self, platform: Platform) -> tuple[dict[str, str], dict[str, str], list[tuple[str, str]]]:
        """What applies to the project: its own properties win over those of its parents."""
        place = (platform.parent, platform.boms, platform.properties)
        if place not in self.models:
            self.models[place] = self._combined(platform.parent, dict(platform.properties), list(platform.boms))
        return self.models[place]

    def _bom(self, bom: tuple[str, str]) -> tuple[dict[str, str], dict[str, str], list[tuple[str, str]]]:
        """A BOM uses its own properties, not those of the project."""
        if bom not in self.models:
            pom = self._pom(bom)
            self.models[bom] = self._combined(bom, own_values(pom), []) if pom else ({}, {}, [])
        return self.models[bom]

    def _combined(self, start: Optional[tuple[str, str]], values: dict[str, str], boms: list[tuple[str, str]]) -> tuple[dict[str, str], dict[str, str], list[tuple[str, str]]]:
        chain = []
        while start and len(chain) < MAX_LEVELS:
            pom = self._pom(start)
            if pom is None:
                break
            chain.append(pom)
            start = (pom["parent"]["name"], pom["parent"]["version"]) if pom["parent"] else None
        for pom in chain:
            values = pom["properties"] | values
        if chain:
            values = own_values(chain[0]) | values
        managed: dict[str, str] = {}
        for pom in chain:
            managed = {fill(n, values): fill(v, values) for n, v in pom["managed"].items()} | managed
            boms = boms + [(fill(n, values), fill(v, values)) for n, v in pom["boms"]]
        return values, managed, boms

    def _in_boms(self, boms: list[tuple[str, str]], name: str, level: int, seen: set[tuple[str, str]]) -> Optional[str]:
        boms = [b for b in boms if b not in seen]
        if level >= MAX_LEVELS or not boms:
            return None
        missing = [b for b in boms if b not in self.known]
        for _ in self.lookups._each("Looking up versions set by parent files", missing, self._pom, self.progress):
            pass
        for bom in boms:  # the first one that names the package wins, as in Maven
            seen.add(bom)
            _, managed, inner = self._bom(bom)
            found = managed.get(name) or self._in_boms(inner, name, level + 1, seen)
            if found:
                return found
        return None

    def _pom(self, place: tuple[str, str]) -> Optional[dict[str, Any]]:
        from stackbom.lookups import LookupFailed
        if place not in self.known:
            name, version = place
            pom = None
            if (NAME.fullmatch(name) and VERSION.fullmatch(version) and not version.upper().endswith("SNAPSHOT") and len(self.known) < MAX_BOMS
                    and not any(fnmatch(name.lower(), pattern) for pattern in self.exclude)):
                pom = self.lookups.cache.cached(f"pom:{name}:{version}", MONTH)
                if pom is None:
                    group, _, artifact = name.partition(":")
                    try:
                        found = self.lookups._maven_file(group, artifact, f"{version}/{artifact}-{version}.pom")
                        pom = {} if found is None else read(found)
                        self.lookups.cache.remember(f"pom:{name}:{version}", pom)
                    except LookupFailed:
                        pom = None
            self.known[place] = pom or None
        return self.known[place]
