"""npm updates, tested with npm itself: a cleaned copy of the project's package files, in a temporary folder.

npm only works out versions there (--package-lock-only), with every script turned off. The copy has no
scripts, no settings with passwords, and no package that is not from the public registry.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

from stackbom.files import Project, UnreadableFile, host_of, items, join, scrub, table, text_or_none
from stackbom.lookups import skip_reason
from stackbom.models import Component
from stackbom.parsers.npm import EXACT, PUBLIC_HOSTS, Declared, NpmParser, Registries
from stackbom.trial import CannotTest, Outcome, Session, Update
from stackbom.trial.run import environment, find, run

REGISTRY = "https://registry.npmjs.org/"
NAME = re.compile(r"(?:@[A-Za-z0-9~_-][\w.~-]*/)?[A-Za-z0-9~_-][\w.~-]*")
SECTIONS = ("dependencies", "optionalDependencies", "devDependencies", "peerDependencies")
LOCKS = ("npm-shrinkwrap.json", "package-lock.json")
# What npm runs by itself while installing. A project's own ones often prepare the real folder, not a copy.
INSTALL_SCRIPTS = {"preinstall", "install", "postinstall", "prepare", "preprepare", "postprepare", "prepublish", "dependencies"}
OFFLINE = re.compile(r"ECONN|ENOTFOUND|ETIMEDOUT|EAI_AGAIN|SOCKET|CERT|SSL|TLS|E5\d\d|E429|ENETUNREACH|EHOSTUNREACH|ENOTCACHED|FETCH_ERROR")


def test(session: Session, project: Project, update: Update, exclude: list[str], outcome: Outcome) -> Any:
    if not NAME.fullmatch(update.name) or not EXACT.fullmatch(update.target) or not update.target[0].isdigit():
        raise CannotTest("That is not a valid package name or version.")
    npm = Npm.find()
    files = project.folders[update.place]
    if not files & {*LOCKS, "package.json"}:
        raise CannotTest("No npm package files were found in that folder. Scan again, then retry.")
    if other_manager(files):
        from stackbom.trial import managers
        return managers.test(session, project, update, exclude, outcome)
    if not files & set(LOCKS) and files & {"bun.lock", "bun.lockb"}:
        raise CannotTest("This project uses Bun. Only projects that use npm, Yarn or pnpm can be tested for now.")
    copy = Copy(project, update.place, exclude, outcome)
    if copy.leaves_out(update.name):
        raise CannotTest(f"{update.name} does not come from the public registry, or is on your list of packages never to send, "
                         "so it cannot be tested.")
    session.progress("Preparing a copy", 0, 0)
    with tempfile.TemporaryDirectory(prefix="stackbom-", ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        copy.write(work / "project")
        npm.use(session, work, work / "project")
        _run(session, npm, copy, update, outcome)


def other_manager(files: set[str]) -> bool:
    """Does Yarn or pnpm decide the versions here? The same choice as when scanning."""
    return "package.json" in files and not files & set(LOCKS) and bool(files & {"yarn.lock", "pnpm-lock.yaml"})


def _run(session: Session, npm: "Npm", copy: "Copy", update: Update, outcome: Outcome) -> None:
    name, target = update.name, update.target
    # First without the update, so that only what the update changes is reported.
    session.progress("Reading the current versions", 0, 0)
    problem = npm.install()
    if problem and problem.code == "ERESOLVE":
        outcome.note(f"Not caused by this update, but already the case today: {problem.conflict()}")
        npm.relaxed = True
        problem = npm.install()
    if problem:
        raise CannotTest(problem.sentence("npm could not read this project as it is now"))
    before, wrong_before = Tree(copy.lock()), npm.wrong()
    outcome.compared = len({entry_name(place, entry) for place, entry in before.packages.items()})
    current = update.current or next(iter(before.versions(name)), None)
    direct = copy.set(name, target)
    if direct is None:
        raise CannotTest(f"Your project also asks for another version of {name} directly, so this copy of it cannot be tested on its own yet.")

    session.progress("Working out the new versions", 0, 0)
    problem = npm.install()
    if problem and problem.code == "ERESOLVE":
        outcome.status, outcome.reasons = "blocked", [problem.conflict()]
        return
    if problem and problem.code in ("ETARGET", "E404", "ENOVERSIONS"):
        raise CannotTest(f"{name} {target}, or something it needs, was not found in the npm registry. Check the version number.")
    if problem:
        raise CannotTest(problem.sentence("npm could not work out this update"))
    after = Tree(copy.lock())
    if target not in after.versions(name):
        raise CannotTest("npm did not use the new version, so there is no result.")

    session.progress("Comparing versions", 0, 0)
    outcome.reasons = [text for text in npm.wrong() if text not in wrong_before]
    if wrong_before:
        more = f", and {len(wrong_before) - 5} more" if len(wrong_before) > 5 else ""
        outcome.note(f"Not caused by this update, but already the case today: {'; '.join(wrong_before[:5])}{more}.")
    # Packages that do not accept the new version keep a copy of the old one.
    keep = sorted(after.askers(name, current)) if current and current != target else []
    if keep and direct:
        outcome.note(f"{name} {current} stays next to the new version, because {_few(keep)}.")
    elif keep:
        outcome.reasons.append(f"{name} {current} would stay in the project, because {_few(keep)}. Update {'that package' if len(keep) == 1 else 'those packages'} first.")
    _changes(before, after, name, outcome)
    outcome.status = "blocked" if outcome.reasons else "fits"  # npm changes the packages in between by itself

    entry = after.entry(name, target)
    old = before.entry(name, current) if current else {}
    needs_node = text_or_none(table(entry.get("engines")).get("node"))
    if needs_node and needs_node != table(old.get("engines")).get("node"):
        outcome.note(f"{name} {target} asks for Node.js {needs_node[:60]}. Check that you use that.")
    if entry.get("hasInstallScript"):
        outcome.note(f"{name} {target} runs a script of its own when it is installed. The test did not run it.")
    if entry.get("deprecated"):
        outcome.note(f"The authors no longer support {name} {target}.")
    if not copy.locked:
        outcome.note("There is no lockfile, so the versions you really have are not known. The test used the newest versions your package.json allows.")
    if direct and copy.replaced:
        outcome.note(f"Your package.json asks for {name} {' and '.join(sorted(copy.replaced))}. If that does not include {target}, change it there.")
    if not direct:
        outcome.note(f"Your project does not ask for {name} itself. It comes in through other packages.")
    if outcome.status != "blocked":
        known = before.files()
        session.verify([file for checksum, file in after.files().items() if checksum not in known], outcome)


def _few(texts: list[str]) -> str:
    return "; ".join(texts[:4]) + (f"; and {len(texts) - 4} more" if len(texts) > 4 else "")


def _changes(before: "Tree", after: "Tree", name: str, outcome: Outcome) -> None:
    """Which versions of other packages come and go."""
    old, new = before.by_name(), after.by_name()
    for other in sorted(new):
        if other == name:
            continue
        gone, come = sorted(old.get(other, set()) - new[other]), sorted(new[other] - old.get(other, set()))
        for number, version in enumerate(come):
            outcome.changes.append({"name": other, "from": gone[number] if number < len(gone) else None, "to": version,
                                    "why": "; ".join(sorted(after.askers(other, version))[:3])})


def entry_name(place: str, entry: dict[str, Any]) -> str:
    return text_or_none(entry.get("name")) or place.rpartition("node_modules/")[2]


class Tree:
    """The packages in a lockfile that npm wrote."""

    def __init__(self, lock: dict[str, Any]):
        self.all = {place: table(entry) for place, entry in table(lock.get("packages")).items()}
        self.packages = {place: entry for place, entry in self.all.items() if "node_modules/" in place and not entry.get("link")}

    def by_name(self) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for place, entry in self.packages.items():
            found.setdefault(entry_name(place, entry), set()).add(str(entry.get("version")))
        return found

    def versions(self, name: str) -> set[str]:
        return self.by_name().get(name, set())

    def entry(self, name: str, version: str) -> dict[str, Any]:
        return next((e for p, e in self.packages.items() if entry_name(p, e) == name and e.get("version") == version), {})

    def find(self, start: str, name: str) -> Optional[str]:
        """Node's own rule: look in node_modules here, then in each folder above."""
        while True:
            place = f"{start}/node_modules/{name}" if start else f"node_modules/{name}"
            if place in self.all:
                return place
            if not start:
                return None
            start = start.rpartition("/node_modules/")[0] if "/node_modules/" in start else "" if start.startswith("node_modules/") else start.rpartition("/")[0]

    def askers(self, name: str, version: str) -> set[str]:
        """Who uses this copy, as "express 4.17.1 needs qs 6.7.0"."""
        found = set()
        for place, entry in self.packages.items():
            for section in ("dependencies", "optionalDependencies", "peerDependencies"):
                for wanted, spec in table(entry.get(section)).items():
                    target = self.find(place, wanted)
                    if target in self.packages and entry_name(target, self.packages[target]) == name and self.packages[target].get("version") == version:
                        found.add(f"{entry_name(place, entry)} {entry.get('version')} needs {name} {spec}")
        return found

    def files(self) -> dict[str, tuple[str, str, str, bytes]]:
        """What to download for each package, by checksum."""
        found = {}
        for place, entry in self.packages.items():
            url, integrity = str(entry.get("resolved", "")), str(entry.get("integrity", ""))
            match = re.match(r"(sha512|sha1)-([A-Za-z0-9+/=]+)", integrity)
            if match and url.startswith("https://") and host_of(url) in PUBLIC_HOSTS:
                found[integrity] = (entry_name(place, entry), url, match[1], base64.b64decode(match[2]))
        return found


