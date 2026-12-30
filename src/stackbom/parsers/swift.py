"""Swift packages: Package.resolved (also inside an Xcode project), Package.swift and project.pbxproj. The last two are only read as text."""
from __future__ import annotations

import re
from typing import Any, Optional

from stackbom.files import items, join, table, text_or_none
from stackbom.models import Component, Result, ScanInput, Source
from stackbom.parsers.base import Reader, line_of

PACKAGE = re.compile(r"\.package\s*\(\s*(?:name:\s*\"[^\"]*\"\s*,\s*)?url:\s*\"([^\"]+)\"\s*,?([^)]*(?:\([^)]*\)[^)]*)?)\)")


class SwiftParser(Reader):
    ecosystem = "swift"
    label = "Swift"
    asked: Optional[set[str]] = None
    resolved: Optional[set[str]] = None

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        if "Package.resolved" in files:
            path = join(folder, "Package.resolved")
            data = self.read(result, self.project.json, path)
            if data is not None:
                text, asked = self.project.text(path), self._asked()
                for address, state in _pins(data):
                    name, origin = _place(address)
                    version = text_or_none(state.get("version"))
                    other = text_or_none(state.get("branch")) or (text_or_none(state.get("revision")) or "")[:12]
                    result.add(Component("swift", name, version, name.lower() in asked or not asked, "runtime", "high" if version else "low" if other else "unknown", origin=origin,
                                         specs=set() if version or not other else {other}, sources={Source(path, line_of(text, text.find(address)))}))
                result.inputs.add(ScanInput(path, "swift", "Package.resolved", False))
        elif "Package.swift" in files:
            path = join(folder, "Package.swift")
            text = _without_comments(self.read(result, self.project.text, path) or "")
            for match in PACKAGE.finditer(text):
                name, origin = _place(match[1])
                if name.lower() in self._resolved():
                    continue  # the app that uses this package has the exact version
                exact = re.search(r"(?:\bexact:|\.exact\()\s*\"([\w.+-]+)\"", match[2])
                wanted = " ".join(match[2].split()).strip(" ,")
                result.add(Component("swift", name, exact[1] if exact else None, True, "runtime", "medium" if exact else "low" if wanted else "unknown", origin=origin,
                                     specs=set() if exact or not wanted else {wanted[:100]}, sources={Source(path, line_of(text, match.start()))}))
            if result.components:
                result.inputs.add(ScanInput(path, "swift", "Package.swift", False))
                result.warn(path, "No Package.resolved could be read, so only the packages named in Package.swift are listed. Run \"swift package resolve\" to create one.")
        return result

    def _asked(self) -> set[str]:
        """What the project's own files ask for. The rest was brought in by other packages."""
        if self.asked is None:
            self.asked = set()
            for folder, files in self.project.folders.items():
                for name, pattern in (("Package.swift", PACKAGE), ("project.pbxproj", re.compile(r"\brepositoryURL\s*=\s*\"([^\"]+)\""))):
                    text = self.quietly(self.project.text, join(folder, name)) if name in files else None
                    self.asked |= {_place(m[1])[0].lower() for m in pattern.finditer(_without_comments(text) if name == "Package.swift" and text else text or "")}
        return self.asked

    def _resolved(self) -> set[str]:
        if self.resolved is None:
            self.resolved = {_place(address)[0].lower() for folder, files in self.project.folders.items() if "Package.resolved" in files
                             for address, _ in _pins(self.quietly(self.project.json, join(folder, "Package.resolved")) or {})}
        return self.resolved


def _pins(data: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    pins = items(data.get("pins")) or items(table(data.get("object")).get("pins"))  # the second is from before Swift 5.6
    found = [(text_or_none(table(p).get("location")) or text_or_none(table(p).get("repositoryURL")), table(table(p).get("state"))) for p in pins]
    return [(address, state) for address, state in found if address]


def _place(address: str) -> tuple[str, str]:
    """"https://github.com/apple/swift-nio.git" -> "github.com/apple/swift-nio", and where that is."""
    own_key = re.match(r"(?:ssh://)?[\w.-]+@", address)  # needs someone's own key, so it is probably not public
    name = re.sub(r"^(?:\w+://)?(?:[^/@\s]*@)?", "", address.strip()).split("?")[0].removesuffix("/").removesuffix(".git")
    name = re.sub(r"^([\w.-]+):(?!\d+/)", r"\1/", name)
    host, _, rest = name.partition("/")
    if not re.match(r"\w+://|[\w.-]+@", address):
        return address.rstrip("/").replace("\\", "/").rpartition("/")[2] or address, "path"
    return f"{host.lower()}/{rest}", "private" if own_key else "registry" if host.lower() in ("github.com", "www.github.com") else "git" if host.lower() in ("gitlab.com", "bitbucket.org") else "private"


def _without_comments(text: str) -> str:
    return re.sub(r"(?m)(?<!:)//.*$", "", text)
