"""Excel and CSV. Names and texts come from untrusted projects, so no cell may ever become a formula."""
from __future__ import annotations

import csv
import io
import re
from typing import Any, Iterable

import xlsxwriter

from stackbom.lookups import SEVERITIES
from stackbom.report import urgency

SEVERITY = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low", "unknown": "Not rated"}
STATUS = {"affected": "Vulnerable", "review": "Needs review", "clear": "No known issues", "unchecked": "Not checked"}
USE = {"runtime": "Runtime", "optional": "Optional", "dev": "Development", "build": "Build tool", "unknown": "Not requested"}
ORIGIN = {"registry": "Public registry", "private": "Private source", "git": "Git", "url": "Web address", "path": "Local file", "sdk": "Part of the SDK"}
ECOSYSTEM = {"python": "Python", "npm": "npm", "dart": "Flutter/Dart", "maven": "Android/Java", "gradle": "Gradle plugin", "docker": "Container image",
             "nuget": ".NET", "go": "Go", "cargo": "Rust", "composer": "PHP", "gem": "Ruby", "hex": "Elixir", "swift": "Swift",
             "conan": "C/C++ (Conan)", "vcpkg": "C/C++ (vcpkg)", "cmake": "C/C++ (CMake)", "godot": "Godot add-on", "product": "Program"}

PACKAGES = (("Package", 34), ("Version", 14), ("Asked for as", 16), ("Type", 15), ("Direct or indirect", 16), ("Use", 14), ("Vulnerability", 17),
            ("Known issues", 13), ("Worst severity", 14), ("Issue IDs", 30), ("Update to", 13), ("Latest version", 14), ("Licence", 22),
            ("Licence group", 16), ("Licence rule", 22), ("Comes from", 16), ("Confidence", 12), ("Why not checked", 24), ("Deprecated", 24), ("Fixes until", 14), ("Found in", 60))
ISSUES = (("Severity", 11), ("CVSS", 8), ("Exploited now", 16), ("Chance of being exploited in 30 days", 16), ("Package", 28), ("Version", 13), ("Type", 15), ("Issue", 24), ("Also known as", 28), ("Summary", 70),
          ("Affected versions", 26), ("Fixed in", 13), ("Match", 14), ("Published", 12))


def package_rows(scan: dict[str, Any]) -> list[list[Any]]:
    found: dict[int, list[dict[str, Any]]] = {}
    for f in scan["findings"]:
        if f["confirmed"]:
            found.setdefault(f["component_id"], []).append(f)
    rows = []
    for c in scan["components"]:
        issues = found.get(c["id"], [])
        checked = c["status"] != "unchecked"
        rows.append([
            c["name"], c["version"] or "Unknown", c["specs"], ECOSYSTEM.get(c["ecosystem"], c["ecosystem"]),
            "Direct" if c["direct"] else "Indirect", USE[c["scope"]], STATUS[c["status"]], len(issues) if checked else "",
            SEVERITY[min((f["severity"] for f in issues), key=SEVERITIES.index)] if issues else "",
            ", ".join(f["advisory"] for f in issues), c["fix"], c["latest"] or "Not checked", c["licence"] or "Unknown", c["licence_kind"].capitalize(),
            f"Not allowed: {c['licence_rule']}" if c.get("licence_rule") else "",
            ORIGIN[c["origin"]], c["confidence"].capitalize(), "" if checked else c["reason"], c["deprecated"], _until(c),
            "; ".join(f"{s['file']}:{s['line']}" if s["line"] else s["file"] for s in c["sources"])])
    return rows


def _until(c: dict[str, Any]) -> str:
    return c["support_until"] or {"ended": "Ended", "supported": "No end date yet"}.get(c["support"], "")


def _attacked(f: dict[str, Any]) -> str:
    return "Not checked" if f["exploited"] is None else f"Yes, since {f['exploited']}" if f["exploited"] else "Not on the list"


def issue_rows(scan: dict[str, Any]) -> list[list[Any]]:
    names = {c["id"]: c for c in scan["components"]}
    order = sorted(scan["findings"], key=lambda f: (*urgency(f), names[f["component_id"]]["name"]))
    return [[SEVERITY[f["severity"]], f["score"], _attacked(f), f["epss"],
             names[f["component_id"]]["name"], names[f["component_id"]]["version"],
             ECOSYSTEM.get(names[f["component_id"]]["ecosystem"], ""), f["advisory"], ", ".join(f["aliases"]), f["summary"], f["affected"],
             f["fixed"] or "No fix yet", "Confirmed" if f["confirmed"] else "Needs review", f["published"]] for f in order]