class Copy:
    """The project's package.json files and lockfile, without anything private or that could run."""

    def __init__(self, project: Project, place: str, exclude: list[str], outcome: Outcome):
        self.registries = Registries(project, place)
        self.parser = NpmParser(project)
        self.exclude, self.outcome = exclude, outcome
        self.manifests: dict[str, dict[str, Any]] = {}
        self.locked: dict[str, Any] = {}
        self.names_out: set[str] = set()
        self.replaced: set[str] = set()
        self.folder: Path
        self.complete = False  # keep the rest of package.json too, such as the scripts: only for running the project's own tests
        try:
            manifest = project.json(join(place, "package.json")) if project.exists(join(place, "package.json")) else {}
            lock = next((name for name in LOCKS if name in project.folders[place]), None)
            if lock:
                self.locked = project.json(join(place, lock))
        except UnreadableFile as error:
            raise CannotTest(f"The project's npm files could not be read: {error}") from None
        entries = {str(p): table(e) for p, e in table(self.locked.get("packages")).items()}
        members = {str(e.get("resolved")) for e in entries.values() if e.get("link")}
        members = {m for m in members if m in entries and _inside(m)}
        self.names_out |= {p.rpartition("node_modules/")[2] for p, e in entries.items() if e.get("link")}
        self.names_out |= {str(entries[m]["name"]) for m in members if entries[m].get("name")}
        sources = {"": manifest or entries.get("", {})}
        for member in sorted(members):
            path = join(join(place, member), "package.json")
            try:
                sources[member] = project.json(path) if project.exists(path) else entries[member]
            except UnreadableFile:
                sources[member] = entries[member]
        if manifest.get("workspaces") and not members:
            outcome.note("Only the main package.json was used. The project's other folders were not included.")

        for entry_place, entry in entries.items():
            if "node_modules/" in entry_place and not entry.get("link"):
                self._judge(entry_name(entry_place, entry), self.registries.origin(entry_name(entry_place, entry), text_or_none(entry.get("resolved"))))
        for member, source in sources.items():
            for section in SECTIONS:
                for name, spec in table(source.get(section)).items():
                    found = self.parser._component(Declared(name, str(spec), "runtime", "", 0), self.registries)
                    if found is None or found.origin != "registry":
                        self.names_out.add(name)
                    if found is not None:
                        self._judge(found.name, found.origin)
        self.originals = sources
        for member, source in sources.items():
            clean: dict[str, Any] = {"name": f"project-{len(self.manifests)}", "version": "1.0.0", "private": True}
            if member and entries.get(member, {}).get("name"):
                clean["name"] = entries[member]["name"]  # the lockfile knows it by this name; it is only used on this computer
            for section in SECTIONS:
                clean[section] = {n: s for n, s in table(source.get(section)).items() if isinstance(s, str) and self._allowed(n, s)}
            if isinstance(source.get("peerDependenciesMeta"), dict):
                clean["peerDependenciesMeta"] = source["peerDependenciesMeta"]
            self.manifests[member] = clean
        if members:
            self.manifests[""]["workspaces"] = sorted(members)
        self.manifests[""]["overrides"] = self._overrides(manifest.get("overrides"))
        self.settings = ""
        path = join(place, ".npmrc")
        if project.exists(path):
            try:
                self.settings = "\n".join(re.findall(r"(?m)^\s*((?:legacy-peer-deps|strict-peer-deps)\s*=\s*(?:true|false))\s*$", project.text(path)))
            except UnreadableFile:
                pass

    def _judge(self, name: str, origin: str) -> None:
        reason = skip_reason(Component("npm", name, None, origin=origin), self.exclude) or (None if NAME.fullmatch(name) else "Not a valid package name")
        if reason:
            self.names_out.add(name)
            self.outcome.leave_out(name, reason)

    def leaves_out(self, name: str) -> bool:
        return name in self.names_out

    def _allowed(self, name: str, spec: str) -> bool:
        alias = re.fullmatch(r"npm:(@?[^@]+)(?:@.*)?", spec)
        return name not in self.names_out and (alias is None or alias[1] not in self.names_out) and bool(NAME.fullmatch(name))

    def _overrides(self, value: Any) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for name, wanted in table(value).items():
            plain = re.sub(r"(?<=.)@.*", "", name)
            if name != "." and not self._allowed(plain, "") :
                continue
            if isinstance(wanted, dict):
                found[name] = self._overrides(wanted)
            elif isinstance(wanted, str) and (wanted.startswith("$") and wanted[1:] in self.manifests[""]["dependencies"]
                                              or re.fullmatch(r"[\d.xX*^~<>=|\s\w+-]*", wanted)):
                found[name] = wanted
        return found

    # -- writing ----------------------------------------------------------------

    def write(self, folder: Path) -> None:
        self.folder = folder
        self.folder.mkdir(exist_ok=True)
        for name in (*LOCKS, ".npmrc"):
            (self.folder / name).unlink(missing_ok=True)
        self._write_manifests()
        if self.locked:
            lock: dict[str, Any] = {"name": "project-0", "version": "1.0.0", "requires": True, "lockfileVersion": self.locked.get("lockfileVersion")}
            if isinstance(self.locked.get("packages"), dict):
                lock["packages"] = self._packages()
            else:
                lock["dependencies"] = self._version_1(self.locked)
            (self.folder / "package-lock.json").write_text(json.dumps(lock), "utf-8")
        if self.settings:
            (self.folder / ".npmrc").write_text(self.settings + "\n", "utf-8")

    def _write_manifests(self) -> None:
        root = self.folder.resolve()
        for member, manifest in self.manifests.items():
            folder = (self.folder / member).resolve()
            if not folder.is_relative_to(root):  # checked before as well; never write anywhere else
                raise CannotTest("The project's npm files point outside the project folder.")
            folder.mkdir(parents=True, exist_ok=True)
            if self.complete:
                own = dict(self.originals[member])
                own["scripts"] = {name: text for name, text in table(own.get("scripts")).items() if name not in INSTALL_SCRIPTS}
                manifest = {**own, **manifest, **{key: own[key] for key in ("name", "version") if key in own}}
            (folder / "package.json").write_text(json.dumps(manifest), "utf-8")

    def _packages(self) -> dict[str, Any]:
        kept: dict[str, Any] = {}
        for place, entry in table(self.locked["packages"]).items():
            entry = dict(table(entry))
            if "node_modules/" not in place:
                if place in self.manifests:
                    kept[place] = {k: v for k, v in self.manifests[place].items() if k != "overrides"}
                continue
            if entry.get("link"):
                if entry.get("resolved") in self.manifests:
                    kept[place] = {"resolved": entry["resolved"], "link": True}
                continue
            names = re.findall(r"node_modules/((?:@[^/]+/)?[^/]+)", place)
            if not all(self._allowed(n, "") for n in names) or not self._allowed(entry_name(place, entry), "") or not _inside(place):
                continue
            for section in (*SECTIONS, "peerDependenciesMeta"):
                if section in entry:
                    entry[section] = {n: s for n, s in table(entry[section]).items() if self._allowed(n, s if isinstance(s, str) else "")}
            kept[place] = entry
        return kept

    def _version_1(self, data: dict[str, Any]) -> dict[str, Any]:
        kept: dict[str, Any] = {}
        for name, entry in table(data.get("dependencies")).items():
            entry = dict(table(entry))
            version = str(entry.get("version", ""))
            plain = bool(EXACT.fullmatch(version))
            origin = self.registries.origin(name, text_or_none(entry.get("resolved")) if plain or version.startswith("npm:") else version)
            self._judge(name, origin)
            if not self._allowed(name, version):
                continue
            entry["requires"] = {n: s for n, s in table(entry.get("requires")).items() if self._allowed(n, str(s))}
            if "dependencies" in entry:
                entry["dependencies"] = self._version_1(entry)
            kept[name] = entry
        return kept

    def lock(self) -> dict[str, Any]:
        try:
            return table(json.loads((self.folder / "package-lock.json").read_text("utf-8")))
        except (OSError, ValueError):
            raise CannotTest("npm did not write a result.") from None

    def set(self, name: str, target: str) -> Optional[bool]:
        """Ask for the new version. True if the project asks for this package itself; None if that is not possible."""
        direct = False
        for manifest in self.manifests.values():
            for section in SECTIONS:
                if section == "peerDependencies" and direct:
                    continue  # a range for others; the version to use is in another section
                for key, spec in manifest[section].items():
                    if key == name and not spec.startswith("npm:"):
                        self.replaced.add(spec)
                        manifest[section][key], direct = target, True
                    elif spec.startswith(f"npm:{name}@"):
                        self.replaced.add(spec.rpartition("@")[2])
                        manifest[section][key], direct = f"npm:{name}@{target}", True
        root = self.manifests[""]
        if isinstance(root["overrides"].get(name), str):
            root["overrides"][name] = target
        elif not direct:
            root["dependencies"][name] = target
        self._write_manifests()
        return direct


