"""Comparing versions. Each package type has its own rules for which one is newer."""
from __future__ import annotations

import re
from itertools import zip_longest
from functools import total_ordering
from typing import Any, Optional

from packaging.version import InvalidVersion, Version

_SEMVER = re.compile(r"v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?")


@total_ordering
class SemVer:
    def __init__(self, text: str):
        match = _SEMVER.fullmatch(text.strip())
        if not match:
            raise ValueError(text)
        self.release = tuple(int(part) for part in match.group(1, 2, 3))
        self.pre = match[4]
        # A version without a pre-release tag is newer than the same one with it. Numbers sort before words.
        parts = [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in self.pre.split(".")] if self.pre else []
        self._order = (self.release, not self.pre, parts)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SemVer) and self._order == other._order

    def __lt__(self, other: "SemVer") -> bool:
        return self._order < other._order

    def __hash__(self) -> int:
        return hash((self.release, self.pre))


class DartVersion(SemVer):
    """Like SemVer, except that 1.0.0+1 is newer than 1.0.0."""

    def __init__(self, text: str):
        super().__init__(text)
        build = text.strip().partition("+")[2]
        self._order += ([(0, int(p), "") if p.isdigit() else (1, 0, p) for p in build.split(".")] if build else [],)


@total_ordering
class MavenVersion:
    """Maven's own order (maven.apache.org/pom.html, "Version Order Specification"), which Gradle projects use too."""

    WORDS = {"alpha": 0, "beta": 1, "milestone": 2, "rc": 3, "cr": 3, "snapshot": 4, "": 5, "final": 5, "ga": 5, "release": 5, "sp": 6}
    SHORT = {"a": "alpha", "b": "beta", "m": "milestone"}

    def __init__(self, text: str):
        text = text.strip().lower()
        if not re.match(r"v?\d", text) or len(text) > 200:
            raise ValueError(text)
        parts: list[tuple[str, Any]] = []
        joint = "-"
        for piece in re.split(r"([.\-_])", text.removeprefix("v")):
            if piece in (".", "-", "_"):
                joint = "." if piece == "." else "-"
                continue
            runs = re.findall(r"\d+|\D+", piece) or ["0"]
            for number, run in enumerate(runs):
                if run in self.SHORT and number + 1 < len(runs):
                    run = self.SHORT[run]
                parts.append((joint if number == 0 else "-", int(run) if run.isdigit() else run))
        self.release = tuple(self._numbers(parts))
        # Endings that mean nothing are dropped, at the end and before each "-": 1.0.0 is 1, and 1.0-rc is 1-rc.
        kept: list[tuple[str, Any]] = []
        for joint, value in reversed(parts):
            if (not kept or kept[-1][0] == "-" or isinstance(kept[-1][1], str)) and (value == 0 or not isinstance(value, int) and self.WORDS.get(value) == 5):
                continue
            kept.append((joint, value))
        self.parts = kept[::-1]
        self.stable = not any(isinstance(v, str) and (self.WORDS.get(v, 5) < 5 or v in ("dev", "eap", "pre", "preview", "canary", "nightly", "test", "a", "b", "m"))
                              for _, v in parts)

    @staticmethod
    def _numbers(parts: list[tuple[str, Any]]) -> Any:
        for _, value in parts:
            if not isinstance(value, int):
                return
            yield value

    @classmethod
    def _rank(cls, part: tuple[str, Any]) -> tuple[Any, ...]:
        joint, value = part
        if isinstance(value, int):
            return (2 if joint == "." else 1, value, "")
        return (0, cls.WORDS.get(value, 7), "" if value in cls.WORDS else value)

    def _compare(self, other: "MavenVersion") -> int:
        for a, b in zip_longest(self.parts, other.parts):
            a = a or (b[0], 0 if b[0] == "." and isinstance(b[1], int) else "")
            b = b or (a[0], 0 if a[0] == "." and isinstance(a[1], int) else "")
            x, y = self._rank(a), self._rank(b)
            if x != y:
                return -1 if x < y else 1
        return 0

    def __eq__(self, other: object) -> bool:
        return isinstance(other, MavenVersion) and self._compare(other) == 0

    def __lt__(self, other: "MavenVersion") -> bool:
        return self._compare(other) < 0

    def __hash__(self) -> int:
        return hash(tuple(self._rank(p) for p in self.parts))


class NuGetVersion(SemVer):
    """Like SemVer, but with one to four numbers, and 1.0 is 1.0.0.0. Capitals make no difference."""

    def __init__(self, text: str):
        match = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})(-[0-9a-z.-]+)?(?:\+[0-9a-z.-]+)?", text.strip().lower(), re.A)
        if not match:
            raise ValueError(text)
        numbers = [int(part) for part in match[1].split(".")]
        super().__init__("0.0.0" + (match[2] or ""))
        self.release = tuple(numbers + [0] * (4 - len(numbers)))
        self._order = (self.release, *self._order[1:])


