"""Exported files: correct, honest about what was not checked, and safe to open."""
import csv
import io
import json

import httpx
import openpyxl
import pytest
from cyclonedx.schema import SchemaVersion
from cyclonedx.validation.json import JsonStrictValidator
from fastapi.testclient import TestClient

from stackbom import cli, report
from stackbom.export import FORMATS, file_name
from stackbom.lookups import Facts, Finding, Lookups
from stackbom.models import Component, Result, ScanInput, Source
from stackbom.scanner import scan as scan_folder
from stackbom.store import Store
from stackbom.web.server import create_app
from test_safety import write
from test_samples import SAMPLES

EVIL = ["=HYPERLINK(\"http://evil.example\",\"x\")", "+1+1", "-2+3", "@SUM(1+1)", "\t=1+1", " =1+1", "#N/A", "a\x00\x1b[2Jb", "half\ud800", "\ufffe", "x" * 40000]


def valid(content):
    problem = JsonStrictValidator(SchemaVersion.V1_6).validate_str(content.decode("utf-8"))
    assert problem is None, problem
    return json.loads(content)


def sheets(content):
    book = openpyxl.load_workbook(io.BytesIO(content))
    return {page.title: [list(row) for row in page.iter_rows(values_only=True)] for page in book}, book


@pytest.fixture
def example():
    """app asks for web and tool; web needs @scope/part; one package is private; one check found issues."""
    result = Result()
    lock = Source("package-lock.json", 3)
    web = result.add(Component("npm", "web", "1.0.0", True, "runtime", "high", "MIT", sources={lock}))
    part = result.add(Component("npm", "@scope/part", "2.0.0+build", False, "runtime", "high", "(MIT OR Apache-2.0)", sources={lock}))
    result.add(Component("python", "tool", None, True, "dev", "low", "BSD License / Other", specs={">=2"}, sources={Source("requirements.txt")}))
    result.add(Component("npm", "inside", "1.0.0", True, "unknown", "high", origin="private", sources={lock}))
    result.edges |= {(web, part), (part, part)}
    result.inputs |= {ScanInput("package-lock.json", "npm", "package-lock.json", True), ScanInput("requirements.txt", "python", "requirements.txt", False)}
    result.warn("setup.sh", "This script installs packages.")

    def finding(advisory, confirmed, **more):
        return Finding(web, advisory, ["CVE-2024-1", "PYSEC-1"], "high", 7.5, "About it", "<1.2.0", "1.2.0" if confirmed else None, confirmed, "2024-01-02", **more)
    facts = {web: Facts("affected", "", "3.0.0", "", findings=[finding("GHSA-1", True), finding("GHSA-2", False)], fix="1.2.0"), part: Facts("clear", "")}
    return report.build(result, facts, True, 1)


def test_cyclonedx_contents(example):
    bom = valid(FORMATS["cyclonedx"].write("my app", example))
    parts = {c["name"]: c for c in bom["components"]}
    assert {n: c.get("purl") for n, c in parts.items()} == {
        "web": "pkg:npm/web@1.0.0", "part": "pkg:npm/%40scope/part@2.0.0%2Bbuild", "tool": "pkg:pypi/tool", "inside": None}
    assert parts["part"]["group"] == "@scope" and "version" not in parts["tool"]
    assert {n: c.get("scope") for n, c in parts.items()} == {"web": "required", "part": "required", "tool": "excluded", "inside": None}
    assert parts["part"]["licenses"] == [{"expression": "(MIT OR Apache-2.0)"}]
    assert "license" in parts["tool"]["licenses"][0] and "licenses" not in parts["inside"]
    assert parts["web"]["evidence"]["occurrences"] == [{"location": "package-lock.json", "line": 3}]
    links = {d["ref"]: d["dependsOn"] for d in bom["dependencies"]}
    assert links["project"] == sorted(["pkg:npm/web@1.0.0", "pkg:pypi/tool", parts["inside"]["bom-ref"]])
    assert links["pkg:npm/web@1.0.0"] == ["pkg:npm/%40scope/part@2.0.0%2Bbuild"] and links["pkg:npm/%40scope/part@2.0.0%2Bbuild"] == []
    assert "pkg:pypi/tool" not in links  # not known, which is different from "needs nothing"
    sure, unsure = bom["vulnerabilities"]
    assert "analysis" not in sure and unsure["analysis"]["state"] == "in_triage"
    assert sure["affects"][0] == {"ref": "pkg:npm/web@1.0.0", "versions": [{"version": "1.0.0", "status": "affected"}]}
    assert bom["compositions"][0]["aggregate"] == "incomplete"


