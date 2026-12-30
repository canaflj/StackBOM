"""Looking across scans: what changed, where a package is used, licence rules and the page to share."""
import json
import re
import sqlite3
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from stackbom import cli, report
from stackbom.compare import compare
from stackbom.export import FORMATS
from stackbom.licences import broken_rule
from stackbom.lookups import Facts, Finding
from stackbom.models import Component, Result, Source
from stackbom.store import Store
from stackbom.web.server import create_app
from test_export import EVIL


def scan(*packages, online=True):
    """Each package: (name, version, status, [issue names], more)."""
    result, facts = Result(), {}
    for name, version, status, issues, *more in packages:
        key = result.add(Component("npm", name, version, True, "runtime", "high", sources={Source("package-lock.json")}, **(more[0] if more else {})))
        facts[key] = Facts(status, "" if status != "unchecked" else "Private source")
        for names in issues:
            first, *aliases = names.split()
            facts[key].findings.append(Finding(key, first, aliases, "high", 7.5, f"About {first}", "<9", "9.0.0", True, "2024-01-02", exploited="", epss=0.1))
    return report.build(result, facts, online, 1)


def compared(old, new):
    return compare({**old, "id": 1}, {**new, "id": 2})


def test_packages_that_changed():
    result = compared(scan(("a", "1.0.0", "clear", []), ("b", "1.0.0", "clear", []), ("c", "1.0.0", "clear", [], {"licence": "MIT"}), ("d", "1.0.0", "clear", [])),
                      scan(("a", "1.0.0", "clear", []), ("b", "2.0.0", "clear", []), ("b", "1.0.0", "clear", []), ("c", "1.0.1", "clear", [], {"licence": "BUSL-1.1"}), ("e", "1.0.0", "clear", [])))
    assert [e["name"] for e in result["added"]] == ["e"] and [e["name"] for e in result["removed"]] == ["d"] and result["same"] == 1
    assert [(e["name"], e["from"], e["to"], e["licence"]) for e in result["changed"]] == [
        ("b", ["1.0.0"], ["1.0.0", "2.0.0"], None), ("c", ["1.0.0"], ["1.0.1"], [["MIT"], ["BUSL-1.1"]])]


def test_issues_that_came_and_went():
    old = scan(("stays", "1", "affected", ["GHSA-1"]), ("updated", "1", "affected", ["GHSA-2"]), ("removed", "1", "affected", ["GHSA-3"]), ("quiet", "1", "affected", ["GHSA-4"]),
               ("corrected", "1", "affected", ["GHSA-5"]), ("fresh", "1", "clear", []), ("late", "1", "unchecked", []))
    new = scan(("stays", "1", "affected", ["CVE-1 GHSA-1"]), ("updated", "2", "clear", []), ("quiet", "1", "unchecked", []), ("corrected", "1", "clear", []),
               ("fresh", "1", "affected", ["GHSA-6"]), ("late", "1", "affected", ["GHSA-7"]), ("added", "1", "affected", ["GHSA-8"]))
    issues = compared(old, new)["issues"]
    assert {i["name"]: i["why"] for i in issues["gone"]} == {
        "updated": "Another version of the package is used now", "removed": "The package was removed", "corrected": "The issue was withdrawn or corrected"}
    assert [i["name"] for i in issues["unknown"]] == ["quiet"]  # no longer checked is not the same as fixed
    assert {i["name"]: i["why"] for i in issues["new"]} == {
        "fresh": "Published or changed since the earlier scan", "late": "This was not checked in the earlier scan", "added": "The package is new"}


def test_issues_are_not_compared_with_a_scan_that_did_not_check_them():
    checked, not_checked = scan(("a", "1", "affected", ["GHSA-1"])), scan(("a", "1", "unchecked", []), online=False)
    assert compared(checked, not_checked)["issues"] is None and compared(not_checked, checked)["issues"] is None


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "data")


@pytest.fixture
def client(store):
    app = create_app(store)
    return TestClient(app, base_url="http://127.0.0.1:8420", headers={"X-StackBOM-Token": app.state.token})


def test_comparing_in_the_dashboard(client, store, tmp_path):
    one, other = store.add_project(tmp_path / "one"), store.add_project(tmp_path / "other")
    first, second = store.save_scan(one, scan(("a", "1", "clear", []))), store.save_scan(one, scan(("a", "2", "clear", [])))
    foreign = store.save_scan(other, scan(("a", "3", "clear", [])))
    for path in (f"{first}/{second}", f"{second}/{first}"):  # the older one always comes first
        (change,) = client.get(f"/api/compare/{path}").json()["changed"]
        assert (change["from"], change["to"]) == (["1"], ["2"])
    assert client.get(f"/api/compare/{first}/{foreign}").status_code == 404 and client.get(f"/api/compare/{first}/99").status_code == 404


