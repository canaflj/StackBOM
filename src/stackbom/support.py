"""Until when a version gets fixes, from endoflife.date.

The site publishes which packages it knows. Matching is done here, so only the names of well-known
products (such as "django") are sent, never a package it does not know.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Iterable, Optional
from urllib.parse import quote

if TYPE_CHECKING:
    from stackbom.lookups import Facts, Lookups
    from stackbom.models import Component

SITE = "endoflife.date"
API = f"https://{SITE}/api/v1"
TYPES = {"python": "pypi", "npm": "npm", "maven": "maven", "docker": "docker", "nuget": "nuget", "go": "golang", "cargo": "cargo", "composer": "composer", "gem": "gem", "hex": "hex", "swift": "swift"}
PROGRAMS = {"MySQL": "mysql", "MariaDB": "mariadb", "PostgreSQL": "postgresql", "Godot": "godot", "Blender": "blender"}  # as the site calls them
SOON = timedelta(days=180)
DAY = 24 * 60 * 60


def address(component: "Component") -> str:
    """The package's public address without its version, as the site writes it."""
    name = component.name.replace(":", "/") if component.ecosystem == "maven" else component.name
    if component.ecosystem == "docker" and "/" not in name:
        name = f"library/{name}"
    return f"pkg:{TYPES[component.ecosystem]}/" + "/".join(quote(part, safe=".-_~") for part in name.split("/"))


def check(lookups: "Lookups", components: Iterable["Component"], facts: dict[Any, "Facts"], progress: Any, today: Optional[date] = None) -> list[str]:
    """Fills in the support dates. Returns what could not be checked."""
    components = [c for c in components if c.version]
    matched = [(c, PROGRAMS[c.name]) for c in components if c.ecosystem == "product" and c.name in PROGRAMS]
    components = [c for c in components if c.ecosystem in TYPES]
    known = _products(lookups) if components else {}
    problems = ["End-of-life dates could not be read."] if known is None else []
    known = known or {}
    matched += [(c, known[a]) for c in components if (a := address(c)) in known]
    if not matched:
        return problems
    answers = dict(lookups._each("Checking end-of-life dates", sorted({product for _, product in matched}), lambda p: _product(lookups, p), progress))
    for component, product in matched:
        if answers[product]:
            fact = facts[component.key]
            fact.support, fact.support_until, fact.support_name = judge(component.version or "", answers[product], today or date.today())
    failed = sorted(p for p, answer in answers.items() if answer is None)
    return problems + ([f"End-of-life dates could not be read for: {', '.join(failed)}."] if failed else [])


def judge(version: str, product: dict[str, Any], today: date) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """"ended", "soon" or "supported", with the date and the name. Nothing if the site does not list this version."""
    match = re.match(r"v?(\d+(?:\.\d+)*)", version, re.A)
    if not match:
        return None, None, None
    numbers = match[1].split(".")
    fitting = [r for r in product["releases"] if numbers[:r["name"].count(".") + 1] == r["name"].split(".")]
    if not fitting:
        return None, None, None
    release = max(fitting, key=lambda r: r["name"].count("."))
    name = f"{product['label']} {release['name']}"
    try:
        until = date.fromisoformat(release["until"]) if release["until"] else None
    except ValueError:
        until = None
    if release["ended"] or until and until <= today:
        return "ended", until and until.isoformat(), name
    return "soon" if until and until - today <= SOON else "supported", until and until.isoformat(), name


def _products(lookups: "Lookups") -> Optional[dict[str, str]]:
    known = lookups.cache.cached("support:all-products-2", 7 * DAY)
    if known is None:
        answer = _get(lookups, "identifiers/purl")
        rows = answer.get("result") if isinstance(answer, dict) else None
        if not isinstance(rows, list) or not rows:
            return None
        known = {}
        for row in rows:
            row = row if isinstance(row, dict) else {}
            name, product = str(row.get("identifier")), str((row.get("product") or {}).get("name"))
            if name.startswith(tuple(f"pkg:{kind}/" for kind in TYPES.values())) and re.fullmatch(r"[a-z0-9][a-z0-9.-]*", product):
                known.setdefault(name, product)
        lookups.cache.remember("support:all-products-2", known)
    return known


def _product(lookups: "Lookups", product: str) -> Optional[dict[str, Any]]:
    known = lookups.cache.cached(f"support:{product}", DAY)
    if known is None:
        answer = _get(lookups, f"products/{product}")
        result = answer.get("result") if isinstance(answer, dict) else None
        if not isinstance(result, dict) or not isinstance(result.get("releases"), list):
            return None
        releases = [{"name": str(r.get("name")), "until": str(r.get("eolFrom") or "")[:10], "ended": bool(r.get("isEol"))} for r in result["releases"]
                    if isinstance(r, dict) and re.fullmatch(r"\d+(\.\d+)*", str(r.get("name")), re.A)]
        known = {"label": str(result.get("label") or product)[:80], "releases": releases}
        lookups.cache.remember(f"support:{product}", known)
    return known


def _get(lookups: "Lookups", path: str) -> Any:
    from stackbom.lookups import LookupFailed
    try:
        return lookups.request("GET", f"{API}/{path}")
    except LookupFailed:
        return None