def test_unchecked_is_never_shown_as_safe(tmp_path):
    write(tmp_path, {"requirements.txt": "web==1.0\n"})
    offline = report.build(scan_folder(tmp_path), {}, False, 1)
    bom = valid(FORMATS["cyclonedx"].write("p", offline))
    assert "vulnerabilities" not in bom
    assert {"name": "stackbom:online-checks", "value": "off"} in bom["metadata"]["properties"]
    assert {"name": "stackbom:not-checked-because", "value": "Online checks are off"} in bom["components"][0]["properties"]
    (row,) = csv.DictReader(io.StringIO(FORMATS["csv"].write("p", offline).decode("utf-8-sig")))
    assert (row["Vulnerability"], row["Known issues"], row["Latest version"], row["Why not checked"]) == ("Not checked", "", "Not checked", "Online checks are off")
    pages, _ = sheets(FORMATS["excel"].write("p", offline))
    assert ["Vulnerable packages", "Not checked"] in pages["Summary"]
    assert pages["Vulnerabilities"][1][0] == "Online checks were off, so nothing has been checked."


def test_excel_contents(example):
    pages, _ = sheets(FORMATS["excel"].write("my app", example))
    assert list(pages) == ["Summary", "Packages", "Vulnerabilities", "Files read", "Warnings"]
    assert ["Project", "my app"] in pages["Summary"] and ["Vulnerable packages", 1] in pages["Summary"]
    rows = {r[0]: dict(zip(pages["Packages"][0], r)) for r in pages["Packages"][1:]}
    assert (rows["web"]["Known issues"], rows["web"]["Worst severity"], rows["web"]["Update to"], rows["web"]["Issue IDs"]) == (1, "High", "1.2.0", "GHSA-1")
    assert rows["tool"]["Version"] == "Unknown" and rows["tool"]["Asked for as"] == ">=2"
    assert [r[12] for r in pages["Vulnerabilities"][1:]] == ["Confirmed", "Needs review"]


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda p: p.name)
def test_every_sample_is_valid_cyclonedx(sample):
    data = report.build(scan_folder(sample / "project"), {}, False, 1)
    bom = valid(FORMATS["cyclonedx"].write(sample.name, data))
    assert len(bom["components"]) == len(data["components"])
    refs = {c["bom-ref"] for c in bom["components"]} | {"project"}
    assert len(refs) == len(bom["components"]) + 1
    assert all(d["ref"] in refs and set(d["dependsOn"]) <= refs for d in bom["dependencies"])


@pytest.fixture
def hostile():
    result = Result()
    for text in EVIL:
        result.add(Component("npm", text, text, True, licence=text, specs={text}, sources={Source(text)}))
        result.warn(text, text)
    result.add(Component("npm", "@scope/name", "1.0.0", sources={Source("a")}))
    return report.build(result, {}, False, 1)


def test_no_cell_becomes_a_formula(hostile):
    _, book = sheets(FORMATS["excel"].write("=1+1", hostile))
    cells = [cell for page in book for row in page.iter_rows() for cell in row if cell.value is not None]
    assert {cell.data_type for cell in cells} <= {"s", "n"} and not any(cell.hyperlink for cell in cells)
    content = FORMATS["csv"].write("=1+1", hostile).decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(content)))
    assert not [c for row in rows for c in row if c.lstrip()[:1] in tuple("=+-@") and c != "@scope/name"]
    assert "@scope/name" in {row[0] for row in rows}
    assert "\x00" not in content and "\x1b" not in content


def test_strange_names_are_still_valid_cyclonedx(hostile):
    assert len(valid(FORMATS["cyclonedx"].write("p", hostile))["components"]) == len(EVIL) + 1


