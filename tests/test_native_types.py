"""Elixir, Swift, C and C++, Godot, Blender and databases: odd files, private names, and online checks against a pretend internet."""
import json
from datetime import date

import httpx
import pytest

from stackbom import lookups as online
from stackbom.cli import main
from stackbom.lookups import NOT_IN_OSV, OSV_NAMES, Lookups
from stackbom.models import Component, Result
from stackbom.parsers.swift import _place
from test_lookups import Internet, check, net  # noqa: F401  (fixtures)
from test_more_types import put


def found(result):
    return {c.name: (c.version, c.origin) for c in result.components.values()}


# -- reading files ---------------------------------------------------------------

@pytest.mark.parametrize("name", ["mix.exs", "mix.lock", "Package.swift", "Package.resolved", "App.xcodeproj/project.pbxproj", "conanfile.txt", "conanfile.py", "conan.lock", "vcpkg.json",
                                  "CMakeLists.txt", "deps.cmake", "project.godot", "addons/x/plugin.cfg", "blender_manifest.toml", "a.sql", "a.blend", ".gitmodules"])
@pytest.mark.parametrize("content", [
    "", "\x00\x01\x02", "[]", "{}", "null", '{"pins": 5, "object": [], "requires": [1, "x", "/", "a/"], "dependencies": [1, {}, {"name": 5}], "overrides": [2], "features": {"a": 1}}',
    '{"pins": [1, {"location": 5}, {"location": "x"}, {"location": "https://github.com/a/b", "state": 7}], "graph_lock": {"nodes": {"1": 3, "2": {"ref": 4}}}, "features": [1]}',
    'defp deps do\n[{:a}, {:b, }, {:"c", "1"}, {]\nend', '%{\n"a": {:hex, :a},\n"b": {:hex, },\n"c": {:git},\n}', '.package(url: "", from: )\n.package(url: "x"', "[requires]\n/\nfmt\n[",
    "FetchContent_Declare()\nCPMAddPackage()\nCPMAddPackage(\"\")\nFetchContent_Declare(a GIT_TAG)\nfind_package()", "config_version=\nconfig/features=PackedStringArray(", '[plugin]\nname="', 'wheels = [5, "x.whl"]',
    "-- Server version\n-- Dumped from database version", "BLENDER", "BLENDER-v", '[submodule "a"]\n\tpath =\n'])
def test_odd_files_never_stop_a_scan(tmp_path, scan, name, content):
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(content, "utf-8")
    scan(tmp_path)  # fails if a reader broke


@pytest.mark.parametrize("address,expected", [
    ("https://github.com/Apple/swift-nio.git", ("github.com/Apple/swift-nio", "registry")), ("https://github.com/a/b/", ("github.com/a/b", "registry")),
    ("https://token:secret@github.com/a/b.git", ("github.com/a/b", "registry")), ("git@github.com:a/b.git", ("github.com/a/b", "private")), ("ssh://git@github.com/a/b.git", ("github.com/a/b", "private")),
    ("https://gitlab.com/a/b.git", ("gitlab.com/a/b", "git")), ("https://git.acme.example/a/b", ("git.acme.example/a/b", "private")), ("../Models", ("Models", "path")), ("/home/me/Models", ("Models", "path"))])
def test_where_a_swift_package_is(address, expected):
    assert _place(address) == expected


def test_passwords_in_addresses_are_not_kept(tmp_path, scan):
    result = scan(put(tmp_path, **{"Package.resolved": json.dumps({"pins": [{"location": "https://me:hunter2@github.com/a/b.git", "state": {"version": "1.0.0"}}]}),
                                   "CMakeLists.txt": "FetchContent_Declare(x GIT_REPOSITORY https://me:hunter2@git.acme.example/x.git GIT_TAG v1.0.0)"}))
    assert set(found(result)) == {"github.com/a/b", "x"} and "hunter2" not in repr(result)


def test_older_kinds_of_lockfiles(tmp_path, scan):
    put(tmp_path, **{"a/Package.resolved": json.dumps({"version": 1, "object": {"pins": [{"package": "Log", "repositoryURL": "https://github.com/apple/swift-log.git", "state": {"branch": None, "version": "1.4.0"}}]}}),
                     "b/conan.lock": json.dumps({"graph_lock": {"nodes": {"0": {"ref": "app/1.0", "requires": ["1"]}, "1": {"ref": "zlib/1.2.11#abc"}, "2": {"path": "conanfile.py"}}}, "version": "0.4"})})
    names = found(scan(tmp_path))
    assert names["github.com/apple/swift-log"] == ("1.4.0", "registry") and names["zlib"] == ("1.2.11", "registry") and "app" not in names