def _known(scan: dict[str, Any]) -> Any:
    known = [f for f in scan["findings"] if f["exploited"] is not None]
    return sum(f["confirmed"] and bool(f["exploited"]) for f in known) if known or scan["online"] and not scan["findings"] else "Not checked"


def summary_rows(project: str, scan: dict[str, Any]) -> list[list[Any]]:
    c, online = scan["counts"], scan["online"]

    def checked(value: int) -> Any:
        return value if online else "Not checked"
    return [["Project", project], ["Scanned (UTC)", scan["finished"][:16].replace("T", " ")], ["StackBOM version", scan["version"]],
            ["Online checks", "On" if online else "Off: vulnerabilities and newer versions were not checked"],
            ["Packages", c["components"]], ["Direct packages", c["direct"]], ["Indirect packages", c["components"] - c["direct"]],
            ["Vulnerable packages", checked(c["affected"])], ["Packages to review", checked(c["review"])], ["Packages not checked", c["unchecked"]],
            ["Known issues exploited now", _known(scan)], ["Updates available", checked(c["outdated"])], ["Licence unknown", c["no_licence"]], ["Warnings", c["warnings"]]]


# -- CSV ----------------------------------------------------------------------

def csv_file(project: str, scan: dict[str, Any]) -> bytes:
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow([title for title, _ in PACKAGES])
    writer.writerows([_no_formula(value) for value in row] for row in package_rows(scan))
    return text.getvalue().encode("utf-8-sig")  # the mark at the start tells Excel that it is UTF-8


def _no_formula(value: Any) -> Any:
    value = _text(value) if isinstance(value, str) else value
    if isinstance(value, str) and value.lstrip()[:1] in tuple("=+-@") and not re.fullmatch(r"@[\w.~-]+/[\w.~-]+", value, re.A):
        return "'" + value  # an npm name such as @scope/name is safe as it is
    return value


def _text(value: str) -> str:
    """Without control characters."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\ufffe\uffff]+", " ", value)


# -- Excel --------------------------------------------------------------------

def excel(project: str, scan: dict[str, Any]) -> bytes:
    file = io.BytesIO()
    with xlsxwriter.Workbook(file, {"in_memory": True}) as book:
        book.set_properties({"title": "StackBOM scan", "comments": f"Made by StackBOM {scan['version']}"})
        bold = book.add_format({"bold": True, "valign": "top"})
        page = book.add_worksheet("Summary")
        page.set_column(0, 0, 24)
        page.set_column(1, 1, 60)
        for number, (label, value) in enumerate(summary_rows(project, scan)):
            page.write_string(number, 0, label, bold)
            _cell(page, number, 1, value, book.add_format({"align": "left"}))
        _sheet(book, "Packages", PACKAGES, package_rows(scan), "No packages were found.")
        _sheet(book, "Vulnerabilities", ISSUES, issue_rows(scan), "Online checks were off, so nothing has been checked." if not scan["online"] else
               "No packages were found, so nothing could be checked. This does not mean that the project is safe." if not scan["components"] else
               "No known issues in the packages that were checked. See \"Why not checked\" on the Packages sheet for the rest."
               if scan["counts"]["unchecked"] else "No known issues were found.")
        _sheet(book, "Files read", (("File", 70), ("Type", 12), ("Kind", 28), ("Shows which package brought in which", 36)),
               [[i["file"], ECOSYSTEM.get(i["ecosystem"], i["ecosystem"]), i["kind"], "Yes" if i["has_tree"] else "No"] for i in scan["inputs"]],
               "No supported files were found.")
        _sheet(book, "Warnings", (("File", 60), ("Warning", 120)), [[w["file"] or ".", w["message"]] for w in scan["warnings"]], "No warnings.")
    return file.getvalue()


def _sheet(book: Any, name: str, columns: Iterable[tuple[str, int]], rows: list[list[Any]], empty: str) -> None:
    page = book.add_worksheet(name)
    head = book.add_format({"bold": True, "bg_color": "#1F3A5F", "font_color": "#FFFFFF", "valign": "vcenter"})
    columns = list(columns)
    for number, (title, width) in enumerate(columns):
        page.set_column(number, number, width)
        page.write_string(0, number, title, head)
    page.freeze_panes(1, 1)
    for line, row in enumerate(rows, 1):
        for number, value in enumerate(row):
            _cell(page, line, number, value)
    if rows:
        page.autofilter(0, 0, len(rows), len(columns) - 1)
    else:
        page.write_string(1, 0, empty)


def _cell(page: Any, line: int, column: int, value: Any, style: Any = None) -> None:
    if isinstance(value, (int, float)):
        page.write_number(line, column, value, style)
    elif value:
        page.write_string(line, column, _text(value)[:32000], style)  # always text, never a formula or a link
