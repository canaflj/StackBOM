"""Yarn and pnpm updates, tested with the version of Yarn or pnpm that the project itself uses.

That program is fetched with npm and kept in StackBOM's own data folder, so only Node.js has to be on the computer.
As for npm, it works in a cleaned copy: no scripts, no settings with passwords, and only packages of the public registry.
"""
from __future__ import annotations

import base64
import copy as copying
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import quote as in_address

import yaml

from stackbom.files import Project, UnreadableFile, host_of, join, table, text_or_none
from stackbom.parsers.npm import EXACT, PUBLIC_HOSTS, Declared, NpmParser, Registries, _pnpm_name, _split_descriptor, _unquote, _yarn_classic
from stackbom.store import data_folder
from stackbom.trial import CannotTest, Outcome, Session, Update, npm as npm_tool
from stackbom.trial.npm import INSTALL_SCRIPTS, NAME, OFFLINE, SECTIONS, Copy, Npm, _changes, _few
from stackbom.trial.run import clean, environment, run

LOCKS = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn"}
CLASSIC = "1.22.22"  # the last one, and it reads the lockfiles of all others
SETTINGS = ".stackbom-yarnrc.yml"  # a name of its own, so that Yarn does not read settings in folders above the copy
ROOM = 1024 ** 3
# Settings that decide which versions are chosen and where they are put. Nothing with an address, a password or a program in it.
YARN_SETTINGS = ("nodeLinker", "nmHoistingLimits", "nmMode", "nmSelfReferences", "pnpMode", "pnpFallbackMode", "pnpIgnorePatterns", "pnpEnableEsmLoader",
                 "packageExtensions", "compressionLevel", "supportedArchitectures", "defaultSemverRangePrefix", "catalog", "catalogs", "npmMinimalAgeGate",
                 "npmPreapprovedPackages")
PNPM_SETTINGS = ("overrides", "packageExtensions", "peerDependencyRules", "neverBuiltDependencies", "onlyBuiltDependencies", "ignoredBuiltDependencies", "allowBuilds",
                 "allowedDeprecatedVersions", "ignoredOptionalDependencies", "catalog", "catalogs", "nodeLinker", "shamefullyHoist", "publicHoistPattern", "hoistPattern",
                 "hoist", "autoInstallPeers", "strictPeerDependencies", "dedupePeerDependents", "resolutionMode", "minimumReleaseAge", "minimumReleaseAgeExclude",
                 "linkWorkspacePackages", "preferWorkspacePackages", "injectWorkspacePackages", "supportedArchitectures", "strictDepBuilds")
PNPM_LINES = re.compile(r"(?m)^\s*((?:shamefully-hoist|node-linker|auto-install-peers|strict-peer-dependencies|public-hoist-pattern(?:\[\])?|hoist-pattern(?:\[\])?|hoist"
                        r"|resolution-mode|link-workspace-packages|prefer-workspace-packages|dedupe-peer-dependents)\s*=\s*[^$\s]+)\s*$")
NOT_THERE = re.compile(r"ERR_PNPM_NO_MATCHING_VERSION|ERR_PNPM_FETCH_404|Couldn't find (?:any versions|package)|404 Not Found|No candidates found|Package not found|YN0035")
TOO_NEW = re.compile(r"NO_MATURE|minimumReleaseAge|minimum release age|MinimalAgeGate|quarantine", re.I)
OVERRIDES = re.compile(r"(?m)^overrides:\n(?:[ \t]+.*\n)+\n?")
PEER = re.compile(r'warning "(.*?)" has (incorrect|unmet) peer dependency "(.+?)"\.')


# -- the program itself --------------------------------------------------------------------

@dataclass(frozen=True)
class Manager:
    kind: str     # yarn1, yarn (2 and later) or pnpm
    version: str  # exact, or only its first number when the project does not say more

    @property
    def title(self) -> str:
        return f"{'pnpm' if self.kind == 'pnpm' else 'Yarn'} {self.version}"

    @property
    def package(self) -> str:
        return {"yarn1": "yarn", "yarn": "@yarnpkg/cli-dist", "pnpm": "pnpm"}[self.kind] + f"@{self.version}"

    def script(self, folder: Path) -> Optional[Path]:
        names = {"yarn1": ("yarn/bin/yarn.js",), "yarn": ("@yarnpkg/cli-dist/bin/yarn.js",), "pnpm": ("pnpm/bin/pnpm.mjs", "pnpm/bin/pnpm.cjs")}[self.kind]
        return next((folder / "node_modules" / name for name in names if (folder / "node_modules" / name).is_file()), None)

    def install(self, only_versions: bool = False, scripts: bool = True) -> list[str]:
        """What to say to it. `only_versions`: work out the lockfile, install nothing (Yarn 1 cannot do that)."""
        if self.kind == "yarn1":
            return ["install", "--non-interactive", "--no-progress", *([] if scripts else ["--ignore-scripts"])]
        if self.kind == "yarn":
            return ["install", *(["--mode=update-lockfile"] if only_versions else [] if scripts else ["--mode=skip-build"])]
        return ["install", "--no-frozen-lockfile", *(["--lockfile-only"] if only_versions else []), *([] if scripts else ["--ignore-scripts"])]

    def variables(self, cache: str) -> dict[str, str]:
        """Settings for a copy: only ours, nothing of the user's."""
        address = npm_tool.REGISTRY
        found = {"CI": "true", "NO_COLOR": "1", "FORCE_COLOR": "0"}
        if self.kind == "pnpm":
            settings = {"registry": address, "store_dir": f"{cache}/store", "cache_dir": f"{cache}/pnpm", "state_dir": f"{cache}/state", "manage_package_manager_versions": "false",
                        "verify_deps_before_run": "false", "update_notifier": "false"}
            return found | {f"{start}_{name}": value for start in ("npm_config", "pnpm_config") for name, value in settings.items()}
        if self.kind == "yarn1":
            return found | {"YARN_CACHE_FOLDER": f"{cache}/yarn", "npm_config_registry": address}
        return found | {"YARN_RC_FILENAME": SETTINGS, "YARN_CACHE_FOLDER": f"{cache}/yarn", "YARN_GLOBAL_FOLDER": f"{cache}/global", "YARN_ENABLE_GLOBAL_CACHE": "false",
                        "YARN_ENABLE_TELEMETRY": "0", "YARN_ENABLE_IMMUTABLE_INSTALLS": "false", "YARN_IGNORE_PATH": "1", "YARN_NPM_REGISTRY_SERVER": address.rstrip("/"),
                        **({"YARN_UNSAFE_HTTP_WHITELIST": "127.0.0.1"} if address.startswith("http://127.0.0.1") else {})}

    def options(self) -> list[str]:
        return ["--no-default-rc"] if self.kind == "yarn1" else []  # or it reads settings in every folder above


