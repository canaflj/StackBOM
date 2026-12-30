"""Yarn and pnpm updates. The last part uses the real programs, against a registry on this computer.

It runs when STACKBOM_TEST_TOOLS names a folder to keep them in. What is missing there is fetched from the npm registry.
"""
import json
import os
from pathlib import Path

import pytest

from stackbom import change
from stackbom.change import CannotChange, managers as changing
from stackbom.files import Project
from stackbom.lookups import Lookups
from stackbom.store import Store
from stackbom.trial import CannotTest, Outcome, Session, managers, npm
from stackbom.trial.managers import Locked, Manager, Packages, detect, move, rule_name
from stackbom.trial import Update, try_update
from test_trial_npm import registry  # noqa: F401  (fixture)

CLASSIC = """# yarn lockfile v1


"@corp/secret@^1.0.0":
  version "1.0.0"
  resolved "https://npm.corp.example/@corp/secret/-/secret-1.0.0.tgz#aa"

lib@^1.0.0:
  version "1.0.0"
  resolved "https://registry.yarnpkg.com/lib/-/lib-1.0.0.tgz#bb"

lib@1.1.0:
  version "1.1.0"
  resolved "https://registry.yarnpkg.com/lib/-/lib-1.1.0.tgz#cc"

web@^1.0.0:
  version "1.0.0"
  resolved "https://registry.yarnpkg.com/web/-/web-1.0.0.tgz#dd"
  dependencies:
    lib "^1.0.0"
"""
BERRY = """__metadata:
  version: 8
  cacheKey: 10c0

"app@workspace:.":
  version: 0.0.0-use.local
  resolution: "app@workspace:."
  dependencies:
    lib: "npm:^2.0.0"
    web: "npm:^1.0.0"
  languageName: unknown
  linkType: soft

"lib@npm:^2.0.0":
  version: 2.0.0
  resolution: "lib@npm:2.0.0"
  languageName: node
  linkType: hard

"typescript@patch:typescript@npm%3A^5.0.0#optional!builtin<compat/typescript>":
  version: 5.0.0
  resolution: "typescript@patch:typescript@npm%3A5.0.0#optional!builtin<compat/typescript>::version=5.0.0"
  languageName: node
  linkType: hard

"web@npm:^1.0.0":
  version: 1.0.0
  resolution: "web@npm:1.0.0"
  peerDependencies:
    lib: ^1.0.0
    maybe: "*"
    must: "*"
  peerDependenciesMeta:
    maybe:
      optional: true
  languageName: node
  linkType: hard
"""
PNPM = """lockfileVersion: '9.0'

importers:

  .:
    dependencies:
      lib:
        specifier: ^2.0.0
        version: 2.0.0
      web:
        specifier: ^1.0.0
        version: 1.0.0(lib@2.0.0)

packages:

  lib@2.0.0:
    resolution: {integrity: sha512-aa==}

  web@1.0.0:
    resolution: {integrity: sha512-bb==}
    peerDependencies:
      lib: ^1.0.0
      must: '*'

snapshots:

  lib@2.0.0: {}

  web@1.0.0(lib@2.0.0):
    dependencies:
      lib: 2.0.0
"""


def folder(tmp_path, **files):
    for name, content in files.items():
        path = tmp_path / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2), "utf-8", newline="\n")
    return Project(tmp_path)


def test_reading_lockfiles():
    classic = Locked("yarn1", CLASSIC)
    assert classic.by_name() == {"@corp/secret": {"1.0.0"}, "lib": {"1.0.0", "1.1.0"}, "web": {"1.0.0"}}
    assert classic.askers("lib", "1.0.0") == {"web 1.0.0 needs lib ^1.0.0"} and classic.askers("lib", "1.1.0") == set()
    for kind, text in (("yarn", BERRY), ("pnpm", PNPM)):
        found = Locked(kind, text)
        assert {n: v for n, v in found.by_name().items() if n in ("web", "lib")} == {"lib": {"2.0.0"}, "web": {"1.0.0"}}
        assert found.peers() == [("web 1.0.0", "lib", "^1.0.0", "2.0.0"), ("web 1.0.0", "must", "*", None)]