def test_elixir_private_servers(tmp_path, scan):
    line = '  "{0}": {{:hex, :{0}, "1.0.0", "aa", [:mix], [], "{1}", "bb"}},\n'
    put(tmp_path, **{"mix.lock": "%{\n" + line.format("open", "hexpm") + line.format("ours", "hexpm:acme") + line.format("inside", "acme_repo") + "}\n"})
    assert {n: o for n, (_, o) in found(scan(tmp_path)).items()} == {"open": "registry", "ours": "private", "inside": "private"}


def test_downloaded_code_is_not_read_as_the_projects_own(tmp_path, scan):
    mix = 'defmodule A do\n  defp deps do\n    [{:%s, "1.0.0"}]\n  end\nend\n'
    swift = '.package(url: "https://github.com/a/%s", exact: "1.0.0")\n'
    cmake = "FetchContent_Declare(%s URL https://x.example/a-1.0.0.zip)\n"
    put(tmp_path, **{"e/mix.exs": mix % "own", "e/deps/x/mix.exs": mix % "copied", "e/_build/x/mix.exs": mix % "copied", "s/Package.swift": swift % "own2", "s/.build/checkouts/x/Package.swift": swift % "copied",
                     "i/Podfile": "", "i/Pods/x/Package.swift": swift % "copied", "c/CMakeLists.txt": cmake % "own3", "c/out/_deps/x/CMakeLists.txt": cmake % "copied",
                     "deps/CMakeLists.txt": cmake % "own4"})  # an ordinary folder that is only called deps
    assert set(found(scan(tmp_path))) == {"own", "github.com/a/own2", "own3", "own4"}


@pytest.mark.parametrize("text,expected", [
    ("-- MySQL dump 10.13\n-- Server version\t5.7.33-log\n", ("MySQL", "5.7.33")),
    ("-- MariaDB dump 10.19  Distrib 10.6.12-MariaDB, for debian\n-- Server version\t10.6.12-MariaDB-0ubuntu0.22.04.1\n", ("MariaDB", "10.6.12")),
    ("-- Server version\t5.5.5-10.4.28-MariaDB\n", ("MariaDB", "10.4.28")), ("# phpMyAdmin SQL Dump\n# Server version: 5.0.51\n", ("MySQL", "5.0.51")),
    ("/*\n Source Server Version : 50733\n*/", None), ("INSERT INTO a VALUES ('-- Server version 5.7.1');", None), ("INSERT INTO a VALUES ('\n-- x');", None)])
def test_databases_by_their_exports(tmp_path, scan, text, expected):
    result = scan(put(tmp_path, **{"a.sql": text}))
    assert [(c.name, c.version) for c in result.components.values()] == ([expected] if expected else [])


@pytest.mark.parametrize("head,version", [("BLENDER-v279", "2.79"), ("BLENDER_v306", "3.6"), ("BLENDER17-01v0500", "5.0"), ("(\xb5/\xfd", None)])
def test_blender_versions(tmp_path, scan, head, version):
    (tmp_path / "a.blend").write_bytes(head.encode("latin-1") + bytes(range(256)))
    assert [c.version for c in scan(tmp_path).components.values()] == ([version] if version else [])


def test_older_godot_project_has_no_version(tmp_path, scan):
    (component,) = scan(put(tmp_path, **{"project.godot": 'config_version=4\n[application]\nconfig/name="x"\n'})).components.values()
    assert (component.version, component.specs) == (None, {"3.x"})


def test_git_submodules_are_named(tmp_path, scan):
    (warning,) = scan(put(tmp_path, **{".gitmodules": '[submodule "a"]\n\tpath = libs/imgui\n\turl = https://me:hunter2@git.acme.example/imgui.git\n'})).warnings
    assert "libs/imgui" in warning.message and "hunter2" not in warning.message


@pytest.mark.parametrize("files,expected", [
    ({"a.scala": ""}, ["Scala code was found (1 file), but StackBOM does not support Scala yet."]), ({"package.json": "{}", "a.pl": ""}, []),
    ({"package.json": "{}", **{f"{n}.lua": "" for n in range(5)}}, ["Lua code was found (5 files), but StackBOM does not support Lua yet."]),
    ({"main.cpp": ""}, ["C or C++ code was found (1 file), but no conanfile, vcpkg.json or CMakeLists.txt."]), ({"main.cpp": "", "CMakeLists.txt": ""}, []),
    ({"App.swift": ""}, ["Swift code was found (1 file), but no Package.swift or Xcode project."]), ({"App.swift": "", "A.xcodeproj/project.pbxproj": ""}, []),
    ({"lib.ex": ""}, ["Elixir code was found (1 file), but no mix.exs."]),
    ({"app/pubspec.yaml": "name: a", **{f"app/windows/runner/{n}.cpp": "" for n in range(9)}, **{f"app/ios/Runner/{n}.swift": "" for n in range(9)}}, []),  # made by Flutter
    ({"app/pubspec.yaml": "name: a", **{f"native/windows/{n}.cpp": "" for n in range(5)}}, ["C or C++ code was found (5 files), but no conanfile, vcpkg.json or CMakeLists.txt."])])
