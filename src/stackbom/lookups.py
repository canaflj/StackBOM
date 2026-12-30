"""Online checks: known vulnerabilities (OSV), latest versions and licences (from each type's own registry, and deps.dev),
attacked issues (exploits.py) and end-of-life dates (support.py).

Only names and versions of packages from the public registry are sent, and numbers of public issues.
A check that did not happen is always reported as "unchecked" with the reason, never as clear.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
import xml.etree.ElementTree as ElementTree
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fnmatch import fnmatch
from typing import Any, Callable, Iterable, Optional, Protocol
from urllib.parse import quote, unquote

import httpx
from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
from packaging.utils import canonicalize_name

from stackbom import __version__, exploits, poms, support
from stackbom.files import safe_xml
from stackbom.licences import FROM_LATEST
from stackbom.models import Component, Key, Result
from stackbom.versions import check_ranges, parse

SITES = (
    {"site": "api.osv.dev", "purpose": "Known vulnerabilities", "sends": "Package names and versions"},
    {"site": "pypi.org", "purpose": "Latest version and licence of Python packages", "sends": "Package names and versions"},
    {"site": "registry.npmjs.org", "purpose": "Latest version and licence of npm packages", "sends": "Package names and versions"},
    {"site": "pub.dev", "purpose": "Latest version and licence of Flutter and Dart packages", "sends": "Package names and versions"},
    {"site": "dl.google.com", "purpose": "Latest version and licence of Android packages", "sends": "Package names and versions"},
    {"site": "repo1.maven.org", "purpose": "Latest version and licence of Android and Java packages", "sends": "Package names and versions"},
    {"site": "api.nuget.org", "purpose": "Latest version and licence of .NET packages", "sends": "Package names"},
    {"site": "proxy.golang.org", "purpose": "Latest version of Go packages", "sends": "Package names"},
    {"site": "index.crates.io", "purpose": "Latest version of Rust packages", "sends": "Package names"},
    {"site": "repo.packagist.org", "purpose": "Latest version and licence of PHP packages", "sends": "Package names"},
    {"site": "rubygems.org", "purpose": "Latest version of Ruby packages", "sends": "Package names"},
    {"site": "hex.pm", "purpose": "Latest version and licence of Elixir packages", "sends": "Package names"},
    {"site": "github.com", "purpose": "Latest version of Swift packages, which are published there", "sends": "Package names"},
    {"site": "center2.conan.io", "purpose": "Latest version of C and C++ packages from Conan", "sends": "Package names"},
    {"site": "api.deps.dev", "purpose": "Licence of Go, Rust and Ruby packages", "sends": "Package names and versions"},
    {"site": exploits.KEV_SITE, "purpose": "Which known issues are being exploited now", "sends": "Nothing: the whole list is downloaded"},
    {"site": exploits.EPSS_SITE, "purpose": "How likely it is that a known issue is exploited", "sends": "Numbers of known issues (CVE)"},
    {"site": support.SITE, "purpose": "Until when a version gets fixes", "sends": "Names of well-known products, such as django"},
)
FIRST_SITES = tuple(s["site"] for s in SITES[:6])  # the ones there were before users' agreement was saved by site
ONLINE = "Online checks"  # stands in for a file name in warnings
OSV = "https://api.osv.dev/v1"
OSV_NAMES = {"python": "PyPI", "npm": "npm", "dart": "Pub", "maven": "Maven", "nuget": "NuGet", "go": "Go", "cargo": "crates.io",
             "composer": "Packagist", "gem": "RubyGems", "hex": "Hex", "swift": "SwiftURL"}
NOT_IN_OSV = {"gradle": "Build plugins cannot be checked for vulnerabilities", "conan": "The vulnerability database has no list of C and C++ packages",
              "vcpkg": "The vulnerability database has no list of C and C++ packages", "product": "Only the End-of-Life date of programs is checked"}
NO_REGISTRY = {"vcpkg": "Newer versions of vcpkg packages are not checked yet", "product": "Newer versions of programs are not checked yet"}
NEW_SITES = {"nuget": {"api.nuget.org"}, "go": {"proxy.golang.org", "api.deps.dev"}, "cargo": {"index.crates.io", "api.deps.dev"},
             "composer": {"repo.packagist.org"}, "gem": {"rubygems.org", "api.deps.dev"}, "hex": {"hex.pm"}, "swift": {"github.com"},
             "conan": {"center2.conan.io"}}  # the first sites are not here: everyone agreed to those
VALID_NAMES = {"maven": r"\w[\w-]*(\.[\w-]+)*(:\w[\w.-]*)?", "gradle": r"\w[\w-]*(\.[\w-]+)*(:\w[\w.-]*)?", "nuget": r"\w[\w.-]*",
               "go": r"\w[\w.~-]*(/[\w~-][\w.~-]*)*", "cargo": r"\w[\w-]*", "composer": r"\w[\w.-]*/\w[\w.-]*", "gem": r"\w[\w.-]*", "hex": r"\w+",
               "swift": r"(www\.)?github\.com/\w[\w-]*/\w[\w.-]*", "conan": r"\w[\w+.-]*", "vcpkg": r"\w[\w-]*", "product": r"[A-Za-z]+"}
NUGET = "https://api.nuget.org/v3/registration5-gz-semver2/"
DEPS_DEV = {"go": "go", "cargo": "cargo", "gem": "rubygems"}
ONE_ANSWER = ("hex", "swift", "conan")  # one question tells everything there is about a package
GEM_PAUSE = 0.11  # rubygems.org allows ten questions a second
HEX_A_MINUTE = 90  # hex.pm allows 100
GOOGLE_MAVEN = "https://dl.google.com/android/maven2"
MAVEN_CENTRAL = "https://repo1.maven.org/maven2"
GOOGLE_GROUPS = ("androidx.", "android.arch.", "com.android.", "com.google.", "com.crashlytics.")
SEVERITIES = ("critical", "high", "medium", "low", "unknown")
DAY = 24 * 60 * 60
WORKERS = 12
OFF = "Online checks are off"

Progress = Callable[[str, int, int], None]


class Cache(Protocol):
    def cached(self, key: str, max_age: Optional[float]) -> Optional[dict[str, Any]]: ...
    def remember(self, key: str, value: dict[str, Any]) -> None: ...


@dataclass
class Finding:
    component: Key
    advisory: str
    aliases: list[str]
    severity: str
    score: Optional[float]
    summary: str
    affected: str
    fixed: Optional[str]
    confirmed: bool  # the advisory's own range, checked again here, includes this version
    published: str
    malicious: bool = False
    exploited: Optional[str] = None  # when it was added to CISA's list of attacked issues; "" = not on it, None = not known
    epss: Optional[float] = None     # chance that it is attacked in the next 30 days, 0 to 1
    ranges: list[dict[str, Any]] = field(default_factory=list, repr=False)  # as published; not saved


@dataclass
class Facts:
    """What the online checks found out about one component."""
    status: str = "unchecked"  # affected, review, clear or unchecked
    reason: str = OFF
    latest: Optional[str] = None
    latest_reason: str = OFF
    licence: Optional[str] = None
    summary: Optional[str] = None
    deprecated: Optional[str] = None
    findings: list[Finding] = field(default_factory=list)
    fix: Optional[str] = None  # the lowest version outside the ranges of every issue that has a fix
    unfixed: int = 0           # confirmed issues that version does not fix
    fix_issues: Optional[int] = None  # known issues of that version itself; None = could not be checked
    support: Optional[str] = None    # ended, soon or supported; None = no date is published for it, or it was not checked
    support_until: Optional[str] = None
    support_name: Optional[str] = None


class LookupFailed(Exception):
    pass


def skip_reason(component: Component, exclude: Iterable[str]) -> Optional[str]:
    if component.ecosystem == "docker":
        return "Container images are listed, but not opened or checked"
    return _keep_private(component, exclude)


def _keep_private(component: Component, exclude: Iterable[str]) -> Optional[str]:
    if component.origin != "registry":
        return {"private": "Private source", "git": "Comes from Git", "url": "Comes from a web address",
                "path": "Local file", "sdk": "Comes with the SDK"}.get(component.origin, "Not from the public registry")
    if component.ecosystem not in OSV_NAMES and component.ecosystem != "docker" and component.ecosystem not in NOT_IN_OSV:
        return "This package type is not supported yet"
    if re.search(r"[\x00-\x20\x7f\ud800-\udfff]", component.name + (component.version or "")):
        return "Not a valid package name or version"
    if component.ecosystem in VALID_NAMES and not re.fullmatch(VALID_NAMES[component.ecosystem], component.name, re.A if component.ecosystem in NEW_SITES else 0):
        return "Not a valid package name or version"
    if any(fnmatch(component.name.lower(), pattern.lower()) for pattern in exclude):
        return "Excluded in settings"
    return None


class Lookups:
    def __init__(self, cache: Cache, client: Optional[httpx.Client] = None, retry_wait: float = 1.0):
        self.cache = cache
        self.retry_wait = retry_wait
        self._gems, self._next_gem = threading.Lock(), 0.0
        self._hex, self._asked_hex = threading.Lock(), deque[float](maxlen=HEX_A_MINUTE)
        self.client = client or httpx.Client(timeout=20, headers={"User-Agent": f"stackbom/{__version__}"},
                                             limits=httpx.Limits(max_connections=WORKERS))

    def run(self, result: Result, exclude: Iterable[str] = (), progress: Progress = lambda *_: None,
            sites: Optional[Iterable[str]] = None) -> dict[Key, Facts]:
        """"sites" are the ones the user agreed to; None means all of them."""
        exclude = list(exclude)
        poms.fill_versions(self, result, exclude, progress)
        facts: dict[Key, Facts] = {}
        allowed: list[Component] = []
        for key, component in result.components.items():
            reason = skip_reason(component, exclude)
            facts[key] = Facts(reason=reason or "", latest_reason=reason or "")
            if reason is None:
                allowed.append(component)
                if not component.version:
                    facts[key].reason = "No exact version"
                facts[key].reason = NOT_IN_OSV.get(component.ecosystem, facts[key].reason)
        self._vulnerabilities([c for c in allowed if c.version and c.ecosystem in OSV_NAMES], facts, progress)
        waiting = {ecosystem for ecosystem, needed in NEW_SITES.items() if sites is not None and not needed <= set(sites)}
        for component in allowed:
            if component.ecosystem in waiting:
                facts[component.key].latest_reason = "This check uses a site you have not agreed to yet"
            elif component.ecosystem in NO_REGISTRY:
                facts[component.key].latest_reason = NO_REGISTRY[component.ecosystem]
        self._registries([c for c in allowed if c.ecosystem not in waiting and c.ecosystem not in NO_REGISTRY], facts, progress)
        problems = exploits.rank(self, [f for fact in facts.values() for f in fact.findings], sites)
        if sites is None or support.SITE in sites:
            images = [c for c in result.components.values() if c.ecosystem == "docker" and _keep_private(c, exclude) is None]
            problems += support.check(self, allowed + images, facts, progress)
        for problem in problems:
            result.warn(ONLINE, problem)
        return facts

    # -- network ------------------------------------------------------------

    def request(self, method: str, url: str, read: Callable[[httpx.Response], Any] = httpx.Response.json, missing: tuple[int, ...] = (404, 410), **options: Any) -> Any:
        """The parsed answer, None for "not found"; anything else is a failure."""
        for attempt in range(3):
            try:
                response = self.client.request(method, url, **options)
                if response.status_code in missing:
                    return None
                if response.status_code == 200:
                    return read(response)
                if response.status_code != 429 and response.status_code < 500:
                    break
            except (httpx.HTTPError, ValueError):
                pass
            if attempt < 2:
                time.sleep(self.retry_wait * (attempt + 1))
        raise LookupFailed

    # -- vulnerabilities ------------------------------------------------------

    def _vulnerabilities(self, components: list[Component], facts: dict[Key, Facts], progress: Progress) -> None:
        found: dict[Key, dict[str, str]] = {}
        progress("Checking vulnerabilities", 0, len(components))
        for start in range(0, len(components), 500):
            batch = components[start:start + 500]
            try:
                found.update(self._matches(batch))
            except LookupFailed:
                for component in batch:
                    facts[component.key].reason = "The vulnerability check failed"
            progress("Checking vulnerabilities", start + len(batch), len(components))

        wanted = {(advisory, modified) for matches in found.values() for advisory, modified in matches.items()}
        details = dict(self._each("Reading advisories", sorted(wanted), lambda w: self._advisory(*w), progress))
        for component in components:
            if component.key not in found:
                continue
            fact = facts[component.key]
            fact.reason = ""
            advisories = [(a, details.get((a, m))) for a, m in found[component.key].items()]
            fact.findings = _findings(component, advisories)
            fact.status = ("affected" if any(f.confirmed for f in fact.findings) else "review" if fact.findings else "clear")
            fact.fix, fact.unfixed = recommended(component.ecosystem, fact.findings)
            if component.ecosystem == "go" and fact.fix:
                fact.fix = f"v{fact.fix.removeprefix('v')}"  # advisories leave out the "v" that Go wants
        self._check_fixes(components, facts)

    def _check_fixes(self, components: list[Component], facts: dict[Key, Facts]) -> None:
        """A suggested version must not quietly have other problems of its own."""
        targets = {c.key: Component(c.ecosystem, c.name, facts[c.key].fix) for c in components if facts[c.key].fix}
        unique = list({t.key: t for t in targets.values()}.values())
        for start in range(0, len(unique), 500):
            try:
                matches = self._matches(unique[start:start + 500])
            except LookupFailed:
                continue
            for key, target in targets.items():
                if target.key in matches:
                    facts[key].fix_issues = len(matches[target.key])

    def _matches(self, batch: list[Component]) -> dict[Key, dict[str, str]]:
        found: dict[Key, dict[str, str]] = {c.key: {} for c in batch}
        pending: list[tuple[Component, str, Optional[str]]] = [(c, name, None) for c in batch for name in sorted({c.name, c.name.lower()} if c.ecosystem == "swift" else {c.name})]
        for _ in range(20):  # some packages need more than one page
            queries = []
            for component, name, token in pending:
                query = {"package": {"ecosystem": OSV_NAMES[component.ecosystem], "name": name}, "version": component.version}
                queries.append({**query, "page_token": token} if token else query)
            answer = self.request("POST", f"{OSV}/querybatch", json={"queries": queries})
            results = answer.get("results") if isinstance(answer, dict) else None
            if not isinstance(results, list) or len(results) != len(pending):
                raise LookupFailed
            following = []
            for (component, name, _), one in zip(pending, results):
                one = one or {}
                for match in one.get("vulns") or []:
                    found[component.key][str(match["id"])] = str(match.get("modified", ""))
                if one.get("next_page_token"):
                    following.append((component, name, one["next_page_token"]))
            if not following:
                return found
            pending = following
        raise LookupFailed

    def _advisory(self, advisory: str, modified: str) -> Optional[dict[str, Any]]:
        key = f"osv:{advisory}:{modified}"
        known = self.cache.cached(key, None)  # never out of date: a change gets a new "modified"
        if known is None:
            try:
                known = self.request("GET", f"{OSV}/vulns/{quote(advisory, safe='')}")
            except LookupFailed:
                return None
            if isinstance(known, dict):
                known = {k: known.get(k) for k in ("id", "aliases", "summary", "details", "severity", "affected", "published",
                                                   "withdrawn", "database_specific")}
                known["details"] = str(known["details"] or "")[:600]
                self.cache.remember(key, known)
        return known

    # -- registries -----------------------------------------------------------

    def _registries(self, components: list[Component], facts: dict[Key, Facts], progress: Progress) -> None:
        wanted = {(c.ecosystem, c.name, version) for c in components for version in ((None,) if c.ecosystem in ONE_ANSWER else (None, c.version)) if version or version is None}
        answers = dict(self._each("Checking versions and licences", sorted(wanted, key=str), lambda w: self._package(*w), progress))
        for component in components:
            fact = facts[component.key]
            latest = answers.get((component.ecosystem, component.name, None))
            exact = answers.get((component.ecosystem, component.name, component.version)) if component.version else None
            if latest is None:
                fact.latest_reason = "The version check failed"
            elif not latest:
                fact.latest_reason = "Not in the public registry"
            else:
                fact.latest, fact.latest_reason = _same_kind(latest, component.version), ""
                if component.version in latest.get("retracted", ()):
                    fact.deprecated = "Withdrawn by its authors"
            source = exact or ({} if component.version and component.ecosystem not in ONE_ANSWER else latest) or {}
            if component.ecosystem in ONE_ANSWER:
                fact.deprecated = fact.deprecated or (source.get("retired") or {}).get(component.version)
            fact.licence = source.get("licence")
            fact.deprecated = fact.deprecated or source.get("deprecated") or (latest or {}).get("discontinued")
            fact.summary = source.get("summary") or (latest or {}).get("summary")

    def _package(self, ecosystem: str, name: str, version: Optional[str]) -> Optional[dict[str, Any]]:
        """Facts about one version (None = the latest). {} = not found, None = the check failed."""
        key = f"{ecosystem}:{name}:{version or 'latest'}"
        known = self.cache.cached(key, DAY if version is None else 30 * DAY)
        if known is not None:
            return known
        if ecosystem not in ("python", "npm"):
            sources = {"dart": self._from_pub, "nuget": self._from_nuget, "go": self._from_go, "cargo": self._from_crates,
                       "composer": self._from_packagist, "gem": self._from_rubygems, "hex": self._from_hex, "swift": self._from_github, "conan": self._from_conan}
            try:
                known = sources[ecosystem](name, version) if ecosystem in sources else self._from_maven(ecosystem, name, version)
            except LookupFailed:
                return None
            self.cache.remember(key, known)
            return known
        if ecosystem == "python":
            url = f"https://pypi.org/pypi/{quote(name, safe='')}/" + (f"{quote(version, safe='')}/json" if version else "json")
        else:
            url = f"https://registry.npmjs.org/{quote(name, safe='@')}/{quote(version, safe='') if version else 'latest'}"
        try:
            answer = self.request("GET", url)
        except LookupFailed:
            return None
        known = {} if not isinstance(answer, dict) else _from_pypi(answer) if ecosystem == "python" else _from_npm(answer)
        self.cache.remember(key, known)
        return known

    def _from_pub(self, name: str, version: Optional[str]) -> dict[str, Any]:
        address = f"https://pub.dev/api/packages/{quote(name, safe='')}"
        if version:
            score = self.request("GET", f"{address}/versions/{quote(version, safe='')}/score")
            licence = _pub_licence(score)
            if not licence:  # pub.dev only reads the licence of recent versions
                licence = _pub_licence(self.request("GET", f"{address}/score"))
                licence = f"{licence}{FROM_LATEST}" if licence else None
            return {"licence": licence}
        answer = self.request("GET", address)
        if not isinstance(answer, dict):
            return {}
        latest = answer.get("latest") or {}
        replaced = answer.get("replacedBy")
        return {"version": latest.get("version"), "summary": _short((latest.get("pubspec") or {}).get("description")),
                "discontinued": _short(f"Discontinued by its authors{f'. Use {replaced} instead' if replaced else ''}") if answer.get("isDiscontinued") else None,
                "retracted": [v.get("version") for v in answer.get("versions") or [] if v.get("retracted")]}

    def _from_maven(self, ecosystem: str, name: str, version: Optional[str]) -> dict[str, Any]:
        group, _, artifact = name.partition(":") if ecosystem == "maven" else (name, "", f"{name}.gradle.plugin")
        if version is None:
            return _maven_versions(self._maven_file(group, artifact, "maven-metadata.xml"))
        if ecosystem == "gradle":
            return {}  # its file only points at the real package, and states no licence
        facts: dict[str, Any] = {}
        for _ in range(6):  # a licence is often stated only by the package's parent
            pom = self._maven_file(group, artifact, f"{quote(version, safe='')}/{artifact}-{quote(version, safe='')}.pom")
            if pom is None:
                break
            names = [_short(n.text) for n in pom.findall("{*}licenses/{*}license/{*}name")]
            facts = {"licence": " / ".join(n for n in names if n) or None, "summary": facts.get("summary") or _pom_text(pom, "description"),
                     "deprecated": facts.get("deprecated") or _moved(pom)}
            above = [_short(pom.findtext(f"{{*}}parent/{{*}}{part}")) or "" for part in ("groupId", "artifactId", "version")]
            if facts["licence"] or not all(re.fullmatch(r"\w[\w.+-]*", part) for part in above):
                break
            group, artifact, version = above
        return facts

    def _maven_file(self, group: str, artifact: str, file: str) -> Optional[ElementTree.Element]:
        path = f"{group.replace('.', '/')}/{artifact}/{file}"
        for site in (GOOGLE_MAVEN, MAVEN_CENTRAL) if (group + ".").startswith(GOOGLE_GROUPS) else (MAVEN_CENTRAL,):
            found = self.request("GET", f"{site}/{path}", read=_xml)
            if found is not None:
                return found
        return None

    def _from_nuget(self, name: str, version: Optional[str]) -> dict[str, Any]:
        answer = self.request("GET", f"{NUGET}{quote(name.lower(), safe='')}/index.json")
        pages = [p for p in (answer.get("items") if isinstance(answer, dict) else None) or [] if isinstance(p, dict)]
        wanted = parse("nuget", version)
        if version:
            limits = [(p, parse("nuget", str(p.get("lower"))), parse("nuget", str(p.get("upper")))) for p in pages]
            pages = [p for p, low, high in limits if None not in (wanted, low, high) and low <= wanted <= high]
        newest: Optional[tuple[Any, dict[str, Any]]] = None
        for page in pages[:-6:-1]:  # newest first. Five pages hold the last few hundred versions
            entries = page.get("items")
            if entries is None and str(page.get("@id")).startswith(NUGET):  # large packages have their versions in files of their own
                entries = (self.request("GET", str(page["@id"])) or {}).get("items")
            found = [(v, e) for item in entries or [] if isinstance(e := item.get("catalogEntry"), dict) and (v := parse("nuget", e.get("version"))) is not None]
            if version:
                exact = next((e for v, e in found if v == wanted), None)
                return _nuget_facts(exact) if exact else {}
            listed = [(v, e) for v, e in found if e.get("listed") is not False]
            finished = [f for f in listed if not f[0].pre]
            newest = newest or max(listed, key=lambda f: f[0], default=None)
            if finished:
                newest = max(finished, key=lambda f: f[0])
                break
        return _nuget_facts(newest[1]) if newest else {}

    def _from_go(self, name: str, version: Optional[str]) -> dict[str, Any]:
        if version:
            return self._from_deps_dev("go", name, version)
        answer = self.request("GET", f"https://proxy.golang.org/{re.sub('[A-Z]', lambda m: '!' + m[0].lower(), name)}/@latest")
        return {"version": _short(answer.get("Version"), 100)} if isinstance(answer, dict) else {}

    def _from_crates(self, name: str, version: Optional[str]) -> dict[str, Any]:
        if version:
            return self._from_deps_dev("cargo", name, version)
        low = name.lower()
        place = f"{len(low)}/{low}" if len(low) < 3 else f"3/{low[0]}/{low}" if len(low) == 3 else f"{low[:2]}/{low[2:4]}/{low}"
        rows = self.request("GET", f"https://index.crates.io/{place}", read=_json_lines) or []
        versions = [(v, str(r["vers"])) for r in rows if not r.get("yanked") and (v := parse("cargo", str(r.get("vers")))) is not None]
        finished = [v for v in versions if not v[0].pre] or versions
        return {"version": max(finished)[1] if finished else None, "retracted": [str(r.get("vers")) for r in rows if r.get("yanked")]} if rows else {}

    def _from_packagist(self, name: str, version: Optional[str]) -> dict[str, Any]:
        answer = self.request("GET", f"https://repo.packagist.org/p2/{quote(name.lower())}.json")
        rows = ((answer.get("packages") if isinstance(answer, dict) else None) or {}).get(name.lower()) or []
        entries, current = [], {}
        for row in rows:  # each one only says what differs from the one before
            current = {k: v for k, v in {**current, **row}.items() if v != "__unset"}
            if (parsed := parse("composer", str(current.get("version")))) is not None:
                entries.append((parsed, current))
        if version:
            wanted = parse("composer", version)
            entries = [e for e in entries if e[0] == wanted]
        finished = [e for e in entries if e[0].stable] or entries
        if not finished:
            return {}
        entry = max(finished, key=lambda e: e[0])[1]
        licences, gone = [str(n) for n in entry.get("license") or [] if n], entry.get("abandoned")
        return {"version": entry["version"], "summary": _short(entry.get("description")), "licence": _short(" OR ".join(licences)),
                "deprecated": _short(f"Abandoned by its authors{f'. Use {gone} instead' if isinstance(gone, str) else ''}") if gone else None}

    def _from_rubygems(self, name: str, version: Optional[str]) -> dict[str, Any]:
        if version:
            return self._from_deps_dev("gem", name, version)
        with self._gems:
            now = time.monotonic()
            wait, self._next_gem = max(0.0, self._next_gem - now), max(now, self._next_gem) + GEM_PAUSE * min(1, self.retry_wait)
        time.sleep(wait)
        answer = self.request("GET", f"https://rubygems.org/api/v1/gems/{quote(name, safe='')}.json")
        return {"version": _short(answer.get("version"), 100), "summary": _short(answer.get("info"))} if isinstance(answer, dict) else {}

    def _from_hex(self, name: str, _: Optional[str]) -> dict[str, Any]:
        with self._hex:  # waiting inside the lock keeps the others waiting too
            if len(self._asked_hex) == HEX_A_MINUTE:
                time.sleep(max(0.0, self._asked_hex[0] + 60 - time.monotonic()) * min(1, self.retry_wait))
            self._asked_hex.append(time.monotonic())
        answer = self.request("GET", f"https://hex.pm/api/packages/{quote(name, safe='')}")
        if not isinstance(answer, dict):
            return {}
        about, retired = answer.get("meta") or {}, answer.get("retirements") or {}
        return {"version": _short(answer.get("latest_stable_version") or answer.get("latest_version"), 100), "summary": _short(about.get("description")),
                "licence": _short(" / ".join(str(n) for n in about.get("licenses") or [] if n)),
                "retired": {v: _short(f"Withdrawn by its authors{': ' + str(r['message']) if isinstance(r, dict) and r.get('message') else ''}") for v, r in retired.items()}}

    def _from_github(self, name: str, _: Optional[str]) -> dict[str, Any]:
        """The versions of a Swift package are the tags of its repository. This is the question Git itself asks."""
        tags = self.request("GET", f"https://{name.removeprefix('www.')}.git/info/refs?service=git-upload-pack", read=_tags, missing=(401, 403, 404, 410), follow_redirects=True)  # to its new name
        versions = [(v, tag) for tag in tags or [] if (v := parse("swift", tag)) is not None]
        finished = [v for v in versions if not v[0].pre] or versions
        return {"version": max(finished)[1].removeprefix("v")} if finished else {}

    def _from_conan(self, name: str, _: Optional[str]) -> dict[str, Any]:
        answer = self.request("GET", f"https://center2.conan.io/v2/conans/search?q={quote(name, safe='')}/*")
        found = [str(r).partition("@")[0].partition("/") for r in (answer.get("results") if isinstance(answer, dict) else None) or []]
        versions = [(v, text) for one, _, text in found if one == name and (v := parse("conan", text)) is not None]
        return {"version": max(versions, key=lambda v: v[0])[1]} if versions else {}

    def _from_deps_dev(self, ecosystem: str, name: str, version: str) -> dict[str, Any]:
        """For registries that do not state the licence themselves, or only through an address with a low limit."""
        answer = self.request("GET", f"https://api.deps.dev/v3/systems/{DEPS_DEV[ecosystem]}/packages/{quote(name, safe='')}/versions/{quote(version, safe='')}")
        if not isinstance(answer, dict):
            return {}
        names = [str(n) for n in answer.get("licenses") or [] if n]
        reason = _short(answer.get("deprecatedReason"))
        return {"licence": _short(" / ".join(names)), "deprecated": (reason or "Deprecated by its authors") if answer.get("isDeprecated") else None}

    def _each(self, title: str, wanted: list[Any], action: Callable[[Any], Any], progress: Progress) -> Iterable[tuple[Any, Any]]:
        progress(title, 0, len(wanted))
        with ThreadPoolExecutor(WORKERS) as pool:
            for done, (item, answer) in enumerate(zip(wanted, pool.map(action, wanted)), 1):
                progress(title, done, len(wanted))
                yield item, answer


# -- reading the answers ------------------------------------------------------

def _short(value: Any, length: int = 300) -> Optional[str]:
    return " ".join(value.split())[:length] or None if isinstance(value, str) else None


def _from_pypi(answer: dict[str, Any]) -> dict[str, Any]:
    info = answer.get("info") or {}
    names = [c.rpartition(" :: ")[2] for c in info.get("classifiers") or [] if c.startswith("License :: ")]
    names = [n for n in names if n != "OSI Approved"]
    text = info.get("license") or ""
    licence = info.get("license_expression") or " / ".join(names) or (text if len(text) <= 60 and "\n" not in text else None)
    withdrawn = f"Withdrawn by its authors{': ' + info['yanked_reason'] if info.get('yanked_reason') else ''}" if info.get("yanked") else None
    return {"version": info.get("version"), "licence": _short(licence), "summary": _short(info.get("summary")),
            "deprecated": _short(withdrawn)}


def _from_npm(answer: dict[str, Any]) -> dict[str, Any]:
    licence = answer.get("license")
    if isinstance(licence, dict):
        licence = licence.get("type")
    return {"version": answer.get("version"), "licence": _short(licence), "summary": _short(answer.get("description")),
            "deprecated": _short(answer.get("deprecated"))}


def _pub_licence(answer: Any) -> Optional[str]:
    tags = [t[8:] for t in (answer.get("tags") if isinstance(answer, dict) else None) or [] if isinstance(t, str) and t.startswith("license:")]
    names = []
    for tag in tags:
        if tag not in ("fsf-libre", "osi-approved", "unknown"):
            try:
                names.append(str(canonicalize_license_expression(tag)))
            except InvalidLicenseExpression:
                names.append(tag)
    return _short(" / ".join(names))


def _nuget_facts(entry: dict[str, Any]) -> dict[str, Any]:
    address, gone = str(entry.get("licenseUrl") or ""), entry.get("deprecation")
    licence = entry.get("licenseExpression") or (unquote(address.removeprefix("https://licenses.nuget.org/")) if address.startswith("https://licenses.nuget.org/") else None)
    deprecated = "Hidden by its authors" if entry.get("listed") is False else None
    if isinstance(gone, dict):
        other = (gone.get("alternatePackage") or {}).get("id")
        deprecated = gone.get("message") or f"Deprecated by its authors{f'. Use {other} instead' if other else ''}"
    return {"version": _short(entry.get("version"), 100), "licence": _short(licence), "summary": _short(entry.get("description")), "deprecated": _short(deprecated)}


def _tags(response: httpx.Response) -> list[str]:
    return re.findall(r"(?m) refs/tags/([\w.+-]{1,100})$", response.text, re.A)


def _json_lines(response: httpx.Response) -> list[dict[str, Any]]:
    return [row for line in response.text.splitlines() if line.strip() and isinstance(row := json.loads(line), dict)]


def _xml(response: httpx.Response) -> ElementTree.Element:
    return safe_xml(response.content)


def _pom_text(pom: ElementTree.Element, name: str) -> Optional[str]:
    text = _short(pom.findtext(f"{{*}}{name}"))
    return text if text and "${" not in text else None


def _moved(pom: ElementTree.Element) -> Optional[str]:
    place = pom.find("{*}distributionManagement/{*}relocation")
    if place is None:
        return None
    parts = [_short(place.findtext(f"{{*}}{part}")) or _short(pom.findtext(f"{{*}}{part}")) or "?" for part in ("groupId", "artifactId")]
    return _short(f"Moved to {':'.join(parts)}")


def _maven_versions(metadata: Optional[ElementTree.Element]) -> dict[str, Any]:
    """The newest finished version: the file's own "release" is often an alpha."""
    if metadata is None:
        return {}
    texts = [t for v in metadata.findall("{*}versioning/{*}versions/{*}version") if (t := _short(v.text, 100))]
    versions = [(parsed, text) for text in texts if (parsed := parse("maven", text)) is not None]
    if not versions:
        return {"version": _short(metadata.findtext("{*}versioning/{*}release"), 100)}
    finished = [v for v in versions if v[0].stable] or versions
    release = parse("maven", _short(metadata.findtext("{*}versioning/{*}release"), 100))
    if release is not None and release.release[:1] < (1900,):  # some old packages were once numbered by date
        finished = [v for v in finished if v[0].release[:1] < (1900,)] or finished
    kinds = {kind: max(v)[1] for kind in ("jre", "android") if (v := [f for f in finished if f[1].endswith(f"-{kind}")])}
    return {"version": max(finished)[1], "kinds": kinds}