def test_moving_a_range_in_a_lockfile():
    moved = move("yarn1", CLASSIC, "lib", ["^1.0.0"], None, "1.1.0")
    assert Locked("yarn1", moved).askers("lib", "1.1.0") == {"web 1.0.0 needs lib ^1.0.0"} and Locked("yarn1", moved).versions("lib") == {"1.1.0"}
    assert move("yarn1", CLASSIC, "lib", [], "1.1.0", "^1.1.0") == CLASSIC.replace("lib@1.1.0:", "lib@^1.1.0:")
    assert move("yarn1", CLASSIC, "@corp/secret", [], "^1.0.0", ">=1 <3") == CLASSIC.replace('"@corp/secret@^1.0.0":', '"@corp/secret@>=1 <3":')
    text = BERRY.replace('"lib@npm:^2.0.0":\n', '"lib@npm:2.0.0":\n') + '\n"lib@npm:^1.0.0, lib@npm:~1.0.0":\n  version: 1.0.0\n  resolution: "lib@npm:1.0.0"\n'
    moved = json.loads(move("yarn", text, "lib", ["npm:^1.0.0"], None, "2.0.0"))
    assert "lib@npm:2.0.0, lib@npm:^1.0.0" in moved and "lib@npm:~1.0.0" in moved
    moved = json.loads(move("yarn", BERRY, "typescript", [], "^5.0.0", "^5.1.0"))
    assert "typescript@patch:typescript@npm%3A^5.1.0#optional!builtin<compat/typescript>" in moved


@pytest.mark.parametrize("key, name", [("web", "web"), ("web@^1", "web"), ("@a/b", "@a/b"), ("@a/b@>=1.0", "@a/b"), ("x>web", "web"), ("x@1>@a/b@2", "@a/b"), ("**/web", "web"), ("x/**/@a/b", "@a/b"), ("web@>=1 <2", "web")])
def test_what_a_rule_is_about(key, name):
    assert rule_name(key) == name


@pytest.mark.parametrize("files, expected", [
    ({"yarn.lock": CLASSIC}, Manager("yarn1", "1.22.22")), ({"yarn.lock": BERRY}, Manager("yarn", "4")), ({"yarn.lock": BERRY.replace("version: 8", "version: 6")}, Manager("yarn", "3")),
    ({"yarn.lock": BERRY, ".yarnrc.yml": "yarnPath: .yarn/releases/yarn-4.1.0.cjs\n"}, Manager("yarn", "4.1.0")),
    ({"yarn.lock": BERRY, "said": "yarn@4.5.1+sha512.ab"}, Manager("yarn", "4.5.1")), ({"yarn.lock": CLASSIC, "said": "yarn@1.22.4"}, Manager("yarn1", "1.22.22")),
    ({"pnpm-lock.yaml": PNPM}, Manager("pnpm", "10")), ({"pnpm-lock.yaml": "lockfileVersion: '6.0'\n"}, Manager("pnpm", "8")), ({"pnpm-lock.yaml": PNPM, "said": "pnpm@9.1.0"}, Manager("pnpm", "9.1.0")),
    ({"pnpm-lock.yaml": PNPM, "node_modules__.modules.yaml": "packageManager: pnpm@11.2.3\n"}, Manager("pnpm", "11.2.3")),
    ({"yarn.lock": BERRY, "said": "yarn@2.4.3"}, "Yarn 2.4.3"), ({"pnpm-lock.yaml": "lockfileVersion: 5.4\n"}, "old version of pnpm")])
def test_the_version_that_the_project_uses(tmp_path, files, expected):
    said = files.pop("said", None)
    project = folder(tmp_path, **files, **{"package.json": {}})
    if isinstance(expected, str):
        with pytest.raises(CannotTest, match=expected):
            detect(project, "", {"packageManager": said})
    else:
        assert detect(project, "", {"packageManager": said})[1] == expected


