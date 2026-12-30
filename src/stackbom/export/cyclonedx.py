"""CycloneDX 1.6, the format that other security and compliance tools read."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Optional
from urllib.parse import quote

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression

from stackbom.lookups import ONLINE

# "excluded" is the standard's word for packages that are used, but not when the project runs.
SCOPE = {"runtime": "required", "optional": "optional", "dev": "excluded", "build": "excluded"}
PURL_TYPES = {"python": "pypi", "npm": "npm", "dart": "pub", "maven": "maven", "gradle": "maven", "docker": "docker",
              "nuget": "nuget", "go": "golang", "cargo": "cargo", "composer": "composer", "gem": "gem", "hex": "hex", "swift": "swift",
              "conan": "conan", "vcpkg": "vcpkg"}


def write(project: str, scan: dict[str, Any]) -> bytes:
    refs = _refs(scan["components"])
    document: dict[str, Any] = {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json", "bomFormat": "CycloneDX", "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}", "version": 1,
        "metadata": {
            "timestamp": scan["finished"], "tools": {"components": [{"type": "application", "name": "StackBOM", "version": scan["version"]}]},
            "component": {"type": "application", "bom-ref": "project", "name": project},
            "properties": _properties({"online-checks": "on" if scan["online"] else "off", "not-checked": str(scan["counts"]["unchecked"])})
            + [{"name": "stackbom:warning", "value": f"{w['file'] or '.'}: {w['message']}"} for w in scan["warnings"]]},
        "components": [_component(c, refs[c["id"]]) for c in scan["components"]],
        "dependencies": _dependencies(scan, refs),
        # Reading files can miss things, so the list is never declared complete.
        "compositions": [{"aggregate": "incomplete" if any(w["file"] != ONLINE for w in scan["warnings"]) else "unknown", "assemblies": ["project"]}]}
    if scan["online"]:
        by_id = {c["id"]: c for c in scan["components"]}
        document["vulnerabilities"] = [_vulnerability(f, by_id[f["component_id"]], refs) for f in scan["findings"]]
    return (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def purl(component: dict[str, Any]) -> Optional[str]:
    """The package's public address. Anything not from the public registry has none, so it cannot be mistaken for a public package."""
    if component["origin"] != "registry" or component["ecosystem"] not in PURL_TYPES:
        return None
    name, more = component["name"], ""
    if component["ecosystem"] == "maven":
        name = name.replace(":", "/")
    elif component["ecosystem"] == "gradle":  # the name under which plugins are published
        name = f"{name}/{name}.gradle.plugin"
    elif component["ecosystem"] == "go":
        name = name.lower()  # the standard asks for this
    elif component["ecosystem"] == "docker":
        host, slash, rest = name.partition("/")
        if slash and "." in host:
            name, more = rest, f"?repository_url={quote(host, safe='.-_~')}"
    name = "/".join(quote(part, safe=".-_~") for part in name.split("/"))
    version = f"@{quote(component['version'], safe='.-_~:')}" if component["version"] else ""
    return f"pkg:{PURL_TYPES[component['ecosystem']]}/{name}{version}{more}"


def _refs(components: list[dict[str, Any]]) -> dict[int, str]:
    refs, used = {}, {"project"}
    for c in components:
        ref = purl(c) or f"component-{c['id']}"
        refs[c["id"]] = ref if ref not in used else f"{ref}#{c['id']}"
        used.add(refs[c["id"]])
    return refs


def _properties(values: dict[str, Optional[str]]) -> list[dict[str, str]]:
    return [{"name": f"stackbom:{name}", "value": value} for name, value in values.items() if value]


def _version(c: dict[str, Any]) -> Optional[str]:
    return c["version"][:1024] if c["version"] else None  # the longest the standard allows