def detect(project: Project, place: str, manifest: dict[str, Any]) -> tuple[str, Manager]:
    """The lockfile, and the program that goes with it."""
    lock = next((name for name in LOCKS if name in project.folders[place]), None)
    if lock is None:
        raise CannotTest("No Yarn or pnpm lockfile was found in that folder. Scan again, then retry.")
    said = re.match(r"(yarn|pnpm)@(\d+\.\d+\.\d+(?:-[\w.]+)?)(?=$|\+)", str(manifest.get("packageManager") or ""))
    version = said[2] if said and said[1] == LOCKS[lock] else None
    start = project.head(join(place, lock), 2000)
    if lock == "yarn.lock":
        if "__metadata:" not in start and (version is None or version.startswith("1.")):
            return lock, Manager("yarn1", CLASSIC)
        if version is None:
            settings = join(place, ".yarnrc.yml")
            found = re.search(r"(?m)^yarnPath:.*?yarn-(\d+\.\d+\.\d+)\.c?js", project.text(settings)) if project.exists(settings) else None
            made = re.search(r"(?m)^\s+version: \"?(\d+)", start)
            version = found[1] if found else "4" if not made or int(made[1]) >= 8 else "3"
        if int(version.split(".")[0]) < 3:
            raise CannotTest(f"This project uses Yarn {version}. Yarn 1, and Yarn 3 or later, can be tested.")
        return lock, Manager("yarn", version)
    made = re.search(r"(?m)^lockfileVersion: ['\"]?(\d+)", start)
    if made and int(made[1]) < 6 or version and int(version.split(".")[0]) < 8:
        raise CannotTest("This project uses an old version of pnpm. Version 8 or later is needed for this.")
    if version is None:  # what installed the packages that are there now
        installed = join(place, "node_modules/.modules.yaml")
        found = re.search(r"packageManager['\"]?:\s*['\"]?pnpm@(\d+\.\d+\.\d+)", project.text(installed)) if project.exists(installed) else None
        version = found[1] if found and int(found[1].split(".")[0]) >= 8 else "8" if made and int(made[1]) < 9 else "10"
    return lock, Manager("pnpm", version)


def fetch(session: Session, npm: Npm, manager: Manager) -> Path:
    """The program, from the public npm registry. npm compares it with the registry's checksum. Kept for the next time."""
    tools = data_folder() / "tools"
    kept = tools / re.sub(r"[^\w.-]", "", f"{manager.kind}-{manager.version}")
    found = manager.script(kept)
    if found:
        return found
    session.progress(f"Getting {manager.title}", 0, 0)
    tools.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="new-", dir=tools, ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        for name in ("home", "tool"):
            (work / name).mkdir()
        (work / "empty").write_text("")
        (work / "tool/package.json").write_text('{"private": true}')
        command = [str(npm.node), str(npm.script), "install", manager.package, "--json", "--ignore-scripts", *Npm.settings(work / "cache", work / "empty")]
        code, output = run(session, command, work / "tool", environment(work / "home"), work / "out")
        if code or manager.script(work / "tool") is None:
            raise CannotTest("registry.npmjs.org could not be reached. Check your internet connection and try again." if OFFLINE.search(output)
                             else f"{manager.title}, which this project uses, could not be fetched from the npm registry.")
        try:
            (work / "tool").replace(kept)
        except OSError:  # another test fetched it at the same time, or an earlier one was cut off
            if manager.script(kept) is None:
                shutil.rmtree(kept, ignore_errors=True)
                shutil.copytree(work / "tool", kept)
    return manager.script(kept)  # type: ignore[return-value]


def why(text: str) -> str:
    """Its own reason, in one line."""
    if TOO_NEW.search(text):
        return "this version was published very recently, and the project's settings say to wait with those."
    lines = [re.sub(r"^➤ YN\d+: [│┌└·\s]*", "", line).strip() for line in clean(text).splitlines()]
    errors = [line for line in lines if re.search(r"(?i)^error\b|ERR_PNPM|\berror:|✘|can't|cannot|couldn't|failed", line)] or [line for line in lines if line]
    return re.sub(r"(?i)^(?:error:?|\[?ERR_PNPM\w*\]?|ERROR|✘|\s)+[:\s]*", "", errors[0]).strip()[:250] if errors else "no reason was given."


# -- what a lockfile says --------------------------------------------------------------------

@dataclass
class Node:
    name: str
    version: str
    needs: dict[str, Optional[str]] = field(default_factory=dict)  # the range, or None when the lockfile does not say it
    links: dict[str, str] = field(default_factory=dict)            # which one it gets
    peers: dict[str, str] = field(default_factory=dict)            # packages that must be there next to it
    optional: set[str] = field(default_factory=set)
    own: bool = False                                              # a folder of the project itself
    file: Optional[tuple[str, str]] = None                         # address and checksum