def _inside(place: str) -> bool:
    return not re.search(r"(^|[/\\])\.\.([/\\]|$)|^[/\\]|:|\x00", place) and "\\" not in place


class Problem:
    """Why npm stopped, from its own report."""

    def __init__(self, error: dict[str, Any]):
        self.code = str(error.get("code") or "")
        self.summary = str(error.get("summary") or "")
        self.detail = str(error.get("detail") or "")

    def conflict(self) -> str:
        _, _, text = self.detail.partition("Could not resolve dependency:")
        match = re.search(r'(?:peer|dev|optional|peerOptional|\s)*\s*(\S+)@"([^"]+)" from (the root project|\S+@\S+)', text) or \
            re.search(r'(\S+)@"([^"]+)" from (the root project|\S+@\S+)', self.detail)
        if not match:
            return "Some packages ask for versions that do not go together."
        by = "Your project" if match[3] == "the root project" else match[3][::-1].replace("@", " ", 1)[::-1]
        return f"{by} needs {match[1]} {match[2]}"

    def sentence(self, start: str) -> str:
        if OFFLINE.search(self.code):
            return "registry.npmjs.org could not be reached. Check your internet connection and try again."
        why = " ".join(scrub(self.summary).split())[:200]
        return f"{start}{f' ({self.code})' if self.code else ''}{f': {why}' if why else '.'}"


