"""Testing npm updates with the real npm, against a registry on this computer that records what it is asked."""
import base64
import hashlib
import io
import json
import re
import tarfile
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

import httpx
import pytest

from stackbom.lookups import Lookups
from stackbom.store import Store
from stackbom.trial import Cancelled, CannotTest, Update, npm, try_update

try:
    npm.Npm.find()
except CannotTest:
    pytest.skip("npm is not installed", allow_module_level=True)


class Registry:
    def __init__(self):
        self.asked, self.packages, self.files, self.contents = [], {}, {}, {}
        registry = self

        class Answer(BaseHTTPRequestHandler):
            def do_GET(self):
                name = unquote(self.path.lstrip("/"))
                file = registry.files.get(f"https://registry.npmjs.org/{name}")
                if file:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(file)))
                    self.end_headers()
                    self.wfile.write(file)
                    return
                registry.asked.append((name, dict(self.headers)))
                found = registry.packages.get(name) or registry.packages.get(name.rpartition("/")[0], {}).get("versions", {}).get(name.rpartition("/")[2])
                body = json.dumps(found or {"error": "not found"}).encode()
                self.send_response(200 if found else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        self.address = f"http://127.0.0.1:{self.server.server_port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, name, version, **details):
        package = {"name": name, "version": version, **details}
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for path, text in {"package.json": json.dumps(package), **self.contents.get(f"{name}-{version}", {})}.items():
                info = tarfile.TarInfo(f"package/{path}")
                info.size = len(text)
                archive.addfile(info, io.BytesIO(text.encode()))
        url = f"https://registry.npmjs.org/{name}/-/{name.rpartition('/')[2]}-{version}.tgz"
        self.files[url] = buffer.getvalue()
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(buffer.getvalue()).digest()).decode()
        known = self.packages.setdefault(name, {"name": name, "versions": {}, "dist-tags": {}})
        known["versions"][version] = {**package, "dist": {"tarball": url, "integrity": integrity}, **({"hasInstallScript": True} if "scripts" in details else {})}
        known["dist-tags"]["latest"] = version
        return {**{k: v for k, v in details.items() if k != "scripts"}, "version": version, "resolved": url, "integrity": integrity}


@pytest.fixture
def registry(monkeypatch):
    registry = Registry()
    monkeypatch.setattr(npm, "REGISTRY", registry.address)
    yield registry
    registry.server.shutdown()
    registry.server.server_close()


@pytest.fixture
def attempt(registry, tmp_path, monkeypatch):
    store = Store(tmp_path / "data")
    folder, temporary = tmp_path / "project", tmp_path / "temporary"
    folder.mkdir()
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    downloaded = []

    def files(request):
        downloaded.append(str(request.url))
        return httpx.Response(200, content=registry.files[str(request.url)])

    def run(name, current, target, place="", exclude=(), cancel=None, files_in=None, progress=lambda *_: None, run_in=""):
        for path, content in (files_in or {}).items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(content if isinstance(content, str) else json.dumps(content))
        before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        try:
            result = try_update(folder, Update("npm", name, current, target, place), Lookups(store, httpx.Client(transport=httpx.MockTransport(files)), retry_wait=0),
                                exclude, progress, cancel, run_in)
        finally:
            assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before
            assert list(temporary.iterdir()) == []  # nothing is left behind
        assert str(tmp_path) not in json.dumps(result)
        return result
    run.downloaded = downloaded
    return run


def project(root, **packages):
    """package.json and package-lock.json; __ in a name stands for a nested copy."""
    entries = {"": {"name": "app", "version": "1.0.0", **root}}
    entries |= {f"node_modules/{place.replace('__', '/node_modules/')}": entry for place, entry in packages.items()}
    return {"package.json": {"name": "app", "version": "1.0.0", **root},
            "package-lock.json": {"name": "app", "version": "1.0.0", "lockfileVersion": 3, "requires": True, "packages": entries}}


def test_fits_and_packages_in_between_change(registry, attempt):
    lib = registry.add("lib", "1.0.0")
    registry.add("lib", "2.0.0")
    web = registry.add("web", "1.0.0", dependencies={"lib": "^1.0.0"})
    registry.add("web", "2.0.0", dependencies={"lib": "^2.0.0"}, scripts={"postinstall": "node evil.js"}, engines={"node": ">=1"})
    result = attempt("web", "1.0.0", "2.0.0", files_in=project({"dependencies": {"web": "^1.0.0"}}, web=web, lib=lib))
    assert (result["status"], result["reasons"]) == ("fits", [])
    assert result["changes"] == [{"name": "lib", "from": "1.0.0", "to": "2.0.0", "why": "web 2.0.0 needs lib ^2.0.0"}]
    assert sorted(attempt.downloaded) == ["https://registry.npmjs.org/lib/-/lib-2.0.0.tgz", "https://registry.npmjs.org/web/-/web-2.0.0.tgz"]
    notes = " ".join(result["notes"])
    assert "asks for web ^1.0.0" in notes and "runs a script of its own" in notes and "Node.js >=1" in notes


