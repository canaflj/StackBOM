"""Reading a project folder safely. The folder is untrusted input and is never written to."""
from __future__ import annotations

import copy
import json
import os
import re
import stat
import tomllib
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

import yaml

from stackbom.models import Result

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_FOLDERS = 100_000
MAX_DEPTH = 40

SKIP_FOLDERS = {
    ".git", ".hg", ".svn", "node_modules", "bower_components", "__pycache__", ".tox", ".nox",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".gradle", ".dart_tool", ".yarn", ".pnpm-store", ".symlinks", ".plugin_symlinks",
    ".godot", "_deps", "vcpkg_installed", "deriveddata",
}

DOTNET_PROJECTS = (".csproj", ".vbproj", ".fsproj")

# BaseLoader builds only text, lists and dicts: no objects, and "1.10" stays "1.10".
_YAML_LOADER = getattr(yaml, "CBaseLoader", yaml.BaseLoader)


class UnreadableFile(Exception):
    """The message is safe to show: it never contains file contents."""


class Project:
    """The folders of a project, and safe access to the files in them.

    Folders are named relative to the root, with "/" and with "" for the root itself.
    """

    def __init__(self, root: Path, exclude: Iterable[str] = ()):
        self.root = Path(os.path.realpath(root))
        self.exclude = {name.lower() for name in exclude}
        self.folders: dict[str, set[str]] = {}
        self.venvs: dict[str, list[str]] = {}
        self.notes = Result()
        self._changed: dict[str, bytes] = {}
        self._walk()

    def with_changes(self, files: dict[str, bytes]) -> Project:
        """The same project as it would be with other contents in these files. Nothing is written."""
        changed = copy.copy(self)
        changed._changed = {**self._changed, **files}
        return changed

    # -- finding files ------------------------------------------------------

    def _walk(self) -> None:
        pending = [("", 0)]
        while pending:
            folder, depth = pending.pop()
            if len(self.folders) >= MAX_FOLDERS:
                self.notes.warn(folder, f"Stopped after {MAX_FOLDERS} folders; the rest was not scanned.")
                return
            files: set[str] = set()
            try:
                entries = sorted(os.scandir(self.root / folder), key=lambda e: e.name)
            except OSError:
                self.notes.warn(folder, "Folder could not be opened, so it was not scanned.")
                continue
            beside = {entry.name.lower() for entry in entries}
            for entry in entries:
                path = join(folder, entry.name)
                try:
                    is_folder = entry.is_dir()
                    is_link = _is_link(entry)
                except OSError:
                    continue
                if not is_folder:
                    files.add(entry.name)
                    continue
                name = entry.name.lower()
                if name in self.exclude or name in SKIP_FOLDERS:
                    if name == "node_modules":
                        files.add("node_modules")
                    continue
                if is_link:
                    self.notes.warn(path, "Linked folder, not followed.")
                elif self._is_output(path, name, beside):
                    continue
                elif os.path.isfile(self.root / path / "pyvenv.cfg"):
                    self.venvs.setdefault(folder, []).append(path)
                elif name == "site-packages":
                    self.notes.warn(path, "Installed Python packages outside a virtual environment were not read.")
                elif depth >= MAX_DEPTH:
                    self.notes.warn(path, "Too deeply nested, not scanned.")
                else:
                    pending.append((path, depth + 1))
            self.folders[folder] = files
        # Parents first, so a workspace root is handled before its members.
        self.folders = dict(sorted(self.folders.items(), key=lambda item: (item[0].count("/"), item[0] != "", item[0])))

    def _is_output(self, path: str, name: str, beside: set[str]) -> bool:
        """Build output and downloaded packages: they repeat what the project's own files say, and are not the project's code."""
        if name in ("bin", "obj"):
            return any(file.endswith(DOTNET_PROJECTS) for file in beside)
        if name == "target":
            return bool(beside & {"pom.xml", "cargo.toml"})
        if name in ("deps", "_build"):
            return "mix.exs" in beside
        if name == ".build":
            return "package.swift" in beside
        if name == "pods":
            return "podfile" in beside
        if name == "bundle":  # Ruby
            return path.lower().endswith("vendor/bundle")
        full = self.root / path
        if name == "vendor":  # PHP and Go, then Rust
            return any((full / file).is_file() for file in ("autoload.php", "composer/installed.json", "modules.txt")) or (
                "cargo.toml" in beside and self._first_has(full, ".cargo-checksum.json"))
        return name == "packages" and self._first_has(full, ".nupkg")  # older .NET projects

    @staticmethod
    def _first_has(folder: Path, ending: str) -> bool:
        try:
            first = next((f for f in sorted(os.scandir(folder), key=lambda e: e.name) if f.is_dir() and not _is_link(f)), None)
            return first is not None and any(name.endswith(ending) for name in os.listdir(first.path))
        except OSError:
            return False

    # -- reading files ------------------------------------------------------

    def _locate(self, path: str) -> Path:
        full = Path(os.path.realpath(self.root / path))
        if not full.is_relative_to(self.root):
            raise UnreadableFile("Points outside the project folder, so it was not read.")
        return full

    def exists(self, path: str) -> bool:
        try:
            return self._locate(path).is_file()
        except (UnreadableFile, OSError, ValueError):
            return False

    def list(self, path: str) -> list[str]:
        try:
            return sorted(os.listdir(self._locate(path)))
        except (UnreadableFile, OSError):
            return []

    def head(self, path: str, size: int) -> str:
        """The first part of a text file."""
        try:
            with self._locate(path).open("rb") as file:
                return file.read(size).decode("utf-8-sig", errors="replace")
        except (OSError, ValueError) as error:
            raise UnreadableFile("Could not be opened.") from error

    def text(self, path: str) -> str:
        data = self._changed.get(path)
        return _decoded(self._bytes(path) if data is None else data)

    def _bytes(self, path: str) -> bytes:
        try:
            full = self._locate(path)
            info = full.stat()
            if not stat.S_ISREG(info.st_mode):
                raise UnreadableFile("Not a regular file, so it was not read.")
            if info.st_size > MAX_FILE_BYTES:
                raise UnreadableFile("Too large, so it was not read.")
            return full.read_bytes()
        except (OSError, ValueError) as error:
            raise UnreadableFile("Could not be opened.") from error

    def json(self, path: str) -> dict[str, Any]:
        return self._parse(path, json.loads, "JSON")

    def toml(self, path: str) -> dict[str, Any]:
        return self._parse(path, tomllib.loads, "TOML")

    def xml(self, path: str) -> ElementTree.Element:
        try:
            return safe_xml(self.text(path))
        except ValueError as error:
            raise UnreadableFile("Not valid XML, so it was not read.") from error

    def yaml_documents(self, path: str) -> list[dict[str, Any]]:
        def load(text: str) -> Any:
            return {"all": [d for d in yaml.load_all(text, Loader=_YAML_LOADER) if isinstance(d, dict)]}
        return self._parse(path, load, "YAML")["all"]

    def yaml(self, path: str) -> dict[str, Any]:
        documents = self.yaml_documents(path)
        return documents[-1] if documents else {}

    def _parse(self, path: str, load: Any, kind: str) -> dict[str, Any]:
        text = self.text(path)
        try:
            data = load(text)
        except (ValueError, yaml.YAMLError, RecursionError) as error:
            raise UnreadableFile(f"Not valid {kind}, so it was not read.") from error
        if not isinstance(data, dict):
            raise UnreadableFile(f"Unexpected {kind} content, so it was not read.")
        return data


