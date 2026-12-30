"""Walks a project, runs the parsers and combines what they find."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from stackbom.files import Project
from stackbom.models import Result
from stackbom.parsers import PARSERS


def scan(folder: Path, exclude: Iterable[str] = ()) -> Result:
    project = Project(folder, exclude)
    result = Result()
    result.merge(project.notes)
    for parser_class in PARSERS:
        parser = parser_class(project)
        for name, files in project.folders.items():
            try:
                result.merge(parser.parse(name, files))
            except Exception as error:  # one odd file must not stop the scan, or go unnoticed
                result.warn(name or ".", f"{parser.label} files here could not be processed "
                                         f"({type(error).__name__}). Results are incomplete.")
    return result