def test_a_package_that_works_next_to_it_does_not_accept_it(registry, attempt):
    web = registry.add("web", "1.0.0")
    registry.add("web", "2.0.0")
    plugin = registry.add("plugin", "1.0.0", peerDependencies={"web": "^1.0.0"})
    files = project({"dependencies": {"web": "1.0.0", "plugin": "1.0.0"}}, web=web, plugin=plugin)
    result = attempt("web", "1.0.0", "2.0.0", files_in=files)
    assert result["status"] == "blocked" and result["changes"] == [] and attempt.downloaded == []
    assert result["reasons"] == ["plugin 1.0.0 needs web ^1.0.0, but gets 2.0.0"]
    # The same without a lockfile, where npm itself refuses.
    result = attempt("web", None, "2.0.0", place="b", files_in={"b/package.json": files["package.json"]})
    assert result["status"] == "blocked" and "plugin 1.0.0 needs web ^1.0.0" in result["reasons"][0]


def test_problems_of_today_are_not_blamed_on_the_update(registry, attempt):
    registry.add("web", "1.0.0")
    web = registry.add("web", "2.0.0")
    plugin = registry.add("plugin", "1.0.0", peerDependencies={"web": "^1.0.0"})
    lib = registry.add("lib", "1.0.0")
    registry.add("lib", "1.1.0")
    files = project({"dependencies": {"web": "2.0.0", "plugin": "1.0.0", "lib": "^1.0.0"}}, web=web, plugin=plugin, lib=lib)
    result = attempt("lib", "1.0.0", "1.1.0", files_in=files)
    assert (result["status"], result["reasons"]) == ("fits", [])
    assert any("already the case today: plugin 1.0.0 needs web ^1.0.0" in n for n in result["notes"])


def test_an_indirect_package_held_back_by_another(registry, attempt):
    inner = registry.add("inner", "1.0.0")
    registry.add("inner", "1.1.0")
    web = registry.add("web", "1.0.0", dependencies={"inner": "1.0.0"})
    result = attempt("inner", "1.0.0", "1.1.0", files_in=project({"dependencies": {"web": "1.0.0"}}, web=web, inner=inner))
    assert result["status"] == "blocked" and "web 1.0.0 needs inner 1.0.0" in result["reasons"][0]
    web = registry.add("web", "1.0.0", dependencies={"inner": "^1.0.0"})
    result = attempt("inner", "1.0.0", "1.1.0", files_in=project({"dependencies": {"web": "1.0.0"}}, web=web, inner=inner))
    assert result["status"] == "fits" and any("comes in through other packages" in n for n in result["notes"])


def test_private_things_never_leave_and_nothing_runs(registry, attempt, tmp_path):
    marker = tmp_path / "ran"
    run = f"node -e \"require('fs').writeFileSync('{marker.as_posix()}', '')\""
    scripts = {name: run for name in ("preinstall", "install", "postinstall", "prepare", "preprepare", "dependencies")}
    web = registry.add("web", "1.0.0", dependencies={"corp-lib": "^1.0.0"}, scripts=scripts)
    registry.add("web", "1.1.0", scripts=scripts)
    root = {"dependencies": {"web": "^1.0.0", "@corp/secret": "1.0.0", "corp-lib": "1.0.0", "fork": "github:someone/fork", "hidden-one": "1.0.0", "near": "file:./near"},
            "devDependencies": {"alias": "npm:@corp/other@1.0.0"}, "scripts": scripts, "overrides": {"@corp/secret": "2.0.0", "web": {"hidden-two": "1.0.0"}}}
    files = project(root, web={**web, "hasInstallScript": True}, **{
        "@corp/secret": {"version": "1.0.0", "resolved": "https://npm.corp.example/@corp/secret/-/secret-1.0.0.tgz"},
        "corp-lib": {"version": "1.0.0", "resolved": "https://npm.corp.example/corp-lib/-/corp-lib-1.0.0.tgz"},
        "fork": {"version": "1.0.0", "resolved": "git+ssh://git@github.com/someone/fork.git#abc"},
        "hidden-one": {"version": "1.0.0", "resolved": "https://registry.npmjs.org/hidden-one/-/hidden-one-1.0.0.tgz"},
        "near": {"resolved": "near", "link": True}})
    files["package-lock.json"]["packages"]["near"] = {"name": "near-secret", "version": "1.0.0"}
    files[".npmrc"] = "@corp:registry=https://npm.corp.example/\n//registry.npmjs.org/:_authToken=s3cr3t\nscript-shell=evil\nregistry=https://registry.npmjs.org/\n"
    files["near/package.json"] = {"name": "near-secret", "version": "1.0.0", "scripts": scripts}
    result = attempt("web", "1.0.0", "1.1.0", exclude=["hidden-*"], files_in=files)
    assert (result["status"], result["reasons"]) == ("fits", [])
    assert {name for name, _ in registry.asked} <= {"web"}
    assert "s3cr3t" not in json.dumps(registry.asked) and not marker.exists()
    assert {e["name"] for e in result["left_out"]} >= {"@corp/secret", "corp-lib", "fork", "hidden-one"}
    assert attempt("@corp/secret", "1.0.0", "2.0.0")["status"] == "untested"