def test_file_names_are_safe(example):
    day = example["finished"][:10]
    assert file_name('../..\\evil"\r\nX: y', example, "csv") == f"evil-X-y-{day}.csv"
    assert file_name("プロジェクト", example, "cyclonedx") == f"project-{day}.cdx.json"


# -- command line -------------------------------------------------------------

@pytest.fixture
def project(tmp_path):
    write(tmp_path, {"app/requirements.txt": "web==1.0\n", "app/package.json": '{"dependencies": {"x": "1.0.0"}}'})
    return tmp_path / "app"


def test_command_line_saves_each_type(project, tmp_path, capsys):
    files = [tmp_path / "a.json", tmp_path / "b.xlsx", tmp_path / "C.CSV", tmp_path / "d.html"]
    assert cli.main(["scan", str(project), *(part for f in files for part in ("--export", str(f)))]) == 0
    bom = valid(files[0].read_bytes())
    assert bom["metadata"]["component"]["name"] == "app" and str(tmp_path) not in json.dumps(bom) and tmp_path.name not in json.dumps(bom)
    assert len(sheets(files[1].read_bytes())[0]["Packages"]) == 3 and files[2].read_bytes().startswith(b"\xef\xbb\xbf")
    assert capsys.readouterr().out.count("Saved: ") == 4 and b"were not checked" in files[3].read_bytes()


def test_command_line_does_not_replace_files_unasked(project, tmp_path, capsys):
    before = (project / "package.json").read_bytes()
    assert cli.main(["scan", str(project), "--export", str(project / "package.json")]) == 2
    assert "already exists" in capsys.readouterr().err and (project / "package.json").read_bytes() == before
    (tmp_path / "old.csv").write_text("old")
    assert cli.main(["scan", str(project), "--export", str(tmp_path / "old.csv"), "--overwrite"]) == 0
    assert "web" in (tmp_path / "old.csv").read_text("utf-8-sig")


@pytest.mark.parametrize("name", ["report.pdf", "report", "missing/report.csv"])
def test_command_line_refuses_before_scanning(project, tmp_path, capsys, name):
    assert cli.main(["scan", str(project), "--export", str(tmp_path / name)]) == 2
    assert "Read from" not in capsys.readouterr().out


# -- dashboard ----------------------------------------------------------------

def test_dashboard_downloads(tmp_path, project, example):
    store = Store(tmp_path / "data")
    number = store.save_scan(store.add_project(project, 'na"me\r\nX: 1'), example)
    app = create_app(store)
    client = TestClient(app, base_url="http://127.0.0.1:8420", headers={"X-StackBOM-Token": app.state.token})
    for format, kind in FORMATS.items():
        answer = client.get(f"/api/scans/{number}/export/{format}")
        assert answer.status_code == 200 and answer.headers["content-type"] == kind.media_type and "x" not in answer.headers
        assert answer.headers["content-disposition"] == f'attachment; filename="na-me-X-1-{example["finished"][:10]}{kind.ending}"'
    assert str(project) not in client.get(f"/api/scans/{number}/export/cyclonedx").text
    assert client.get(f"/api/scans/{number}/export/pdf").status_code == 404
    assert client.get("/api/scans/999/export/csv").status_code == 404


def test_saved_scan_exports_the_same_as_a_fresh_one(tmp_path, project, example):
    store = Store(tmp_path / "data")
    saved = store.scan(store.save_scan(store.add_project(project), example))
    for format in ("csv", "cyclonedx", "webpage"):
        fresh, stored = (FORMATS[format].write("p", s).decode("utf-8-sig") for s in (example, saved))
        if format == "cyclonedx":
            fresh, stored = ({**json.loads(t), "serialNumber": ""} for t in (fresh, stored))
        assert fresh == stored


def test_names_no_file_can_hold_do_not_stop_a_scan(tmp_path):
    write(tmp_path, {"app/package.json": '{"dependencies": {"half\\ud800": "1.0.0"}}'})
    store = Store(tmp_path / "data")
    result = scan_folder(tmp_path / "app")
    facts = Lookups(store, httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("sent"))), retry_wait=0).run(result)
    (saved,) = store.scan(store.save_scan(store.add_project(tmp_path / "app"), report.build(result, facts, True, 1)))["components"]
    assert (saved["status"], saved["reason"]) == ("unchecked", "Not a valid package name or version")
