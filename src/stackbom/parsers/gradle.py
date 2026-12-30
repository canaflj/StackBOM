"""Android and other Gradle projects: gradle.lockfile, version catalogs and build files.

Build files are programs. They are never run, only searched for the usual ways to name a package, so
anything that is worked out while Gradle runs cannot be seen. Lines that look like a dependency but could
not be understood are reported.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from stackbom.files import Project, UnreadableFile, host_of, items, join, table, text_or_none
from stackbom.models import Component, Key, Result, ScanInput, Source

MAX_BUILD_FILE = 1024 * 1024
OWN_BUILD_CODE = {"buildsrc", "build-logic", "buildlogic", "build-conventions", "build-plugins"}
PUBLIC_HOSTS = {"repo1.maven.org", "repo.maven.apache.org", "maven.google.com", "dl.google.com", "plugins.gradle.org", "repo.gradle.org",
                "oss.sonatype.org", "s01.oss.sonatype.org", "central.sonatype.com", "jcenter.bintray.com", "storage.googleapis.com",
                "repo.spring.io", "maven.pkg.jetbrains.space", "androidx.dev", "jitpack.io", "www.jitpack.io"}
# When a private source is in use too, only these are sure to be public.
WELL_KNOWN = ("androidx.", "android.arch.", "com.android.", "com.google.", "org.jetbrains.", "com.squareup.", "io.coil-kt", "junit", "org.junit",
              "org.apache.", "com.fasterxml.", "org.springframework.", "io.ktor", "com.github.bumptech.", "org.slf4j", "org.mockito", "io.mockk",
              "io.reactivex.", "com.facebook.", "io.insert-koin", "com.jakewharton.", "org.robolectric", "io.grpc", "io.netty", "ch.qos.logback",
              "commons-io", "commons-codec", "org.hamcrest", "org.assertj", "com.airbnb.", "io.gitlab.arturbosch.")
CONFIGURATION = (r"\w*(?:implementation|api|compileonly|runtimeonly|compileonlyapi|classpath|annotationprocessor|kapt|ksp|kspandroid|coreLibraryDesugaring|"
                 r"debugCompile|releaseCompile|testCompile|androidTestCompile|compile|provided)")
NOT_CONFIGURATION = {"platform", "enforcedplatform", "testfixtures", "project", "exclude", "because", "kotlin", "version", "constraints", "println", "files",
                     "from", "val", "var", "def", "if", "for", "return", "strictly", "require", "prefer", "module", "group", "name", "url", "add", "substitute", "using"}
COORDINATE = r"[\w.\-]+:[\w.\-]+"
START = re.compile(rf"(?:^|[;{{\n])[ \t]*(?:add[ \t]*\([ \t]*[\"'](?P<added>\w+)[\"'][ \t]*,|[\"']?(?P<known>{CONFIGURATION})\b[\"']?(?=[ \t]*[ \t(])|"
                   rf"[\"']?(?P<other>[A-Za-z]\w*)[\"']?[ \t]*[ \t(][ \t]*(?=(?:platform[ \t]*\([ \t]*)?(?:[\"']{COORDINATE}|libs\.)))", re.I)
LITERAL = re.compile(rf"([\"'])({COORDINATE}(?::[^\"'\n]*)?)\1")
PARTS = re.compile(r"\bgroup\s*[:=]\s*[\"']([\w.\-]+)[\"']\s*,\s*(?:name|module)\s*[:=]\s*[\"']([\w.\-]+)[\"'](?:\s*,\s*version\s*[:=]\s*([\"'][^\"'\n]+[\"']|[\w.]+))?")
KOTLIN = re.compile(r"\bkotlin\s*\(\s*[\"']([\w\-]+)[\"'](?:\s*,\s*([\"'][^\"'\n]+[\"']|[\w.]+))?\s*\)")
RICH = re.compile(r"\s*\)?\s*\{\s*version\s*\{\s*(?:strictly|require|prefer)\s*\(?\s*[\"']([^\"'\n]+)")
NO_PACKAGE = re.compile(r"\b(?:project|files|fileTree|gradleApi|localGroovy|gradleTestKit|gradleKotlinDsl|npm|cocoapods)\s*\(|\bprojects\.")
PLUGIN = re.compile(r"\b(?:id\s*\(?\s*[\"'](?P<id>[\w.\-]+)[\"']|kotlin\s*\(\s*[\"'](?P<kotlin>[\w.\-]+)[\"'])\s*\)?[ \t]*(?:\.?version[ \t]*\(?[ \t]*(?P<version>[\"'][^\"'\n]+[\"']|[\w.]+))?")


@dataclass
class Library:
    name: str
    version: Optional[str]
    line: int
    used: bool = False


@dataclass
class Catalog:
    path: str
    libraries: dict[str, Library] = field(default_factory=dict)
    plugins: dict[str, Library] = field(default_factory=dict)
    bundles: dict[str, list[str]] = field(default_factory=dict)
    versions: dict[str, str] = field(default_factory=dict)


@dataclass
class Build:
    """One Gradle build: the folder with its settings file, and everything below it."""
    folder: str
    files: dict[str, str] = field(default_factory=dict)       # build files without comments
    values: dict[str, set[str]] = field(default_factory=dict)  # texts given to a name, to fill in $versions
    catalogs: dict[str, Catalog] = field(default_factory=dict)
    private: bool = False
    jitpack: bool = False
    private_groups: set[str] = field(default_factory=set)
    locked: dict[str, dict[str, list[Key]]] = field(default_factory=dict)  # folder -> package -> its locked versions


class GradleParser:
    ecosystem = "maven"
    label = "Gradle"

    def __init__(self, project: Project):
        self.project = project
        self.places = {folder: found for folder, files in project.folders.items() if (found := {n for n in files if _is_gradle(folder, n)})}
        self.done: set[str] = set()

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        if folder in self.done or not any(_is_build_file(n) or n.endswith(".lockfile") for n in self.places.get(folder, ())):
            return result
        inner = [p for p in self.places if p != folder and _is_root(self.places[p]) and _inside(p, folder)]
        members = [p for p in self.places if _inside(p, folder) and p not in self.done and not any(_inside(p, i) for i in inner)]
        self.done.update(members)
        self._build(result, folder, members)
        return result

    # -- one build ------------------------------------------------------------

    def _build(self, result: Result, folder: str, members: list[str]) -> None:
        build = Build(folder)
        above = folder
        while True:  # a build inside another one usually borrows its catalog
            for place in (above, join(above, "gradle")):
                for name in sorted(self.places.get(place, ())):
                    if name.endswith(".versions.toml") and name[:-14] not in build.catalogs:
                        catalog = self._catalog(result, join(place, name))
                        if catalog:
                            build.catalogs[name[:-14]] = catalog
            if not above:
                break
            above = above.rpartition("/")[0]
        for member in members:
            for name in sorted(self.places[member]):
                path = join(member, name)
                try:
                    if name.endswith(".lockfile"):
                        self._lockfile(result, build, member, path)
                    elif name == "gradle.properties":
                        for key, value in re.findall(r"(?m)^[ \t]*([\w.\-]+)[ \t]*[=:][ \t]*(\S+)[ \t]*$", self._limited(path)):
                            build.values.setdefault(key.rpartition(".")[2], set()).add(value)
                    elif _is_build_file(name) or name.endswith((".kt", ".java")):
                        build.files[path] = without_comments(self._limited(path))
                    elif name.endswith((".jar", ".aar")):
                        self._local_file(result, path)
                except UnreadableFile as error:
                    result.warn(path, str(error))
        for text in build.files.values():
            _collect_values(build, text)
            _collect_sources(build, text)
        before = len(result.components)
        for path, text in build.files.items():
            if path.endswith((".kt", ".java")):
                self._lookups_in_code(result, build, path, text)
                continue
            used = self._dependencies(result, build, path, text)
            used = self._plugins(result, build, path, text) or used
            if used:
                result.inputs.add(ScanInput(path, "maven", path.rpartition("/")[2], False))
        for catalog in build.catalogs.values():
            if any(_inside(catalog.path, m) for m in members) or _inside(catalog.path, folder):
                result.inputs.add(ScanInput(catalog.path, "maven", "Version catalog", False))
                for library in catalog.libraries.values():
                    if not library.used and library.name not in {c.name for c in result.components.values()}:
                        self._add(result, build, library.name, library.version, None, "unknown", Source(catalog.path, library.line), direct=False)
        if len(result.components) > before and not build.locked:
            result.warn(folder or ".", "No gradle.lockfile, so only the packages named in the build files are listed. The ones they bring in are missing. "
                                       "Turning on Gradle's \"dependency locking\" creates this file.")

    def _limited(self, path: str) -> str:
        text = self.project.text(path)
        if len(text) > MAX_BUILD_FILE:
            raise UnreadableFile("Too large for a build file, so it was not read.")
        return text

    # -- lockfiles --------------------------------------------------------------

    def _lockfile(self, result: Result, build: Build, folder: str, path: str) -> None:
        name = path.rpartition("/")[2]
        if folder.endswith("dependency-locks"):  # the older layout: one file per use, in gradle/dependency-locks
            folder = folder.removesuffix("dependency-locks").rstrip("/").removesuffix("gradle").rstrip("/")
        locked = build.locked.setdefault(folder, {})
        for number, line in enumerate(self.project.text(path).splitlines(), 1):
            match = re.fullmatch(rf"({COORDINATE}):([^:=\s]+)(?:=(.*))?", line.strip())
            if not match:
                if line.strip() and not line.startswith(("#", "empty=")):
                    result.warn(path, "Some lines could not be read.")
                continue
            uses = [u for u in (match[3] or name.removesuffix(".lockfile")).split(",") if u]
            scope = "build" if name.startswith("buildscript") else min((_locked_scope(u) for u in uses), key=("runtime", "dev", "build").index)
            component = Component("maven", match[1], match[2], scope=scope, confidence="high", sources={Source(path, number)})
            locked.setdefault(match[1], []).append(result.add(component))
        result.inputs.add(ScanInput(path, "maven", "gradle.lockfile", False))

    # -- version catalogs -------------------------------------------------------

    def _catalog(self, result: Result, path: str) -> Optional[Catalog]:
        try:
            data = self.project.toml(path)
        except UnreadableFile as error:
            result.warn(path, str(error))
            return None
        lines: dict[tuple[str, str], int] = {}
        section = ""
        for number, line in enumerate(self.project.text(path).splitlines(), 1):
            title, entry = re.match(r"\s*\[([\w.]+)\]", line), re.match(r"\s*[\"']?([\w.\-]+)[\"']?\s*=", line)
            section = title[1] if title else section
            if entry:
                lines.setdefault((section, entry[1]), number)
        catalog = Catalog(path)
        for name, value in table(data.get("versions")).items():
            version = _rich_version(value)
            if version:
                catalog.versions[_alias(name)] = version

        def version_of(value: Any) -> Optional[str]:
            reference = text_or_none(table(value).get("ref"))
            return catalog.versions.get(_alias(reference)) if reference else _rich_version(value)
        for name, value in table(data.get("libraries")).items():
            entry = table(value)
            if isinstance(value, str):
                group, _, rest = value.partition(":")
                artifact, _, version = rest.partition(":")
                module = f"{group}:{artifact}"
            else:
                module, version = text_or_none(entry.get("module")) or f"{entry.get('group')}:{entry.get('name')}", version_of(entry.get("version"))
            if re.fullmatch(COORDINATE, module):
                catalog.libraries[_alias(name)] = Library(module, version or None, lines.get(("libraries", name), 0))
        for name, value in table(data.get("plugins")).items():
            entry = table(value)
            plugin, _, version = value.partition(":") if isinstance(value, str) else (str(entry.get("id")), "", version_of(entry.get("version")))
            if re.fullmatch(r"[\w.\-]+", plugin):
                catalog.plugins[_alias(name)] = Library(plugin, version or None, lines.get(("plugins", name), 0))
        for name, value in table(data.get("bundles")).items():
            catalog.bundles[_alias(name)] = [_alias(v) for v in items(value) if isinstance(v, str)]
        return catalog

    # -- build files ------------------------------------------------------------

    def _dependencies(self, result: Result, build: Build, path: str, text: str) -> bool:
        used = False
        missed: list[int] = []
        names = "|".join(re.escape(n) for n in build.catalogs) or "libs"
        reference = re.compile(rf"(?<![\w.\"'])({names})\.([A-Za-z][\w.]*)")
        for begin, end, before in _blocks(text, "dependencies"):
            block = _blank_blocks(text[begin:end], "constraints")
            in_test = bool(re.search(r"\b\w*Test\w*\b[^{}]*(?:\{\s*)?$", before))
            starts = [m for m in START.finditer(block) if (m["added"] or m["known"] or m["other"]).lower() not in NOT_CONFIGURATION]
            has_platform = re.search(r"\b(enforcedP|p)latform\s*\(", block) is not None
            for number, start in enumerate(starts):
                configuration = start["added"] or start["known"] or start["other"]
                part = block[start.end():starts[number + 1].start() if number + 1 < len(starts) else len(block)]
                offset = begin + start.end()
                scope = "build" if _is_own_build_code(path) else "dev" if in_test else _scope(configuration)
                found = list(self._packages(build, reference, part))
                for position, name, version, spec, sure, extra in found:
                    line = text.count("\n", 0, offset + position) + 1
                    is_platform = re.search(r"latform\s*\(\s*$", part[:position]) is not None
                    if version is None and spec is None and has_platform:
                        spec = "version set by a platform (BOM)"
                    self._declare(result, build, path, name, version, spec, "build" if is_platform else scope, {Source(path, line), *extra}, sure)
                used = used or bool(found)
                if not found and not NO_PACKAGE.search(part) and start["known"] and part.strip(" \t\n()\"'"):
                    missed.append(text.count("\n", 0, offset) + 1)
        if missed:
            shown = ", ".join(map(str, missed[:8])) + (", ..." if len(missed) > 8 else "")
            result.warn(path, f"Some dependencies here are worked out by code, so they are not listed. See line {shown}.")
        return used

    def _packages(self, build: Build, reference: re.Pattern[str], part: str) -> Iterable[tuple[int, str, Optional[str], Optional[str], bool, set[Source]]]:
        """Every package named in one statement: position, name, version, what was asked for, whether the version is written right there, more sources."""
        for match in LITERAL.finditer(part):
            if re.search(r"\b(?:because|project)\s*\(\s*$|\bpath\s*[:=]\s*$", part[:match.start()][-40:]):
                continue
            name, _, version = _split(match[2])
            if not version:
                rich, plus = RICH.match(part, match.end()), re.match(r"\s*\+\s*([\w.\[\]\"']+)", part[match.end():match.end() + 200])
                version = rich[1] if rich else f"${{{plus[1]}}}" if plus and match[2].endswith(":") else ""
            yield (match.start(), name, *_known(build, version), set())
        for match in PARTS.finditer(part):
            yield (match.start(), f"{match[1]}:{match[2]}", *_known(build, _quoted_or_name(match[3])), set())
        for match in KOTLIN.finditer(part):
            yield (match.start(), f"org.jetbrains.kotlin:kotlin-{match[1]}", *_known(build, _quoted_or_name(match[2])), set())
        for match in reference.finditer(part):
            catalog, alias = build.catalogs.get(match[1]), re.sub(r"\.(get|asProvider)$", "", match[2])
            if not catalog or alias.startswith(("versions.", "plugins.")):
                continue
            for one in catalog.bundles.get(alias[8:], []) if alias.startswith("bundles.") else [alias]:
                library = catalog.libraries.get(one)
                if library:
                    library.used = True
                    yield (match.start(), library.name, *_known(build, library.version or ""), {Source(catalog.path, library.line)})
        for match in re.finditer(r"\b[a-z]\w*\(\s*[\"']([\w.\-]+)[\"']\s*\)", part):  # a helper that asks the catalog by name: lib("okhttp")
            for catalog in build.catalogs.values():
                library = catalog.libraries.get(_alias(match[1]))
                if library:
                    library.used = True
                    yield (match.start(), library.name, *_known(build, library.version or ""), {Source(catalog.path, library.line)})
        for match in re.finditer(r"(?<![\w.\"'$])[A-Z]\w*(?:\.\w+)+", part):  # Deps.okhttp, kept as text in buildSrc
            for value in _single(build, match[0].rpartition(".")[2]):
                if re.fullmatch(rf"{COORDINATE}(:.*)?", value):
                    name, _, version = _split(value)
                    version, spec, _ = _known(build, version)
                    yield match.start(), name, version, spec, False, set()

    def _lookups_in_code(self, result: Result, build: Build, path: str, text: str) -> None:
        """Build code that asks the catalog by name: add("implementation", libs.findLibrary("x").get())"""
        for match in re.finditer(r"\bfind(Library|Bundle)\(\s*\"([\w.\-]+)\"", text):
            line = text[text.rfind("\n", 0, match.start()) + 1:match.start()]
            for catalog in build.catalogs.values():
                alias = _alias(match[2])
                for one in catalog.bundles.get(alias, []) if match[1] == "Bundle" else [alias]:
                    library = catalog.libraries.get(one)
                    if library:
                        library.used = True
                        self._declare(result, build, path, library.name, *_known(build, library.version or "")[:2], "dev" if re.search("test|debug", line, re.I) else "runtime",
                                      {Source(path, text.count("\n", 0, match.start()) + 1), Source(catalog.path, library.line)}, True)

    def _plugins(self, result: Result, build: Build, path: str, text: str) -> bool:
        used = False
        for begin, end, _ in _blocks(text, "plugins"):
            block = text[begin:end]
            found = [(m.start(), m["id"] or f"org.jetbrains.kotlin.{m['kotlin']}", _quoted_or_name(m["version"]), set()) for m in PLUGIN.finditer(block)]
            for match in re.finditer(r"\balias\s*\(?\s*(\w+)\.plugins\.([\w.]+)", block):
                library = build.catalogs[match[1]].plugins.get(match[2]) if match[1] in build.catalogs else None
                if library:
                    found.append((match.start(), library.name, library.version or "", {Source(build.catalogs[match[1]].path, library.line)}))
            for position, name, version, extra in found:
                # Without a version it is built in, part of the project, or already listed where its version is.
                if not version or "." not in name or name.startswith("dev.flutter."):
                    continue
                used = True
                version, spec, sure = _known(build, version)
                self._add(result, build, name, version, spec, "build", Source(path, text.count("\n", 0, begin + position) + 1), extra, sure=sure, ecosystem="gradle")
        return used

    # -- adding packages ----------------------------------------------------------

    def _declare(self, result: Result, build: Build, path: str, name: str, version: Optional[str], spec: Optional[str], scope: str, sources: set[Source], sure: bool) -> None:
        """A package a build file asks for. The lockfile knows its real version, if there is one."""
        locked = build.locked.get(path.rpartition("/")[0], {}).get(name)
        for key in locked or ():
            result.components[key].direct = True
            result.components[key].sources |= sources
        if not locked:
            first, *rest = sorted(sources)
            self._add(result, build, name, version, spec, scope, first, set(rest), sure=sure)

    def _add(self, result: Result, build: Build, name: str, version: Optional[str], spec: Optional[str], scope: str, source: Source, more: Iterable[Source] = (),
             direct: bool = True, sure: bool = True, ecosystem: str = "maven") -> None:
        if version and spec is None and not _is_exact(version):
            version, spec = None, version
        is_range = bool(spec) and "$" not in spec and "(BOM)" not in spec
        result.add(Component(ecosystem, name, version, direct, scope, ("medium" if sure else "low") if version else "low" if is_range else "unknown",
                             origin=_origin(build, name), specs={spec} if spec else set(), sources={source, *more}))

    def _local_file(self, result: Result, path: str) -> None:
        stem = path.rpartition("/")[2].rpartition(".")[0]
        version = re.search(r"-v?(\d[\w.]*(?:-[\w.]+)?)$", stem)
        result.add(Component("maven", stem[:version.start()] if version else stem, version[1] if version else None, True, "runtime",
                             "medium" if version else "unknown", origin="path", sources={Source(path)}))
        result.inputs.add(ScanInput(path, "maven", "Local library", False))


# -- which files matter -------------------------------------------------------

def _is_build_file(name: str) -> bool:
    return name.endswith((".gradle", ".gradle.kts"))


def _is_root(files: set[str]) -> bool:
    return "settings.gradle" in files or "settings.gradle.kts" in files


def _is_own_build_code(path: str) -> bool:
    return any(part.lower() in OWN_BUILD_CODE for part in path.split("/"))


def _is_gradle(folder: str, name: str) -> bool:
    if _is_build_file(name) or name.endswith((".versions.toml", "gradle.lockfile")) or name == "gradle.properties":
        return True
    last = folder.rpartition("/")[2]
    return (name.endswith(".lockfile") and last == "dependency-locks" or name.endswith((".jar", ".aar")) and last == "libs"
            or name.endswith((".kt", ".java")) and _is_own_build_code(folder))


def _inside(path: str, folder: str) -> bool:
    return not folder or path == folder or path.startswith(folder + "/")


# -- reading Gradle's languages -----------------------------------------------

def without_comments(text: str) -> str:
    """Comments become spaces, so that positions and line numbers stay the same."""
    found, place = [], 0
    for_next = re.compile(r"\"\"\"|'''|\"|'|//|/\*")
    while match := for_next.search(text, place):
        found.append(text[place:match.start()])
        kind, begin = match[0], match.start()
        if kind in ("//", "/*"):
            end = text.find("\n" if kind == "//" else "*/", match.end())
            end = len(text) if end < 0 else end if kind == "//" else end + 2
            found.append(re.sub(r"[^\n]", " ", text[begin:end]))
        else:
            end = match.end()
            if len(kind) == 3:
                end = text.find(kind, end)
                end = len(text) if end < 0 else end + 3
            else:
                while end < len(text) and text[end] not in (kind, "\n"):
                    end += 2 if text[end] == "\\" else 1
                end = min(end + 1, len(text))
            found.append(text[begin:end])
        place = end
    return "".join(found) + text[place:]


def _blocks(text: str, name: str) -> list[tuple[int, int, str]]:
    """Where the insides of each `name { ... }` begin and end, and a little of the text before it."""
    found, place = [], 0
    opening = re.compile(rf"\b{name}[ \t]*\{{")
    while match := opening.search(text, place):
        depth, end = 1, len(text)
        for brace in re.compile(r"[{}]|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'").finditer(text, match.end()):
            depth += (brace[0] == "{") - (brace[0] == "}")
            if depth == 0:
                end = brace.start()
                break
        found.append((match.end(), end, text[max(0, match.start() - 80):match.start()]))
        place = max(end, match.end())
    return found


def _blank_blocks(text: str, name: str) -> str:
    for begin, end, _ in _blocks(text, name):
        text = text[:begin] + "".join(c if c == "\n" else " " for c in text[begin:end]) + text[end:]
    return text


def _collect_values(build: Build, text: str) -> None:
    for pattern in (r"\b([A-Za-z_]\w*)[ \t]*(?::[ \t]*String[ \t]*)?=[ \t]*[\"']([^\"'\n]+)[\"']", r"\b(?:set|extra|ext)[ \t]*[(\[][ \t]*[\"'](\w+)[\"'][ \t]*[\])]?[ \t]*[,=][ \t]*[\"']([^\"'\n]+)[\"']",
                    r"\b([A-Za-z_]\w*)[ \t]*:[ \t]*[\"']([^\"'\n]+)[\"']"):
        for name, value in re.findall(pattern, text):
            if name not in ("group", "name", "module", "version", "url", "path"):
                build.values.setdefault(name, set()).add(value)


def _collect_sources(build: Build, text: str) -> None:
    """Which places packages come from. Addresses are only compared, never kept."""
    text = _blank_blocks(text, "publishing")
    for begin, end, _ in _blocks(text, "repositories"):
        block = text[begin:end]
        if re.search(r"\bmavenLocal\s*\(", block):
            build.private = True
        for start, stop, _ in _blocks(block, r"maven(?:[ \t]*\([^)\n]*\))?"):
            address = re.search(r"\burl\b[^\"'\n]*[\"']([^\"'\n]+)", block[start:stop]) or re.search(r"[\"']([^\"'\n]+)[\"']\s*\)[ \t]*\{$", block[:start])
            groups = re.findall(r"\bincludeGroup(?:AndSubgroups)?\s*\(?\s*[\"']([\w.\-]+)", block[start:stop])
            _add_source(build, address[1] if address else "", groups)
        for address in re.findall(r"\bmaven[ \t]*\([^\"'\n]*[\"']([^\"'\n]+)[\"']\s*\)+(?![ \t]*\{)", block):
            _add_source(build, address, [])


def _add_source(build: Build, address: str, groups: list[str]) -> None:
    host = host_of(address)
    if host.endswith("jitpack.io"):
        build.jitpack = True
    elif host not in PUBLIC_HOSTS:
        if groups:
            build.private_groups.update(groups)
        else:
            build.private = True


def _origin(build: Build, name: str) -> str:
    group = name.partition(":")[0]
    if any(group == g or group.startswith(g + ".") for g in build.private_groups):
        return "private"
    if (group + ".").startswith(WELL_KNOWN):
        return "registry"
    if build.jitpack and group.startswith(("com.github.", "com.gitlab.", "org.bitbucket.", "io.github.")):
        return "git"  # JitPack builds packages straight from these sites
    return "private" if build.private else "registry"


# -- small helpers ------------------------------------------------------------

def _alias(name: str) -> str:
    return re.sub(r"[-_]", ".", name)


def _rich_version(value: Any) -> Optional[str]:
    entry = table(value)
    return text_or_none(value) or text_or_none(entry.get("strictly")) or text_or_none(entry.get("require")) or text_or_none(entry.get("prefer"))


def _split(coordinate: str) -> tuple[str, str, str]:
    """"group:name:version:classifier@type" -> name, "", version"""
    group, name, *rest = coordinate.partition("@")[0].split(":")
    return f"{group}:{name}", "", (rest[0] if rest else "").removesuffix("!!")


def _quoted_or_name(value: Optional[str]) -> str:
    return "" if not value else value[1:-1] if value[0] in "\"'" else f"${{{value}}}"


def _is_exact(version: str) -> bool:
    return re.fullmatch(r"[A-Za-z0-9][\w.\-]*", version) is not None and any(c.isdigit() for c in version) and not version.startswith("latest.")


def _single(build: Build, name: str) -> list[str]:
    values = build.values.get(name, set())
    return list(values) if len(values) == 1 else []  # two different values: which one applies is not known


def _known(build: Build, version: str) -> tuple[Optional[str], Optional[str], bool]:
    """(version, what was asked for if that is not an exact version, was it written out). Names such as $okhttp are filled in where possible."""
    wanted, sure = version, True
    for _ in range(5):
        match = re.search(r"\$\{([^}]*)\}|\$(\w+)", version)
        if not match:
            break
        sure = False
        expression = match[1] or match[2] or ""
        catalog = re.match(r"(\w+)\.versions\.([\w.]+?)(?:\.get\(\))?(?:\.toString\(\))?$", expression)
        if catalog and catalog[1] in build.catalogs:
            values = [v for v in [build.catalogs[catalog[1]].versions.get(catalog[2].removesuffix(".get"))] if v]
        else:
            words = [w for w in re.findall(r"\w+", expression) if w not in ("get", "toString", "as", "String")]
            values = _single(build, words[-1]) if words else []
        if not values or len(version) > 500:
            return None, wanted, False
        version = version.replace(match[0], values[0])
    if not version:
        return None, None, sure
    return (version, None, sure) if _is_exact(version) else (None, version if "$" not in version else wanted, sure)


def _scope(configuration: str) -> str:
    name = configuration.lower()
    if "test" in name or name.startswith(("debug", "developmentonly")):
        return "dev"
    if re.search(r"(implementation|api|runtimeonly|compile|runtime|corelibrarydesugaring)$", name):
        return "runtime"
    return "build"


def _locked_scope(configuration: str) -> str:
    name = configuration.lower()
    if "test" in name:
        return "dev"
    if name.startswith("debug") and name.endswith(("compileclasspath", "runtimeclasspath")):
        return "dev"
    return "runtime" if name.endswith(("runtimeclasspath", "compileclasspath", "corelibrarydesugaring")) else "build"
