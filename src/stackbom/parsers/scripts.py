"""Scripts that install packages themselves. They are code, so they are not run or fully understood:
the scan only warns, so that a list without those packages does not look complete."""
from __future__ import annotations

import re

from stackbom.files import Project, UnreadableFile, join
from stackbom.models import Result
from stackbom.parsers.docker import is_dockerfile

ENDINGS = (".sh", ".bash", ".zsh", ".ps1", ".psm1", ".bat", ".cmd")
COMMANDS = (
    ("pip", re.compile(r"\b(?:pip3?|pipx)(?:\.exe)?[\"']?\s+install\b(.*)", re.I)),
    ("npm", re.compile(r"\b(?:npm|pnpm)(?:\.cmd)?\s+(?:install|i|add)\b(.*)", re.I)),
    ("yarn", re.compile(r"\byarn\s+(?:global\s+)?add\b(.*)", re.I)),
    ("ansible-galaxy", re.compile(r"\bansible-galaxy\s+(?:collection\s+|role\s+)?install\b(.*)", re.I)),
    ("system packages", re.compile(r"\b(?:apt|apt-get|yum|dnf|zypper|apk|brew|choco|winget|scoop)\s+(?:-\S+\s+)*(?:install|add)\b(.*)", re.I)),
    ("PowerShell modules", re.compile(r"(?<![\w-])Install-(?:Module|Package|PSResource)\b(.*)", re.I)),
    ("other tools", re.compile(r"\b(?:gem|cargo|go)\s+install\b(.*)", re.I)),
)
# These only install what the project's own files list, and those are read already.
FROM_FILES = re.compile(r"(?:^|\s)(?:-r|--requirement|-e|--editable)[\s=]")
TOOLS = {"pip", "setuptools", "wheel", "build", "."}


class InstallScripts:
    ecosystem = "script"
    label = "Install script"

    def __init__(self, project: Project):
        self.project = project

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        for name in sorted(files):
            if not (name.lower().endswith(ENDINGS) or is_dockerfile(name)):
                continue
            path = join(folder, name)
            try:
                text = self.project.text(path)
            except UnreadableFile as error:
                result.warn(path, str(error))
                continue
            found: dict[str, list[int]] = {}
            for number, line in enumerate(text.splitlines(), 1):
                if re.match(r"\s*(#|::|rem\b)", line, re.I) or re.match(r"\s*(echo|write-(host|output|warning|verbose))\b", line, re.I):
                    continue
                for tool, command in COMMANDS:
                    match = command.search(line)
                    if match and _names_something(tool, match[1]):
                        found.setdefault(tool, []).append(number)
            if found:
                numbers = sorted({n for lines in found.values() for n in lines})
                shown = ", ".join(map(str, numbers[:8])) + (", ..." if len(numbers) > 8 else "")
                result.warn(path, f"This script installs packages that are not in the list ({', '.join(found)}). See line {shown}.")
        return result


def _names_something(tool: str, rest: str) -> bool:
    if tool == "pip" and FROM_FILES.search(rest):
        return False
    rest = re.split(r"\s*(?:&&|\|\||[;|)>]|\s#)", rest)[0]
    words = [w.strip("\"'") for w in rest.split()]
    names = [w for w in words if w and not w.startswith("-") and w not in ("\\", "`")]
    if tool in ("pip", "npm") and not names:
        return tool == "pip" and rest.rstrip().endswith(("\\", "`"))  # "npm install" alone reads package.json
    return any(re.split(r"[\[<>=!~]", name)[0].lower() not in TOOLS for name in names) if names else True