@pytest.mark.parametrize("lock, text", [("yarn.lock", CLASSIC), ("yarn.lock", BERRY + '\n"@corp/secret@npm:^1.0.0":\n  version: 1.0.0\n  resolution: "@corp/secret@npm:1.0.0"\n'),
                                        ("pnpm-lock.yaml", PNPM.replace("packages:\n", "packages:\n\n  '@corp/secret@1.0.0':\n    resolution: {integrity: sha512-aa==}\n").replace("snapshots:\n", "snapshots:\n\n  '@corp/secret@1.0.0': {}\n"))])
def test_the_copy_has_nothing_private(tmp_path, lock, text):
    project = folder(tmp_path / "project", **{lock: text, ".npmrc": "@corp:registry=https://npm.corp.example/\n//npm.corp.example/:_authToken=hush\nshamefully-hoist=true\n",
                     ".yarnrc.yml": "npmScopes:\n  corp:\n    npmRegistryServer: https://npm.corp.example\n    npmAuthToken: hush\nnodeLinker: node-modules\n",
                     "package.json": {"name": "hidden-name", "scripts": {"postinstall": "hush"}, "dependencies": {"web": "^1.0.0", "lib": "^2.0.0", "@corp/secret": "^1.0.0", "mine": "link:../mine", "fork": "me/fork"}}})
    outcome = Outcome()
    copy = Packages(project, "", [], outcome)
    copy.write(tmp_path / "copy")
    written = {p.name: p.read_text("utf-8") for p in (tmp_path / "copy").iterdir()}
    assert not any(word in "".join(written.values()) for word in ("corp", "hush", "mine", "fork", "hidden"))
    assert '"web": "^1.0.0"' in written["package.json"] and copy.leaves_out("@corp/secret") and outcome.left_out[0]["name"] == "@corp/secret"
    assert "yarn.lock" not in written or "node-modules" in written.get(managers.SETTINGS, "node-modules")
    assert lock != "pnpm-lock.yaml" or written[".npmrc"].strip() == "shamefully-hoist=true"


def test_a_public_package_that_needs_a_private_one_is_not_tested(tmp_path):
    text = CLASSIC.replace('    lib "^1.0.0"\n', '    lib "^1.0.0"\n    "@corp/secret" "^1.0.0"\n')
    with pytest.raises(CannotTest, match="web needs @corp/secret"):
        Packages(folder(tmp_path, **{"yarn.lock": text, "package.json": {"dependencies": {"web": "^1.0.0"}}}), "", [], Outcome())


@pytest.mark.parametrize("files, reason", [
    ({"pnpm-lock.yaml": PNPM, ".pnpmfile.cjs": ""}, "program of its own"), ({"pnpm-lock.yaml": PNPM, "pnpm-workspace.yaml": "patchedDependencies:\n  web: x.patch\n"}, "patches of its own"),
    ({"yarn.lock": BERRY + '\n"x@patch:x@npm%3A1#~/.yarn/patches/x.patch":\n  version: 1.0.0\n  resolution: "x@patch:x"\n'}, "patches of its own"),
    ({"yarn.lock": CLASSIC, "resolutions": {"web": "https://example.com/web.tgz"}}, "rule of its own"), ({"pnpm-lock.yaml": "a: &x [1]\nb: *x\n"}, "aliases")])
def test_projects_that_cannot_be_tested(tmp_path, files, reason):
    more = {"resolutions": files.pop("resolutions")} if "resolutions" in files else {}
    with pytest.raises(CannotTest, match=reason):
        Packages(folder(tmp_path, **files, **{"package.json": {"dependencies": {"web": "^1.0.0"}, **more}}), "", [], Outcome())