def test_code_that_cannot_be_listed_is_reported(tmp_path, scan, files, expected):
    messages = [w.message for w in scan(put(tmp_path, **files)).warnings if " code was found" in w.message]
    assert [m.split(" So ")[0] for m in messages] == expected


# -- online -----------------------------------------------------------------------

def tags(*names):
    return "001e# service=git-upload-pack\n0000" + "".join(f"003f{'a' * 40} {n}\n" for n in ("HEAD\0multi_ack agent=git/2 symref=HEAD:refs/heads/main", "refs/heads/9.9.9", *(f"refs/tags/{n}" for n in names)))


class Web(Internet):
    """Also answers as github.com does, which is not JSON."""
    repositories = {}

    def __call__(self, request):
        if request.url.host != "github.com":
            return super().__call__(request)
        self.sent.append((request.url.host, request.url.raw_path.decode(), "", {}))
        text = self.repositories.get(request.url.path)
        return httpx.Response(200, text=text) if text else httpx.Response(401)


@pytest.fixture
def net():  # noqa: F811
    return Web()


def test_answers_about_the_new_types(net, check):  # noqa: F811
    net.repositories = {"/apple/swift-nio.git/info/refs": tags("1.0.0", "2.9.0", "v2.62.0", "2.62.0^{}", "3.0.0-beta.1", "swift-9", "2.10.0")}
    net.packages = {
        "/api/packages/jason": {"latest_stable_version": "1.4.4", "latest_version": "2.0.0-rc.1", "meta": {"licenses": ["Apache-2.0"], "description": "JSON"}, "retirements": {"1.0.0": {"reason": "security", "message": "Use 1.4"}}},
        "/v2/conans/search?q=zlib/*": {"results": ["zlib/1.2.13@_/_", "zlib/1.3.1@_/_", "zlib/1.2.8@_/_", "zlib-ng/9.0@_/_"]}}
    facts = check(Component("hex", "jason", "1.0.0"), Component("swift", "github.com/apple/swift-nio", "2.40.0"), Component("conan", "zlib", "1.2.11"), Component("vcpkg", "fmt", "9.1.0"),
                  Component("swift", "github.com/a/gone", "1.0.0"))
    assert {n: (f.latest, f.licence, f.deprecated, f.status, f.latest_reason) for n, f in facts.items() if n != "warnings"} == {
        "jason": ("1.4.4", "Apache-2.0", "Withdrawn by its authors: Use 1.4", "clear", ""), "github.com/apple/swift-nio": ("2.62.0", None, None, "clear", ""),
        "zlib": ("1.3.1", None, None, "unchecked", ""), "fmt": (None, None, None, "unchecked", "Newer versions of vcpkg packages are not checked yet"),
        "github.com/a/gone": (None, None, None, "clear", "Not in the public registry")}
    assert facts["zlib"].reason == facts["fmt"].reason == "The vulnerability database has no list of C and C++ packages"


@pytest.mark.parametrize("ecosystem", ["conan", "vcpkg", "product", "cmake", "godot"])
def test_types_without_advisories_are_never_called_clear(net, check, ecosystem):  # noqa: F811
    assert ecosystem not in OSV_NAMES and (ecosystem in NOT_IN_OSV or ecosystem in ("cmake", "godot"))
    origin = {"cmake": "git", "godot": "path"}.get(ecosystem, "registry")
    fact = check(Component(ecosystem, "name", "1.0.0", origin=origin))["name"]
    assert fact.status == "unchecked" and fact.reason not in ("", "This package type is not supported yet") and fact.latest_reason and "name" not in repr([s[2] for s in net.sent])


