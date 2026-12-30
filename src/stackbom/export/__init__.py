"""Saving a scan as a file. Each format takes the project's name and the scan from report.build or Store.scan."""
from __future__ import annotations

import re
from typing import Any, Callable, NamedTuple

from stackbom.export import cyclonedx, tables, webpage


class Format(NamedTuple):
    ending: str
    media_type: str
    write: Callable[[str, dict[str, Any]], bytes]


FORMATS = {
    "cyclonedx": Format(".cdx.json", "application/vnd.cyclonedx+json; version=1.6", cyclonedx.write),
    "excel": Format(".xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", tables.excel),
    "webpage": Format(".html", "text/html; charset=utf-8", webpage.write),
    "csv": Format(".csv", "text/csv; charset=utf-8", tables.csv_file),
}
ENDINGS = {".json": "cyclonedx", ".xlsx": "excel", ".html": "webpage", ".csv": "csv"}


def file_name(project: str, scan: dict[str, Any], format: str) -> str:
    """Safe on every system and in a web header, whatever the project is called."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", project).strip("-.")[:60] or "project"
    return f"{name}-{scan['finished'][:10]}{FORMATS[format].ending}"