def test_the_project_s_own_folders_are_never_looked_up(tmp_path):
    files = {"package.json": {"workspaces": ["packages/*"]}, "packages__lib__package.json": {"name": "@me/lib", "version": "1.4.0"}, "packages__app__package.json": {"name": "@me/app", "dependencies": {"@me/lib": "^1.0.0", "web": "^1.0.0"}}}
    for lock, spec in ((CLASSIC, "1.4.0"), (BERRY, "workspace:*")):
        copy = Packages(folder(tmp_path, **{**files, "yarn.lock": lock}), "", [], Outcome())
        assert copy.manifests["packages/app"]["dependencies"] == {"@me/lib": spec, "web": "^1.0.0"} and copy.manifests[""]["workspaces"] == ["packages/app", "packages/lib"]


def test_the_lines_to_change(tmp_path):
    rules = "# mine\npackages: ['packages/*']\ncatalog:\n  web: ^1.0.0 # why\ncatalogs:\n  old:\n    web: 1.0.0\n"
    project = folder(tmp_path, **{"pnpm-lock.yaml": PNPM.replace("  .:\n", "  packages/a: {}\n\n  packages/b: {}\n\n  .:\n"), "pnpm-workspace.yaml": rules, "package.json": '{\n  "devDependencies": {\n    "web": "~1.0.0"\n  }\n}\n',
                     "packages__a__package.json": {"dependencies": {"web": "catalog:"}}, "packages__b__package.json": {"dependencies": {"web": "catalog:old"}}})
    edits, exact = changing.edits_for(Packages(project, "", [], Outcome()), "web", "1.2.0")
    assert not edits.by_hand and [(e.file, e.line, e.new) for e in edits.lines] == [("package.json", 3, '"web": "~1.2.0"'), ("pnpm-workspace.yaml", 4, "web: ^1.2.0 # why"), ("pnpm-workspace.yaml", 7, "web: 1.2.0")]
    assert edits.files["pnpm-workspace.yaml"][1].decode() == rules.replace("^1.0.0", "^1.2.0").replace("web: 1.0.0", "web: 1.2.0") and b'"web": "1.2.0"' in exact["package.json"]


def test_reasons_in_plain_words():
    assert "published very recently" in managers.why(" ERR_PNPM_NO_MATURE_MATCHING_VERSION  Version 2.0.0 (released 3 hours ago)")
    assert managers.why("➤ YN0000: · Yarn\n➤ YN0001: │ Error: disk is full\n") == "disk is full" and managers.why("") == "no reason was given."


# -- the real programs --------------------------------------------------------------------------

TOOLS = os.environ.get("STACKBOM_TEST_TOOLS")
VERSIONS = [("yarn1", "1.22.22"), ("yarn", "3.8.7"), ("yarn", "4.19.0"), ("pnpm", "8.15.9"), ("pnpm", "9.15.9"), ("pnpm", "10.34.10"), ("pnpm", "12.31.0")]
real = pytest.mark.skipif(not TOOLS, reason="STACKBOM_TEST_TOOLS is not set")


