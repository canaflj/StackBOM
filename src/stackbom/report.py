"""One finished scan as plain data: what the dashboard shows, the database keeps and the exports contain."""
from __future__ import annotations

from datetime import datetime, timezone
from fnmatch import fnmatchcase
from typing import Any

from stackbom import __version__, licences
from stackbom.lookups import SEVERITIES, Facts
from stackbom.models import Key, Result
from stackbom.versions import update_kind


def build(result: Result, facts: dict[Key, Facts], online: bool, seconds: float) -> dict[str, Any]:
    components, findings, ids = [], [], {}
    for number, (key, c) in enumerate(sorted(result.components.items()), 1):
        fact = facts.get(key) or Facts()
        licence = licences.tidy(c.licence or fact.licence)
        ids[key] = number
        components.append({
            "id": number, "ecosystem": c.ecosystem, "name": c.name, "version": c.version, "direct": c.direct, "scope": c.scope,
            "confidence": c.confidence, "origin": c.origin, "specs": ", ".join(sorted(c.specs)), "licence": licence,
            "licence_kind": licences.kind(licence), "latest": fact.latest, "latest_reason": fact.latest_reason,
            "update_kind": update_kind(c.ecosystem, c.version, fact.latest), "status": fact.status, "reason": fact.reason, "fix": fact.fix,
            "unfixed": fact.unfixed, "fix_issues": fact.fix_issues, "support": fact.support, "support_until": fact.support_until, "support_name": fact.support_name,
            "summary": fact.summary, "deprecated": fact.deprecated,
            "sources": [{"file": s.file, "line": s.line} for s in sorted(c.sources)]})
        findings += [{"component_id": number, "advisory": f.advisory, "aliases": f.aliases, "severity": f.severity, "score": f.score,
                      "summary": f.summary, "affected": f.affected, "fixed": f.fixed, "confirmed": f.confirmed,
                      "published": f.published, "malicious": f.malicious, "exploited": f.exploited, "epss": f.epss} for f in fact.findings]
    report = {
        "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"), "seconds": round(seconds, 1), "version": __version__,
        "online": online, "components": components, "findings": findings, "edges": [[ids[a], ids[b]] for a, b in sorted(result.edges)],
        "inputs": [{"file": i.file, "ecosystem": i.ecosystem, "kind": i.kind, "has_tree": i.has_tree} for i in sorted(result.inputs)],
        "warnings": [{"file": w.file, "message": w.message} for w in sorted(result.warnings)]}
    return {**_writable(report), "counts": _counts(report)}


def urgency(finding: dict[str, Any]) -> tuple[Any, ...]:
    """What to fix first: malicious, then attacked now, then by severity, then by chance of attack."""
    return (not finding["malicious"], not finding["exploited"], SEVERITIES.index(finding["severity"]), -(finding["epss"] or 0), -(finding["score"] or 0))


def fix_first(scan: dict[str, Any]) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Vulnerable packages with their confirmed issues, the most urgent first."""
    found: dict[int, list[dict[str, Any]]] = {}
    for f in scan["findings"]:
        if f["confirmed"]:
            found.setdefault(f["component_id"], []).append(f)
    rows = [(c, sorted(found[c["id"]], key=urgency)) for c in scan["components"] if c["status"] == "affected"]
    return sorted(rows, key=lambda row: (*urgency(row[1][0])[:3], not row[0]["direct"], urgency(row[1][0])[3:], row[0]["name"]))


def apply_licence_rules(scan: dict[str, Any], deny: list[str], allow: list[str]) -> None:
    """Marks the packages whose licence the user does not allow. "allow" holds package names that are fine anyway."""
    for c in scan["components"]:
        excused = any(fnmatchcase(c["name"].lower(), name.lower()) for name in allow)
        c["licence_rule"] = None if excused else licences.broken_rule(c["licence"], deny)


def _writable(value: Any) -> Any:
    """Text can hold half of a character pair (JSON allows it), which no database or file can."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, dict):
        return {name: _writable(item) for name, item in value.items()}
    return [_writable(item) for item in value] if isinstance(value, list) else value


def _counts(report: dict[str, Any]) -> dict[str, int]:
    rows = report["components"]
    counts = {"components": len(rows), "direct": sum(r["direct"] for r in rows), "warnings": len(report["warnings"]),
              "outdated": sum(r["update_kind"] in ("major", "minor", "patch") for r in rows),
              "no_licence": sum(not r["licence"] for r in rows)}
    for status in ("affected", "review", "clear", "unchecked"):
        counts[status] = sum(r["status"] == status for r in rows)
    counts["exploited"] = sum(f["confirmed"] and bool(f["exploited"]) for f in report["findings"])
    for state in ("ended", "soon"):
        counts[f"support_{state}"] = sum(r["support"] == state for r in rows)
    for severity in SEVERITIES:
        counts[severity] = sum(f["confirmed"] and f["severity"] == severity for f in report["findings"])
    return counts
