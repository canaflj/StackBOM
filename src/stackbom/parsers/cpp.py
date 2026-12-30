"""C and C++ projects: Conan, vcpkg, and what CMake downloads. The files that are programs are only read as text."""
from __future__ import annotations

import re
from typing import Any, Optional

from stackbom.files import items, join, table, text_or_none
from stackbom.models import Component, Result, ScanInput, Source
from stackbom.parsers.base import Reader, line_of

RECIPE = re.compile(r"([a-z0-9_][a-z0-9_+.-]*)/([^@#\s\"']+)(@[^#\s\"']*)?", re.I)
VERSION = re.compile(r"v?\d[\w.+-]*")
FOR_TESTS = {"googletest", "gtest", "catch2", "doctest", "benchmark", "googlebenchmark"}
SECTIONS = {"requires": "runtime", "tool_requires": "build", "build_requires": "build", "test_requires": "dev", "python_requires": "build"}


class CppParser(Reader):
    ecosystem = "conan"
    label = "C and C++"

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        self._conan(result, folder, files)
        if "vcpkg.json" in files:
            self._vcpkg(result, join(folder, "vcpkg.json"))
        for name in sorted(files):
            if name == "CMakeLists.txt" or name.endswith(".cmake"):
                self._cmake(result, join(folder, name))
        return result

    # -- Conan ------------------------------------------------------------------

    def _conan(self, result: Result, folder: str, files: set[str]) -> None:
        asked: dict[str, Component] = {}
        for name in ("conanfile.txt", "conanfile.py"):
            text = self.read(result, self.project.text, join(folder, name)) if name in files else None
            for scope, start, reference in _in_text(text or "") if name.endswith(".txt") else _in_program(text or ""):
                component = _recipe(reference, scope, "medium", Source(join(folder, name), line_of(text or "", start)))
                if component:
                    asked.setdefault(component.name, component)
        lock = self.read(result, self.project.json, join(folder, "conan.lock")) if "conan.lock" in files else None
        if lock is None:
            for component in asked.values():
                result.add(component)
                source = next(iter(component.sources))
                result.inputs.add(ScanInput(source.file, "conan", source.file.rpartition("/")[2], False))
                result.warn(source.file, "No conan.lock could be read, so only the packages named here are listed. Run \"conan lock create .\" to create one.")
            return
        path = join(folder, "conan.lock")
        text = self.project.text(path)
        rows = [(SECTIONS[s], r) for s in SECTIONS for r in items(lock.get(s))]
        rows += [("runtime", table(node).get("ref")) for number, node in table(table(lock.get("graph_lock")).get("nodes")).items() if number != "0"]  # Conan 1; 0 is the project itself
        for scope, reference in rows:
            component = _recipe(reference, scope, "high", Source(path, line_of(text, text.find(reference)))) if isinstance(reference, str) else None
            if component:
                wanted = asked.get(component.name)
                component.direct = wanted is not None or not asked
                component.scope = wanted.scope if wanted else scope
                result.add(component)
        result.inputs.add(ScanInput(path, "conan", "conan.lock", False))

    # -- vcpkg --------------------------------------------------------------------

    def _vcpkg(self, result: Result, path: str) -> None:
        data = self.read(result, self.project.json, path)
        if data is None:
            return
        text = self.project.text(path)
        fixed = {table(o).get("name"): text_or_none(table(o).get("version")) or text_or_none(table(o).get("version-semver")) or text_or_none(table(o).get("version-string"))
                 for o in items(data.get("overrides"))}
        rows = [(d, "optional") for f in table(data.get("features")).values() for d in items(table(f).get("dependencies"))]
        for one, scope in [(d, "runtime") for d in items(data.get("dependencies"))] + rows:
            name = one if isinstance(one, str) else text_or_none(table(one).get("name"))
            if not name:
                continue
            version, least = fixed.get(name), text_or_none(table(one).get("version>="))
            result.add(Component("vcpkg", name, version, True, "build" if table(one).get("host") is True else "dev" if name.lower() in FOR_TESTS else scope,
                                 "high" if version else "low" if least else "unknown", specs={f">={least}"} if least and not version else set(),
                                 sources={Source(path, line_of(text, text.find(f'"{name}"')))}))
        if result.components:
            result.inputs.add(ScanInput(path, "vcpkg", "vcpkg.json", False))
            result.warn(path, "vcpkg.json does not say which versions are used, unless they are under \"overrides\", and does not name the packages that others bring in.")

    # -- CMake --------------------------------------------------------------------

    def _cmake(self, result: Result, path: str) -> None:
        raw = self.read(result, self.project.text, path)
        if raw is None or len(raw) > 2_000_000:
            return
        text = re.sub(r"(?m)#(?!\[).*$", lambda m: " " * len(m[0]) if not re.search(r"\"[^\"\n]*$", raw[raw.rfind("\n", 0, m.start()) + 1:m.start()]) else m[0], raw)
        found = []
        for match in re.finditer(r"(?i)\b(FetchContent_Declare|ExternalProject_Add|CPMAddPackage|CPMFindPackage)\s*\(([^()]*)\)", text):
            words = [w.strip('"') for w in re.findall(r"\"[^\"]*\"|\S+", match[2])]
            found.append((match.start(), _download(match[1].lower().startswith("cpm"), words)))
        for start, one in found:
            if one is None:
                result.warn(path, "Some downloads here are worked out by code, so they are not listed.")
                continue
            name, version, spec, origin = one
            result.add(Component("cmake", name, version, True, "dev" if name.lower() in FOR_TESTS else "runtime", "medium" if version else "low" if spec else "unknown",
                                 origin=origin, specs={spec} if spec and not version else set(), sources={Source(path, line_of(text, start))}))
        if any(one for _, one in found):
            result.inputs.add(ScanInput(path, "cmake", "CMake file", False))
        needed = sorted({m[1] for m in re.finditer(r"(?i)\bfind_package\s*\(\s*([\w.+-]+)", text)} - {"Threads", "PkgConfig", "Git", "Doxygen", "OpenMP"} - {o[0] for _, o in found if o})
        if needed:
            shown = ", ".join(needed[:10]) + (", ..." if len(needed) > 10 else "")
            result.warn(path, f"Uses what is installed on the computer: {shown}. Which versions those are is not known, so they are not listed here.")


