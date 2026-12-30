"""What several readers share."""
from __future__ import annotations

from typing import Callable, Optional, TypeVar

from stackbom.files import Project, UnreadableFile
from stackbom.models import Result

T = TypeVar("T")


class Reader:
    ecosystem = ""
    label = ""

    def __init__(self, project: Project):
        self.project = project

    def read(self, result: Result, how: Callable[[str], T], path: str) -> Optional[T]:
        """The contents, or None with a warning."""
        try:
            return how(path)
        except UnreadableFile as error:
            result.warn(path, str(error))
            return None

    def quietly(self, how: Callable[[str], T], path: str) -> Optional[T]:
        """For a second look at a file that another folder's turn already warns about."""
        return self.read(Result(), how, path)

    def above(self, folder: str) -> list[str]:
        """This folder and those it is in, nearest first."""
        found = [folder]
        while folder:
            folder = folder.rpartition("/")[0]
            found.append(folder)
        return found

    def file_like(self, folder: str, name: str) -> Optional[str]:
        """A file by name, whatever its capitals."""
        return next((f for f in sorted(self.project.folders.get(folder, ())) if f.lower() == name.lower()), None)


def line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1 if position >= 0 else 0