def _component(c: dict[str, Any], ref: str) -> dict[str, Any]:
    group, _, name = c["name"].rpartition("/") if c["name"].startswith("@") or c["ecosystem"] in ("go", "composer", "swift") else c["name"].rpartition(":") if c["ecosystem"] == "maven" else ("", "", c["name"])
    entry: dict[str, Any] = {"type": {"docker": "container", "product": "application"}.get(c["ecosystem"], "library"), "bom-ref": ref, "group": group, "name": name, "version": _version(c), "description": c["summary"],
                             "scope": SCOPE.get(c["scope"]), "licenses": _licences(c["licence"]), "purl": purl(c)}
    entry["properties"] = _properties({
        "ecosystem": c["ecosystem"], "direct": "yes" if c["direct"] else "no", "use": c["scope"], "comes-from": c["origin"], "version-confidence": c["confidence"],
        "asked-for-as": c["specs"], "latest-version": c["latest"], "deprecated": c["deprecated"], "support": c["support"], "support-until": c["support_until"], "licence-not-allowed-by": c.get("licence_rule"), "vulnerability-status": c["status"],
        "not-checked-because": c["reason"] if c["status"] == "unchecked" else None})
    entry["evidence"] = {"occurrences": [{"location": s["file"], **({"line": s["line"]} if s["line"] else {})} for s in c["sources"]]}
    return {key: value for key, value in entry.items() if value}


def _licences(licence: Optional[str]) -> list[dict[str, Any]]:
    if not licence:
        return []
    try:
        return [{"expression": canonicalize_license_expression(licence)}]
    except InvalidLicenseExpression:
        return [{"license": {"name": licence}}]


def _dependencies(scan: dict[str, Any], refs: dict[int, str]) -> list[dict[str, Any]]:
    """A package is left out when nothing recorded what it needs. An empty entry would mean "needs nothing"."""
    children: dict[int, set[int]] = {}
    for parent, child in scan["edges"]:
        if parent != child:
            children.setdefault(parent, set()).add(child)
    trees = [i["file"] for i in scan["inputs"] if i["has_tree"]]
    entries = [{"ref": "project", "dependsOn": sorted(refs[c["id"]] for c in scan["components"] if c["direct"])}]
    for c in scan["components"]:
        needs = children.get(c["id"])
        if needs or any(s["file"] == tree or s["file"].startswith(tree + "/") for s in c["sources"] for tree in trees):
            entries.append({"ref": refs[c["id"]], "dependsOn": sorted(refs[child] for child in needs or ())})
    return entries


def _site(advisory: str) -> dict[str, str]:
    if re.fullmatch(r"CVE-[\d-]+", advisory):
        return {"name": "NVD", "url": f"https://nvd.nist.gov/vuln/detail/{advisory}"}
    return {"name": "OSV", "url": f"https://osv.dev/vulnerability/{quote(advisory, safe='')}"}


def _vulnerability(f: dict[str, Any], component: dict[str, Any], refs: dict[int, str]) -> dict[str, Any]:
    rating: dict[str, Any] = {"severity": f["severity"], **({"score": f["score"]} if f["score"] is not None else {})}
    entry: dict[str, Any] = {
        "id": f["advisory"], "source": {"name": "OSV", "url": f"https://osv.dev/vulnerability/{quote(f['advisory'], safe='')}"},
        "references": [{"id": alias, "source": _site(alias)} for alias in f["aliases"]], "ratings": [rating], "description": f["summary"],
        "recommendation": f"Fixed in {f['fixed']}." if f["fixed"] else "No fixed version has been published.",
        "affects": [{"ref": refs[f["component_id"]], "versions": [{"version": _version(component), "status": "affected" if f["confirmed"] else "unknown"}]}],
        "properties": _properties({"published": f["published"], "affected-versions": f["affected"], "malicious": "yes" if f["malicious"] else None,
                                   "attacked-since": f["exploited"], "chance-of-attack-30-days": None if f["epss"] is None else str(f["epss"])})}
    if not f["confirmed"]:
        entry["analysis"] = {"state": "in_triage", "detail": "Reported for this package, but its version range could not be confirmed."}
    return {key: value for key, value in entry.items() if value}