class Npm:
    """Runs npm's own program with node, never through a shell and never from the project's folder."""

    def __init__(self, node: Path, script: Path):
        self.node, self.script = node, script
        self.relaxed = False
        self.session: Session
        self.work: Path
        self.folder: Path

    @classmethod
    def find(cls) -> "Npm":
        folders = [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p and os.path.isabs(p)]
        node = find("node")
        scripts = []
        for folder in folders:
            if sys.platform == "win32" and (folder / "npm.cmd").is_file():
                scripts.append(folder / "node_modules/npm/bin/npm-cli.js")
            elif sys.platform != "win32" and (folder / "npm").exists():
                scripts += [(folder / "npm").resolve(), folder.parent / "lib/node_modules/npm/bin/npm-cli.js"]
        script = next((s for s in scripts if s.name == "npm-cli.js" and s.is_file()), None)
        if node is None or script is None:
            raise CannotTest("Node.js and npm are needed for this test, and they were not found on this computer. Install them from nodejs.org, then restart StackBOM.")
        try:
            version = str(json.loads((script.parents[1] / "package.json").read_text("utf-8")).get("version"))
            if int(version.split(".")[0]) < 7:
                raise CannotTest(f"npm {version} is too old for this test. Version 7 or newer is needed.")
        except (OSError, ValueError):
            pass
        return cls(node, script)

    def use(self, session: Session, work: Path, folder: Path) -> None:
        self.session, self.work, self.folder = session, work, folder
        (work / "home").mkdir()
        (work / "empty").write_text("")

    def install(self) -> Optional[Problem]:
        more = ["--legacy-peer-deps"] if self.relaxed else []
        code, output = self._run("install", "--package-lock-only", "--lockfile-version", "3", *more)
        if code == 0:
            return None
        return Problem(table(_json(output).get("error")))

    def wrong(self) -> list[str]:
        """Packages that get a version they do not accept, or miss one."""
        _, output = self._run("ls", "--all", "--package-lock-only")
        found: set[str] = set()
        answer = _json(output)
        packages = Tree(_json((self.folder / "package-lock.json").read_text("utf-8"))).all

        def walk(node: dict[str, Any]) -> None:
            pending = [node]
            while pending:
                for name, entry in table(pending.pop().get("dependencies")).items():
                    entry = table(entry)
                    pending.append(entry)
                    for spec, place in re.findall(r'"([^"]*)" from (node_modules/[^\s,]+|the root project|[^\s,]+)', str(entry.get("invalid") or "")):
                        owner = packages.get(place)
                        by = f"{entry_name(place, table(owner))} {table(owner).get('version')}" if owner and "node_modules/" in place else "Your project"
                        found.add(f"{by} needs {name} {spec}, but gets {entry.get('version')}")
        walk(answer)
        for text in items(answer.get("problems")):
            missing = re.match(r"missing: (\S+), required by (\S+)$", str(text))
            if missing:
                name, by = (value[::-1].replace("@", " ", 1)[::-1] for value in missing.groups())
                found.add(f"{'Your project' if by.startswith('project-') else by} needs {name}, which is missing")
        return sorted(found)

    def _run(self, *arguments: str) -> tuple[int, str]:
        command = [str(self.node), str(self.script), *arguments, "--json", "--ignore-scripts", *self.settings(self.work / "cache", self.work / "empty")]
        return run(self.session, command, self.folder, environment(self.work / "home"), self.work / "out", errors=False)

    @staticmethod
    def settings(cache: Any, empty: Any) -> list[str]:
        """Only ours: nothing from the user's own npm settings, which can hold passwords."""
        return ["--no-audit", "--no-fund", "--no-update-notifier", "--registry", REGISTRY, "--cache", str(cache), "--userconfig", str(empty),
                "--globalconfig", f"{empty}-global", "--fetch-retries", "2", "--fetch-retry-mintimeout", "1000", "--fetch-retry-maxtimeout", "4000",
                "--loglevel", "error"]


def _json(text: str) -> dict[str, Any]:
    start = text.find("{")
    try:
        return table(json.loads(text[start:])) if start >= 0 else {}
    except ValueError:
        return {}
