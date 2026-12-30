""".NET, Maven, Go, Rust, PHP and Ruby: odd files, versions, and online checks against a pretend internet."""
import json

import httpx
import pytest

from stackbom.cli import main
from stackbom.export.cyclonedx import purl
from stackbom.lookups import NEW_SITES, NOT_IN_OSV, OSV_NAMES, SITES, Lookups
from stackbom.models import Component
from stackbom.store import Store
from stackbom.versions import GemVersion, NuGetVersion, check_ranges, update_kind
from test_lookups import Internet, check, net  # noqa: F401  (fixtures)

R = "https://api.nuget.org/v3/registration5-gz-semver2"


def put(folder, **files):
    for name, text in files.items():
        path = folder / name.replace("__", "/").replace("_dot_", ".")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
    return folder


# -- versions -------------------------------------------------------------------

def test_gem_order():
    order = ["1.0.0.alpha", "1.0.0.beta", "1.0.0.beta.2", "1.0.0.rc1", "1.0.0", "1.0.0.1", "1.0.1", "1.2", "1.10"]
    assert sorted(reversed(order), key=GemVersion) == order
    assert GemVersion("1.0") == GemVersion("1.0.0") and hash(GemVersion("1.0")) == hash(GemVersion("1")) and GemVersion("1.0.a") == GemVersion("1.a")


def test_nuget_order():
    order = ["1.0.0-alpha", "1.0.0-beta.2", "1.0.0-beta.11", "1.0", "1.0.0.1", "1.0.1", "1.2.0", "1.10.0"]
    assert sorted(reversed(order), key=NuGetVersion) == order
    assert NuGetVersion("1.0") == NuGetVersion("1.0.0.0") and NuGetVersion("1.0.0-RC1") == NuGetVersion("1.0.0-rc1+build")


@pytest.mark.parametrize("ecosystem,current,latest,expected", [
    ("go", "v1.6.0", "v1.13.0", "minor"), ("go", "v0.0.0-20210226172049-e18ecbb05110", "v0.30.0", "minor"), ("go", "v3.2.0+incompatible", "v3.2.0+incompatible", "current"),
    ("cargo", "0.1.42", "0.3.5", "minor"), ("composer", "v5.4.0", "7.0.1", "major"), ("composer", "2.0.0-RC1", "2.0.0", "patch"), ("composer", "1.0.0-patch1", "1.0.0", "current"),
    ("gem", "7.0.8", "8.0.0", "major"), ("nuget", "12.0.1", "13.0.3", "major"), ("nuget", "odd", "1.0.0", None)])
def test_update_kinds(ecosystem, current, latest, expected):
    assert update_kind(ecosystem, current, latest) == expected


