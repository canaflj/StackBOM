"""Online checks, against a pretend internet that records everything it is sent."""
import json
from datetime import date

import httpx
import pytest

from stackbom.lookups import Lookups, cvss3
from stackbom.models import Component, Result, Source
from stackbom.store import Store
from stackbom.support import judge


class Internet:
    def __init__(self):
        self.sent = []
        self.matches = {}     # (name, version) -> advisory ids
        self.advisories = {}
        self.packages = {}    # url path -> answer
        self.products = {"pkg:pypi/django": "django", "pkg:docker/library/python": "python", "pkg:github/x/y": "y"}
        self.broken = set()   # hosts that fail

    def __call__(self, request):
        self.sent.append((request.url.host, request.url.raw_path.decode(), request.content.decode(), dict(request.headers)))
        if request.url.host in self.broken:
            return httpx.Response(503)
        if request.url.path == "/v1/querybatch":
            queries = json.loads(request.content)["queries"]
            return httpx.Response(200, json={"results": [self._match(q) for q in queries]})
        if request.url.host == "api.osv.dev":
            found = self.advisories.get(request.url.path.rpartition("/")[2])
        elif request.url.path == "/api/v1/identifiers/purl":
            return httpx.Response(200, json={"result": [{"identifier": i, "product": {"name": p}} for i, p in self.products.items()]})
        else:
            found = self.packages.get(request.url.raw_path.decode())
        return httpx.Response(200, json=found) if found else httpx.Response(404)

    def _match(self, query):
        ids = self.matches.get((query["package"]["name"], query["version"]), [])
        page = int(query.get("page_token") or 0)
        answer = {"vulns": [{"id": i, "modified": "1"} for i in ids[page:page + 2]]} if ids else {}
        return {**answer, "next_page_token": str(page + 2)} if len(ids) > page + 2 else answer


@pytest.fixture
def net():
    return Internet()


@pytest.fixture
def check(net, tmp_path):
    store = Store(tmp_path / "data")

    def run(*components, exclude=(), sites=None):
        result = Result()
        for c in components:
            c.sources.add(Source("C:/secret-folder/file"))
            result.add(c)
        lookups = Lookups(store, httpx.Client(transport=httpx.MockTransport(net)), retry_wait=0)
        return {key[1]: fact for key, fact in lookups.run(result, exclude, sites=sites).items()} | {"warnings": sorted(w.message for w in result.warnings)}
    return run


def web(version="1.0.0", **more):
    return Component("npm", "web", version, **more)


def issue(name, fixed, ecosystem="npm", introduced="0", severity="HIGH", **more):
    events = [{"introduced": introduced}] + ([{"fixed": fixed}] if fixed else [])
    return {"id": name, "summary": f"About {name}", "database_specific": {"severity": severity},
            "affected": [{"package": {"ecosystem": ecosystem, "name": "web"}, "ranges": [{"type": "SEMVER", "events": events}]}], **more}


def test_clear_only_after_a_real_answer(net, check):
    assert check(web())["web"].status == "clear"
    net.broken.add("api.osv.dev")
    fact = check(web())["web"]
    assert (fact.status, fact.reason) == ("unchecked", "The vulnerability check failed")


@pytest.mark.parametrize("answer", [{}, {"results": []}, {"results": "x"}, []])
def test_strange_answers_are_not_read_as_clear(check, net, answer):
    net._match = None
    original = Internet.__call__
    def odd(request):
        return httpx.Response(200, json=answer) if request.url.path == "/v1/querybatch" else original(net, request)
    store_check = Lookups(type("NoCache", (), {"cached": lambda *_: None, "remember": lambda *_: None})(),
                          httpx.Client(transport=httpx.MockTransport(odd)), retry_wait=0)
    result = Result()
    result.add(web())
    (fact,) = store_check.run(result).values()
    assert fact.status == "unchecked"


def test_nothing_private_is_ever_sent(net, check):
    facts = check(web(), Component("npm", "@corp/hidden", "1.0.0", origin="private"), Component("python", "from-git", "1.0", origin="git"),
                  Component("python", "local-thing", "1.0", origin="path"), Component("npm", "acme-billing", "1.0.0"),
                  Component("npm", "no-version", None, specs={"^1"}), exclude=["ACME-*"])
    everything = repr(net.sent)
    for secret in ("hidden", "from-git", "local-thing", "acme", "secret-folder"):
        assert secret not in everything
    assert {name: f.reason for name, f in facts.items() if name != "warnings" and f.status == "unchecked"} == {
        "@corp/hidden": "Private source", "from-git": "Comes from Git", "local-thing": "Local file",
        "acme-billing": "Excluded in settings", "no-version": "No exact version"}