class Locked:
    """The packages in a lockfile of Yarn or pnpm, as one graph."""

    def __init__(self, kind: str, text: str):
        self.nodes: dict[str, Node] = {}
        self.descriptors: dict[str, str] = {}
        {"yarn1": self._classic, "yarn": self._yarn, "pnpm": self._pnpm}[kind](text)
        self.packages = {key: node for key, node in self.nodes.items() if not node.own}

    def _classic(self, text: str) -> None:
        for entry in _yarn_classic(text):
            url, integrity = (entry.url or "").partition("#")[0], ""
            key = f"{entry.name}@{entry.version}|{entry.descriptors[0]}"
            self.nodes[key] = Node(entry.name, str(entry.version), dict(entry.dependencies), file=(url, integrity))
            self.descriptors |= {descriptor: key for descriptor in entry.descriptors}
        self._connect()

    def _yarn(self, text: str) -> None:
        for header, entry in _load(text, yaml.BaseLoader).items():
            entry = table(entry)
            if header == "__metadata" or not entry.get("resolution"):
                continue
            name, where = _split_descriptor(str(entry["resolution"]))
            if where.startswith("patch:") and "builtin<" in where:
                continue  # the same package again, with a small repair by Yarn itself
            optional = {n for n, details in table(entry.get("peerDependenciesMeta")).items() if str(table(details).get("optional")) == "true"}
            self.nodes[header] = Node(name, str(entry.get("version")), {n: str(s) for n, s in table(entry.get("dependencies")).items()}, {},
                                      {n: str(s) for n, s in table(entry.get("peerDependencies")).items()}, optional, where.startswith("workspace:"))
            self.descriptors |= {descriptor.strip(): header for descriptor in header.split(",")}
        self._connect()

    def _connect(self) -> None:
        for node in self.nodes.values():
            for name, spec in node.needs.items():
                target = next((self.descriptors[d] for d in (f"{name}@{spec}", f"{name}@npm:{spec}") if d in self.descriptors), None)
                if target:
                    node.links[name] = target

    def _pnpm(self, text: str) -> None:
        data = pnpm_document(text)
        info = table(data.get("packages"))
        for key, entry in (table(data.get("snapshots")) or info).items():
            base = key.partition("(")[0]
            details = {**table(info.get(base)), **table(info.get(key))}
            name, version = _pnpm_name(base, False)
            links = {**table(table(entry).get("dependencies")), **table(table(entry).get("optionalDependencies"))}
            optional = {n for n, d in table(details.get("peerDependenciesMeta")).items() if table(d).get("optional") is True}
            peers = {n: str(s) for n, s in table(details.get("peerDependencies")).items()}
            resolution = table(details.get("resolution"))
            url = text_or_none(resolution.get("tarball")) or f"{npm_tool.REGISTRY}{name}/-/{name.rpartition('/')[2]}-{version}.tgz"
            self.nodes[key] = Node(str(details.get("name") or name), str(details.get("version") or version), {n: None for n in links}, {n: str(v) for n, v in links.items()},
                                   peers, optional, resolution.get("type") == "directory", (url, str(resolution.get("integrity", ""))))
        for place, importer in (table(data.get("importers")) or {".": data}).items():
            found = {name: table(value) for section in SECTIONS for name, value in table(table(importer).get(section)).items()}
            self.nodes[f"importer:{place}"] = Node("", "", {n: str(v.get("specifier")) for n, v in found.items()}, {n: str(v.get("version")) for n, v in found.items()}, own=True)
        for node in self.nodes.values():
            node.links = {name: key for name, wanted in node.links.items() for key in (wanted, f"/{name}@{wanted}", f"{name}@{wanted}", f"/{wanted}") if key in self.nodes}

    def by_name(self) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for node in self.packages.values():
            found.setdefault(node.name, set()).add(node.version)
        return found

    def versions(self, name: str) -> set[str]:
        return self.by_name().get(name, set())

    def using(self, name: str, version: str) -> list[tuple[Node, str]]:
        """Which other packages use this one, and under which name."""
        return [(node, alias) for node in self.packages.values() for alias, key in node.links.items()
                if self.nodes[key].name == name and self.nodes[key].version == version and alias not in node.peers]

    def askers(self, name: str, version: str) -> set[str]:
        return {f"{node.name} {node.version} {'uses' if node.needs.get(alias) is None else 'needs'} {name}{_range(node.needs.get(alias))}" for node, alias in self.using(name, version)}

    def peers(self) -> list[tuple[str, str, str, Optional[str]]]:
        """Every package that must be there next to another one: who asks, for what, which range, and what it gets."""
        found: dict[tuple[str, str, str, Optional[str]], None] = {}
        berry = any(node.own and not key.startswith("importer:") for key, node in self.nodes.items())
        for node in self.nodes.values():
            if not berry:  # pnpm writes down what each package gets
                for name, spec in node.peers.items():
                    got = self.nodes.get(node.links.get(name, ""))
                    if got and not got.own or not got and name not in node.optional and name not in node.links:
                        found[f"{node.name} {node.version}", name, spec, got.version if got else None] = None
                continue
            for key in node.links.values():  # with Yarn it gets what the one that asks for it has
                child = self.nodes[key]
                for name, spec in child.peers.items():
                    got = self.nodes.get(node.links.get(name, ""))
                    if name in node.peers or node.name == name or got and got.own or not got and name in child.optional:
                        continue
                    found[f"{child.name} {child.version}", name, spec, got.version if got else None] = None
        return list(found)


def _range(spec: Optional[str]) -> str:
    return f" {spec.removeprefix('npm:')}" if spec else ""