def test_swift_capitals_do_not_hide_an_issue(net, check):  # noqa: F811
    net.matches["github.com/vapor/vapor", "4.50.0"] = ["G"]
    net.advisories = {"G": {"id": "G", "summary": "s", "affected": [{"package": {"ecosystem": "SwiftURL", "name": "github.com/vapor/vapor"}, "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "4.60.3"}]}]}]}}
    fact = check(Component("swift", "github.com/Vapor/Vapor", "4.50.0"))["github.com/Vapor/Vapor"]
    assert (fact.status, fact.fix) == ("affected", "4.60.3")


def test_new_sites_wait_until_the_user_agrees(net, check):  # noqa: F811
    facts = check(Component("hex", "jason", "1.4.0"), Component("swift", "github.com/a/b", "1.0.0"), Component("conan", "zlib", "1.2.11"), sites=["api.osv.dev"])
    assert {f.latest_reason for n, f in facts.items() if n != "warnings"} == {"This check uses a site you have not agreed to yet"} and {host for host, *_ in net.sent} == {"api.osv.dev"}


@pytest.mark.parametrize("ecosystem,name", [("swift", "github.com/../x"), ("swift", "github.com/a/b/c"), ("swift", "evil.example/a/b"), ("swift", "github.com.evil.example/a/b"), ("swift", "github.com/a/b?x"),
                                            ("hex", "a/b"), ("hex", ".."), ("conan", "a/../b"), ("conan", "*")])
def test_names_that_could_change_an_address_are_not_sent(net, check, ecosystem, name):  # noqa: F811
    assert check(Component(ecosystem, name, "1.0.0"))[name].reason == "Not a valid package name or version" and not net.sent


def test_private_names_are_not_sent(tmp_path, scan, net):  # noqa: F811
    from pathlib import Path
    for sample in ("elixir-umbrella", "swift-xcode", "cpp-conan", "cpp-vcpkg-cmake", "game-and-databases"):
        nothing_kept = type("NoCache", (), {"cached": lambda *_: None, "remember": lambda *_: None})()
        Lookups(nothing_kept, httpx.Client(transport=httpx.MockTransport(net)), retry_wait=0).run(scan(Path(__file__).parent / "fixtures" / sample / "project"))
    everything = repr(net.sent).lower()
    assert "swift-nio" in everything and "phoenix" in everything
    assert not [word for word in ("acme", "tracer", "theme", "gitlab", "gut", "own tool", "shop", "runner", "nlohmann", "imgui") if word in everything]


def test_hex_is_not_asked_more_often_than_it_allows(monkeypatch, net):  # noqa: F811
    waits = []
    monkeypatch.setattr(online.time, "sleep", waits.append)
    lookups = Lookups(type("NoCache", (), {"cached": lambda *_: None, "remember": lambda *_: None})(), httpx.Client(transport=httpx.MockTransport(net)))
    result = Result()
    for number in range(online.HEX_A_MINUTE + 2):
        result.add(Component("hex", f"p{number}", "1.0.0"))
    lookups.run(result)
    assert len(waits) == 2 and all(50 < wait <= 60 for wait in waits)


def test_end_of_life_of_programs(net, check):  # noqa: F811
    net.packages = {f"/api/v1/products/{name}": {"result": {"label": label, "releases": [{"name": "4.2", "eolFrom": "2020-01-01", "isEol": True}, {"name": "14", "eolFrom": "2999-01-01", "isEol": False}]}}
                    for name, label in (("godot", "Godot"), ("postgresql", "PostgreSQL"))}
    net.products = {}  # the list of packages cannot be read, which programs do not need
    facts = check(Component("product", "Godot", "4.2"), Component("product", "PostgreSQL", "14.7"), Component("product", "Something", "1.0"), web := Component("npm", "web", "1.0.0"))
    assert (facts["Godot"].support, facts["Godot"].support_name) == ("ended", "Godot 4.2") and facts["PostgreSQL"].support == "supported" and facts["Something"].support is None
    assert "End-of-life dates could not be read." in facts["warnings"] and web.version and date.today()


# -- the rest ----------------------------------------------------------------------

def test_the_new_types_in_every_export(tmp_path):
    put(tmp_path, **{"p/mix.exs": 'defp deps do\n  [{:jason, "1.4.0"}]\nend\n', "p/Package.swift": '.package(url: "https://github.com/Apple/swift-log", exact: "1.4.2")', "p/conanfile.txt": "[requires]\nzlib/1.2.13\n",
                     "p/vcpkg.json": '{"dependencies": ["fmt"], "overrides": [{"name": "fmt", "version": "9.1.0"}]}', "p/CMakeLists.txt": "FetchContent_Declare(json URL https://x.example/json-3.1.0.zip)",
                     "p/project.godot": 'config/features=PackedStringArray("4.2")', "p/addons/gut/plugin.cfg": 'name="Gut"\nversion="9.1.1"\n'})
    files = [tmp_path / f"out.{e}" for e in ("json", "html", "csv", "xlsx")]
    assert main(["scan", str(tmp_path / "p"), *(x for f in files for x in ("--export", str(f)))]) == 0
    components = json.loads(files[0].read_text("utf-8"))["components"]
    assert {c["purl"] for c in components if "purl" in c} == {"pkg:hex/jason@1.4.0", "pkg:swift/github.com/Apple/swift-log@1.4.2", "pkg:conan/zlib@1.2.13", "pkg:vcpkg/fmt@9.1.0"}
    assert {c["name"]: c["type"] for c in components if "purl" not in c} == {"json": "library", "Godot": "application", "Gut": "library"}
    page = files[1].read_text("utf-8")
    assert all(kind in page for kind in ("Elixir", "Swift", "C/C++ (Conan)", "C/C++ (vcpkg)", "C/C++ (CMake)", "Godot add-on", "Program"))