def _same_kind(latest: dict[str, Any], version: Optional[str]) -> Optional[str]:
    """Some packages come as 1.0-jre and 1.0-android; one is not an update for the other."""
    return (latest.get("kinds") or {}).get((version or "").rpartition("-")[2], latest.get("version"))


def _findings(component: Component, advisories: list[tuple[str, Optional[dict[str, Any]]]]) -> list[Finding]:
    """One finding per real issue: the same one is often published as GHSA, CVE and PYSEC."""
    groups: list[tuple[set[str], list[tuple[str, dict[str, Any]]]]] = []
    for advisory, data in advisories:
        data = data or {}
        if data.get("withdrawn"):
            continue
        ids = {advisory, *(data.get("aliases") or [])}
        members = [(advisory, data)]
        rest = []
        for other_ids, other_members in groups:
            if ids & other_ids:
                ids |= other_ids
                members = other_members + members
            else:
                rest.append((other_ids, other_members))
        groups = [*rest, (ids, members)]
    return sorted((_finding(component, ids, members) for ids, members in groups),
                  key=lambda f: (SEVERITIES.index(f.severity), f.advisory))


def _finding(component: Component, ids: set[str], members: list[tuple[str, dict[str, Any]]]) -> Finding:
    prefixes = ("MAL-", "GHSA-", "CVE-", "PYSEC-")
    members.sort(key=lambda m: next((i for i, p in enumerate(prefixes) if m[0].startswith(p)), 9))
    confirmed, fixed, ranges = False, None, ""
    records: list[list[dict[str, Any]]] = []
    for _, data in members:
        records.append([])
        for affected in data.get("affected") or []:
            package = affected.get("package") or {}
            name = str(package.get("name", ""))
            same = (canonicalize_name(name) == component.name if component.ecosystem == "python" else
                    name.lower() == component.name.lower() if component.ecosystem in ("nuget", "composer", "swift") else name == component.name)
            if not same or package.get("ecosystem") != OSV_NAMES[component.ecosystem]:
                continue
            records[-1].append(affected)
            inside, fix, text = check_ranges(component.ecosystem, component.version or "", affected)
            if inside:
                confirmed, fixed, ranges = True, fixed or fix, ranges if confirmed and ranges else text
            else:
                ranges = ranges or text
    # One record may state the fix while another, about the same issue, does not mention it.
    with_fix = [r for r in records if any("fixed" in e for a in r for one in a.get("ranges") or [] for e in one.get("events") or [])]
    published = [affected for record in with_fix or records for affected in record]
    severity, score = "unknown", None
    for _, data in members:
        label, number = _severity(data)
        score = score if score is not None else number
        severity = min(severity, label, key=SEVERITIES.index)
    malicious = any(advisory.startswith("MAL-") for advisory, _ in members)
    first = members[0]
    summary = next((s for _, d in members if (s := _short(d.get("summary")))), None) or next(
        (s for _, d in members if (s := _short(d.get("details"), 160))), "Details could not be read")
    return Finding(component.key, first[0], sorted(ids - {first[0]}), "critical" if malicious else severity, score, summary, ranges,
                   fixed, confirmed, str(first[1].get("published") or "")[:10], malicious, ranges=published)