def _load(text: str, loader: Any) -> dict[str, Any]:
    fast = getattr(yaml, f"C{loader.__name__}", loader)
    try:
        if re.search(r"(?m)[:\-\[,]\s+[&*][A-Za-z]", text) and any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(text, Loader=fast)):
            raise CannotTest("The project's lockfile or settings use a kind of shorthand (YAML aliases) that is not supported.")
        documents = [d for d in yaml.load_all(text, Loader=fast) if isinstance(d, dict)]
    except (yaml.YAMLError, ValueError, RecursionError):
        raise CannotTest("The project's lockfile or settings could not be read.") from None
    return documents[-1] if documents else {}


def pnpm_document(text: str) -> dict[str, Any]:
    return _load(text, yaml.SafeLoader)  # newer versions put pnpm itself in a first document of its own


# -- changing a lockfile ----------------------------------------------------------------------

def move(kind: str, text: str, name: str, moves: Iterable[str], source: Optional[str], target: str) -> str:
    """In a lockfile of Yarn, let the ranges `moves` lead to the entry for the range `target`. `source`: rename that range instead."""
    if kind == "yarn1":
        moved = {f"{name}@{spec}" for spec in moves}
        blocks, changed = re.split(r"\n(?=\S)", text.replace("\r\n", "\n")), []
        for block in blocks:
            header, found, rest = block.partition("\n")
            if header.startswith("#") or not header.endswith(":") or not found:
                changed.append(block)
                continue
            asked = [_unquote(part) for part in re.findall(r'"[^"]*"|[^,\s][^,]*', header[:-1])]
            if source is not None:
                new = [f"{name}@{target}" if d == f"{name}@{source}" else d for d in asked]
            elif f"{name}@{target}" in asked:
                new = asked + sorted(moved - set(asked))
            else:
                new = [d for d in asked if d not in moved]
            if new:
                written = ", ".join(json.dumps(d) if re.search(r"[\s:,\"]|^@|^(?:true|false)|^[^a-zA-Z]", d) else d for d in dict.fromkeys(new))
                changed.append(block if new == asked else f"{written}:\n{rest}")
        return "\n".join(changed)
    data = _load(text, yaml.BaseLoader)

    def rename(descriptor: str, old: str, new: str) -> str:
        return descriptor.replace(f"npm:{old}", f"npm:{new}") if descriptor == f"{name}@npm:{old}" else \
            descriptor.replace(f"npm%3A{old}#", f"npm%3A{new}#") if descriptor.startswith(f"{name}@patch:{name}@npm%3A{old}#") else descriptor
    result: dict[str, Any] = {}
    plain = [spec.removeprefix("npm:") for spec in moves]
    for header, entry in data.items():
        asked = [d.strip() for d in header.split(",")]
        if source is not None:
            new = [rename(d, source, target) for d in asked]
        elif any(rename(d, target, "") != d for d in asked):
            new = asked + [rename(d, target, spec) for d in asked for spec in plain if rename(d, target, spec) != d]
        else:
            new = [d for d in asked if all(rename(d, spec, "") == d for spec in plain)]
        if new:
            result[", ".join(dict.fromkeys(new))] = entry
    return json.dumps(result, indent=1)


# -- the copy -----------------------------------------------------------------------------------

