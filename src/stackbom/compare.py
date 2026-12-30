"""What changed between two scans of the same project."""
from __future__ import annotations

from typing import Any, Optional

from stackbom.report import urgency

Name = tuple[str, str]


def compare(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    before, after = _by_name(old), _by_name(new)
    added, removed, changed = [], [], []
    for key in sorted(before.keys() | after.keys()):
        entry = {"ecosystem": key[0], "name": key[1], "from": _versions(before.get(key, [])), "to": _versions(after.get(key, []))}
        licences = [sorted({c["licence"] for c in side.get(key, []) if c["licence"]}) for side in (before, after)]
        entry["licence"] = licences if all(licences) and licences[0] != licences[1] else None
        if key not in before:
            added.append(entry)
        elif key not in after:
            removed.append(entry)
        elif entry["from"] != entry["to"] or entry["licence"]:
            changed.append(entry)
    result: dict[str, Any] = {"added": added, "removed": removed, "changed": changed, "same": len(before.keys() & after.keys()) - len(changed),
                              "issues": None, "old": _head(old), "new": _head(new)}
    if old["online"] and new["online"]:  # otherwise a missing issue would mean nothing
        result["issues"] = _issues(old, new, before, after)
    return result


def _head(scan: dict[str, Any]) -> dict[str, Any]:
    return {name: scan[name] for name in ("id", "finished", "online")}


def _by_name(scan: dict[str, Any]) -> dict[Name, list[dict[str, Any]]]:
    found: dict[Name, list[dict[str, Any]]] = {}
    for c in scan["components"]:
        found.setdefault((c["ecosystem"], c["name"]), []).append(c)
    return found


def _versions(components: list[dict[str, Any]]) -> list[str]:
    return sorted({c["version"] or (f"? ({c['specs']})" if c["specs"] else "?") for c in components})


def _issues(old: dict[str, Any], new: dict[str, Any], before: dict[Name, Any], after: dict[Name, Any]) -> dict[str, list[dict[str, Any]]]:
    was, now = _findings(old), _findings(new)
    result: dict[str, list[dict[str, Any]]] = {"new": [], "gone": [], "unknown": []}
    for (key, ids), (finding, versions) in now.items():
        if _find(was, key, ids) is None:
            earlier = {c["version"]: c for c in before.get(key, [])}
            why = ("The package is new" if not earlier else "Another version of the package is used now" if not versions & earlier.keys()
                   else "This was not checked in the earlier scan" if all(earlier[v]["status"] == "unchecked" for v in versions & earlier.keys())
                   else "Published or changed since the earlier scan")
            result["new"].append(_entry(key, finding, versions, why))
    for (key, ids), (finding, versions) in was.items():
        if _find(now, key, ids) is None:
            later = {c["version"]: c for c in after.get(key, [])}
            if any(c["status"] == "unchecked" for c in later.values()):  # no longer reported is not the same as fixed
                result["unknown"].append(_entry(key, finding, versions, "The package could not be checked in the newer scan"))
                continue
            why = ("The package was removed" if not later else "Another version of the package is used now" if not versions & later.keys()
                   else "The issue was withdrawn or corrected")
            result["gone"].append(_entry(key, finding, versions, why))
    for rows in result.values():
        rows.sort(key=lambda r: (*urgency(r), r["name"]))
    return result


def _findings(scan: dict[str, Any]) -> dict[tuple[Name, frozenset[str]], tuple[dict[str, Any], set[Optional[str]]]]:
    components = {c["id"]: c for c in scan["components"]}
    found: dict[tuple[Name, frozenset[str]], tuple[dict[str, Any], set[Optional[str]]]] = {}
    for f in scan["findings"]:
        if f["confirmed"]:
            c = components[f["component_id"]]
            key = ((c["ecosystem"], c["name"]), frozenset({f["advisory"], *f["aliases"]}))
            found.setdefault(key, (f, set()))[1].add(c["version"])
    return found


def _find(findings: dict[Any, Any], key: Name, ids: frozenset[str]) -> Optional[Any]:
    """The same issue can be known under more names later, so one shared name is enough."""
    return next((True for other, names in findings if other == key and names & ids), None)


def _entry(key: Name, finding: dict[str, Any], versions: set[Optional[str]], why: str) -> dict[str, Any]:
    return {"ecosystem": key[0], "name": key[1], "versions": sorted(v or "?" for v in versions), "why": why,
            **{name: finding[name] for name in ("advisory", "aliases", "severity", "score", "summary", "fixed", "malicious", "exploited", "epss")}}
