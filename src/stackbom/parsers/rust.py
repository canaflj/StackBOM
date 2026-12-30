"""Rust projects: Cargo.lock and Cargo.toml."""
from __future__ import annotations

import re
from typing import Any, Iterator, Optional

from stackbom.files import items, join, table, text_or_none
from stackbom.models import Component, Key, Result, ScanInput, Source
from stackbom.parsers.base import Reader

SECTIONS = (("dependencies", "runtime"), ("dev-dependencies", "dev"), ("build-dependencies", "build"))
PUBLIC = ("registry+https://github.com/rust-lang/crates.io-index", "sparse+https://index.crates.io/")


class RustParser(Reader):
    ecosystem = "cargo"
    label = "Rust"
    own: Optional[dict[str, str]] = None

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        manifest = (self.read(result, self.project.toml, join(folder, "Cargo.toml")) or {}) if "Cargo.toml" in files else {}
        if "Cargo.lock" in files:
            lock = self.read(result, self.project.toml, join(folder, "Cargo.lock"))
            if lock is not None:
                self._lockfile(result, join(folder, "Cargo.lock"), lock)
                return result
        name = text_or_none(table(manifest.get("package")).get("name"))
        if not manifest or name and self._locked_above(folder, name):
            return result
        path = join(folder, "Cargo.toml")
        declared = list(self._declared(folder, manifest))
        for package, details, scope in declared:
            if "path" in details and self._inside(folder, details["path"]):
                continue
            wanted = text_or_none(details.get("version")) or ""
            exact = re.fullmatch(r"=\s*(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?)", wanted.strip())
            origin = "git" if "git" in details else "path" if "path" in details else "private" if "registry" in details or "registry-index" in details else "registry"
            result.add(Component("cargo", package, exact[1] if exact else None, True, "optional" if scope == "runtime" and details.get("optional") is True else scope,
                                 "medium" if exact else "low" if wanted else "unknown", origin=origin, specs={wanted} if wanted else set(),
                                 sources={Source(path, self._line(path, details["as"]))}))
        if result.components:
            result.inputs.add(ScanInput(path, "cargo", "Cargo.toml", False))
            result.warn(path, "No Cargo.lock could be read, so only the packages named in Cargo.toml are listed. Run \"cargo generate-lockfile\" to create one.")
        return result

    # -- Cargo.toml -----------------------------------------------------------

    def _declared(self, folder: str, manifest: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any], str]]:
        """Real name, details and use of every package that Cargo.toml asks for."""
        shared: Optional[dict[str, Any]] = None
        places = [manifest, *(table(t) for t in table(manifest.get("target")).values())]
        for place in places:
            for section, scope in SECTIONS:
                for name, value in table(place.get(section)).items():
                    details = {"version": value} if isinstance(value, str) else dict(table(value))
                    if details.get("workspace") is True:
                        if shared is None:
                            shared = self._workspace(folder)
                        common = shared.get(name)
                        details = {**({"version": common} if isinstance(common, str) else {k: v for k, v in table(common).items() if k != "path"}), **details}
                        if "path" in table(common):
                            continue  # another part of the project
                    details["as"] = name
                    yield text_or_none(details.get("package")) or name, details, scope
        if not manifest.get("package"):
            for name, value in table(table(manifest.get("workspace")).get("dependencies")).items():
                details = {"version": value} if isinstance(value, str) else dict(table(value))
                yield text_or_none(details.get("package")) or name, {**details, "as": name}, "unknown"

    def _workspace(self, folder: str) -> dict[str, Any]:
        for place in self.above(folder):
            if "Cargo.toml" in self.project.folders.get(place, ()):
                found = table((self.quietly(self.project.toml, join(place, "Cargo.toml")) or {}).get("workspace")).get("dependencies")
                if found:
                    return table(found)
        return {}

    def _own(self) -> dict[str, str]:
        """Packages that are part of the project, and their folders."""
        if self.own is None:
            self.own = {}
            for folder, files in self.project.folders.items():
                if "Cargo.toml" in files:
                    name = table((self.quietly(self.project.toml, join(folder, "Cargo.toml")) or {}).get("package")).get("name")
                    if isinstance(name, str):
                        self.own.setdefault(name, folder)
        return self.own

    def _inside(self, folder: str, path: Any) -> bool:
        return isinstance(path, str) and not re.match(r"[/\\]|[A-Za-z]:", path) and "Cargo.toml" in self.project.folders.get(join(folder, path), ())

    def _locked_above(self, folder: str, name: str) -> bool:
        for place in self.above(folder)[1:]:
            if "Cargo.lock" in self.project.folders.get(place, ()):
                lock = self.quietly(self.project.toml, join(place, "Cargo.lock")) or {}
                return any(table(p).get("name") == name for p in items(lock.get("package")))
        return False

    def _line(self, path: str, name: str) -> int:
        pattern = re.compile(rf"\s*(?:[\"']?{re.escape(name)}[\"']?\s*[.=]|\[[\w.\-'\"() =,]*dependencies\.[\"']?{re.escape(name)}[\"']?\])")
        return next((n for n, line in enumerate(self.project.text(path).splitlines(), 1) if pattern.match(line)), 0)

    # -- Cargo.lock -----------------------------------------------------------

    def _lockfile(self, result: Result, path: str, lock: dict[str, Any]) -> None:
        lines = [n for n, line in enumerate(self.project.text(path).splitlines(), 1) if line.startswith("name =")]
        packages = [table(p) for p in ([lock["root"]] if "root" in lock else []) + items(lock.get("package"))]
        keys: list[Optional[Key]] = []
        by_name: dict[str, list[tuple[str, str, Key]]] = {}
        own: dict[Key, str] = {}
        for number, package in enumerate(packages):
            name, version, source = (text_or_none(package.get(k)) for k in ("name", "version", "source"))
            if not name:
                keys.append(None)
                continue
            origin = "path" if not source else "git" if source.startswith("git+") else "registry" if source.startswith(PUBLIC) else "private"
            key = result.add(Component("cargo", name, version, confidence="high" if version else "unknown", origin=origin,
                                       sources={Source(path, lines[number] if number < len(lines) else 0)}))
            keys.append(key)
            by_name.setdefault(name, []).append((version or "", source or "", key))
            if not source and name in self._own():
                own[key] = self._own()[name]
        roots: dict[str, set[Key]] = {"runtime": set(), "optional": set(), "dev": set(), "build": set()}
        for package, key in zip(packages, keys):
            if key is None:
                continue
            wanted: dict[str, str] = {}
            if key in own:
                manifest = self.quietly(self.project.toml, join(own[key], "Cargo.toml")) or {}
                for name, details, scope in self._declared(own[key], manifest):
                    scope = "optional" if scope == "runtime" and details.get("optional") is True else scope
                    wanted[name] = min(wanted.get(name, scope), scope, key=("runtime", "optional", "dev", "build", "unknown").index)
            for text in items(package.get("dependencies")):
                name, _, rest = str(text).partition(" ")
                version, _, source = rest.partition(" ")
                for found_version, found_source, child in by_name.get(name, []):
                    if (not version or version == found_version) and (not source or source.strip("()") == found_source) and child != key:
                        result.edges.add((key, child))
                        if key in own:
                            roots[wanted.get(name, "runtime")].add(child)
                        break
        result.set_scopes(roots, {key: "runtime" for key in keys if key and key not in own})
        result.drop_own(set(own))
        result.inputs.add(ScanInput(path, "cargo", "Cargo.lock", True))
