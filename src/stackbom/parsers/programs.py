"""Programs that a project was made with or for, where a file says which version: Godot, Blender, and databases by their exports.
Also Godot add-ons, and Python packages inside a Blender add-on."""
from __future__ import annotations

import re

from packaging.utils import InvalidWheelFilename, parse_wheel_filename

from stackbom.files import UnreadableFile, items, join
from stackbom.models import Component, Result, ScanInput, Source
from stackbom.parsers.base import Reader, line_of

MOST_BLENDS = 300


class ProgramParser(Reader):
    ecosystem = "product"
    label = "Program"

    def parse(self, folder: str, files: set[str]) -> Result:
        result = Result()
        for name in sorted(files):
            if name.lower().endswith(".sql"):
                self._export(result, join(folder, name))
        for name in sorted(f for f in files if f.lower().endswith(".blend"))[:MOST_BLENDS]:
            self._blend(result, join(folder, name))
        if "project.godot" in files:
            self._godot(result, join(folder, "project.godot"))
        if "plugin.cfg" in files and "addons" in folder.split("/"):
            self._addon(result, folder)
        if "blender_manifest.toml" in files:
            self._wheels(result, folder)
        return result

    def _program(self, result: Result, name: str, version: str | None, path: str, line: int, kind: str, spec: str = "") -> None:
        result.add(Component("product", name, version, True, "runtime", "low" if version or spec else "unknown", specs={spec} if spec else set(), sources={Source(path, line)}))
        result.inputs.add(ScanInput(path, "product", kind, False))

    def _export(self, result: Result, path: str) -> None:
        """The comments at the top of a database export name the server it came from."""
        try:
            head = self.project.head(path, 6000)
        except UnreadableFile:
            return
        lines = [(n, line) for n, line in enumerate(head.splitlines(), 1) if re.match(r"\s*(--|#|/\*|\*)", line)]
        for number, line in lines:
            if match := re.search(r"Dumped from database version (\d+(?:\.\d+)*)", line):
                return self._program(result, "PostgreSQL", match[1], path, number, "Database export")
            if match := re.search(r"Server version:?\s+(\d+\.\d+(?:\.\d+)?)(.*)", line, re.I):
                maria = any("mariadb" in other.lower() for _, other in lines)
                version = match[1]
                if maria and version == "5.5.5" and (real := re.match(r"-(\d+\.\d+\.\d+)-MariaDB", match[2])):  # what MariaDB tells old programs
                    version = real[1]
                return self._program(result, "MariaDB" if maria else "MySQL", version, path, number, "Database export")
        return None

    def _blend(self, result: Result, path: str) -> None:
        try:
            head = self.project.head(path, 20)
        except UnreadableFile:
            return
        match = re.match(r"BLENDER(?:[-_][vV](\d)(\d\d)|\d\d-\d\dv(\d\d)(\d\d))", head)
        if match:
            self._program(result, "Blender", f"{int(match[1] or match[3])}.{int(match[2] or match[4])}", path, 0, "Blender file")

    def _godot(self, result: Result, path: str) -> None:
        text = self.read(result, self.project.text, path)
        if text is None:
            return
        features = re.search(r"(?m)^config/features\s*=\s*\w+\(([^)]*)\)", text)
        version = re.search(r"\"(\d+\.\d+(?:\.\d+)?)\"", features[1]) if features else None
        made_for = re.search(r"(?m)^config_version\s*=\s*(\d+)", text)
        spec = {"3": "3.0", "4": "3.x", "5": "4.x"}.get(made_for[1], "") if made_for and not version else ""
        self._program(result, "Godot", version[1] if version else None, path, line_of(text, features.start()) if features else 0, "Godot project", spec)

    def _addon(self, result: Result, folder: str) -> None:
        path = join(folder, "plugin.cfg")
        text = self.read(result, self.project.text, path) or ""
        values = {m[1]: m[2] for m in re.finditer(r"(?m)^(name|version)\s*=\s*\"([^\"\n]*)\"", text)}
        version = values.get("version", "").strip()
        exact = re.fullmatch(r"v?\d[\w.+-]*", version) is not None
        result.add(Component("godot", (values.get("name") or folder.rpartition("/")[2]).strip()[:100], version if exact else None, True, "runtime", "medium" if exact else "unknown",
                             origin="path", specs={version} if version and not exact else set(), sources={Source(path)}))
        result.inputs.add(ScanInput(path, "godot", "Godot add-on", False))

    def _wheels(self, result: Result, folder: str) -> None:
        path = join(folder, "blender_manifest.toml")
        data = self.read(result, self.project.toml, path) or {}
        text = self.project.text(path) if data else ""
        for wheel in items(data.get("wheels")):
            try:
                name, version, _, _ = parse_wheel_filename(str(wheel).replace("\\", "/").rpartition("/")[2])
            except InvalidWheelFilename:
                continue
            result.add(Component("python", str(name), str(version), True, "runtime", "high", sources={Source(path, line_of(text, text.find(str(wheel))))}))
        if result.components:
            result.inputs.add(ScanInput(path, "python", "blender_manifest.toml", False))