@total_ordering
class GemVersion:
    """RubyGems: a version with a letter in it comes before the same one without."""

    def __init__(self, text: str):
        text = text.strip().replace("-", ".pre.")
        if not re.fullmatch(r"\d+(\.[0-9A-Za-z]+)*", text, re.A) or len(text) > 200:
            raise ValueError(text)
        parts = [int(p) if p.isdigit() else p for p in re.findall(r"\d+|[A-Za-z]+", text)]
        first = next((n for n, p in enumerate(parts) if isinstance(p, str)), len(parts))
        self.release, self.stable = tuple(parts[:first]), first == len(parts)
        self._order = tuple(self._trimmed(parts[:first]) + self._trimmed(parts[first:]))

    @staticmethod
    def _trimmed(parts: list[Any]) -> list[Any]:
        while parts and parts[-1] == 0:
            parts = parts[:-1]
        return parts

    def __eq__(self, other: object) -> bool:
        return isinstance(other, GemVersion) and self._order == other._order

    def __lt__(self, other: "GemVersion") -> bool:
        for a, b in zip_longest(self._order, other._order, fillvalue=0):
            if a != b:
                return isinstance(a, str) if isinstance(a, str) != isinstance(b, str) else a < b
        return False

    def __hash__(self) -> int:
        return hash(self._order)


RULES = {"python": Version, "npm": SemVer, "dart": DartVersion, "maven": MavenVersion, "gradle": MavenVersion, "nuget": NuGetVersion,
         "go": SemVer, "cargo": SemVer, "composer": MavenVersion, "gem": GemVersion,  # Composer's words (beta, RC, patch) sort as in Maven
         "hex": SemVer, "swift": SemVer, "conan": MavenVersion, "vcpkg": MavenVersion, "cmake": MavenVersion}


def parse(ecosystem: str, text: Optional[str]) -> Any:
    """A comparable version, or None when the text is not one."""
    if not text:
        return None
    try:
        return RULES[ecosystem](text)
    except (InvalidVersion, ValueError, KeyError):
        return None


def update_kind(ecosystem: str, current: Optional[str], latest: Optional[str]) -> Optional[str]:
    """major, minor or patch when `latest` is newer; "current" when it is not; None when unknown."""
    a, b = parse(ecosystem, current), parse(ecosystem, latest)
    if a is None or b is None:
        return None
    if b <= a:
        return "current"
    old, new = (tuple(v.release) + (0, 0, 0) for v in (a, b))
    return "major" if new[0] != old[0] else "minor" if new[1] != old[1] else "patch"


def check_ranges(ecosystem: str, version: str, affected: dict[str, Any]) -> tuple[Optional[bool], Optional[str], str]:
    """Is `version` inside an advisory's own ranges?

    Returns (yes / no / cannot tell, first fixed version, the range as text).
    """
    current = parse(ecosystem, version)
    listed = affected.get("versions") or []
    inside: Optional[bool] = True if version in listed else None
    fixes: list[tuple[Any, str]] = []
    texts: list[str] = []
    for one_range in affected.get("ranges") or []:
        if one_range.get("type") not in ("ECOSYSTEM", "SEMVER"):
            continue
        events = []
        for event in one_range.get("events") or []:
            for kind, value in event.items():
                events.append((kind, str(value), None if value == "0" else parse(ecosystem, str(value))))
        texts.append(_range_text(events))
        if current is None or any(value is None and (kind != "introduced" or text != "0") for kind, text, value in events):
            continue
        vulnerable = False
        for kind, text, value in sorted(events, key=lambda e: (e[2] is not None, e[2]) if e[2] is not None else (False, 0)):
            if kind == "introduced" and (value is None or current >= value):
                vulnerable = True
            elif kind == "fixed" and current >= value or kind == "last_affected" and current > value:
                vulnerable = False
        if vulnerable:
            fixes += [(value, text) for kind, text, value in events if kind == "fixed" and value > current]
        inside = bool(inside) or vulnerable
    return inside, min(fixes)[1] if fixes else None, "; ".join(t for t in texts if t)


def _range_text(events: list[tuple[str, str, Any]]) -> str:
    signs = {"introduced": ">=", "fixed": "<", "last_affected": "<="}
    parts = [f"{signs[kind]} {text}" for kind, text, _ in events if kind in signs and not (kind == "introduced" and text == "0")]
    return ", ".join(parts) or "all versions"
