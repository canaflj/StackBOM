"""Android and other Gradle projects: a new version in a copy of the build files.

Build files are programs, so without the user's agreement they are only read: does the version exist, and what would change with it?
Whether the app still works with it can only be seen by building it (suite.py), with the project's own Gradle.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote
from xml.etree import ElementTree

from stackbom.change.edits import Text
from stackbom.files import Project, UnreadableFile, join, table
from stackbom.lookups import LookupFailed
from stackbom.parsers.gradle import KOTLIN, LITERAL, PARTS, PLUGIN, GradleParser, _blocks, _is_build_file, _split, without_comments
from stackbom.trial import CannotTest, Outcome, Session, Update
from stackbom.trial.run import find

VERSION = re.compile(r"[A-Za-z0-9][\w.\-]{0,80}")
PACKAGE = re.compile(r"[\w.\-]+(?::[\w.\-]+)?")
VARIABLE = re.compile(r"\$\{([^}]*)\}|\$(\w+)")


# -- where a version is written ----------------------------------------------------------

@dataclass
class Found:
    spans: dict[str, set[tuple[int, int]]] = field(default_factory=dict)  # file -> where in its text
    texts: dict[str, Text] = field(default_factory=dict)

    def add(self, path: str, begin: int, version: str) -> None:
        self.spans.setdefault(path, set()).add((begin, begin + len(version)))

    def changed(self, target: str) -> dict[str, tuple[bytes, bytes]]:
        """Each file as it is, and with the new version."""
        result = {}
        for path, spans in self.spans.items():
            whole, file = "".join(self.texts[path].lines), self.texts[path]
            before = file.bytes()
            for begin, end in sorted(spans, reverse=True):
                whole = whole[:begin] + target + whole[end:]
            result[path] = (before, file.bom + whole.encode(file.encoding))
        return result


def root_of(project: Project, place: str) -> str:
    """The folder of the whole Gradle build that a folder belongs to."""
    folder, best = place, None
    while True:
        names = project.folders.get(folder, set())
        if names & {"settings.gradle", "settings.gradle.kts"}:
            best = folder
            break
        if best is None and names & {"gradlew", "gradlew.bat"}:
            best = folder
        if not folder:
            break
        folder = folder.rpartition("/")[0]
    return place if best is None else best


def build_files(project: Project, root: str) -> list[str]:
    return [join(folder, name) for folder, names in project.folders.items() if not root or folder == root or folder.startswith(f"{root}/")
            for name in sorted(names) if _is_build_file(name) or name.endswith(".versions.toml") or name == "gradle.properties"]


def locate(project: Project, root: str, ecosystem: str, name: str, current: str) -> Found:
    """Every place that gives this package this version: directly, through a name, or in a version catalog."""
    found, names, keys = Found(), set(), set()
    files = {}
    for path in build_files(project, root):
        try:
            found.texts[path] = Text(project._locate(path).read_bytes())
        except OSError as error:
            raise UnreadableFile("Could not be opened.") from error
        files[path] = "".join(found.texts[path].lines)

    def version(path: str, text: str, begin: int, value: str) -> None:
        """`value` is what stands there for the version, starting at `begin`."""
        value = value.removesuffix("!!")
        if value.strip("\"'") == current:
            found.add(path, begin + value.index(current), current)
            return
        variable = VARIABLE.search(value)
        expression = (variable[1] or variable[2]) if variable else value if re.fullmatch(r"[A-Za-z_][\w.]*(?:\(\))?", value) else ""
        if expression:
            catalog = re.search(r"\.versions\.([\w.]+?)(?:\.get\(\))?(?:\.toString\(\))?$", expression)
            words = [w for w in re.findall(r"\w+", expression) if w not in ("get", "toString", "as", "String")]
            if catalog:
                keys.add(re.sub(r"[-_]", ".", catalog[1].removesuffix(".get")))
            elif words:
                names.add(words[-1])

    for path, text in files.items():
        if not _is_build_file(path.rpartition("/")[2]):
            continue
        plain = without_comments(text)
        if ecosystem == "gradle":
            for begin, end, _ in _blocks(plain, "plugins"):
                for match in PLUGIN.finditer(plain, begin, end):
                    if (match["id"] or f"org.jetbrains.kotlin.{match['kotlin']}") == name and match["version"]:
                        version(path, text, match.start("version"), match["version"])
            continue
        for match in LITERAL.finditer(plain):
            if _split(match[2])[0] == name and match[2].count(":") > 1:
                begin = match.start(2) + len(name) + 1
                version(path, text, begin, plain[begin:match.end(2)].partition("@")[0].partition(":")[0])
            elif _split(match[2])[0] == name:  # { version { strictly("1.0") } }, or "group:name:" + version
                rich = re.compile(r"\s*\)?\s*\{\s*version\s*\{\s*(?:strictly|require|prefer)\s*\(?\s*([\"'][^\"'\n]+[\"'])").match(plain, match.end())
                if rich:
                    version(path, text, rich.start(1), rich[1])
        for pattern, title in ((PARTS, lambda m: f"{m[1]}:{m[2]}"), (KOTLIN, lambda m: f"org.jetbrains.kotlin:kotlin-{m[1]}")):
            for match in pattern.finditer(plain):
                last = 3 if pattern is PARTS else 2
                if title(match) == name and match[last]:
                    version(path, text, match.start(last), match[last])
    for path, text in files.items():
        if path.endswith(".versions.toml"):
            _in_catalog(project, path, text, ecosystem, name, current, keys, found)
    for word in names:
        definition = re.compile(rf"\b{re.escape(word)}\b[\"']?[ \t]*[\])]?[ \t]*(?::[ \t]*String[ \t]*)?[=:,][ \t]*([\"']){re.escape(current)}\1")
        for path, text in files.items():
            if path.endswith("gradle.properties"):
                for match in re.finditer(rf"(?m)^[ \t]*(?:[\w.\-]+\.)?{re.escape(word)}[ \t]*[=:][ \t]*({re.escape(current)})[ \t]*\r?$", text):
                    found.add(path, match.start(1), current)
            elif _is_build_file(path.rpartition("/")[2]):
                for match in definition.finditer(without_comments(text)):
                    found.add(path, match.end() - 1 - len(current), current)
    return found


def _in_catalog(project: Project, path: str, text: str, ecosystem: str, name: str, current: str, keys: set[str], found: Found) -> None:
    data = project.toml(path)
    wanted: set[tuple[str, str]] = {("versions", key) for key in table(data.get("versions")) if re.sub(r"[-_]", ".", key) in keys}
    for section in ("libraries",) if ecosystem == "maven" else ("plugins",):
        for alias, value in table(data.get(section)).items():
            entry = table(value)
            if section == "libraries":
                module = _split(value)[0] if isinstance(value, str) else str(entry.get("module") or f"{entry.get('group')}:{entry.get('name')}")
            else:
                module = value.partition(":")[0] if isinstance(value, str) else str(entry.get("id"))
            if module == name:
                reference = table(entry.get("version")).get("ref")
                wanted.add(("versions", str(reference)) if reference else (section, alias))
    section, position = "", 0
    for line in text.splitlines(keepends=True):
        title, entry = re.match(r"\s*\[([\w.]+)\]", line), re.match(r"\s*[\"']?([\w.\-]+)[\"']?\s*=", line)
        section = title[1] if title else section
        if entry and (section, entry[1]) in wanted:
            match = re.compile(rf"[\"':]({re.escape(current)})[\"']").search(line, entry.end() - 1)
            if match:
                found.add(path, position + match.start(1), current)
        position += len(line)


def versions(project: Project, root: str) -> dict[tuple[str, str], set[str]]:
    """What the build files ask for, as the scan reads them."""
    parser, found = GradleParser(project), {}
    for folder, files in project.folders.items():
        if not root or folder == root or folder.startswith(f"{root}/"):
            for component in parser.parse(folder, files).components.values():
                if component.version:
                    found.setdefault((component.ecosystem, component.name), set()).add(component.version)
    return found


# -- the test --------------------------------------------------------------------------------

@dataclass
class Plan:
    root: str
    files: dict[str, tuple[bytes, bytes]]
    android: bool
    tests: bool

    def write(self, folder: Path) -> None:
        for path, (_, after) in self.files.items():
            (folder / path).write_bytes(after)


def prepare(project: Project, update: Update) -> tuple[Plan, list[dict[str, Any]]]:
    """The changed build files, and which other packages change with them. Only reads the project."""
    name, target, current = update.name, update.target, update.current
    if not PACKAGE.fullmatch(name) or not VERSION.fullmatch(target) or not any(c.isdigit() for c in target):
        raise CannotTest("That is not a valid package name or version.")
    root = root_of(project, update.place)
    names = {n for f in project.folders if not root or f == root or f.startswith(f"{root}/") for n in project.folders[f]}
    if any(n.endswith("gradle.lockfile") for n in names) or join(root, "gradle/dependency-locks") in project.folders:
        raise CannotTest("This project locks its versions with Gradle's dependency locking. Updates cannot be tested for such projects yet.")
    if "verification-metadata.xml" in project.folders.get(join(root, "gradle"), set()):
        raise CannotTest("This project keeps a list of checksums of its packages (verification-metadata.xml). Updates cannot be tested for such projects yet.")
    before = versions(project, root)
    have = before.get((update.ecosystem, name), set())
    if not have:
        raise CannotTest(f"The version of {name} is not written in the build files. It is set by another package (such as a BOM) or worked out by code, so update that instead.")
    if len(have) > 1:
        raise CannotTest(f"The build files ask for more than one version of {name} ({', '.join(sorted(have))}), so an update cannot be tested yet.")
    if current not in have:
        raise CannotTest(f"The build files do not ask for {name} {current} any more. Scan again, then retry.")
    found = locate(project, root, update.ecosystem, name, str(current))
    if not found.spans:
        raise CannotTest(f"It could not be found where the version of {name} is written, so it cannot be changed.")
    files = found.changed(target)
    after = versions(project.with_changes({path: new for path, (_, new) in files.items()}), root)  # read the same way, to see everything that changes
    if after.get((update.ecosystem, name)) != {target}:
        raise CannotTest(f"The version of {name} is written in more places than could be found, so it cannot be changed.")
    changes = [{"name": other, "from": next(iter(before.get((kind, other), {None}))), "to": version, "why": f"It has the same version setting as {name}"}
               for (kind, other), new in sorted(after.items()) if (kind, other) != (update.ecosystem, name) for version in sorted(new - before.get((kind, other), set()))]
    plain = "\n".join("".join(text.lines) for text in found.texts.values())
    tests = any(re.search(r"(^|/)src/test[^/]*(/|$)", f) and any(n.endswith((".kt", ".java", ".groovy")) for n in names) for f, names in project.folders.items() if not root or f.startswith(f"{root}/"))
    plan = Plan(root, files, "com.android." in plain, tests)
    if any("dev.flutter." in "".join(t.lines) or "flutter.gradle" in "".join(t.lines) for t in found.texts.values()):
        raise CannotTest("These build files belong to a Flutter app, and can only be built through Flutter. Update packages in pubspec.yaml instead.")
    return plan, changes


def test(session: Session, project: Project, update: Update, exclude: list[str], outcome: Outcome) -> Optional[Plan]:
    from stackbom.lookups import skip_reason
    from stackbom.models import Component
    session.progress("Reading the build files", 0, 0)
    plan, changes = prepare(project, update)
    for name in (update.name, *(c["name"] for c in changes)):
        if skip_reason(Component("maven", name), exclude):
            raise CannotTest(f"{name} is on your list of packages never to send, so this cannot be tested.")
    outcome.compared = len(versions(project, plan.root))
    session.progress("Looking for the new version", 0, 0)
    if not _exists(session, update.ecosystem, update.name, update.target):
        raise CannotTest(f"{update.name} {update.target} was not found in Google's and the central Maven repository. Check the version number.")
    missing = [c["name"] for c in changes if not _exists(session, "maven" if ":" in c["name"] else "gradle", c["name"], c["to"])]
    outcome.changes = changes
    if missing:
        outcome.status, outcome.reasons = "blocked", [f"{name} has the same version setting, and there is no {name} {update.target}. Give it a setting of its own first." for name in missing[:5]]
        return None
    outcome.status = "fits"
    outcome.note("Gradle can also choose newer versions of the packages that it brings in. Those are not listed.")
    outcome.note("Only building the app shows whether it still works with the new version. Choose to run your project's tests for that.")
    return plan


def _exists(session: Session, ecosystem: str, name: str, version: str) -> bool:
    group, _, artifact = name.partition(":") if ecosystem == "maven" else (name, "", f"{name}.gradle.plugin")
    file = f"{quote(version, safe='')}/{artifact}-{quote(version, safe='')}.pom"
    session.check()
    try:
        if session.lookups._maven_file(group, artifact, file) is not None:
            return True
        if ecosystem != "gradle":
            return False
        found = session.lookups.request("GET", f"https://plugins.gradle.org/m2/{group.replace('.', '/')}/{artifact}/{file}", read=lambda answer: answer.text)
        return found is not None
    except LookupFailed:
        raise CannotTest("The Maven repositories could not be reached. Check your internet connection and try again.") from None


# -- building ------------------------------------------------------------------------------------

def command(copy: Path, plan: Plan) -> tuple[list[str], dict[str, str]]:
    """The project's own Gradle, started without a shell. It keeps what it downloads in the user's own Gradle folder, as always."""
    home = os.environ.get("JAVA_HOME", "")
    name = "java.exe" if os.name == "nt" else "java"
    java = next((p for p in [Path(home) / "bin" / name] if home and p.is_file()), None) or find("java")
    if java is None:
        raise CannotTest("Java was not found on this computer, and Gradle needs it. Install a JDK (or set JAVA_HOME to the one of Android Studio), then restart StackBOM.")
    jar = copy / plan.root / "gradle/wrapper/gradle-wrapper.jar"
    if not jar.is_file():
        raise CannotTest("This project has no Gradle wrapper (gradlew and gradle/wrapper), so it is not known which Gradle to use.")
    variables = {n: os.environ[n] for n in ("GRADLE_USER_HOME", "GRADLE_RO_DEP_CACHE", "ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_NDK_HOME", "JAVA_HOME") if os.environ.get(n)}
    variables.setdefault("GRADLE_USER_HOME", str(Path.home() / ".gradle"))
    if "ANDROID_HOME" not in variables and "ANDROID_SDK_ROOT" not in variables:
        usual = [Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk", Path.home() / "Library/Android/sdk", Path.home() / "Android/Sdk"]
        variables |= {"ANDROID_HOME": str(sdk) for sdk in usual if sdk.is_dir() and sdk.is_absolute()}
    tasks = (["assembleDebug"] if plan.android else ["assemble"]) + (["test"] if plan.tests else [])
    return [str(java), "-Xmx64m", "-Dorg.gradle.appname=gradlew", "-classpath", str(jar), "org.gradle.wrapper.GradleWrapperMain", *tasks,
            "--no-daemon", "--continue", "--console=plain", "--warning-mode=none", "-Pkotlin.compiler.execution.strategy=in-process"], variables


def only_folders(copy: Path, root: str) -> bool:
    """local.properties says where the Android SDK is, but often holds keys too. Keeps the first only; True if something was left out."""
    path = copy / root / "local.properties"
    if not path.is_file():
        return False
    lines = [line for line in path.read_text("utf-8", errors="replace").splitlines() if line.strip() and not line.lstrip().startswith(("#", "!"))]
    kept = [line for line in lines if re.match(r"\s*(?:sdk|ndk|cmake)\.dir\s*[=:]", line)]
    path.write_text("\n".join(kept) + "\n", "utf-8")
    return len(kept) < len(lines)


def why(text: str) -> list[str]:
    """The lines of Gradle's output that say what is wrong."""
    code = re.findall(r"(?m)^(?:e: (?:file:/+)?(.+)|(\S.*\.(?:java|kt):\d+: error: .+))$", text)
    found = [_short(a or b) for a, b in code]
    for block in re.findall(r"\* What went wrong:\n(.+?)(?=\n\s*\n\* |\n\* |\Z)", text, re.S):
        lines = [line.strip(" >") for line in block.splitlines() if line.strip(" >")]
        found += [_short(" ".join(lines[1:5] if len(lines) > 1 and lines[0].startswith(("Execution failed", "A problem occurred")) else lines[:4]))]
    return list(dict.fromkeys(f for f in found if f and not re.search(r"There were failing tests|Compilation error\. See log|Compilation failed; see the compiler", f)))


def _short(text: str) -> str:
    return " ".join(text.split())[:400]


def build_failed(text: str) -> bool:
    """Did something else go wrong than a test that fails?"""
    failed = re.findall(r"Execution failed for task '([^']+)'", text)
    return any(not re.fullmatch(r"test\w*", task.rpartition(":")[2]) for task in failed) or not failed


def reports(copy: Path, root: str) -> list[tuple[str, Path]]:
    base = copy / root
    return [(path.relative_to(base).as_posix().partition("/build/")[0].replace("build", "").strip("/"), path) for path in sorted(base.glob("**/build/test-results/**/TEST-*.xml"))]


def is_report(text: str) -> bool:
    try:
        ElementTree.fromstring(text)
        return True
    except ElementTree.ParseError:
        return False