def test_same_issue_under_several_names_is_one(net, check):
    net.matches["web", "1.0.0"] = ["PYSEC-1", "GHSA-a", "CVE-1", "GHSA-b"]
    net.advisories = {"PYSEC-1": issue("PYSEC-1", None, severity="", aliases=["CVE-1"]), "CVE-1": issue("CVE-1", "1.1.0", severity="LOW"),
                      "GHSA-a": issue("GHSA-a", "1.1.0", aliases=["CVE-1"]), "GHSA-b": issue("GHSA-b", "1.2.0", severity="CRITICAL")}
    fact = check(web())["web"]
    assert [(f.advisory, f.aliases, f.severity, f.fixed) for f in fact.findings] == [
        ("GHSA-b", [], "critical", "1.2.0"), ("GHSA-a", ["CVE-1", "PYSEC-1"], "high", "1.1.0")]
    assert (fact.status, fact.fix, fact.unfixed) == ("affected", "1.2.0", 0)


def test_suggested_version_really_is_outside_every_range(net, check):
    # 1.5.0 is the highest "first fix", but the second issue came back in 1.4.0 and was fixed again in 1.6.0.
    net.matches["web", "1.0.0"] = ["A", "B"]
    second = issue("B", "1.2.0")
    second["affected"][0]["ranges"][0]["events"] += [{"introduced": "1.4.0"}, {"fixed": "1.6.0"}]
    net.advisories = {"A": issue("A", "1.5.0"), "B": second}
    assert check(web())["web"].fix == "1.6.0"


def test_suggested_version_with_its_own_issues_is_reported(net, check):
    net.matches = {("web", "1.0.0"): ["A"], ("web", "1.1.0"): ["NEW"]}
    net.advisories = {"A": issue("A", "1.1.0")}
    fact = check(web())["web"]
    assert (fact.fix, fact.fix_issues) == ("1.1.0", 1)


def test_issue_without_a_fix(net, check):
    net.matches["web", "1.0.0"] = ["A", "B"]
    net.advisories = {"A": issue("A", None), "B": issue("B", "1.1.0")}
    fact = check(web())["web"]
    assert (fact.fix, fact.unfixed) == ("1.1.0", 1)


def test_outside_the_published_range_or_unreadable_needs_review(net, check):
    net.matches["web", "1.0.0"] = ["A", "GONE"]
    net.advisories = {"A": issue("A", "3.0.0", introduced="2.0.0")}
    fact = check(web())["web"]
    assert fact.status == "review" and len(fact.findings) == 2 and not any(f.confirmed for f in fact.findings)


def test_withdrawn_issues_are_left_out_and_malicious_ones_are_critical(net, check):
    net.matches["web", "1.0.0"] = ["A", "MAL-1"]
    net.advisories = {"A": issue("A", None, withdrawn="2020-01-01"), "MAL-1": issue("MAL-1", None, severity="")}
    (finding,) = check(web())["web"].findings
    assert finding.malicious and finding.severity == "critical"


def test_versions_licences_and_saved_answers(net, check):
    net.packages = {"/@s%2fweb/latest": {"version": "2.0.0", "license": "MIT"}, "/@s%2fweb/1.0.0": {"version": "1.0.0", "license": {"type": "ISC"}, "deprecated": "Use other"},
                    "/@s%2Fweb/latest": {"version": "2.0.0", "license": "MIT"}, "/@s%2Fweb/1.0.0": {"version": "1.0.0", "license": {"type": "ISC"}, "deprecated": "Use other"},
                    "/pypi/tool/json": {"info": {"version": "3.0"}}, "/pypi/tool/1.0/json": {"info": {"version": "1.0", "classifiers": ["License :: OSI Approved :: MIT License"], "yanked": True}}}
    components = lambda: (Component("npm", "@s/web", "1.0.0"), Component("python", "tool", "1.0"), Component("npm", "missing", "1.0.0"))
    facts = check(*components())
    assert (facts["@s/web"].latest, facts["@s/web"].licence, facts["@s/web"].deprecated) == ("2.0.0", "ISC", "Use other")
    assert (facts["tool"].latest, facts["tool"].licence, facts["tool"].deprecated) == ("3.0", "MIT License", "Withdrawn by its authors")
    assert facts["missing"].latest_reason == "Not in the public registry"
    before = len(net.sent)
    check(*components())
    assert [host for host, *_ in net.sent[before:]] == ["api.osv.dev"]  # vulnerabilities are always asked again


def test_failed_version_check_is_not_saved(net, check):
    net.broken.add("registry.npmjs.org")
    assert check(web())["web"].latest_reason == "The version check failed"
    net.broken.clear()
    net.packages["/web/latest"] = {"version": "1.0.0"}
    assert check(web())["web"].latest == "1.0.0"


def test_scores_match_published_examples():
    assert [cvss3(v) for v in ("CVSS:3.0/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:N/A:N", "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H",
                               "CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N", "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", "nonsense")] == [8.6, 9.8, 6.1, 0.0, None]


# -- which issues matter most, and until when versions are supported ------------

