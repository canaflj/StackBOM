"""Ruby projects: Gemfile.lock, Gemfile and *.gemspec. The last two are programs, and are only read as text."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator, Optional

from stackbom.files import host_of, join
from stackbom.models import Component, Key, Result, ScanInput, Source
from stackbom.parsers.base import Reader

PUBLIC = {"rubygems.org", "www.rubygems.org", "index.rubygems.org"}
NOT_AT_RUNTIME = {"development", "test", "tests", "ci", "lint", "linting", "rubocop", "doc", "docs", "documentation", "console", "debug"}
LOCKS = (("Gemfile", "Gemfile.lock"), ("gems.rb", "gems.locked"))
EXACT = re.compile(r"=?\s*(\d[0-9A-Za-z.]*)")


@dataclass
class Section:
    kind: str
    line: int
    remotes: list[str] = field(default_factory=list)
    gems: list[tuple[int, str, str, list[str]]] = field(default_factory=list)  # line, name, version, what it needs


class RubyParser(Reader):
    ecosystem = "gem"
    label = "Ruby"

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        specs = sorted(f for f in files if f.endswith(".gemspec"))
        for gemfile, lock in LOCKS:
            declared = self._gemfile(result, join(folder, gemfile)) if gemfile in files else []
            declared += [c for name in specs for c in self._gemspec(result, join(folder, name))]
            text = self.read(result, self.project.text, join(folder, lock)) if lock in files else None
            if text is not None:
                self._lockfile(result, folder, join(folder, lock), text, declared)
                return result
            if gemfile not in files and self._locked_above(folder):
                continue
            if gemfile in files or specs and gemfile == "gems.rb":
                self._without_lock(result, declared, lock if gemfile in files else "Gemfile.lock")
                return result
        return result

    def _without_lock(self, result: Result, declared: list[Component], lock: str) -> None:
        for component in declared:
            result.add(component)
        for path in {s.file for c in declared for s in c.sources}:
            result.inputs.add(ScanInput(path, "gem", "gemspec" if path.endswith(".gemspec") else path.rpartition("/")[2], False))
            result.warn(path, f"No {lock} could be read, so only the packages named here are listed. Run \"bundle lock\" to create one.")

    # -- Gemfile and gemspec ----------------------------------------------------

    def _gemfile(self, result: Result, path: str) -> list[Component]:
        text = self.read(result, self.project.text, path)
        found: dict[str, Component] = {}
        blocks: list[tuple[Optional[set[str]], Optional[str]]] = []  # groups and origin that a "do ... end" sets
        usual = "registry"
        for number, code in _statements(text or ""):
            if match := re.match(r"source\s*\(?\s*[\"']([^\"']+)[\"']\s*\)?\s*(do\b)?", code):
                origin = "registry" if host_of(match[1]) in PUBLIC else "private"
                if match[2]:
                    blocks.append((None, origin))
                else:
                    usual = origin if usual == "registry" else usual
            elif match := re.match(r"group\b(.*)\bdo\b", code):
                blocks.append((set(re.findall(r"[:\"'](\w+)", match[1])), None))
            elif re.match(r"(git|path|github)\b.*\bdo\b", code):
                blocks.append((None, "path" if code.startswith("path") else "git"))
            elif match := re.match(r"gem\s*\(?\s*[\"']([\w.-]+)[\"'](.*)", code):
                name, rest = match[1], match[2]
                inline = re.search(r"\bgroups?(?::|\s*=>|[\"']\s*=>)\s*(\[[^\]]*\]|:\w+|[\"']\w+[\"'])", rest)
                groups = set().union(*(g for g, _ in blocks if g)) | set(re.findall(r"[:\"'](\w+)", inline[1]) if inline else ())
                origin = next((o for _, o in reversed(blocks) if o), usual)
                if re.search(r"\b(git|github|gitlab|bitbucket|gist)(:|\s*=>)", rest):
                    origin = "git"
                elif re.search(r"\bpath(:|\s*=>)", rest):
                    origin = "path"
                elif source := re.search(r"\bsource(?::|\s*=>)\s*[\"']([^\"']+)", rest):
                    origin = "registry" if host_of(source[1]) in PUBLIC else "private"
                wanted = re.match(r"(?:\s*,\s*[\"'][^\"']*[\"'](?!\s*=>))*", rest)
                component = _component(name, re.findall(r"[\"']([^\"']*)[\"']", wanted[0] if wanted else ""),
                                       "dev" if groups and groups <= NOT_AT_RUNTIME else "runtime", origin, Source(path, number))
                if name in found:
                    found[name].merge(component)
                else:
                    found[name] = component
            elif code == "end" or code.startswith("end "):
                if blocks:
                    blocks.pop()
            elif re.match(r"(if|unless|case|begin|def|while)\b", code) or re.search(r"\bdo\b\s*(\|[^|]*\|)?$", code):
                blocks.append((None, None))
        return list(found.values())

    def _gemspec(self, result: Result, path: str) -> list[Component]:
        text = self.read(result, self.project.text, path)
        found = []
        for number, code in _statements(text or ""):
            match = re.search(r"\.add_(runtime_|development_)?dependency\s*\(?\s*[\"']([\w.-]+)[\"'](.*)", code)
            if match:
                found.append(_component(match[2], re.findall(r"[\"']([^\"']*)[\"']", match[3]), "dev" if match[1] == "development_" else "runtime", "registry", Source(path, number)))
        return found

    # -- Gemfile.lock -----------------------------------------------------------

    def _lockfile(self, result: Result, folder: str, path: str, text: str, declared: list[Component]) -> None:
        keys: dict[str, Key] = {}
        needs: list[tuple[Key, list[str]]] = []
        own: set[Key] = set()
        asked: list[str] = []
        for section in _sections(text):
            if section.kind == "DEPENDENCIES":
                asked = [name for _, name, _, _ in section.gems]
                continue
            origin = {"GIT": "git", "PATH": "path", "PLUGIN SOURCE": "private"}.get(section.kind) or (
                "registry" if section.remotes and all(host_of(r) in PUBLIC for r in section.remotes) else "private")
            mine = section.kind == "PATH" and all(self._inside(folder, remote) for remote in section.remotes)
            for line, name, version, wanted in section.gems:
                version = version.partition("-")[0]  # what follows is the kind of computer: 1.15.4-x86_64-linux
                keys[name] = result.add(Component("gem", name, version or None, confidence="high" if version else "unknown", origin=origin, sources={Source(path, line)}))
                needs.append((keys[name], wanted))
                if mine:
                    own.add(keys[name])
        for key, wanted in needs:
            result.edges |= {(key, keys[name]) for name in wanted if name in keys and keys[name] != key}
        use: dict[str, str] = {}
        for component in declared:
            use[component.name] = min(use.get(component.name, component.scope), component.scope, key=("runtime", "dev").index)
        roots: dict[str, set[Key]] = {"runtime": set(), "dev": set()}
        for name in asked:
            if name in keys:
                roots[use.get(name, "runtime")].add(keys[name])
        result.set_scopes(roots, {key: "runtime" for key in keys.values()})
        result.drop_own(own)
        result.inputs.add(ScanInput(path, "gem", path.rpartition("/")[2], True))
        for component in declared:
            if component.name not in keys and component.origin != "path" and not any(s.file.endswith(".gemspec") for s in component.sources):
                result.add(component)
                result.warn(path, "Out of date, or made for another kind of computer: the Gemfile asks for packages that are not in it. Run \"bundle lock\".")

    def _locked_above(self, folder: str) -> bool:
        """Is this a gem that a lockfile higher up already covers?"""
        for place in self.above(folder)[1:]:
            for _, lock in LOCKS:
                text = self.quietly(self.project.text, join(place, lock)) if lock in self.project.folders.get(place, ()) else None
                if any(s.kind == "PATH" and folder in [join(place, r) for r in s.remotes] for s in _sections(text or "")):
                    return True
        return False

    def _inside(self, folder: str, path: str) -> bool:
        if re.match(r"[/\\]|[A-Za-z]:", path):
            return False
        return any(f.endswith(".gemspec") for f in self.project.folders.get(join(folder, path), ()))


def _component(name: str, wanted: list[str], scope: str, origin: str, source: Source) -> Component:
    wanted = [w for w in wanted if re.match(r"\s*[<>=~!]*\s*\d", w)]
    exact = EXACT.fullmatch(wanted[0].strip()) if len(wanted) == 1 else None
    return Component("gem", name, exact[1] if exact else None, True, scope, "medium" if exact else "low" if wanted else "unknown", origin=origin,
                     specs={", ".join(wanted)} if wanted else set(), sources={source})


def _statements(text: str) -> Iterator[tuple[int, str]]:
    """Lines without comments. One that ends with a comma goes on in the next."""
    start, code = 0, ""
    for number, line in enumerate(text.splitlines(), 1):
        line = re.sub(r"(^|\s)#(?!\{).*$", "", line).strip()
        if not code:
            start = number
        code = f"{code} {line}" if code else line
        if code and (not code.endswith(",") or len(code) > 5000):
            yield start, code
            code = ""
    if code:
        yield start, code


def _sections(text: str) -> list[Section]:
    found: list[Section] = []
    for number, line in enumerate(text.splitlines(), 1):
        if line and not line.startswith(" "):
            found.append(Section(line.strip(), number))
        elif not found:
            continue
        elif match := re.fullmatch(r"  remote: (\S+)\s*", line):
            found[-1].remotes.append(match[1])
        elif found[-1].kind == "DEPENDENCIES" and (match := re.match(r"  ([\w.-]+)!?(?:\s|$)", line)):
            found[-1].gems.append((number, match[1], "", []))
        elif found[-1].kind in ("GEM", "GIT", "PATH", "PLUGIN SOURCE"):
            if match := re.fullmatch(r"    ([\w.-]+)(?: \(([^)]*)\))?\s*", line):
                found[-1].gems.append((number, match[1], match[2] or "", []))
            elif (match := re.match(r"      ([\w.-]+)", line)) and found[-1].gems:
                found[-1].gems[-1][3].append(match[1])
    return found