def test_go_advisories_leave_out_the_v():
    data = {"ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "1.9.1"}]}]}
    assert check_ranges("go", "v1.9.0", data)[:2] == (True, "1.9.1") and check_ranges("go", "v1.9.1", data)[0] is False


# -- reading files ---------------------------------------------------------------

@pytest.mark.parametrize("name", ["go.mod", "Cargo.toml", "Cargo.lock", "composer.json", "composer.lock", "Gemfile", "Gemfile.lock", "x.gemspec", "pom.xml", "Web.csproj",
                                  "packages.config", "packages.lock.json", "Directory.Packages.props", "NuGet.config", "obj/project.assets.json", ".config/dotnet-tools.json"])
@pytest.mark.parametrize("content", [
    "", "\x00\x01\x02", "[]", "{}", "null", '{"packages": 5, "dependencies": [1], "require": "x", "targets": {"a": 1}, "project": [], "tools": [2]}',
    '{"packages": [1, {"name": 5, "require": []}], "require": {"a/b": 7}, "dependencies": {"net8.0": {"A": 1, "B": {"dependencies": 3}}}}',
    'package = 5\nroot = 1\ndependencies = "x"', '[[package]]\nname = 5\n[[package]]\nname = "a"\ndependencies = [1, "a b c d"]\n[dependencies]\nx = 5\ny = []',
    "require (\nrequire x\nreplace => =>\nreplace a =>\n)", "GEM\n  remote: \n  specs:\n      orphan\n    a (\nDEPENDENCIES\n  !\n", "end\nend\ngem\ngem 'a',\n", "group :a do",
    "<project/>", "<Project><ItemGroup><PackageReference/><PackageVersion/></ItemGroup></Project>", "<project><parent/><dependencies><dependency/></dependencies></project>",
    '<!DOCTYPE a [<!ENTITY b "c">]><project>&b;</project>', "<project><version>${project.version}</version><parent><version>${project.version}</version></parent></project>"])
def test_odd_files_never_stop_a_scan(tmp_path, scan, name, content):
    put(tmp_path, **{"Web.csproj": "<Project/>"})
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(content, "utf-8")
    scan(tmp_path)  # fails if a reader broke


def test_maven_parents_that_go_round_in_a_circle(tmp_path, scan):
    pom = "<project><parent><groupId>g</groupId><artifactId>{}</artifactId><version>1</version><relativePath>../{}/pom.xml</relativePath></parent><artifactId>{}</artifactId>" \
          "<properties><a>${{b}}</a><b>${{a}}</b></properties><dependencies><dependency><groupId>x</groupId><artifactId>y</artifactId><version>${{a}}</version></dependency></dependencies></project>"
    put(tmp_path, **{"one/pom.xml": pom.format("two", "two", "one"), "two/pom.xml": pom.format("one", "one", "two")})
    (component,) = scan(tmp_path).components.values()
    assert component.version is None


def test_maven_bom_inside_the_project_and_snapshots(tmp_path, scan):
    put(tmp_path, **{
        "bom/pom.xml": "<project><groupId>com.acme</groupId><artifactId>versions</artifactId><version>1</version><properties><v>2.5</v></properties><dependencyManagement><dependencies>"
                       "<dependency><groupId>org.a</groupId><artifactId>b</artifactId><version>${v}</version></dependency></dependencies></dependencyManagement></project>",
        "app/pom.xml": "<project><groupId>com.acme</groupId><artifactId>app</artifactId><version>1</version><properties><v>9.9</v></properties><dependencyManagement><dependencies><dependency>"
                       "<groupId>com.acme</groupId><artifactId>versions</artifactId><version>1</version><type>pom</type><scope>import</scope></dependency></dependencies></dependencyManagement>"
                       "<dependencies><dependency><groupId>org.a</groupId><artifactId>b</artifactId></dependency>"
                       "<dependency><groupId>org.a</groupId><artifactId>c</artifactId><version>1-SNAPSHOT</version></dependency></dependencies></project>"})
    assert {(c.name, c.version, c.origin) for c in scan(tmp_path).components.values()} == {("org.a:b", "2.5", "registry"), ("org.a:c", "1-SNAPSHOT", "private")}


@pytest.mark.parametrize("name,origin", [("github.com/a/b", "registry"), ("golang.org/x/net", "registry"), ("gopkg.in/yaml.v3", "registry"), ("code.gitea.io/sdk", "registry"),
                                         ("gitlab.com/a/b", "registry"), ("gitlab.acme.com/a/b", "private"), ("build.corp/x", "private"), ("host.internal/x/y", "private")])
def test_go_servers_inside_a_company(tmp_path, scan, name, origin):
    (component,) = scan(put(tmp_path, **{"go.mod": f"module m\ngo 1.21\nrequire {name} v1.0.0\n"})).components.values()
    assert component.origin == origin


def test_dotnet_without_a_source_map_keeps_unknown_names_private(tmp_path, scan):
    put(tmp_path, **{"nuget.config": '<configuration><packageSources><add key="corp" value="https://nuget.acme.example/index.json"/></packageSources></configuration>',
                     "a/A.csproj": '<Project><ItemGroup><PackageReference Include="Acme.Pay" Version="1.0.0"/><PackageReference Include="Serilog" Version="[2.0.0]"/></ItemGroup></Project>'})
    assert {c.name: (c.version, c.origin) for c in scan(tmp_path).components.values()} == {"Acme.Pay": ("1.0.0", "private"), "Serilog": ("2.0.0", "registry")}


def test_dotnet_sources_from_settings_outside_the_project(tmp_path, scan):
    assets = {"targets": {"net8.0": {"Acme.Pay/1.0.0": {"type": "package"}}}, "project": {"restore": {"sources": {"https://nuget.acme.example/index.json": {}}},
              "frameworks": {"net8.0": {"dependencies": {"Acme.Pay": {"target": "Package"}}}}}}
    put(tmp_path, **{"A.csproj": '<Project><ItemGroup><PackageReference Include="Acme.Pay" Version="1.0.0"/></ItemGroup></Project>', "obj/project.assets.json": json.dumps(assets)})
    (component,) = scan(tmp_path).components.values()
    assert (component.origin, component.confidence) == ("private", "high")


def test_types_that_are_not_read_are_reported(tmp_path, scan):
    result = scan(put(tmp_path, **{"Cartfile": "", "native/build.sbt": "", "go.mod": "module m\ngo 1.21\nrequire github.com/a/b v1.0.0\n"}))
    assert sorted(w.message.split(" packages")[0] for w in result.warnings) == ["Scala (sbt)", "iOS (Carthage)"] and len(result.components) == 1


def test_ordinary_folders_with_these_names_are_still_read(tmp_path, scan):
    put(tmp_path, **{f"{name}/requirements.txt": f"in-{name}==1.0\n" for name in ("bin", "obj", "target", "vendor", "packages", "bundle")})
    assert {c.name for c in scan(tmp_path).components.values()} >= {f"in-{name}" for name in ("bin", "obj", "target", "vendor", "packages", "bundle")}


# -- online -----------------------------------------------------------------------

def test_every_new_type_is_complete():
    known = {s["site"] for s in SITES}
    for ecosystem, sites in NEW_SITES.items():
        assert sites <= known and (ecosystem in OSV_NAMES or ecosystem in NOT_IN_OSV)
        assert purl({"ecosystem": ecosystem, "name": "a/b", "version": "v1", "origin": "registry"}).endswith("a/b@v1")


def test_answers_of_the_new_registries(net, check):
    entry = lambda v, **more: {"catalogEntry": {"version": v, "listed": True, "licenseExpression": "MIT", "description": "About it", **more}}
    base = "/v3/registration5-gz-semver2/big.lib"
    net.packages = {
        f"{base}/index.json": {"items": [{"lower": "1.0.0", "upper": "1.9.0", "@id": f"{R}/big.lib/page/1.json"}, {"lower": "2.0.0-a", "upper": "2.0.0-b", "items": [entry("2.0.0-a"), entry("2.0.0-b")]}]},
        f"{base}/page/1.json": {"items": [entry("1.0.0", licenseExpression="", licenseUrl="https://licenses.nuget.org/Apache-2.0", deprecation={"reasons": ["Legacy"], "alternatePackage": {"id": "Other"}}),
                                          entry("1.8.0"), entry("1.9.0", listed=False)]},
        "/github.com/!big/mod/@latest": {"Version": "v1.5.0"},
        "/v3/systems/go/packages/github.com%2FBig%2Fmod/versions/v1.0.0": {"licenses": ["BSD-3-Clause"], "isDeprecated": True, "deprecatedReason": "use another"},
        "/v3/systems/cargo/packages/abc/versions/1.0.0": {"licenses": ["MIT OR Apache-2.0"]},
        "/p2/a/b.json": {"minified": "composer/2.0", "packages": {"a/b": [{"name": "a/b", "version": "v3.0.0-beta1", "license": ["MIT", "GPL-2.0"], "abandoned": "c/d", "description": "B"},
                                                                           {"version": "v2.1.0"}, {"version": "v1.0.0", "abandoned": "__unset", "license": ["BSD-3-Clause"]}]}},
        "/api/v1/gems/rack.json": {"version": "3.0.0", "info": "Web servers"}, "/v3/systems/rubygems/packages/rack/versions/2.2.8": {"licenses": ["MIT"]}}
    original = net.__call__

    def with_crates(request):
        if request.url.host == "index.crates.io":
            net.sent.append((request.url.host, request.url.path, "", {}))
            rows = [{"vers": "1.0.0", "yanked": True}, {"vers": "1.2.0", "yanked": False}, {"vers": "2.0.0-rc.1", "yanked": False}, {"vers": "1.3.0", "yanked": True}]
            return httpx.Response(200, text="\n".join(map(json.dumps, rows))) if request.url.path == "/3/a/abc" else httpx.Response(404)
        return original(request)
    lookups = Lookups(type("NoCache", (), {"cached": lambda *_: None, "remember": lambda *_: None})(), httpx.Client(transport=httpx.MockTransport(with_crates)), retry_wait=0)
    from stackbom.models import Result
    result = Result()
    for ecosystem, name, version in (("nuget", "Big.Lib", "1.0"), ("go", "github.com/Big/mod", "v1.0.0"), ("cargo", "abc", "1.0.0"), ("composer", "a/b", "v2.1.0"), ("gem", "rack", "2.2.8")):
        result.add(Component(ecosystem, name, version))
    facts = {key[0]: (f.latest, f.licence, f.deprecated) for key, f in lookups.run(result).items()}
    assert facts == {
        "nuget": ("1.8.0", "Apache-2.0", "Deprecated by its authors. Use Other instead"), "go": ("v1.5.0", "BSD-3-Clause", "use another"),
        "cargo": ("1.2.0", "MIT OR Apache-2.0", "Withdrawn by its authors"), "composer": ("v2.1.0", "MIT OR GPL-2.0", "Abandoned by its authors. Use c/d instead"),
        "gem": ("3.0.0", "MIT", None)}


def test_a_page_address_from_the_answer_cannot_lead_elsewhere(net, check):
    net.packages = {"/v3/registration5-gz-semver2/x/index.json": {"items": [{"lower": "1.0.0", "upper": "2.0.0", "@id": "https://evil.example/page.json"}]}}
    check(Component("nuget", "X", "1.0.0"))
    assert "evil.example" not in {host for host, *_ in net.sent}


def test_new_registries_wait_until_the_user_agrees(net, check):
    facts = check(Component("go", "github.com/a/b", "v1.0.0"), Component("npm", "web", "1.0.0"), sites=["api.osv.dev", "registry.npmjs.org"])
    assert facts["github.com/a/b"].latest_reason == "This check uses a site you have not agreed to yet" and facts["github.com/a/b"].status == "clear"
    assert {host for host, *_ in net.sent} == {"api.osv.dev", "registry.npmjs.org"}


@pytest.mark.parametrize("ecosystem,name", [("go", "github.com/../../x"), ("go", "a//b"), ("composer", "a/../b"), ("composer", "plain"), ("gem", "../x"), ("cargo", "a.b"), ("nuget", "..")])
def test_names_that_could_change_an_address_are_not_sent(net, check, ecosystem, name):
    assert check(Component(ecosystem, name, "1.0.0"))[name].reason == "Not a valid package name or version" and not net.sent


def test_go_fix_is_written_as_go_wants_it(net, check):
    net.matches["github.com/a/b", "v1.0.0"] = ["GO-1"]
    net.advisories = {"GO-1": {"id": "GO-1", "summary": "s", "affected": [{"package": {"ecosystem": "Go", "name": "github.com/a/b"}, "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "1.2.0"}]}]}]}}
    fact = check(Component("go", "github.com/a/b", "v1.0.0"))["github.com/a/b"]
    assert (fact.status, fact.fix) == ("affected", "v1.2.0")


def test_nuget_capitals_do_not_hide_an_issue(net, check):
    net.matches["newtonsoft.json", "12.0.1"] = ["G"]
    net.advisories = {"G": {"id": "G", "summary": "s", "affected": [{"package": {"ecosystem": "NuGet", "name": "Newtonsoft.Json"}, "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "13.0.1"}]}]}]}}
    assert check(Component("nuget", "newtonsoft.json", "12.0.1"))["newtonsoft.json"].status == "affected"


# -- versions that Maven leaves to a parent ------------------------------------------

POM = "<project xmlns='http://maven.apache.org/POM/4.0.0'>{}</project>"
MANAGED = "<dependencyManagement><dependencies>{}</dependencies></dependencyManagement>"


def dependency(name, version="", more=""):
    group, artifact = name.split(":")
    return f"<dependency><groupId>{group}</groupId><artifactId>{artifact}</artifactId>{f'<version>{version}</version>' if version else ''}{more}</dependency>"


@pytest.fixture
def central(tmp_path):
    """Returns (scan online, what was asked for)."""
    files, asked = {}, []

    def answer(request):
        asked.append(request.url.path)
        if request.url.path == "/v1/querybatch":
            return httpx.Response(200, json={"results": [{} for _ in json.loads(request.content)["queries"]]})
        return httpx.Response(200, text=files[request.url.path]) if request.url.path in files else httpx.Response(404)

    def run(project, poms, exclude=()):
        from stackbom.scanner import scan
        for name, text in poms.items():
            group, artifact, version = name.split(":")
            files[f"/maven2/{group.replace('.', '/')}/{artifact}/{version}/{artifact}-{version}.pom"] = POM.format(text)
        folder = tmp_path / "project"
        folder.mkdir(exist_ok=True)
        (folder / "pom.xml").write_text(POM.format(project), "utf-8")
        result = scan(folder)
        Lookups(Store(tmp_path / "data"), httpx.Client(transport=httpx.MockTransport(answer)), retry_wait=0).run(result, exclude)
        return {c.name: c.version for c in result.components.values()}
    return run, asked


PARENT = "<parent><groupId>org.boot</groupId><artifactId>parent</artifactId><version>3.0</version><relativePath/></parent><artifactId>app</artifactId>"


def test_versions_from_a_public_parent_and_its_boms(central):
    run, _ = central
    found = run(PARENT + "<properties><json.version>2.99</json.version></properties><dependencies>" + "".join(map(dependency, ("org.a:web", "org.json:core", "org.k:deep", "org.no:where")))
                + dependency("org.p:own", "${extra.version}") + "</dependencies>", {
        "org.boot:parent:3.0": "<parent><groupId>org.boot</groupId><artifactId>all</artifactId><version>3.0</version></parent><artifactId>parent</artifactId><properties><extra.version>7.1</extra.version></properties>",
        "org.boot:all:3.0": "<groupId>org.boot</groupId><artifactId>all</artifactId><version>3.0</version><properties><json.version>2.15</json.version><k>1.4</k></properties>" + MANAGED.format(
            dependency("org.a:web", "${project.parent.version}") + dependency("org.json:core", "${json.version}") + dependency("org.k:bom", "${k}", "<type>pom</type><scope>import</scope>")),
        "org.k:bom:1.4": "<groupId>org.k</groupId><artifactId>bom</artifactId><version>1.4</version>" + MANAGED.format(dependency("org.k:deep", "${project.version}"))})
    assert found == {"org.a:web": "3.0", "org.json:core": "2.99", "org.k:deep": "1.4", "org.no:where": None, "org.p:own": "7.1"}


def test_excluded_and_private_parents_are_never_asked_for(central):
    run, asked = central
    needs = "<dependencies>" + dependency("org.a:web") + "</dependencies>"
    assert run(PARENT + needs, {}, exclude=["ORG.BOOT:*"]) == {"org.a:web": None}
    run(PARENT.replace("org.boot", "com.acme") + "<repositories><repository><url>https://nexus.acme.example</url></repository></repositories>" + needs, {})
    run(PARENT.replace("3.0", "3.0-SNAPSHOT") + needs, {})
    assert not [path for path in asked if "boot" in path or "acme" in path]


def test_boms_that_include_each_other(central):
    run, _ = central
    bom = lambda name, other: f"<groupId>org.c</groupId><artifactId>{name}</artifactId><version>1</version>" + MANAGED.format(dependency(f"org.c:{other}", "1", "<scope>import</scope>"))
    project = "<artifactId>app</artifactId>" + MANAGED.format(dependency("org.c:x", "1", "<scope>import</scope>")) + "<dependencies>" + dependency("org.a:web") + "</dependencies>"
    assert run(project, {"org.c:x:1": bom("x", "y"), "org.c:y:1": bom("y", "x")}) == {"org.a:web": None}


# -- the rest ----------------------------------------------------------------------

def test_the_new_types_in_every_export(tmp_path, capsys):
    put(tmp_path, **{"p/go.mod": "module m\ngo 1.21\nrequire github.com/A/b v1.0.0\n", "p/Gemfile": 'gem "rack", "2.0.0"\n', "p/composer.json": '{"require": {"a/b": "1.0.0"}}',
                     "p/Cargo.toml": '[package]\nname = "x"\n[dependencies]\nserde = "=1.0.0"\n', "p/A.csproj": '<Project><ItemGroup><PackageReference Include="Serilog" Version="2.0.0"/></ItemGroup></Project>',
                     "p/pom.xml": "<project><artifactId>x</artifactId><dependencies><dependency><groupId>g</groupId><artifactId>a</artifactId><version>1</version></dependency></dependencies></project>"})
    files = [tmp_path / f"out.{e}" for e in ("json", "html", "csv", "xlsx")]
    assert main(["scan", str(tmp_path / "p"), *(x for f in files for x in ("--export", str(f)))]) == 0
    assert {c["purl"] for c in json.loads(files[0].read_text("utf-8"))["components"]} == {
        "pkg:golang/github.com/a/b@v1.0.0", "pkg:gem/rack@2.0.0", "pkg:composer/a/b@1.0.0", "pkg:cargo/serde@1.0.0", "pkg:nuget/Serilog@2.0.0", "pkg:maven/g/a@1"}
    assert all(kind in files[1].read_text("utf-8") for kind in (".NET", "Go", "Rust", "PHP", "Ruby", "Android/Java"))


# -- code without a file that names its packages --------------------------------------

@pytest.mark.parametrize("files,expected", [
    ({"a.php": "", "b/c.PHP": ""}, ["PHP code was found (2 files), but no composer.json."]),
    ({"a.py": ""}, ["Python code was found (1 file), but no requirements.txt or pyproject.toml."]),
    ({"Main.java": "", "x.cs": ""}, [".NET code was found (1 file), but no project file (such as .csproj).", "Java or Kotlin code was found (1 file), but no pom.xml or build.gradle."]),
    ({"a.php": "", "composer.json": "{}"}, []), ({"a.py": "", "requirements-dev.txt": ""}, []), ({"a.py": "", "env/pyvenv.cfg": ""}, []),
    ({"index.html": "", "own.js": ""}, []),
    ({"package.json": "{}", "tool.py": ""}, []),  # one helper script next to another type
    ({"package.json": "{}", **{f"{n}.py": "" for n in range(5)}}, ["Python code was found (5 files), but no requirements.txt or pyproject.toml."])])
def test_code_without_a_package_file_is_reported(tmp_path, scan, files, expected):
    found = [w.message for w in scan(put(tmp_path, **files)).warnings if " code was found" in w.message]
    assert [m.split(" So it is")[0] for m in sorted(found)] == expected


def test_reports_of_an_empty_project_do_not_sound_safe(tmp_path):
    import io

    from openpyxl import load_workbook

    from stackbom import report
    from stackbom.export import FORMATS
    from stackbom.scanner import scan as read
    data = report.build(read(put(tmp_path, **{"a.php": ""})), {}, True, 1.0) | {"finished": "2026-01-01T00:00:00+00:00", "version": "0"}
    page = FORMATS["webpage"].write("old", data).decode()
    assert "does not mean that the project is safe" in page and "No known issues in" not in page and "PHP code was found" in page
    sheet = load_workbook(io.BytesIO(FORMATS["excel"].write("old", data)))["Vulnerabilities"]
    assert any("does not mean that the project is safe" in str(v) for row in sheet.iter_rows(values_only=True) for v in row)