def test_search_looks_in_the_newest_scan_of_every_project(client, store, tmp_path, monkeypatch, capsys):
    one, two = store.add_project(tmp_path / "one"), store.add_project(tmp_path / "two")
    store.add_project(tmp_path / "three")
    store.save_scan(one, scan(("log4j", "1.0", "clear", [])))
    store.save_scan(one, scan(("log4j", "2.14.1", "affected", ["GHSA-x CVE-2021-44228"]), ("log4j-api", "2.14.1", "clear", [])))
    store.save_scan(two, scan(("log4j", "2.17.0", "clear", []), ("50%_off", "1.0", "clear", [])))

    def find(text):
        return [(r["project"], r["name"], r["version"]) for r in client.get("/api/search", params={"q": text}).json()["rows"]]
    assert find("log4j") == [("one", "log4j", "2.14.1"), ("two", "log4j", "2.17.0"), ("one", "log4j-api", "2.14.1")]
    assert find("LOG4J 2.17") == [("two", "log4j", "2.17.0")] and find("cve-2021-44228") == [("one", "log4j", "2.14.1")]
    assert find("%") == [("two", "50%_off", "1.0")] and find("") == find("   ") == find("nothing-like-it") == []
    assert client.get("/api/search", params={"q": "log4j"}).json()["not_scanned"] == ["three"]
    monkeypatch.setenv("STACKBOM_DATA", str(store.folder))
    assert cli.main(["find", "log4j", "2.14"]) == 0
    printed = capsys.readouterr().out
    assert "one: log4j 2.14.1 (direct, vulnerable)" in printed and "2 found" in printed and "Not scanned yet: three" in printed


def test_a_database_from_an_earlier_version_still_works(tmp_path):
    store = Store(tmp_path / "data")
    with sqlite3.connect(store.path) as db:
        for table, columns in (("components", ("support", "support_until", "support_name")), ("findings", ("exploited", "epss"))):
            for column in columns:
                db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        db.execute("INSERT INTO projects VALUES(1, 'old', 'x', '')")
        db.execute("INSERT INTO scans VALUES(1, 1, '2024-01-01T00:00:00+00:00', 1, '0.4.0', 1, ?)", (json.dumps({"components": 1, "direct": 1, "warnings": 0, "outdated": 0, "no_licence": 1, "affected": 1, "review": 0, "clear": 0, "unchecked": 0, "high": 1}),))
        db.execute("INSERT INTO components(id, scan_id, ecosystem, name, version, direct, scope, confidence, origin, licence_kind, status, reason, specs) VALUES(1, 1, 'npm', 'a', '1', 1, 'runtime', 'high', 'registry', 'unknown', 'affected', '', '')")
        db.execute("INSERT INTO findings VALUES(1, 1, 'GHSA-1', '[]', 'high', 7.5, 's', '<2', '2', 1, '', 0)")
    db.close()
    store = Store(tmp_path / "data")
    old = store.scan(1)
    assert old["findings"][0]["exploited"] is None and old["components"][0]["support"] is None
    new = store.scan(store.save_scan(1, scan(("a", "2", "clear", []))))
    assert compare(old, new)["issues"]["gone"][0]["name"] == "a"
    for kind in FORMATS.values():
        assert kind.write("old", old)


# -- licence rules ----------------------------------------------------------------

@pytest.mark.parametrize("licence,deny,broken", [
    ("GPL-3.0-only", ["strong copyleft"], True), ("AGPL-3.0-only", ["agpl-*"], True), ("GPL-3.0-only", ["AGPL-*"], False), ("LGPL-2.1-only", ["Strong-Copyleft"], False),
    ("MIT OR GPL-3.0-only", ["strong copyleft"], False), ("MIT AND GPL-3.0-only", ["strong copyleft"], True), ("(MIT OR Apache-2.0) AND GPL-2.0-only", ["strong copyleft"], True),
    ("MIT AND (GPL-2.0-only OR LGPL-2.1-only)", ["strong copyleft"], False), ("MIT AND (GPL-2.0-only OR LGPL-2.1-only)", ["strong copyleft", "weak copyleft"], True),
    ("GNU General Public License v3 or later (GPLv3+)", ["strong copyleft"], True), (None, ["unknown"], True), (None, ["strong copyleft", "*"], False),
    ("Custom terms", ["other"], True), ("MIT", [], False), ("BSD License / Custom", ["other"], True), ("MIT) OR (GPL-3.0-only AND", ["strong copyleft"], True)])