def _severity(data: dict[str, Any]) -> tuple[str, Optional[float]]:
    scores = [cvss3(str(s.get("score"))) for s in data.get("severity") or [] if str(s.get("type")) == "CVSS_V3"]
    score = next((s for s in scores if s is not None), None)
    label = str((data.get("database_specific") or {}).get("severity") or "").lower()
    label = {"moderate": "medium"}.get(label, label)
    if label not in SEVERITIES[:4]:
        label = "unknown" if not score else "critical" if score >= 9 else "high" if score >= 7 else "medium" if score >= 4 else "low"
    return label, score


def cvss3(vector: str) -> Optional[float]:
    """The CVSS 3.x base score of a vector, by the published formula."""
    m = dict(part.split(":", 1) for part in vector.split("/") if ":" in part)
    try:
        changed = m["S"] == "C"
        weight = {"H": 0.56, "L": 0.22, "N": 0.0}
        base = 1 - (1 - weight[m["C"]]) * (1 - weight[m["I"]]) * (1 - weight[m["A"]])
        impact = 7.52 * (base - 0.029) - 3.25 * (base - 0.02) ** 15 if changed else 6.42 * base
        privileges = {"N": 0.85, "L": 0.68 if changed else 0.62, "H": 0.5 if changed else 0.27}[m["PR"]]
        ease = (8.22 * {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}[m["AV"]] * {"L": 0.77, "H": 0.44}[m["AC"]]
                * privileges * {"N": 0.85, "R": 0.62}[m["UI"]])
    except KeyError:
        return None
    if impact <= 0:
        return 0.0
    total = min((1.08 if changed else 1) * (impact + ease), 10)
    return math.ceil(round(total * 100000) / 10000) / 10  # "round up", without floating point surprises


def recommended(ecosystem: str, findings: Iterable[Finding]) -> tuple[Optional[str], int]:
    """The lowest version that fixes every confirmed issue that has a fix, and how many issues it leaves."""
    confirmed = [f for f in findings if f.confirmed]
    fixable = [f for f in confirmed if f.fixed]
    if not fixable:
        return None, len(confirmed)
    current = parse(ecosystem, fixable[0].component[2])
    texts = {str(event["fixed"]) for f in fixable for affected in f.ranges for one in affected.get("ranges") or []
             if one.get("type") in ("ECOSYSTEM", "SEMVER") for event in one.get("events") or [] if "fixed" in event}
    candidates = sorted((v, text) for text in texts if (v := parse(ecosystem, text)) is not None and v > current)

    def left(version: str) -> int:
        return sum(any(check_ranges(ecosystem, version, affected)[0] for affected in f.ranges) for f in fixable)

    best = min(candidates, key=lambda c: (left(c[1]), c[0]))[1]
    return best, len(confirmed) - len(fixable) + left(best)