def test_attacked_issues_and_chance_of_attack(net, check):
    net.matches["web", "1.0.0"] = ["GHSA-a", "GHSA-b", "GHSA-c"]
    net.advisories = {"GHSA-a": issue("GHSA-a", "1.1.0", aliases=["CVE-2021-0001"]), "GHSA-b": issue("GHSA-b", "1.1.0", aliases=["CVE-2021-0002"]),
                      "GHSA-c": issue("GHSA-c", "1.1.0")}
    net.packages = {"/sites/default/files/feeds/known_exploited_vulnerabilities.json": {"vulnerabilities": [{"cveID": "CVE-2021-0001", "dateAdded": "2022-01-02"}, {"cveID": "CVE-1999-0001"}]},
                    "/data/v1/epss?cve=CVE-2021-0001%2CCVE-2021-0002&limit=50": {"data": [{"cve": "CVE-2021-0001", "epss": "0.97"}, {"cve": "CVE-2021-0002", "epss": "strange"}]}}
    found = {f.advisory: (f.exploited, f.epss) for f in check(web())["web"].findings}
    assert found == {"GHSA-a": ("2022-01-02", 0.97), "GHSA-b": ("", None), "GHSA-c": (None, None)}  # without a CVE number nothing is known
    assert "web" not in repr([s for s in net.sent if s[0] in ("www.cisa.gov", "api.first.org")])
    before = len(net.sent)
    check(web())
    assert not {s[0] for s in net.sent[before:]} & {"www.cisa.gov", "api.first.org"}  # kept for a day


def test_a_failed_ranking_is_reported_and_never_reads_as_not_attacked(net, check):
    net.matches["web", "1.0.0"] = ["CVE-2021-0001"]
    net.advisories = {"CVE-2021-0001": issue("CVE-2021-0001", "1.1.0")}
    net.broken |= {"www.cisa.gov", "api.first.org"}
    facts = check(web())
    (finding,) = facts["web"].findings
    assert (finding.exploited, finding.epss) == (None, None) and len(facts["warnings"]) == 2 and facts["web"].status == "affected"


def test_sites_the_user_did_not_agree_to_are_not_contacted(net, check):
    net.matches["web", "1.0.0"] = ["CVE-2021-0001"]
    net.advisories = {"CVE-2021-0001": issue("CVE-2021-0001", "1.1.0")}
    facts = check(web(), Component("python", "django", "3.2"), sites=["api.osv.dev"])
    assert not {s[0] for s in net.sent} & {"www.cisa.gov", "api.first.org", "endoflife.date"} and facts["warnings"] == []


def test_support_dates(net, check):
    def release(name, until, ended):
        return {"name": name, "eolFrom": until, "isEol": ended}
    net.packages = {"/api/v1/products/django": {"result": {"label": "Django", "releases": [release("4.2", "2020-04-01", True), release("5.2", "2999-04-01", False), release("6.0", None, False)]}},
                    "/api/v1/products/python": {"result": {"label": "Python", "releases": [release("3.1", "2012-04-09", True), release("3.12", "2999-10-31", False)]}}}
    def one(component):
        fact = check(component)[component.name]
        return fact.support, fact.support_until, fact.support_name
    assert one(Component("python", "django", "4.2.7")) == ("ended", "2020-04-01", "Django 4.2")
    assert one(Component("python", "django", "5.2")) == ("supported", "2999-04-01", "Django 5.2")
    assert one(Component("python", "django", "6.0.1")) == ("supported", None, "Django 6.0")
    assert one(Component("python", "django", "1.11")) == (None, None, None)  # the site does not list it, so nothing is claimed
    assert one(Component("docker", "python", "3.12-slim", origin="registry")) == ("supported", "2999-10-31", "Python 3.12")
    assert one(Component("docker", "python", "3")) == (None, None, None)  # could be any 3.x
    assert one(web()) == (None, None, None)
    assert {path for host, path, *_ in net.sent if host == "endoflife.date"} == {"/api/v1/identifiers/purl", "/api/v1/products/django", "/api/v1/products/python"}


def test_support_dates_of_private_packages_are_not_asked(net, check):
    check(Component("python", "django", "4.2", origin="private"), Component("docker", "python", "3.12", origin="private"), Component("npm", "acme", "1.0.0"))
    check(Component("python", "django", "4.2"), exclude=["django"])
    assert not [s for s in net.sent if "products" in s[1]]


def test_failed_support_dates_are_reported(net, check):
    facts = check(Component("python", "django", "4.2"))  # known product, but its page is missing
    assert facts["django"].support is None and facts["warnings"] == ["End-of-life dates could not be read for: django."]
    net.broken.add("endoflife.date")
    assert check(Component("docker", "python", "3.12"))["warnings"] == ["End-of-life dates could not be read for: python."]


def test_support_that_ends_soon():
    product = {"label": "X", "releases": [{"name": "1", "until": "2026-06-01", "ended": False}]}
    states = [judge("1.5", product, date.fromisoformat(day))[0] for day in ("2025-06-01", "2026-01-01", "2026-06-01")]
    assert states == ["supported", "soon", "ended"]