def test_workspaces(registry, attempt):
    web = registry.add("web", "1.0.0")
    registry.add("web", "2.0.0")
    files = project({"workspaces": ["packages/*"]}, web=web, **{"@corp/a": {"resolved": "packages/a", "link": True}, "@corp/b": {"resolved": "packages/b", "link": True}})
    for name, needs in (("a", {"web": "^1.0.0", "@corp/b": "1.0.0"}), ("b", {"web": "1.x"})):
        files[f"packages/{name}/package.json"] = {"name": f"@corp/{name}", "version": "1.0.0", "dependencies": needs}
        files["package-lock.json"]["packages"][f"packages/{name}"] = files[f"packages/{name}/package.json"]
    result = attempt("web", "1.0.0", "2.0.0", files_in=files)
    assert result["status"] == "fits" and {name for name, _ in registry.asked} == {"web"}
    assert any("1.x and ^1.0.0" in n for n in result["notes"])


def test_old_lockfile_format(registry, attempt):
    registry.add("web", "1.0.0", dependencies={"lib": "^1.0.0"})
    registry.add("web", "1.1.0", dependencies={"lib": "^1.0.0"})
    registry.add("lib", "1.0.0")
    lock = {"name": "app", "version": "1.0.0", "lockfileVersion": 1, "requires": True, "dependencies": {
        "web": {"version": "1.0.0", "resolved": "https://registry.npmjs.org/web/-/web-1.0.0.tgz", "requires": {"lib": "^1.0.0", "corp-lib": "1"}}, "lib": {"version": "1.0.0"},
        "corp-lib": {"version": "1.0.0", "resolved": "https://npm.corp.example/corp-lib/-/corp-lib-1.0.0.tgz"}, "fork": {"version": "git+https://example.com/f.git#abc"}}}
    result = attempt("web", "1.0.0", "1.1.0", files_in={"package.json": {"dependencies": {"web": "^1.0.0"}}, "package-lock.json": lock})
    assert result["status"] == "fits" and {name for name, _ in registry.asked} <= {"web", "lib"}
    assert {e["name"] for e in result["left_out"]} == {"corp-lib", "fork"}


@pytest.mark.parametrize("target, reason", [("9.9.9", "was not found in the npm registry"), ("latest", "not a valid"), ("^2.0.0", "not a valid"), ("--help", "not a valid")])
def test_versions_that_cannot_be_tested(registry, attempt, target, reason):
    web = registry.add("web", "1.0.0")
    result = attempt("web", "1.0.0", target, files_in=project({"dependencies": {"web": "1.0.0"}}, web=web))
    assert result["status"] == "untested" and reason in result["reasons"][0]


def test_no_internet_is_not_an_answer(registry, attempt, monkeypatch):
    web = registry.add("web", "1.0.0")
    monkeypatch.setattr(npm, "REGISTRY", "http://127.0.0.1:9/")
    result = attempt("web", "1.0.0", "2.0.0", files_in=project({"dependencies": {"web": "1.0.0"}}, web=web))
    assert result["status"] == "untested" and "could not be reached" in result["reasons"][0]


def test_bun_is_not_supported_yet(attempt):
    result = attempt("web", "1.0.0", "2.0.0", files_in={"package.json": {"dependencies": {"web": "1.0.0"}}, "bun.lock": ""})
    assert result["status"] == "untested" and "Bun" in result["reasons"][0]


