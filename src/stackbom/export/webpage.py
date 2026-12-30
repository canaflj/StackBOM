"""One web page to share: it needs no internet, runs no scripts and says what was not checked."""
from __future__ import annotations

import base64
import hashlib
import re
from html import escape
from typing import Any, Iterable, Optional
from urllib.parse import quote

from stackbom.export.tables import ECOSYSTEM, ORIGIN, SEVERITY, STATUS, USE
from stackbom.lookups import SEVERITIES
from stackbom.report import fix_first, urgency

STYLE = """
:root{--bg:#fff;--ink:#17202b;--muted:#566273;--line:#d8dfe8;--soft:#f3f5f8;--accent:#0b766c;--critical:#dc3c3d;--high:#e8743c;--medium:#e0a010;--low:#257de0;--good:#0a8f1f;--none:#8a95a5;color-scheme:light}
*{box-sizing:border-box}body{margin:0 auto;max-width:1180px;padding:32px 24px 60px;background:var(--bg);color:var(--ink);font:14px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif}
h1{font-size:26px;margin:0;overflow-wrap:anywhere}h2{font-size:17px;margin:34px 0 8px}p{margin:6px 0}a{color:var(--accent)}
.muted,small{color:var(--muted)}small{display:block}.mono{font-family:Consolas,"SF Mono","DejaVu Sans Mono",monospace;font-size:.93em}
.note{border:1px solid var(--line);border-left:4px solid var(--medium);border-radius:6px;padding:10px 14px;margin:16px 0}
.totals{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin:20px 0}.totals div{border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.totals b{display:block;font-size:26px;line-height:1.2}.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%}
th{text-align:left;background:var(--soft);font-size:12.5px;color:var(--muted);white-space:nowrap}th,td{padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
td{overflow-wrap:anywhere}td:first-child{min-width:150px}.tag{white-space:nowrap}.tag i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px;background:var(--none)}
.critical i,.affected i,.ended i{background:var(--critical)}.high i{background:var(--high)}.medium i,.review i,.soon i{background:var(--medium)}.low i{background:var(--low)}.clear i,.supported i{background:var(--good)}
summary{cursor:pointer;font-weight:600;font-size:17px;margin:34px 0 8px}
@media print{body{max-width:none;padding:0}tr{break-inside:avoid}}
"""
POLICY = "default-src 'none'; style-src 'sha256-{}'; base-uri 'none'; form-action 'none'"
SUPPORT = {"ended": "Ended", "soon": "Ends soon", "supported": "Supported"}


class Html(str):
    """Text that is already safe. Everything else is escaped."""