class Real:
    def __init__(self, kind, version, tmp_path, registry, monkeypatch):  # noqa: F811
        self.manager, self.registry, self.folder, self.store = Manager(kind, version), registry, tmp_path / "project", Store(tmp_path / "data")
        monkeypatch.setattr(managers, "data_folder", lambda: Path(TOOLS))
        address = npm.REGISTRY
        monkeypatch.setattr(npm, "REGISTRY", "https://registry.npmjs.org/")
        self.script = managers.fetch(Session(Lookups(self.store)), npm.Npm.find(), self.manager)
        monkeypatch.setattr(npm, "REGISTRY", address)
        monkeypatch.setattr(managers, "host_of", lambda url: "registry.npmjs.org" if url.startswith(("https://registry.npmjs.org/", address)) else "")
        monkeypatch.setattr("stackbom.parsers.npm.PUBLIC_HOSTS", {"registry.npmjs.org", "registry.yarnpkg.com", "127.0.0.1", address.split("/")[2]})
        home = tmp_path / "home"
        for name, value in {**self.manager.variables(str(home)), "HOME": str(home), "USERPROFILE": str(home), "LOCALAPPDATA": str(home), "XDG_DATA_HOME": str(home), "npm_config_registry": address}.items():
            if name != "YARN_RC_FILENAME":
                monkeypatch.setenv(name, value)
        monkeypatch.setattr(managers.Packages, "settings_files", self._no_waiting(managers.Packages.settings_files))
        self.work = tmp_path / "work"
        self.work.mkdir()

    @staticmethod
    def _no_waiting(real_one):  # the pretend registry does not say when something was published
        return lambda copy: {name: json.dumps({**json.loads(text), "minimumReleaseAge": 0}) if name == "pnpm-workspace.yaml" else text for name, text in real_one(copy).items()}

    def add(self, name, version, **more):
        self.registry.add(name, version, **more)
        dist = self.registry.packages[name]["versions"][version]["dist"]
        dist["tarball"] = dist["tarball"].replace("https://registry.npmjs.org/", npm.REGISTRY)

    def attempt(self, name, current, target, run_in=""):
        before = self.files()
        result = try_update(self.folder, Update("npm", name, current, target), Lookups(self.store, retry_wait=0), run=run_in)
        assert self.files() == before
        return result

    def start(self, manifest, **files):
        manifest = {"name": "app", "version": "1.0.0", "private": True, "packageManager": f"{self.manager.kind.rstrip('1')}@{self.manager.version}", **manifest}
        if self.manager.version.startswith("12."):
            del manifest["packageManager"]  # it would look for itself in the pretend registry; now it is found by what it installed
        if self.manager.kind == "pnpm":
            files.setdefault("pnpm-workspace.yaml", "packages: ['.']\nminimumReleaseAge: 0\n")
        if self.manager.kind == "yarn":
            files.setdefault(".yarnrc.yml", "nodeLinker: node-modules\n" + ("npmMinimalAgeGate: 0\n" if self.manager.version.startswith("4.") else ""))
        folder(self.folder, **{"package.json": manifest, **files})
        if self.manager.kind == "yarn":
            (self.folder / "yarn.lock").touch()
        self.install()

    def install(self):
        import subprocess
        done = subprocess.run([npm.Npm.find().node, self.script, *self.manager.install()], cwd=self.folder, capture_output=True, text=True, encoding="utf-8")
        assert done.returncode == 0, done.stdout + done.stderr

    def lock(self):
        name = "pnpm-lock.yaml" if self.manager.kind == "pnpm" else "yarn.lock"
        return Locked(self.manager.kind, (self.folder / name).read_text("utf-8"))

    def files(self):
        return {p.relative_to(self.folder).as_posix(): p.read_bytes() for p in self.folder.rglob("*") if p.is_file() and "node_modules" not in p.parts and p.name != "install-state.gz"}

    def installed(self, name):
        return json.loads((self.folder / "node_modules" / name / "package.json").read_text())["version"]


@pytest.fixture(params=VERSIONS, ids=lambda v: "-".join(v))
def shop(request, tmp_path, registry, monkeypatch):  # noqa: F811
    return Real(*request.param, tmp_path, registry, monkeypatch)


@real
def test_test_install_and_undo(shop, monkeypatch):
    shop.add("lib", "1.0.0")
    shop.add("web", "1.0.0", dependencies={"lib": "^1.0.0"})
    shop.start({"dependencies": {"web": "^1.0.0"}, "scripts": {"test": "node test.js"}}, **{"test.js": "require('web/package.json'); console.log('1 passing')\n"})
    shop.add("lib", "2.0.0")
    shop.add("web", "1.2.0", dependencies={"lib": "^2.0.0"})
    shop.add("web", "1.3.0")  # newer than the one that is tested; it must not be chosen
    before = shop.files()
    result = shop.attempt("web", "1.0.0", "1.2.0", run_in="here")
    assert (result["status"], result["reasons"]) == ("passes", []) and [(c["name"], c["from"], c["to"]) for c in result["changes"]] == [("lib", "1.0.0", "2.0.0")]
    project = shop.store.add_project(shop.folder)
    trial = shop.store.trial(project, shop.store.save_trial(project, result))
    monkeypatch.setattr(change, "try_update", lambda *_: {**result, "status": "fits"})
    steps = change.guide(shop.folder, trial)
    assert steps["install"] and [e["new"] for e in steps["edits"]] == ['"web": "^1.2.0"']
    number = change.install(shop.store, shop.folder, project, trial, steps["id"])
    assert shop.lock().by_name() == {"web": {"1.2.0"}, "lib": {"2.0.0"}} and shop.installed("web") == "1.2.0" and '"web": "^1.2.0"' in (shop.folder / "package.json").read_text()
    assert change.guide(shop.folder, trial)["done"]
    change.undo(shop.store, shop.folder, project, number)
    assert shop.files() == before and shop.installed("web") == "1.0.0"


