"""Go projects: go.mod."""
from __future__ import annotations

import re
from typing import Iterator, Optional

from stackbom.files import join
from stackbom.models import Component, Result, ScanInput, Source
from stackbom.parsers.base import Reader

VERSION = re.compile(r"v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
# Go does not write down where a package comes from. These names are for servers inside a company.
INSIDE = re.compile(r"^(?:git|gitlab|gitea|bitbucket|stash|ghe|github|code|scm|svn|vcs|repo|source)\.(?!com/|org/|io/)|^[^/]*\.(?:local|internal|intranet|corp|lan|home|private|test|localhost)(?::\d+)?(?:/|$)|^[^/.]+/", re.I)
PUBLIC = ("code.gitea.io/", "code.cloudfoundry.org/", "git.sr.ht/", "gitea.com/", "gitlab.freedesktop.org/", "gitlab.gnome.org/", "git.apache.org/", "code.google.com/", "source.golang.org/")


class GoParser(Reader):
    ecosystem = "go"
    label = "Go"
    own: Optional[set[str]] = None

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        if "go.mod" not in files:
            return result
        path = join(folder, "go.mod")
        text = self.read(result, self.project.text, path)
        if text is None:
            return result
        replaced: dict[tuple[str, str], tuple[str, str]] = {}
        required: list[tuple[int, str, str, bool]] = []
        go = (0, 0)
        for line, verb, words, comment in _statements(text):
            if verb == "go" and words and (match := re.match(r"(\d+)\.(\d+)", words[0])):
                go = (int(match[1]), int(match[2]))
            elif verb == "require" and len(words) >= 2:
                required.append((line, words[0], words[1], re.match(r"\s*indirect\b", comment) is None))
            elif verb == "replace" and "=>" in words:
                arrow = words.index("=>")
                old, new = words[:arrow], words[arrow + 1:]
                if old and new:
                    replaced[old[0], old[1] if len(old) > 1 else ""] = (new[0], new[1] if len(new) > 1 else "")
        complete = go >= (1, 17)
        for line, name, version, direct in required:
            specs: set[str] = set()
            other = replaced.get((name, version)) or replaced.get((name, ""))
            if other and not other[1]:  # a folder
                if self._inside(folder, other[0]):
                    continue
                result.add(Component("go", name, None, direct, "runtime", "unknown", origin="path", specs={"replaced by a local folder"}, sources={Source(path, line)}))
                continue
            if other:
                specs, (name, version) = {f"instead of {name} {version}"}, other
            elif name in self._own():
                continue
            exact = VERSION.fullmatch(version) is not None
            result.add(Component("go", name, version if exact else None, direct, "runtime", ("high" if complete else "medium") if exact else "low",
                                 origin=_origin(name), specs=specs if exact else {version}, sources={Source(path, line)}))
        if required:
            result.inputs.add(ScanInput(path, "go", "go.mod", False))
            if not complete:
                result.warn(path, "This project is set to a Go version before 1.17, so go.mod does not name every package that other packages bring in. "
                                  "Setting a newer version and running \"go mod tidy\" adds them.")
        return result

    def _own(self) -> set[str]:
        """Modules that are part of the project."""
        if self.own is None:
            self.own = set()
            for folder, files in self.project.folders.items():
                text = self.quietly(self.project.text, join(folder, "go.mod")) if "go.mod" in files else None
                self.own |= {words[0] for _, verb, words, _ in _statements(text or "") if verb == "module" and words}
        return self.own

    def _inside(self, folder: str, path: str) -> bool:
        if re.match(r"[/\\]|[A-Za-z]:", path):
            return False
        place = join(folder, path.replace("\\", "/"))
        return "go.mod" in self.project.folders.get(place, ())


def _statements(text: str) -> Iterator[tuple[int, str, list[str], str]]:
    """Line number, the word it starts with (also inside brackets), the other words, and the comment."""
    block = None
    for number, line in enumerate(text.splitlines(), 1):
        code, _, comment = line.partition("//")
        words = [w.strip("\"`") for w in code.split()]
        if not words:
            continue
        if block:
            if words[0] == ")":
                block = None
            else:
                yield number, block, words, comment
        elif match := re.fullmatch(r"\s*(\w+)\s*\(\s*", code):
            block = match[1]
        else:
            yield number, words[0], words[1:], comment


def _origin(name: str) -> str:
    return "private" if INSIDE.search(name) and not name.startswith(PUBLIC) else "registry"