def test_licence_rules(licence, deny, broken):
    assert bool(broken_rule(licence, deny)) == broken


def test_licence_rules_apply_to_scans_that_were_already_made(client, store, tmp_path):
    number = store.save_scan(store.add_project(tmp_path), scan(("a", "1", "clear", [], {"licence": "GPL-3.0-only"}), ("b", "1", "clear", [], {"licence": "GPL-3.0-only"}), ("c", "1", "clear", [])))

    def denied():
        return {c["name"]: c["licence_rule"] for c in client.get(f"/api/scans/{number}").json()["components"] if c["licence_rule"]}
    assert denied() == {}
    client.put("/api/settings", json={"licence_deny": ["strong copyleft"], "licence_allow": ["B"]})
    assert denied() == {"a": "strong copyleft"}
    assert b"Licences that are not allowed (1)" in client.get(f"/api/scans/{number}/export/webpage").content


def test_licence_rules_on_the_command_line(tmp_path, capsys):
    (tmp_path / "package-lock.json").write_text('{"lockfileVersion": 3, "packages": {"": {"dependencies": {"a": "1.0.0"}}, "node_modules/a": {"version": "1.0.0", "license": "GPL-3.0-only"}}}')
    assert cli.main(["scan", str(tmp_path), "--deny-licence", "strong copyleft"]) == 1
    assert "a 1.0.0: GPL-3.0-only (rule: strong copyleft)" in capsys.readouterr().out
    assert cli.main(["scan", str(tmp_path), "--deny-licence", "AGPL*"]) == 0


# -- the page to share --------------------------------------------------------------

class Page(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.tags, self.attributes, self.text = [], [], ""
        self.feed(content.decode("utf-8"))

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attributes += attrs

    def handle_data(self, data):
        self.text += data


HOSTILE = ["<script>alert(1)</script>", "\"><img src=x onerror=alert(1)>", "' onmouseover='x", "</style><script>", "javascript:alert(1)", "&lt;b&gt;", *EVIL]


def test_nothing_in_a_project_becomes_part_of_the_page():
    result, facts = Result(), {}
    for text in HOSTILE:
        key = result.add(Component("npm", text, text, True, licence=text, specs={text}, sources={Source(text)}))
        facts[key] = Facts("affected", text, text, summary=text, deprecated=text, support="ended", support_until=text, support_name=text, fix=text,
                           findings=[Finding(key, text, [text], "high", 7.5, text, text, text, True, text, exploited=text, epss=0.5)])
        result.warn(text, text)
    data = report.build(result, facts, True, 1)
    report.apply_licence_rules(data, ["*"], [])
    page = Page(FORMATS["webpage"].write(HOSTILE[0], data))
    assert not {"script", "img", "iframe", "object", "form", "base", "link"} & set(page.tags) and page.tags.count("style") == 1
    assert not [name for name, _ in page.attributes if name.startswith("on") or name == "style"]
    assert all(value.startswith("https://osv.dev/vulnerability/") for name, value in page.attributes if name in ("href", "src"))
    assert "<script>alert(1)</script>" in page.text and "\x1b" not in page.text
    assert "default-src 'none'" in dict(page.attributes)["content"] or any("default-src 'none'" in (v or "") for _, v in page.attributes)


def test_the_page_says_what_was_not_checked():
    offline = Page(FORMATS["webpage"].write("p", scan(("a", "1", "unchecked", []), online=False))).text
    assert "were not checked" in offline and "No known issues" not in offline
    some = Page(FORMATS["webpage"].write("p", scan(("a", "1", "unchecked", []), ("b", "1", "clear", [])))).text
    assert "1 of 2 packages could not be checked" in some and "Private source" in some and "No known issues in the 1 packages" in some


def test_attacked_issues_come_first():
    data = scan(("mild", "1", "affected", ["GHSA-1"]), ("worst", "1", "affected", ["GHSA-2"]), ("attacked", "1", "affected", ["GHSA-3"]))
    by_name = {f["advisory"]: f for f in data["findings"]}
    by_name["GHSA-2"]["severity"], by_name["GHSA-3"]["severity"], by_name["GHSA-3"]["exploited"] = "critical", "low", "2024-01-01"
    assert [c["name"] for c, _ in report.fix_first(data)] == ["attacked", "worst", "mild"]
    text = Page(FORMATS["webpage"].write("p", data)).text
    assert re.search(r"Fix first.*attacked.*Exploited now \(listed 2024-01-01\).*worst.*mild", text, re.S)