def safe_xml(data: str | bytes) -> ElementTree.Element:
    """Without the parts of XML that can load other files or grow without end. Raises ValueError."""
    if any((mark if isinstance(data, str) else mark.encode()) in data for mark in ("<!DOCTYPE", "<!ENTITY")):
        raise ValueError("not expected in these files")
    if isinstance(data, str):  # it is text already, so what it says about its encoding no longer holds
        data = re.sub(r"^\s*<\?xml[^>]*\?>", "", data)
    try:
        return ElementTree.fromstring(data)
    except (ElementTree.ParseError, RecursionError) as error:
        raise ValueError("not valid") from error


def _decoded(data: bytes) -> str:
    # PowerShell's "pip freeze > requirements.txt" can write UTF-16.
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8-sig", errors="replace")


def _is_link(entry: os.DirEntry) -> bool:
    if entry.is_symlink():
        return True
    # Windows junctions are not symlinks, but they lead elsewhere just the same.
    attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
    return bool(attributes & 0x400) and tag == 0xA0000003


def join(folder: str, name: str) -> str:
    """Join and normalise project-relative paths. A result starting with ".." is outside the project."""
    path = os.path.normpath(f"{folder}/{name}" if folder else name).replace("\\", "/")
    return "" if path == "." else path


# -- small helpers for untrusted values --------------------------------------

def table(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def text_or_none(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value else None


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def scrub(value: str) -> str:
    """Remove passwords and tokens from anything that may contain a URL."""
    value = re.sub(r"(://)[^/\s]*@", r"\1", value)
    return re.sub(r"(://[^\s?]*)\?[^\s#]*", r"\1", value)
