"""Flutter and Dart projects: pubspec.lock, pubspec.yaml and, for the tree, .dart_tool/package_graph.json."""
from __future__ import annotations

import re
from typing import Any, Optional

from stackbom.files import Project, UnreadableFile, host_of, items, join, table, text_or_none
from stackbom.models import Component, Key, Result, ScanInput, Source

PUBLIC_HOSTS = {"pub.dev", "pub.dartlang.org", "pub.flutter-io.cn"}
SECTIONS = (("dependencies", "runtime"), ("dependency_overrides", "runtime"), ("dev_dependencies", "dev"))
EXACT = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?")
GRAPH = ".dart_tool/package_graph.json"


class DartParser:
    ecosystem = "dart"
    label = "Dart"

    def __init__(self, project: Project):
        self.project = project

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        if "Podfile" in files or "Podfile.lock" in files:
            result.warn(join(folder, "Podfile.lock" if "Podfile.lock" in files else "Podfile"),
                        "iOS packages (CocoaPods) are not supported yet, so they are not in the list.")
        if "pubspec.yaml" not in files and "pubspec.lock" not in files:
            return result
        manifest: dict[str, Any] = {}
        if "pubspec.yaml" in files:
            manifest = self._read(result, self.project.yaml, join(folder, "pubspec.yaml")) or {}
        if "pubspec.lock" in files:
            lock = self._read(result, self.project.yaml, join(folder, "pubspec.lock"))
            if lock is not None:
                self._lockfile(result, folder, lock, manifest)
                return result
        declared = self._declared(folder, manifest)
        if manifest.get("resolution") == "workspace" and self._workspace_lock(folder):
            return result  # the lockfile higher up covers this folder
        if declared:
            result.warn(join(folder, "pubspec.yaml"), "No pubspec.lock could be read, so only the packages named in pubspec.yaml are listed. "
                                                      "Run \"flutter pub get\" or \"dart pub get\" to create one.")
            result.inputs.add(ScanInput(join(folder, "pubspec.yaml"), "dart", "pubspec.yaml", False))
        for component in declared:
            result.add(component)
        return result

    def _read(self, result: Result, reader: Any, path: str) -> Optional[dict[str, Any]]:
        try:
            return reader(path)
        except UnreadableFile as error:
            result.warn(path, str(error))
            return None

    def _workspace_lock(self, folder: str) -> bool:
        while folder:
            folder = folder.rpartition("/")[0]
            if "pubspec.lock" in self.project.folders.get(folder, ()):
                return True
        return False

    # -- pubspec.yaml -------------------------------------------------------

    def _declared(self, folder: str, manifest: dict[str, Any]) -> list[Component]:
        path = join(folder, "pubspec.yaml")
        lines: dict[tuple[str, str], int] = {}
        section = ""
        for number, line in enumerate(self.project.text(path).splitlines() if manifest else (), 1):
            top, inner = re.match(r"(\w+)\s*:", line), re.match(r"\s+[\"']?(\w+)[\"']?\s*:", line)
            section = top[1] if top else section
            if inner:
                lines.setdefault((section, inner[1]), number)
        found: dict[str, Component] = {}
        for section, scope in SECTIONS:
            for name, wanted in table(manifest.get(section)).items():
                details = table(wanted)
                if not isinstance(name, str) or not name or self._own(folder, details.get("path")):
                    continue
                version = (text_or_none(details.get("version")) if details else text_or_none(wanted)) or ""
                exact = EXACT.fullmatch(version.strip())
                origin = "registry"
                if "sdk" in details:
                    origin = "sdk"
                elif "git" in details:
                    origin = "git"
                elif "path" in details:
                    origin = "path"
                elif "hosted" in details:
                    hosted = details["hosted"]
                    origin = _host_origin(hosted if isinstance(hosted, str) else table(hosted).get("url"))
                component = Component("dart", name, exact[0] if exact else None, True, scope,
                                      "medium" if exact else "low" if version not in ("", "any") else "unknown", origin=origin,
                                      specs={version} if version else set(), sources={Source(path, lines.get((section, name), 0))})
                if section == "dependency_overrides" and name in found:
                    component.scope = found[name].scope
                if section != "dev_dependencies" or name not in found:
                    found[name] = component
        return list(found.values())

    def _own(self, folder: str, path: Any) -> bool:
        """Is this a package inside the project itself?"""
        if not isinstance(path, str) or re.match(r"[/\\]|[A-Za-z]:", path):
            return False
        place = join(folder, path)
        return place != ".." and not place.startswith("../") and "pubspec.yaml" in self.project.folders.get(place, ())

    # -- pubspec.lock ---------------------------------------------------------

    def _lockfile(self, result: Result, folder: str, lock: dict[str, Any], manifest: dict[str, Any]) -> None:
        path = join(folder, "pubspec.lock")
        packages = {name: table(p) for name, p in table(lock.get("packages")).items() if isinstance(name, str) and name}
        lines = {m[1]: n for n, line in enumerate(self.project.text(path).splitlines(), 1) if (m := re.match(r"  [\"']?(\w+)[\"']?:\s*$", line))}
        flutter = text_or_none(table(lock.get("sdks")).get("flutter"))
        keys: dict[str, Key] = {}
        own: set[Key] = set()
        roots: dict[str, set[Key]] = {"runtime": set(), "dev": set()}
        for name, package in packages.items():
            source, details = package.get("source"), table(package.get("description"))
            origin = {"git": "git", "path": "path", "sdk": "sdk"}.get(source) or (_host_origin(details.get("url")) if source == "hosted" else "private")
            version = text_or_none(package.get("version"))
            component = Component("dart", name, version, confidence="high" if version else "unknown", origin=origin, sources={Source(path, lines.get(name, 0))})
            if origin == "sdk":  # the lockfile only says 0.0.0 here
                component.version, component.confidence = None, "low" if flutter else "unknown"
                component.specs = {f"Flutter {flutter}"} if flutter else set()
            keys[name] = result.add(component)
            if source == "path" and self._own(folder, details.get("path")):
                own.add(keys[name])
            wanted = str(package.get("dependency") or "")
            if wanted.startswith("direct"):
                roots["dev" if wanted == "direct dev" else "runtime"].add(keys[name])
        has_tree = self._tree(result, folder, packages, keys)
        result.set_scopes(roots, None if has_tree else {key: "runtime" for key in keys.values()})
        if not has_tree and any(not p.get("dependency", "").startswith("direct") for p in packages.values() if isinstance(p.get("dependency"), str)):
            result.warn(path, "This file does not say which package brought in which, so indirect packages are all shown as runtime, even if only "
                              "development tools need them. Run \"flutter pub get\" or \"dart pub get\" to get the full tree.")
        result.drop_own(own)
        result.inputs.add(ScanInput(path, "dart", "pubspec.lock", has_tree))
        for component in self._declared(folder, manifest):
            if component.name not in packages:
                result.add(component)
                result.warn(path, "Out of date: pubspec.yaml asks for packages that are not in it. Run \"flutter pub get\" or \"dart pub get\".")

    def _tree(self, result: Result, folder: str, packages: dict[str, dict[str, Any]], keys: dict[str, Key]) -> bool:
        path = join(folder, GRAPH)
        if not self.project.exists(path):
            return False
        graph = self._read(result, self.project.json, path)
        if graph is None:
            return False
        roots = {r for r in items(graph.get("roots")) if isinstance(r, str)}
        nodes = {n["name"]: n for n in items(graph.get("packages")) if isinstance(n, dict) and isinstance(n.get("name"), str) and n["name"] not in roots}
        if {(n, str(p.get("version"))) for n, p in packages.items()} != {(n, str(p.get("version"))) for n, p in nodes.items()}:
            result.warn(path, "Does not match pubspec.lock, so it was not used for the tree.")
            return False
        for name, node in nodes.items():
            for child in items(node.get("dependencies")):
                if isinstance(child, str) and child in keys and child != name:
                    result.edges.add((keys[name], keys[child]))
        return True


def _host_origin(url: Any) -> str:
    return "registry" if isinstance(url, str) and host_of(url) in PUBLIC_HOSTS else "private"