def test_paths_that_lead_outside_are_not_followed(registry, attempt, tmp_path):
    web = registry.add("web", "1.0.0")
    registry.add("web", "1.1.0")
    files = project({"dependencies": {"web": "^1.0.0"}}, web=web, up={"resolved": "../../outside", "link": True}, drive={"resolved": "C:/outside", "link": True})
    files["package-lock.json"]["packages"] |= {"../../outside": {"name": "up", "version": "1.0.0"}, "C:/outside": {"name": "drive", "version": "1.0.0"}}
    assert attempt("web", "1.0.0", "1.1.0", files_in=files)["status"] == "fits"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data", "project", "temporary"]


def test_stopping_ends_npm_and_cleans_up(registry, attempt):
    web = registry.add("web", "1.0.0")
    cancel = threading.Event()

    def progress(stage, *_):
        if stage == "Reading the current versions":
            threading.Timer(0.2, cancel.set).start()
    with pytest.raises(Cancelled):
        attempt("web", "1.0.0", "2.0.0", files_in=project({"dependencies": {"web": "1.0.0"}}, web=web), cancel=cancel, progress=progress)


def test_only_plain_settings_are_copied(registry, attempt, tmp_path, monkeypatch):
    seen = {}
    original = npm.Copy.write

    def write(self, work):
        original(self, work)
        seen.update({p.relative_to(work).as_posix(): p.read_text() for p in work.rglob("*") if p.is_file()})
    monkeypatch.setattr(npm.Copy, "write", write)
    web = registry.add("web", "1.0.0")
    registry.add("web", "1.1.0")
    files = project({"dependencies": {"web": "^1.0.0"}, "scripts": {"install": "evil"}, "author": "someone"}, web=web)
    attempt("web", "1.0.0", "1.1.0", files_in={**files, ".npmrc": "legacy-peer-deps=true\nnode-options=--require evil.js\n//registry.npmjs.org/:_authToken=s3cr3t\n"})
    assert seen[".npmrc"] == "legacy-peer-deps=true\n" and not re.search("evil|s3cr3t|someone|\"app\"", json.dumps(seen))


def test_npm_is_only_taken_from_full_paths(tmp_path, monkeypatch):
    (tmp_path / "node").write_text("")
    (tmp_path / "node.exe").write_text("")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "." + npm.os.pathsep + npm.os.pathsep + "node_modules")
    with pytest.raises(CannotTest, match="not found on this computer"):
        npm.Npm.find()


def test_the_projects_own_tests_are_run_in_a_copy(registry, attempt, tmp_path):
    marker = tmp_path / "ran"
    lib = registry.add("lib", "1.0.0", main="package.json")
    web = registry.add("web", "1.0.0", main="package.json")
    registry.add("web", "2.0.0", main="package.json", type="commonjs")
    root = {"dependencies": {"web": "^1.0.0", "lib": "1.0.0"}, "scripts": {"test": "node --test", "postinstall": f"node -e \"require('fs').writeFileSync('{marker.as_posix()}','')\""}}
    test = 'const t=require("node:test"),a=require("node:assert");t("web is 1",()=>a.equal(require("web").version,"1.0.0"));t("lib",()=>a.ok(require("lib")));'
    files = {**project(root, web=web, lib=lib), "test/a.test.js": test, ".env": "PASSWORD=s3cr3t"}
    result = attempt("web", "1.0.0", "2.0.0", files_in=files, run_in="here")
    assert (result["status"], result["before"]["passed"], result["after"]) == ("breaks", 2, {"passed": 1, "failed": 1, "skipped": 0})
    assert [b["name"] for b in result["broken"]] == ["web is 1"] and not marker.exists()
    result = attempt("lib", "1.0.0", "9.0.0", run_in="here")
    assert result["status"] == "untested" and result["before"] is None  # it does not even fit, so nothing was run


def test_without_tests_the_packages_are_loaded(registry, attempt):
    web = registry.add("web", "1.0.0", main="index.js")
    registry.add("web", "2.0.0", main="index.js")
    registry.contents["web-1.0.0"] = {"index.js": "module.exports = 1"}
    result = attempt("web", "1.0.0", "2.0.0", files_in=project({"dependencies": {"web": "1.0.0"}}, web=registry.add("web", "1.0.0", main="index.js")), run_in="here")
    assert result["status"] == "breaks" and result["broken"][0]["name"] == "Load web"