def _in_text(text: str) -> list[tuple[str, int, str]]:
    found, scope, position = [], None, 0
    for line in text.splitlines(keepends=True):
        code = line.partition("#")[0].strip() if not re.match(r"\s*[\w+.-]+/[^\s#]+#", line) else line.strip()
        if match := re.fullmatch(r"\[([\w.-]+)\]", code):
            scope = SECTIONS.get(match[1])
        elif code and scope:
            found.append((scope, position, code))
        position += len(line)
    return found


def _in_program(text: str) -> list[tuple[str, int, str]]:
    text = re.sub(r"(?m)(^|\s)#.*$", lambda m: " " * len(m[0]), text)
    found = []
    for match in re.finditer(r"(?<![\w.])(?:self\.)?(requires|tool_requires|build_requires|test_requires|python_requires)\s*(?:=|\()\s*((?:[\[(]?\s*(?:\"[^\"\n]*\"|'[^'\n]*')\s*,?\s*)+)", text):
        found += [(SECTIONS[match[1]], match.start(), one) for one in re.findall(r"[\"']([^\"']+)[\"']", match[2]) if "/" in one]
    return found


def _recipe(reference: str, scope: str, confidence: str, source: Source) -> Optional[Component]:
    match = RECIPE.match(reference.strip())
    if not match:
        return None
    ranged = match[2].startswith("[")
    version = match[2].partition("]")[0] + "]" if ranged else match[2]
    own = match[3] not in (None, "@", "@_/_")  # name/1.0@team/stable: from someone's own server
    return Component("conan", match[1], None if ranged else version, True, "dev" if scope == "runtime" and match[1].lower() in FOR_TESTS else scope, "low" if ranged else confidence,
                     origin="private" if own else "registry", specs={reference.strip().partition("/")[2]} if ranged else set(), sources={source})


def _download(cpm: bool, words: list[str]) -> Optional[tuple[str, Optional[str], str, str]]:
    """(name, version, what was asked for, where from)"""
    if cpm and len(words) == 1:  # "gh:fmtlib/fmt#7.1.3"
        match = re.fullmatch(r"\w+:([\w.-]+/)?([\w.-]+)(?:[#@]([^#@]+))?.*", words[0])
        return _named(match[2], match[3] or "", "git") if match else None
    values: dict[str, Any] = {w.upper(): following for w, following in zip(words, words[1:])}
    name = values.get("NAME") if cpm else words[0] if words else None
    place = values.get("GIT_REPOSITORY") or values.get("GITHUB_REPOSITORY") or values.get("GITLAB_REPOSITORY")
    if cpm and not name and place:
        name = place.rstrip("/").rpartition("/")[2].removesuffix(".git")
    if not name or "$" in name:
        return None
    wanted = values.get("VERSION" if cpm and "VERSION" in values else "GIT_TAG", "")
    if not place and "URL" in values:
        inside = re.search(r"[-_/v](\d+(?:\.\d+)+)", values["URL"])
        return _named(name, inside[1] if inside else "", "url")
    return _named(name, wanted, "git") if place or wanted else None


def _named(name: str, wanted: str, origin: str) -> tuple[str, Optional[str], str, str]:
    version = re.sub(r"^(?:release|version|" + re.escape(name) + r")[-_/]", "", wanted, flags=re.I)
    exact = VERSION.fullmatch(version) and ("." in version) and "$" not in version
    return name, version if exact else None, wanted[:60] if "$" not in wanted else "", origin