def _h(value: Any) -> Html:
    if isinstance(value, Html):
        return value
    text = "" if value is None else str(value)
    return Html(escape(re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069\ufffe\uffff]+", " ", text), quote=True))


def _tag(kind: str, text: str) -> Html:
    return Html(f'<span class="tag {_h(kind)}"><i></i>{_h(text)}</span>')


def _table(titles: Iterable[str], rows: Iterable[Iterable[Any]]) -> Html:
    head = "".join(f'<th scope="col">{_h(t)}</th>' for t in titles)
    body = "".join("<tr>" + "".join(f"<td>{_h(cell)}</td>" for cell in row) + "</tr>\n" for row in rows)
    return Html(f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>\n{body}</tbody></table></div>')


def _small(main: Any, more: Any) -> Html:
    return Html(f"{_h(main)}<small>{_h(more)}</small>") if more else _h(main)


def chance(epss: Optional[float]) -> str:
    return "" if epss is None else "below 1%" if epss < 0.01 else "over 99%" if epss >= 0.995 else f"{epss:.0%}"


def _urgent(f: dict[str, Any]) -> str:
    parts = ["Malicious package" if f["malicious"] else "", f"Exploited now (listed {f['exploited']})" if f["exploited"] else "",
             f"{chance(f['epss'])} chance of being exploited in 30 days" if f["epss"] is not None else ""]
    return ". ".join(p for p in parts if p)


def _todo(c: dict[str, Any], issues: list[dict[str, Any]]) -> str:
    if any(f["malicious"] for f in issues):
        return "Remove it now, and change any passwords or keys it could have reached"
    if not c["fix"]:
        return "No fixed version yet"
    return f"Update to {c['fix']} or later" + (f"; {c['unfixed']} would remain" if c["unfixed"] else "") + ("; that version has known issues too" if c["fix_issues"] else "")


def write(project: str, scan: dict[str, Any]) -> bytes:
    counts, online, components = scan["counts"], scan["online"], scan["components"]
    names = {c["id"]: c for c in components}
    parts = [Html(f'<h1>{_h(project)}</h1><p class="muted">Packages this project uses. Scanned {_h(scan["finished"][:16].replace("T", " "))} UTC with StackBOM {_h(scan["version"])}.</p>')]
    if not online:
        parts.append(Html('<p class="note"><b>Vulnerabilities and newer versions were not checked.</b> Nothing on this page should be read as safe.</p>'))
    elif counts["unchecked"]:
        reasons = sorted({c["reason"] for c in components if c["status"] == "unchecked" and c["reason"]})
        parts.append(Html(f'<p class="note"><b>{counts["unchecked"]} of {counts["components"]} packages could not be checked for vulnerabilities.</b> {_h(", ".join(reasons))}.</p>'))

    denied = [c for c in components if c.get("licence_rule")]
    totals = [("Packages", counts["components"], f"{counts['direct']} direct"), ("Vulnerable", counts["affected"] if online else "–", "packages" if online else "not checked"),
              ("Exploited now", counts.get("exploited", 0) if any(f["exploited"] is not None for f in scan["findings"]) else "–", "known issues"),
              ("Updates", counts["outdated"] if online else "–", "available" if online else "not checked"), ("Licence unknown", counts["no_licence"], "packages")]
    parts.append(Html('<div class="totals">' + "".join(f"<div>{_h(t)}<b>{_h(n)}</b><span class=muted>{_h(s)}</span></div>" for t, n, s in totals) + "</div>"))

    first = fix_first(scan)
    if first:
        parts.append(Html("<h2>Fix first</h2>"))
        parts.append(_table(("Package", "Worst issue", "Known issues", "What to do"), (
            (_small(c["name"], f"{c['version']}, {'direct' if c['direct'] else 'indirect'}"), _small(_tag(issues[0]["severity"], SEVERITY[issues[0]["severity"]]), _urgent(issues[0])),
             len(issues), _todo(c, issues)) for c, issues in first)))
    if denied:
        parts.append(Html(f"<h2>Licences that are not allowed ({len(denied)})</h2>"))
        parts.append(_table(("Package", "Licence", "Rule"), ((_small(c["name"], c["version"]), c["licence"] or "Unknown", c["licence_rule"]) for c in denied)))
    dated = sorted((c for c in components if c["support"] in ("ended", "soon")), key=lambda c: (c["support"], c["support_until"] or "", c["name"]))
    if dated:
        parts.append(Html("<h2>No more fixes, or soon</h2>"))
        parts.append(_table(("Package", "Support", "Until"), ((_small(c["name"], c["version"]), _small(_tag(c["support"], SUPPORT[c["support"]]), c["support_name"]), c["support_until"] or "No date given")
                                                              for c in dated)))
    if online:
        issues = sorted(scan["findings"], key=lambda f: (not f["confirmed"], *urgency(f), names[f["component_id"]]["name"]))
        parts.append(Html(f"<h2>Known issues ({len(issues)})</h2>"))
        parts.append(_table(("Severity", "Package", "Issue", "Affected versions", "Fixed in"), (
            (_small(_tag(f["severity"], SEVERITY[f["severity"]]), _urgent(f)), _small(names[f["component_id"]]["name"], names[f["component_id"]]["version"]),
             Html(f"{_h(f['summary'])}<small>{_link(f['advisory'])} {_h(' '.join(f['aliases']))}{'' if f['confirmed'] else ' <b>Needs review: it could not be confirmed for this version.</b>'}</small>"),
             f["affected"] or "–", f["fixed"] or "No fix yet") for f in issues)) if issues else Html(
            f'<p>No known issues in the {counts["clear"]} packages that could be checked.</p>' if scan["components"] else
            "<p>No packages were found, so nothing could be checked. This does not mean that the project is safe.</p>"))
    if scan["warnings"]:
        parts.append(Html(f"<h2>Could not be read or checked ({len(scan['warnings'])})</h2>"))
        parts.append(_table(("Where", "What"), ((w["file"] or ".", w["message"]) for w in scan["warnings"])))
    parts.append(Html(f"<details open><summary>All packages ({len(components)})</summary>"))
    parts.append(_table(("Package", "Version", "Type", "Use", "Vulnerability", "Latest", "Licence", "Comes from"), (
        (c["name"], c["version"] or f"Unknown {c['specs']}", ECOSYSTEM.get(c["ecosystem"], c["ecosystem"]), f"{'Direct' if c['direct'] else 'Indirect'}, {USE[c['scope']].lower()}",
         _small(_tag(c["status"], STATUS[c["status"]]), c["reason"] if c["status"] == "unchecked" else ""), c["latest"] or "Not checked", c["licence"] or "Unknown", ORIGIN[c["origin"]])
        for c in components)))
    parts.append(Html("</details><h2>Read from</h2>"))
    parts.append(_table(("File", "Type"), ((i["file"], i["kind"]) for i in scan["inputs"])))
    parts.append(Html('<p class="muted">Vulnerabilities come from OSV, exploited issues from CISA, chances of being exploited from FIRST (EPSS), and end dates from endoflife.date. '
                      "Licences are grouped as a general guide, not legal advice.</p>"))
    style = base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode()
    page = (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{POLICY.format(style)}">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><title>{_h(project)}: packages</title>'
            f"<style>{STYLE}</style></head><body>\n" + "\n".join(parts) + "\n</body></html>\n")
    return page.encode("utf-8", "replace")


def _link(advisory: str) -> Html:
    return Html(f'<a href="https://osv.dev/vulnerability/{quote(advisory, safe="")}" rel="noreferrer noopener" target="_blank">{_h(advisory)}</a>')
