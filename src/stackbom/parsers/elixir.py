"""Elixir projects: mix.lock and mix.exs. Both are programs, and are only read as text."""
from __future__ import annotations

import re

from stackbom.files import join
from stackbom.models import Component, Key, Result, ScanInput, Source
from stackbom.parsers.base import Reader, line_of

LOCKED = re.compile(r"\s*\"(\w+)\":\s*\{:(\w+),\s*(.*)\},?\s*$")
EXACT = re.compile(r"(?:==\s*)?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)")
NOT_AT_RUNTIME = {"dev", "test", "docs", "ci"}


class ElixirParser(Reader):
    ecosystem = "hex"
    label = "Elixir"

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        text = self.read(result, self.project.text, join(folder, "mix.lock")) if "mix.lock" in files else None
        if text is not None:
            self._lockfile(result, folder, text)
        elif "mix.exs" in files and not any("mix.lock" in self.project.folders.get(place, ()) for place in self.above(folder)[1:]):
            path = join(folder, "mix.exs")
            for component in self._declared(result, path):
                result.add(component)
            if result.components:
                result.inputs.add(ScanInput(path, "hex", "mix.exs", False))
                result.warn(path, "No mix.lock could be read, so only the packages named in mix.exs are listed. Run \"mix deps.get\" to create one.")
        return result

    def _declared(self, result: Result, path: str) -> list[Component]:
        text = re.sub(r"(?m)(^|\s)#(?!\{).*$", lambda m: m[1], self.read(result, self.project.text, path) or "")
        found = []
        for block in re.finditer(r"(?ms)^([ \t]*)defp?[ \t]+deps\b.*?^\1end\b", text):
            for one in re.finditer(r"\{\s*:\"?(\w+)\"?\s*,\s*(?:\"([^\"]*)\"\s*,?)?([^{}]*)\}", block[0]):
                name, wanted, rest = one[1], one[2] or "", one[3]
                if re.search(r"\bin_umbrella:\s*true", rest):
                    continue
                inside = re.search(r"\bpath:\s*\"([^\"]+)\"", rest)
                if inside and not re.match(r"[/\\]|[A-Za-z]:", inside[1]) and "mix.exs" in self.project.folders.get(join(path.rpartition("/")[0], inside[1]), ()):
                    continue
                only = re.search(r"\bonly:\s*(\[[^\]]*\]|:\w+)", rest)
                groups = set(re.findall(r":(\w+)", only[1])) if only else set()
                exact = EXACT.fullmatch(wanted.strip())
                origin = "path" if inside else "git" if re.search(r"\b(git|github):", rest) else "private" if re.search(r"\b(organization|repo):\s*(?!\"hexpm\")", rest) else "registry"
                real = re.search(r"\bhex:\s*:?\"?(\w+)", rest)
                found.append(Component("hex", real[1] if real else name, exact[1] if exact else None, True, "dev" if groups and groups <= NOT_AT_RUNTIME else "runtime",
                                       "medium" if exact else "low" if wanted else "unknown", origin=origin, specs={wanted} if wanted else set(),
                                       sources={Source(path, line_of(text, block.start() + one.start()))}))
        return found

    def _lockfile(self, result: Result, folder: str, text: str) -> None:
        path = join(folder, "mix.lock")
        keys: dict[str, Key] = {}
        needs: list[tuple[Key, list[str]]] = []
        for number, line in enumerate(text.splitlines(), 1):
            match = LOCKED.match(line)
            if not match:
                continue
            app, kind, rest = match[1], match[2], match[3]
            if kind == "hex":
                about = re.match(r":\"?(\w+)\"?,\s*\"([^\"]+)\"", rest)
                if not about:
                    result.warn(path, "Some lines could not be read.")
                    continue
                repository = re.search(r"\],\s*\"([^\"]+)\"(?:,\s*\"[0-9a-fA-F]*\")?\s*$", rest)
                component = Component("hex", about[1], about[2], confidence="high", origin="registry" if not repository or repository[1] == "hexpm" else "private")
            else:
                tag = re.search(r"\btag:\s*\"([^\"]+)\"", rest)
                component = Component("hex", app, tag[1] if tag else None, confidence="medium" if tag else "unknown", origin="git" if kind == "git" else "path")
            component.sources = {Source(path, number)}
            keys[app] = result.add(component)
            needs.append((keys[app], re.findall(r"\{:\"?(\w+)\"?,\s*\"[^\"]*\",\s*\[", rest)))
        for key, wanted in needs:
            result.edges |= {(key, keys[name]) for name in wanted if name in keys and keys[name] != key}
        names = {key[1]: key for key in keys.values()}
        roots: dict[str, set[Key]] = {"runtime": set(), "dev": set()}
        for place, files in self.project.folders.items():  # an umbrella project has one lockfile for all its apps
            inside = place == folder or not folder or place.startswith(f"{folder}/")
            if inside and "mix.exs" in files and (place == folder or "mix.lock" not in files):
                for component in self._declared(result, join(place, "mix.exs")):
                    if component.name in names:
                        roots[component.scope].add(names[component.name])
        result.set_scopes(roots, {key: "runtime" for key in keys.values()})
        result.inputs.add(ScanInput(path, "hex", "mix.lock", True))