class Packages(Copy):
    """The project's package.json files, lockfile and settings, without anything private or that could run."""

    def __init__(self, project: Project, place: str, exclude: list[str], outcome: Outcome):
        self.project, self.place = project, place
        self.registries, self.parser = Registries(project, place), NpmParser(project)
        self.exclude, self.outcome = exclude, outcome
        self.manifests, self.names_out, self.replaced, self.complete = {}, set(), set(), False
        self.locked = {"yes": True}
        try:
            root = project.json(join(place, "package.json"))
            self.lock_name, self.manager = detect(project, place, root)
            text = project.text(join(place, self.lock_name))
            self.rules_file = {"pnpm": "pnpm-workspace.yaml", "yarn": ".yarnrc.yml"}.get(self.manager.kind, "")
            settings = _load(project.text(join(place, self.rules_file)), yaml.SafeLoader if self.manager.kind == "pnpm" else yaml.BaseLoader) \
                if self.rules_file and project.exists(join(place, self.rules_file)) else {}
            members = {os.path.relpath(m, place or ".").replace("\\", "/") for m in self.parser._workspace_members(place, root)} if self.manager.kind != "pnpm" else \
                {p for p in table(pnpm_document(text).get("importers")) if p != "."}
            sources = {"": root, **{m: project.json(join(join(place, m), "package.json")) for m in sorted(members) if npm_tool._inside(m)}}
        except UnreadableFile as error:
            raise CannotTest(f"The project's package files could not be read: {error}") from None
        self.originals, self.members = sources, {str(s["name"]) for m, s in sources.items() if m and s.get("name")}
        pnpm = table(root.get("pnpm"))
        if any(project.exists(join(place, f".pnpmfile.{kind}")) for kind in ("cjs", "mjs", "js")) and self.manager.kind == "pnpm":
            raise CannotTest("This project changes its packages with a program of its own (.pnpmfile), so an update cannot be tested without running that.")
        if table(pnpm.get("patchedDependencies")) or table(settings.get("patchedDependencies")) or self.manager.kind == "yarn" and re.search(r"@patch:(?![^\n]*builtin<)", text):
            raise CannotTest("This project repairs some of its packages with patches of its own. Updates cannot be tested for such projects yet.")

        found = NpmParser(project).parse(place, {self.lock_name, "package.json"})
        for component in found.components.values():
            if component.name not in self.members:
                self._judge(component.name, component.origin)
        for source in sources.values():
            for section in SECTIONS:
                for name, spec in table(source.get(section)).items():
                    if name in self.members or str(spec).startswith("workspace:"):
                        continue
                    declared = self.parser._component(Declared(name, str(spec), "runtime", "", 0), self.registries)
                    if declared is None or declared.origin != "registry":
                        self.names_out.add(name)
                    if declared is not None:
                        self._judge(declared.name, declared.origin)
        self.rules: dict[str, str] = {}
        self._settings(root, pnpm, settings)
        for member, source in sources.items():
            clean_one: dict[str, Any] = {"name": f"project-{len(self.manifests)}", "version": "1.0.0", "private": True}
            if member and source.get("name"):
                clean_one |= {"name": source["name"], "version": str(source.get("version") or "0.0.0")}  # only used on this computer, to connect the project's folders
            for section in SECTIONS:
                clean_one[section] = {n: self._own(n, s) for n, s in table(source.get(section)).items() if isinstance(s, str) and self._allowed(n, s)}
            if isinstance(source.get("peerDependenciesMeta"), dict):
                clean_one["peerDependenciesMeta"] = source["peerDependenciesMeta"]
            self.manifests[member] = clean_one
        if self.manager.kind != "pnpm" and len(sources) > 1:
            self.manifests[""]["workspaces"] = sorted(m for m in sources if m)
        if self.rules and self.manager.kind != "pnpm":
            self.manifests[""]["resolutions"] = self.rules
        if self.manager.kind == "pnpm" and self._old_pnpm():
            self.manifests[""]["pnpm"] = {k: v for k, v in self.extra.items() if k not in ("catalog", "catalogs")}
        self.lock = self._clean_lock(text)

    def _old_pnpm(self) -> bool:
        return int(self.manager.version.split(".")[0]) < 10

    def _own(self, name: str, spec: str) -> str:
        """The project's own folders must never be looked up in the registry."""
        if name not in self.members or spec.startswith("workspace:"):
            return spec
        version = next(str(s.get("version") or "0.0.0") for s in self.originals.values() if s.get("name") == name)
        return version if self.manager.kind == "yarn1" else "workspace:*"

    def _settings(self, root: dict[str, Any], pnpm: dict[str, Any], settings: dict[str, Any]) -> None:
        self.lines = ""
        if self.manager.kind == "pnpm":
            self.extra = {name: value for name, value in {**pnpm, **settings}.items() if name in PNPM_SETTINGS}
            rules = {**table(pnpm.get("overrides")), **table(settings.get("overrides")), **table(root.get("resolutions"))}
            path = join(self.place, ".npmrc")
            if self.project.exists(path):
                self.lines = "\n".join(PNPM_LINES.findall(self.project.text(path)))
        else:
            self.extra = {name: value for name, value in settings.items() if name in YARN_SETTINGS} if self.manager.kind == "yarn" else {}
            rules = table(root.get("resolutions"))
        self.catalogs = {"": table(self.extra.get("catalog")), **{n: table(c) for n, c in table(self.extra.get("catalogs")).items()}}
        for name, versions in self.catalogs.items():
            for package in [p for p, spec in versions.items() if not self._allowed(p, str(spec))]:
                del versions[package]
        extensions = table(self.extra.get("packageExtensions"))
        if any(name in json.dumps(extensions) for name in self.names_out):
            self.extra.pop("packageExtensions")
        self.extra.pop("overrides", None)
        for key, value in rules.items():
            if not re.fullmatch(r"(?:npm:|catalog:)?[@\w./^~<>=|*\s+$-]*", str(value)) or "/" in re.sub(r"npm:@[^/]+/", "", str(value)):
                raise CannotTest(f"Your project replaces {rule_name(key)} by a rule of its own, so this update cannot be tested yet.")
            if self._allowed(rule_name(key), str(value)):
                self.rules[key] = str(value)
        if self.rules and self.manager.kind == "pnpm":
            self.extra["overrides"] = self.rules

    def _clean_lock(self, text: str) -> str:
        """Only public packages stay in. A public one that needs a private one cannot be tested without giving away its name."""
        def need(owner: str, names: Iterable[str]) -> None:
            for name in names:
                if name in self.names_out:
                    raise CannotTest(f"{owner} needs {name}, which is not from the public registry or is on your list of packages never to send, so this cannot be tested.")
        if self.manager.kind == "yarn1":
            entries = {entry.line: entry for entry in _yarn_classic(text)}
            kept, keep = [], True
            for number, line in enumerate(text.splitlines(), 1):
                if number in entries:
                    entry = entries[number]
                    keep = self._allowed(entry.name, "") and all(self._allowed(_split_descriptor(d)[0], "") for d in entry.descriptors)
                    if keep:
                        need(entry.name, (n for n, _ in entry.dependencies))
                if keep:
                    kept.append(line)
            return "\n".join(kept) + "\n"
        if self.manager.kind == "yarn":
            data, result = _load(text, yaml.BaseLoader), {}
            for header, entry in data.items():
                name, where = _split_descriptor(str(table(entry).get("resolution") or ""))
                if where.startswith("workspace:") or header != "__metadata" and not self._allowed(name, ""):
                    continue
                need(name, table(table(entry).get("dependencies")))
                result[header] = entry
            return json.dumps(result, indent=1)
        data = pnpm_document(text)
        for section in ("packages", "snapshots"):
            for key, entry in list(table(data.get(section)).items()):
                name = str(table(entry).get("name") or _pnpm_name(key.partition("(")[0], False)[0])
                if not self._allowed(name, ""):
                    del data[section][key]
                    continue
                peers = table(table(table(data.get("packages")).get(key.partition("(")[0])).get("peerDependencies"))
                need(name, (n for part in ("dependencies", "optionalDependencies") for n in table(table(entry).get(part)) if n not in peers))
        for importer in table(data.get("importers")).values():
            for section in SECTIONS:
                for name in [n for n in table(table(importer).get(section)) if not self._allowed(n, "") and n not in self.members]:
                    del importer[section][name]
        for part in ("pnpmfileChecksum", "patchedDependencies", "packageExtensionsChecksum"):
            data.pop(part, None)
        return json.dumps(data, indent=1, default=str)

    # -- writing -------------------------------------------------------------------------

    def state(self) -> tuple[dict[str, Any], str, dict[str, Any]]:
        return copying.deepcopy(self.manifests), self.lock, copying.deepcopy(self.extra)

    def write(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(exist_ok=True)
        self._write_manifests()
        (folder / self.lock_name).write_text(self.lock, "utf-8", newline="\n")
        for name, text in self.settings_files().items():
            (folder / name).write_text(text, "utf-8")

    def settings_files(self) -> dict[str, str]:
        if self.manager.kind == "yarn1":
            return {}
        if self.manager.kind == "yarn":
            return {SETTINGS: json.dumps(self.extra) if self.extra else ""}
        extra = {k: v for k, v in self.extra.items() if not self._old_pnpm() or k in ("catalog", "catalogs")}
        return {"pnpm-workspace.yaml": json.dumps({"packages": sorted(m for m in self.originals if m) or ["."], **extra}), ".npmrc": self.lines + "\n" if self.lines else ""}

    def files(self) -> list[str]:
        """Everything that can differ before and after an update."""
        return [*(join(member, "package.json") for member in self.manifests), self.lock_name, *self.settings_files()]

    def _write_manifests(self) -> None:
        super()._write_manifests()
        if self.complete:
            for member in self.manifests:  # it must not fetch another version of itself, or read the rules that were left out
                path = self.folder / member / "package.json"
                manifest = json.loads(path.read_text("utf-8"))
                for name in ("packageManager", "devEngines", "pnpm", "resolutions"):
                    if name not in self.manifests[member]:
                        manifest.pop(name, None)
                path.write_text(json.dumps(manifest), "utf-8")

    # -- asking for another version ---------------------------------------------------------

    def asked(self, name: str) -> list[tuple[str, str, str]]:
        """Where the project itself asks for a package: folder, section and range."""
        found = [(member, section, str(table(source.get(section))[name])) for member, source in self.originals.items() for section in SECTIONS if name in table(source.get(section))]
        return [f for f in found if f[1] != "peerDependencies"] or found

    def set_exact(self, name: str, target: str) -> None:
        for member, section, spec in self.asked(name):
            if spec.startswith("catalog:"):
                self.catalogs[spec.removeprefix("catalog:").removesuffix("default")][name] = target
            else:
                self.manifests[member][section][name] = target
        self._write_manifests()
        for file, text in self.settings_files().items():
            (self.folder / file).write_text(text, "utf-8")

    def set_extra(self, name: str, target: Optional[str]) -> None:
        if target:
            self.manifests[""]["dependencies"][name] = target
        else:
            self.manifests[""]["dependencies"].pop(name, None)
        self._write_manifests()

    def set_rules(self, rules: dict[str, str]) -> None:
        mine = {**self.rules, **rules}
        self.extra.pop("overrides", None)
        if mine:
            self.extra["overrides"] = mine
        if self._old_pnpm():
            self.manifests[""]["pnpm"] = {k: v for k, v in self.extra.items() if k not in ("catalog", "catalogs")}
        self._write_manifests()
        for file, text in self.settings_files().items():
            (self.folder / file).write_text(text, "utf-8")


def rule_name(key: str) -> str:
    """The package that a rule in "resolutions" or "overrides" is about, such as "a>b@^1" or "**/b"."""
    last = re.split(r">(?!=)", key)[-1]
    match = re.search(r"((?:@[^/@]+/)?[^/@]+)(?:@.+)?$", last)
    return match[1] if match else last


# -- the steps -----------------------------------------------------------------------------------

class Worker:
    """One folder with a project in it: the copy, or (in stackbom.change) the project itself."""

    def __init__(self, session: Session, npm: Npm, manager: Manager, script: Path, folder: Path, lock: str, work: Path, variables: dict[str, str], options: list[str]):
        self.session, self.npm, self.manager, self.script, self.folder, self.lock, self.work = session, npm, manager, script, folder, folder / lock, work
        self.variables, self.options, self.only_versions = variables, options, manager.kind != "yarn1"

    def install(self, scripts: bool = False, only_versions: Optional[bool] = None) -> tuple[int, str]:
        only = self.only_versions if only_versions is None else only_versions
        return run(self.session, [str(self.npm.node), str(self.script), *self.options, *self.manager.install(only, scripts)], self.folder, self.variables, self.work / "out")

    def read(self) -> Locked:
        try:
            return Locked(self.manager.kind, self.lock.read_text("utf-8-sig"))
        except OSError:
            raise CannotTest("There is no lockfile.") from None


def accepts(session: Session, npm: Npm, work: Path, pairs: Iterable[tuple[str, str]]) -> dict[tuple[str, str], Optional[bool]]:
    """Does each range accept the version? None when the range is not one. By npm's own rules, with npm's own code."""
    pairs = sorted(set(pairs))
    module = npm.script.parents[1] / "node_modules/semver"
    if not pairs:
        return {}
    (work / "pairs").write_text(json.dumps([[v, _plain(r)] for v, r in pairs]), "utf-8")
    code, text = run(session, [str(npm.node), "-e", "const s=require(process.argv[1]);console.log('STACKBOM'+JSON.stringify(JSON.parse(require('fs').readFileSync(process.argv[2],'utf8'))"
                               ".map(([v,r])=>s.validRange(r,{loose:true})===null?null:s.satisfies(v,r,{loose:true}))))", str(module), str(work / "pairs")],
                     work, environment(work / "home"), work / "out")
    match = re.search(r"STACKBOM(\[.*\])", text)
    if code or not match:
        raise CannotTest("The versions could not be compared: npm on this computer seems to be damaged.")
    return dict(zip(pairs, json.loads(match[1])))


def _plain(spec: str) -> str:
    """The range in "npm:^1", "npm:other@^1" and "workspace:^1"."""
    spec = re.sub(r"^(npm|workspace):", "", spec)
    return _split_descriptor(spec)[1] if re.match(r"@?[a-zA-Z][^@]*@", spec) else spec


def movers(worker: Worker, now: Locked, name: str, current: str, target: str) -> tuple[list[tuple[Node, str, str]], list[str]]:
    """Packages that use the old version: those whose range also accepts the new one, and why the others do not."""
    using = [(node, alias, node.needs.get(alias)) for node, alias in now.using(name, current)]
    if any(spec is None for _, _, spec in using):  # pnpm does not write the ranges down
        ranges: dict[tuple[str, str], dict[str, Any]] = {}
        worker.session.each("Reading what the packages ask for", {(node.name, node.version) for node, _, _ in using},
                            lambda who: ranges.__setitem__(who, details(worker.session, *who)))
        using = [(node, alias, str({**table(ranges[node.name, node.version].get("dependencies")), **table(ranges[node.name, node.version].get("optionalDependencies"))}.get(alias, "")))
                 for node, alias, _ in using]
    answer = accepts(worker.session, worker.npm, worker.work, [(target, spec) for _, _, spec in using])
    return [(node, alias, spec) for node, alias, spec in using if answer[target, spec]], \
        sorted({f"{node.name} {node.version} needs {name}{_range(spec)}" for node, _, spec in using if not answer[target, spec]})


def details(session: Session, name: str, version: str) -> dict[str, Any]:
    """What the registry says about one version."""
    return table(session.get(f"{npm_tool.REGISTRY}{in_address(name, safe='@')}/{in_address(version)}", lambda answer: answer.json()))


def indirect(worker: Worker, project: Any, now: Locked, name: str, current: str, target: str) -> Optional[tuple[str, list[str]]]:
    """A package that comes in through others: give the new version to every package that accepts it. A problem, or None."""
    accepted, refused = movers(worker, now, name, current, target)
    if refused:
        return "", refused
    if not accepted:
        raise CannotTest(f"No package uses {name} {current} any more. Scan again, then retry.")
    kind, old = worker.manager.kind, worker.lock.read_text("utf-8-sig").replace("\r\n", "\n")
    if kind == "pnpm":
        project.set_rules({f"{node.name}@{node.version}>{alias}": target if alias == name else f"npm:{name}@{target}" for node, alias, _ in accepted})
    else:
        project.set_extra(name, target)
    code, text = worker.install()
    if code:
        return text, []
    if kind == "pnpm":
        # Without the rules pnpm would choose all over again, so they are taken out of the lockfile as well.
        lock = OVERRIDES.sub("", worker.lock.read_text("utf-8"))
        own = OVERRIDES.search(old)
        worker.lock.write_text(re.sub(r"(?m)^(?=importers:|packages:|dependencies:)", lambda _: own[0], lock, count=1) if own else lock, "utf-8", newline="\n")
        project.set_rules({})
    else:
        lock = move(kind, worker.lock.read_text("utf-8"), name, [spec for _, _, spec in accepted], None, target)
        worker.lock.write_text(lock, "utf-8", newline="\n")
        project.set_extra(name, None)
    code, text = worker.install()
    return (text, []) if code else None


@dataclass
class Plan:
    """What the project's own tests need: the same files as in this test, before and after."""
    copy: Packages
    manager: Manager
    script: Path
    npm: Npm
    before: tuple[dict[str, Any], str, dict[str, Any]]
    after: tuple[dict[str, Any], str, dict[str, Any]]

    def write(self, folder: Path, updated: bool) -> None:
        self.copy.complete = True
        self.copy.manifests, self.copy.lock, self.copy.extra = copying.deepcopy(self.after if updated else self.before)
        self.copy.write(folder)


def test(session: Session, project: Project, update: Update, exclude: list[str], outcome: Outcome) -> Optional[Plan]:
    name, target = update.name, update.target
    if not NAME.fullmatch(name) or not EXACT.fullmatch(target) or not target[0].isdigit():
        raise CannotTest("That is not a valid package name or version.")
    npm = Npm.find()
    copy = Packages(project, update.place, exclude, outcome)
    if copy.leaves_out(name):
        raise CannotTest(f"{name} does not come from the public registry, or is on your list of packages never to send, so it cannot be tested.")
    if any(rule_name(key) == name for key in copy.rules):
        raise CannotTest(f"Your project has a rule of its own for the version of {name} (\"{'overrides' if copy.manager.kind == 'pnpm' else 'resolutions'}\"). Change it there first.")
    asked = copy.asked(name)
    if any(spec.startswith("npm:") for _, _, spec in asked):
        raise CannotTest(f"Your project uses another package under the name {name}, so this cannot be tested yet.")
    script = fetch(session, npm, copy.manager)
    session.progress("Preparing a copy", 0, 0)
    with tempfile.TemporaryDirectory(prefix="stackbom-", ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        (work / "home").mkdir()
        if copy.manager.kind == "yarn1" and shutil.disk_usage(work).free < ROOM:
            raise CannotTest("There is not enough free space for a test: Yarn 1 must install the packages in a temporary folder. About 1 GB is needed.")
        copy.write(work / "project")
        worker = Worker(session, npm, copy.manager, script, work / "project", copy.lock_name, work,
                        environment(work / "home", **copy.manager.variables(str(work / "cache")), **({"YARN_ENABLE_SCRIPTS": "false"} if copy.manager.kind == "yarn" else {})), copy.manager.options())
        after = _compare(session, worker, copy, update, bool(asked), outcome)
        return Plan(copy, copy.manager, script, npm, after[0], after[1]) if after else None


def _compare(session: Session, worker: Worker, copy: Packages, update: Update, direct: bool, outcome: Outcome) -> Any:
    name, target, tool = update.name, update.target, worker.manager.title
    # First without the update, so that only what the update changes is reported.
    session.progress("Reading the current versions", 0, 0)
    code, text = worker.install()
    if code:
        raise CannotTest(_offline(text) or f"{tool} could not read this project as it is now: {why(text)}")
    before, wrong_before = worker.read(), _wrong(worker, text)
    copy.lock = worker.lock.read_text("utf-8")
    first = copy.state()
    outcome.compared = len(before.by_name())
    current = update.current or next(iter(sorted(before.versions(name))), None)

    session.progress("Working out the new versions", 0, 0)
    if direct:
        copy.set_exact(name, target)
        code, text = worker.install()
        problem = (text, []) if code else None
    else:
        problem = indirect(worker, copy, before, name, str(current), target)
    if problem and problem[1]:
        outcome.status = "blocked"
        outcome.reasons = [f"{name} {current} would stay in the project, because {_few(problem[1])}. Update {'that package' if len(problem[1]) == 1 else 'those packages'} first."]
        return None
    if problem:
        if NOT_THERE.search(problem[0]) and not TOO_NEW.search(problem[0]):
            raise CannotTest(f"{name} {target}, or something it needs, was not found in the npm registry. Check the version number.")
        raise CannotTest(_offline(problem[0]) or f"{tool} could not work out this update: {why(problem[0])}")
    after = worker.read()
    if target not in after.versions(name):
        raise CannotTest(f"{tool} did not use the new version, so there is no result.")
    copy.lock = worker.lock.read_text("utf-8")

    session.progress("Comparing versions", 0, 0)
    outcome.reasons = [text for text in _wrong(worker, text) if text not in wrong_before] if direct else [text for text in _wrong(worker, "") if text not in wrong_before]
    if wrong_before:
        more = f", and {len(wrong_before) - 5} more" if len(wrong_before) > 5 else ""
        outcome.note(f"Not caused by this update, but already the case today: {'; '.join(wrong_before[:5])}{more}.")
    keep = sorted(after.askers(name, current)) if current and current != target else []
    if keep:
        outcome.note(f"{name} {current} stays next to the new version, because {_few(keep)}.")
    _changes(before, after, name, outcome)  # type: ignore[arg-type]
    outcome.status = "blocked" if outcome.reasons else "fits"
    outcome.note(f"Tested with {tool}, which this project uses.")
    _notes(session, copy, before, after, update, current, direct, outcome)
    return first, copy.state()


def _notes(session: Session, copy: Packages, before: Locked, after: Locked, update: Update, current: Optional[str], direct: bool, outcome: Outcome) -> None:
    name, target = update.name, update.target
    new, old = details(session, name, target), details(session, name, current) if current else {}
    needs_node = text_or_none(table(new.get("engines")).get("node"))
    if needs_node and needs_node != table(old.get("engines")).get("node"):
        outcome.note(f"{name} {target} asks for Node.js {needs_node[:60]}. Check that you use that.")
    if INSTALL_SCRIPTS & set(table(new.get("scripts"))) & {"preinstall", "install", "postinstall"}:
        outcome.note(f"{name} {target} runs a script of its own when it is installed. The test did not run it.")
    if new.get("deprecated"):
        outcome.note(f"The authors no longer support {name} {target}.")
    if not direct:
        outcome.note(f"Your project does not ask for {name} itself. It comes in through other packages.")
    if outcome.status == "blocked" or copy.manager.kind == "yarn1":
        return  # Yarn 1 has downloaded and compared the files already
    old_ones = {(n.name, n.version) for n in before.packages.values()}
    come = sorted({(n.name, n.version) for n in after.packages.values()} - old_ones)
    files: list[tuple[str, str, str, bytes]] = []

    def find(who: tuple[str, str]) -> None:
        known = table(details(session, *who).get("dist"))
        match = re.match(r"(sha512|sha1)-([A-Za-z0-9+/=]+)", str(known.get("integrity", "")))
        if match and host_of(str(known.get("tarball", ""))) in PUBLIC_HOSTS:
            files.append((who[0], str(known["tarball"]), match[1], base64.b64decode(match[2])))
    session.each("Reading the checksums", come, find)
    session.verify(sorted(files), outcome)


def _offline(text: str) -> Optional[str]:
    return "registry.npmjs.org could not be reached. Check your internet connection and try again." if OFFLINE.search(text) and not NOT_THERE.search(text) else None


def _wrong(worker: Worker, output: str) -> list[str]:
    """Packages that get a version they do not accept, or miss one that must be there next to them."""
    if worker.manager.kind == "yarn1":  # its lockfile does not say this, but it warns
        found = set()
        for path, kind, wanted in PEER.findall(clean(output)):
            by, need = (value[::-1].replace("@", " ", 1)[::-1] for value in (path.rpartition(" > ")[2], wanted))
            found.add(f"{by} needs {need}" + (", which is missing" if kind == "unmet" else ", but gets another version"))
        return sorted(found)
    peers = worker.read().peers()
    answer = accepts(worker.session, worker.npm, worker.work, [(got, spec) for _, _, spec, got in peers if got])
    return sorted({f"{by} needs {name} {spec}" + (f", but gets {got}" if got else ", which is missing")
                   for by, name, spec, got in peers if not got or answer[got, spec] is False})
