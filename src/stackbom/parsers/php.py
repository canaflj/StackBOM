"""PHP projects: composer.lock and composer.json."""
from __future__ import annotations

import re
from typing import Any

from stackbom.files import host_of, items, join, table, text_or_none
from stackbom.models import Component, Key, Result, ScanInput, Source
from stackbom.parsers.base import Reader

PUBLIC = {"packagist.org", "repo.packagist.org", "www.packagist.org"}
SECTIONS = (("require", "runtime"), ("require-dev", "dev"))


class PhpParser(Reader):
    ecosystem = "composer"
    label = "PHP"

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        manifest = (self.read(result, self.project.json, join(folder, "composer.json")) or {}) if "composer.json" in files else {}
        lock = self.read(result, self.project.json, join(folder, "composer.lock")) if "composer.lock" in files else None
        if lock is not None:
            self._lockfile(result, folder, lock, manifest)
            return result
        if self._locked_above(folder, str(manifest.get("name")).lower()):
            return result
        for component in self._declared(folder, manifest):
            result.add(component)
        if result.components:
            path = join(folder, "composer.json")
            result.inputs.add(ScanInput(path, "composer", "composer.json", False))
            result.warn(path, "No composer.lock could be read, so only the packages named in composer.json are listed. Run \"composer update\" to create one.")
        return result

    def _locked_above(self, folder: str, name: str) -> bool:
        """Is this a package that a lockfile higher up already covers?"""
        for place in self.above(folder)[1:]:
            lock = self.quietly(self.project.json, join(place, "composer.lock")) if "composer.lock" in self.project.folders.get(place, ()) else None
            if any(str(table(p).get("name")).lower() == name for s in ("packages", "packages-dev") for p in items(table(lock).get(s))):
                return True
        return False

    def _declared(self, folder: str, manifest: dict[str, Any]) -> list[Component]:
        path = join(folder, "composer.json")
        lines = _lines(self.project.text(path)) if manifest else {}
        origins = {self._place_of(r) for r in _repositories(manifest)}
        private = "private" if origins & {"private", "git", "path"} else "registry"  # which one a package comes from is not written down
        found: dict[str, Component] = {}
        for section, scope in SECTIONS:
            for name, wanted in table(manifest.get(section)).items():
                name = name.lower()
                if "/" not in name or name in found:  # without a "/" it is PHP itself or one of its extensions
                    continue
                version = text_or_none(wanted) or ""
                exact = re.fullmatch(r"=?\s*(v?\d+(?:\.\d+){1,3}(?:-[\w.]+)?)", version.strip())
                found[name] = Component("composer", name, exact[1] if exact else None, True, scope, "medium" if exact else "low" if version not in ("", "*") else "unknown",
                                        origin=private, specs={version} if version else set(), sources={Source(path, lines.get(name, 0))})
        return list(found.values())

    @staticmethod
    def _place_of(repository: dict[str, Any]) -> str:
        kind = repository.get("type")
        return "path" if kind == "path" else "registry" if kind == "composer" and host_of(str(repository.get("url"))) in PUBLIC else "private" if kind == "composer" else "git"

    def _lockfile(self, result: Result, folder: str, lock: dict[str, Any], manifest: dict[str, Any]) -> None:
        path = join(folder, "composer.lock")
        lines = _lines(self.project.text(path))
        keys: dict[str, Key] = {}
        needs: list[tuple[Key, dict[str, Any]]] = []
        own: set[Key] = set()
        for section, scope in (("packages", "runtime"), ("packages-dev", "dev")):
            for package in map(table, items(lock.get(section))):
                name, version = (text_or_none(package.get("name")) or "").lower(), text_or_none(package.get("version"))
                if not name:
                    continue
                branch = version is not None and not re.match(r"v?\d+(\.\d+)*([-+.\w]*)$", version)  # such as dev-main: whatever was newest that day
                place = table(package.get("dist"))
                local = place.get("type") == "path"
                licences = [str(n) for n in items(package.get("license")) if isinstance(n, str)]
                keys[name] = result.add(Component(
                    "composer", name, None if branch else version, scope=scope, confidence="low" if branch else "high" if version else "unknown",
                    licence=" OR ".join(licences) or None, origin="path" if local else _origin(package), specs={version} if branch and version else set(),
                    sources={Source(path, lines.get(name, 0))}))
                if local and _is_inside(self.project.folders, folder, place.get("url")):
                    own.add(keys[name])
                needs.append((keys[name], table(package.get("require"))))
        for key, wanted in needs:
            for name in wanted:
                child = keys.get(str(name).lower())
                if child and child != key:
                    result.edges.add((key, child))
        fallback = {key: result.components[key].scope for key in keys.values()}
        declared = self._declared(folder, manifest)
        roots = {scope: {keys[c.name] for c in declared if c.scope == scope and c.name in keys} for scope in ("runtime", "dev")}
        result.set_scopes(roots, fallback)
        result.drop_own(own)
        result.inputs.add(ScanInput(path, "composer", "composer.lock", True))
        missing = [c for c in declared if c.name not in keys]
        for component in missing:
            result.add(component)
        if missing:
            result.warn(path, "Out of date: composer.json asks for packages that are not in it. Run \"composer update\".")


def _repositories(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    found = manifest.get("repositories")
    return [r for r in (found.values() if isinstance(found, dict) else items(found)) if isinstance(r, dict) and "type" in r]


def _origin(package: dict[str, Any]) -> str:
    """Packages from Packagist carry its address for counting downloads. Others do not."""
    if host_of(str(package.get("notification-url"))) in PUBLIC:
        return "registry"
    return "private" if package.get("notification-url") or not package.get("source") else "git"


def _is_inside(folders: dict[str, set[str]], folder: str, path: Any) -> bool:
    return isinstance(path, str) and not re.match(r"[/\\]|[A-Za-z]:", path) and "composer.json" in folders.get(join(folder, path), ())


def _lines(text: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if match := re.match(r"\s*\"name\":\s*\"([^\"]+/[^\"]+)\"|\s*\"([\w.-]+/[\w.-]+)\":", line):
            if match[1]:
                found[match[1].lower()] = number  # where the package itself is described
            else:
                found.setdefault(match[2].lower(), number)
    return found