@real
def test_a_package_that_comes_in_through_others(shop, monkeypatch):
    shop.add("lib", "1.0.0")
    shop.add("web", "1.0.0", dependencies={"lib": "^1.0.0"})
    shop.start({"dependencies": {"web": "^1.0.0"}, "scripts": {"test": "node -e 0"}})
    shop.add("lib", "1.1.0")
    shop.add("lib", "1.2.0")
    shop.add("lib", "2.0.0")
    before = shop.files()
    blocked = shop.attempt("lib", "1.0.0", "2.0.0")
    assert blocked["status"] == "blocked" and "web 1.0.0 needs lib ^1.0.0" in blocked["reasons"][0]
    result = shop.attempt("lib", "1.0.0", "1.1.0", run_in="here")
    assert (result["status"], result["reasons"]) == ("passes", [])
    project = shop.store.add_project(shop.folder)
    trial = shop.store.trial(project, shop.store.save_trial(project, result))
    monkeypatch.setattr(change, "try_update", lambda *_: {**result, "status": "fits"})
    number = change.install(shop.store, shop.folder, project, trial, change.guide(shop.folder, trial)["id"])
    assert shop.lock().by_name() == {"web": {"1.0.0"}, "lib": {"1.1.0"}} and {n: d for n, d in shop.files().items() if "lock" not in n} == {n: d for n, d in before.items() if "lock" not in n}
    change.undo(shop.store, shop.folder, project, number)
    assert shop.files() == before


@real
def test_a_package_next_to_it_does_not_accept_it(shop):
    shop.add("web", "1.0.0")
    shop.add("plugin", "1.0.0", peerDependencies={"web": "^1.0.0"})
    shop.start({"dependencies": {"web": "1.0.0", "plugin": "1.0.0"}})
    shop.add("web", "2.0.0")
    result = shop.attempt("web", "1.0.0", "2.0.0")
    assert result["status"] == "blocked" and "plugin 1.0.0 needs web ^1.0.0" in result["reasons"][0]
    missing = shop.attempt("web", "1.0.0", "9.0.0")
    assert missing["status"] == "untested" and "was not found" in missing["reasons"][0]


@real
def test_when_more_changes_than_was_tested_everything_is_put_back(shop, monkeypatch):
    shop.add("web", "1.0.0")
    shop.start({"dependencies": {"web": "^1.0.0"}, "scripts": {"test": "node -e 0"}})
    shop.add("surprise", "1.0.0")
    shop.add("web", "1.2.0", dependencies={"surprise": "^1.0.0"})
    result = {**shop.attempt("web", "1.0.0", "1.2.0", run_in="here"), "changes": []}
    before, project = shop.files(), shop.store.add_project(shop.folder)
    trial = shop.store.trial(project, shop.store.save_trial(project, result))
    monkeypatch.setattr(change, "try_update", lambda *_: {**result, "status": "fits"})
    with pytest.raises(CannotChange, match="surprise 1.0.0.*Everything was put back"):
        change.install(shop.store, shop.folder, project, trial, change.guide(shop.folder, trial)["id"])
    assert shop.files() == before and shop.installed("web") == "1.0.0"
