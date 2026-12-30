"""What a scan produces."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Optional

# Strongest first. When the same component is found twice, the stronger value wins.
CONFIDENCE = ("high", "medium", "low", "unknown")
SCOPES = ("runtime", "optional", "dev", "build", "unknown")

# Where a package comes from. Only "registry" (the public one) may ever be looked up online.
ORIGINS = ("registry", "private", "git", "url", "path", "sdk")

Key = tuple[str, str, str]


@dataclass(frozen=True, order=True)
class Source:
    file: str
    line: int = 0  # 0 = the line is not known


@dataclass(frozen=True)
class Platform:
    """Maven: where to look for a version that the project's own files leave to a parent or BOM from the public registry."""
    parent: Optional[tuple[str, str]] = None  # name and version
    boms: tuple[tuple[str, str], ...] = ()
    properties: tuple[tuple[str, str], ...] = ()
    wanted: str = ""  # the version as written, if it uses a property that is set there


@dataclass
class Component:
    ecosystem: str
    name: str
    version: Optional[str] = None
    direct: bool = False
    scope: str = "unknown"
    confidence: str = "unknown"
    licence: Optional[str] = None
    origin: str = "registry"
    specs: set[str] = field(default_factory=set)
    extras: set[str] = field(default_factory=set)  # Python only: the optional parts asked for, as in uvicorn[standard]
    sources: set[Source] = field(default_factory=set)
    platform: Optional[Platform] = None

    @property
    def key(self) -> Key:
        return (self.ecosystem, self.name, self.version or "")

    def merge(self, other: "Component") -> None:
        self.direct = self.direct or other.direct
        self.scope = min(self.scope, other.scope, key=SCOPES.index)
        self.confidence = min(self.confidence, other.confidence, key=CONFIDENCE.index)
        self.licence = self.licence or other.licence
        if self.origin == "registry":  # any sign that it is not public wins
            self.origin = other.origin
        self.specs |= other.specs
        self.extras |= other.extras
        self.sources |= other.sources
        self.platform = self.platform or other.platform


@dataclass(frozen=True, order=True)
class ScanWarning:
    file: str
    message: str


@dataclass(frozen=True, order=True)
class ScanInput:
    """A file (or environment) the results were read from."""
    file: str
    ecosystem: str
    kind: str       # e.g. "uv.lock", "package.json"
    has_tree: bool  # does it record which package brought in which?


@dataclass
class Result:
    components: dict[Key, Component] = field(default_factory=dict)
    edges: set[tuple[Key, Key]] = field(default_factory=set)
    warnings: set[ScanWarning] = field(default_factory=set)
    inputs: set[ScanInput] = field(default_factory=set)

    def add(self, component: Component) -> Key:
        existing = self.components.get(component.key)
        if existing is None:
            self.components[component.key] = component
        else:
            existing.merge(component)
        return component.key

    def set_version(self, key: Key, version: str, confidence: str) -> None:
        """Fill in a version that was not known when the files were read."""
        component = self.components.pop(key)
        component.version, component.confidence = version, confidence
        new = self.add(component)
        self.edges = {(new if a == key else a, new if b == key else b) for a, b in self.edges}

    def warn(self, file: str, message: str) -> None:
        self.warnings.add(ScanWarning(file, message))

    def merge(self, other: "Result") -> None:
        for component in other.components.values():
            self.add(component)
        self.edges |= other.edges
        self.warnings |= other.warnings
        self.inputs |= other.inputs

    def set_scopes(self, roots: dict[str, set[Key]], fallback: Optional[dict[Key, str]] = None) -> None:
        """Mark roots as direct, and give every component the strongest scope that reaches it."""
        children: dict[Key, list[Key]] = {}
        for parent, child in self.edges:
            children.setdefault(parent, []).append(child)
        done: set[Key] = set()
        for scope in SCOPES:
            queue = deque(roots.get(scope, ()))
            for key in queue:
                self.components[key].direct = True
            while queue:
                key = queue.popleft()
                if key in done:
                    continue
                done.add(key)
                self.components[key].scope = scope
                queue.extend(children.get(key, ()))
        for key, scope in (fallback or {}).items():
            if key not in done:
                self.components[key].scope = scope

    def drop_own(self, own: set[Key]) -> None:
        """Take the project's own code out of the list. What it uses is then used by the project directly."""
        for parent, child in self.edges:
            if parent in own:
                self.components[child].direct = True
        self.edges = {(a, b) for a, b in self.edges if a not in own and b not in own}
        for key in own:
            del self.components[key]

    def without_parent(self, keys: Iterable[Key]) -> set[Key]:
        brought_in = {child for parent, child in self.edges if parent != child}
        return {key for key in keys if key not in brought_in}
