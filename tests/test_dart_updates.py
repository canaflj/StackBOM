"""Testing and making Flutter/Dart updates, with a pretend pub that treats the files as the real one does."""
import json
import threading
from pathlib import Path

import pytest
import yaml

from stackbom import change
from stackbom.change import CannotChange
from stackbom.change import dart as change_dart
from stackbom.change.dart import new_range, pubspec_edits
from stackbom.files import Project
from stackbom.lookups import Lookups
from stackbom.store import Store
from stackbom.trial import Cancelled, CannotTest, Outcome, Update, dart, places, suite, try_update

PUBSPEC = """name: shop
environment:
  sdk: ^3.0.0
dependencies:
  flutter:
    sdk: flutter
  web: ^1.0.0  # keep
  other: "1.0.0"
dev_dependencies:
  lints: any
flutter:
  uses-material-design: true
  assets: [a.png]
"""


def lock(**packages):
    entry = '  {0}:\n    dependency: transitive\n    description:\n      name: {0}\n      sha256: "ab"\n      url: "https://pub.dev"\n    source: hosted\n    version: "{1}"\n'
    return "packages:\n" + "".join(entry.format(n, v) for n, v in packages.items()) + "sdks:\n  flutter: \">=3.0.0\"\n"


@pytest.mark.parametrize("spec, version, answer", [
    ("^1.2.0", "1.9.0", True), ("^1.2.0", "2.0.0", False), ("^0.19.0", "0.20.2", False), ("^0.19.0", "0.19.5", True), (">=1.0.0 <2.0.0", "1.5.0", True), (">=1.0.0 <2.0.0", "2.0.0", False),
    ("1.0.0", "1.0.0", True), ("1.0.0", "1.0.1", False), ("any", "9.0.0", True), ("", "9.0.0", True), ("nonsense", "1.0.0", False), (">1.0.0", "1.0.0", False), ("<=1.0.0", "1.0.0", True)])
def test_ranges(spec, version, answer):
    assert dart.allows(spec, version) == answer


@pytest.mark.parametrize("old, new", [("^1.0.0", "^2.0.0"), ("1.0.0", "2.0.0"), ("any", "any"), ("", ""), (">=1.0.0 <3.0.0", ">=2.0.0 <3.0.0"), (">=1.0.0 <2.0.0", "^2.0.0")])
def test_new_ranges(old, new):
    assert new_range(old, "2.0.0") == new


class Pub:
    """Takes exact versions and overrides as asked, keeps what the lockfile has, and refuses what does not fit."""

    def __init__(self, folder):
        self.folder, self.calls, self.fail, self.also, self.stop, self.saw = folder, [], "", {}, None, []

    def __call__(self, session, command, folder, variables, out, errors=True):
        session.check()
        self.calls.append(command)
        folder = Path(folder)
        if self.stop and folder == self.folder:
            self.stop.set()
            self.stop = None
        if self.fail and folder == self.folder:
            return 1, self.fail
        manifest = yaml.safe_load((folder / "pubspec.yaml").read_text())
        self.saw.append(manifest)
        path = folder / "pubspec.lock"
        have = dart.versions(path) if path.exists() else {}
        extra = folder / "pubspec_overrides.yaml"
        forced = yaml.safe_load(extra.read_text())["dependency_overrides"] if extra.exists() else {}
        for name, spec in {**manifest["dependencies"], **manifest["dev_dependencies"]}.items():
            if isinstance(spec, dict):
                continue
            spec = spec or "any"
            if name == "web" and "3.0.0" in spec:
                return 1, "Resolving dependencies...\nBecause shop depends on web 3.0.0 which depends on other ^2.0.0, version solving failed.\n\nYou can try the following"
            if name not in have or not dart.allows(spec, have[name]) and name not in forced:
                have[name] = spec.strip("^") if spec[0] in "^0123456789" else "1.0.0"
                if name == "web" and have[name].startswith("2"):
                    have["fresh"] = "1.0.0"
        have.update(forced)
        if forced and folder == self.folder:
            have.update(self.also)
        path.write_text(lock(**have))
        return 0, "Changed"


@pytest.fixture
def shop(tmp_path, monkeypatch):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "pubspec.yaml").write_text(PUBSPEC)
    (folder / "pubspec.lock").write_text(lock(web="1.0.0", other="1.0.0", lints="1.0.0"))
    pub = Pub(folder)
    monkeypatch.setattr(dart, "run", pub)
    monkeypatch.setattr(change_dart, "run", pub)
    monkeypatch.setattr(dart.Tools, "find", classmethod(lambda cls, needs: cls(Path("dart"), Path("flutter") if needs else None)))
    store = Store(tmp_path / "data")
    number = store.add_project(folder)

    def attempt(name="web", target="2.0.0", exclude=(), run=""):
        before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        result = try_update(folder, Update("dart", name, "1.0.0", target, ""), Lookups(store), exclude, run=run)
        assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before
        return result

    def tested():
        return store.trial(number, store.save_trial(number, {**attempt(), "status": "passes", "ran": "here"}))

    def install(trial, cancel=None):
        return change.install(store, folder, number, trial, change.guide(folder, trial)["id"], cancel=cancel)

    def files():
        return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    shop = type("Shop", (), {})()
    shop.folder, shop.pub, shop.store, shop.number, shop.attempt, shop.tested, shop.install, shop.files = folder, pub, store, number, attempt, tested, install, files
    return shop


def test_it_fits(shop):
    result = shop.attempt()
    assert (result["status"], result["changes"]) == ("fits", [{"name": "fresh", "from": None, "to": "1.0.0", "why": ""}])
    assert any("asks for web ^1.0.0" in n for n in result["notes"]) and places("dart", "registry", [("app/pubspec.lock", "dart", "pubspec.lock")], ["app/pubspec.lock"]) == ["app"]


def test_it_does_not_fit(shop):
    result = shop.attempt(target="3.0.0")
    assert result["status"] == "blocked" and result["reasons"] == ["Because shop depends on web 3.0.0 which depends on other ^2.0.0, version solving failed."]


def test_a_package_the_project_does_not_ask_for(shop):
    (shop.folder / "pubspec.lock").write_text(lock(web="1.0.0", other="1.0.0", lints="1.0.0", deep="1.0.0"))
    result = shop.attempt("deep", "1.1.0")
    assert result["status"] == "fits" and any("does not ask for deep itself" in n for n in result["notes"])


def test_private_packages_are_never_sent(shop):
    (shop.folder / "pubspec.yaml").write_text(PUBSPEC + "dependency_overrides:\n  secret:\n    git: https://example.com/secret.git\n  inside:\n    hosted: https://pub.example.com\n    version: ^1.0.0\n")
    result = shop.attempt(exclude=["other"])
    assert {e["name"] for e in result["left_out"]} == {"secret", "inside", "other"}
    assert not any(word in json.dumps(shop.pub.saw) for word in ("secret", "inside", "other", "a.png"))
    assert shop.attempt("other", exclude=["other"])["status"] == "untested"


@pytest.mark.parametrize("name, target", [("web", "2.0"), ("web", "../x"), ("we b", "2.0.0"), ("--help", "2.0.0"), ("web", "^2.0.0")])
def test_odd_names_and_versions(shop, name, target):
    assert shop.attempt(name, target)["status"] == "untested" and not shop.pub.calls


def test_docker_is_not_offered(shop):
    result = shop.attempt(run="docker")
    assert result["status"] == "untested" and "no official Docker image" in result["reasons"][0]


def test_a_yaml_file_that_never_ends(shop):
    text = "a: &a [1,1,1,1,1,1,1,1,1]\n" + "".join(f"{chr(98 + i)}: &{chr(98 + i)} [{','.join('*' + chr(97 + i) for _ in range(9))}]\n" for i in range(9))
    copy = dart.Copy(Project(shop.folder), "", [], Outcome())
    (shop.folder / "pubspec.yaml").write_text(PUBSPEC + text)
    with pytest.raises(CannotTest, match="too large"):
        copy._rest("")


def test_install_and_undo(shop):
    before, trial = shop.files(), shop.tested()
    steps = change.guide(shop.folder, trial)
    assert steps["install"] and steps["commands"] == ["flutter pub get"] and [(e["line"], e["new"]) for e in steps["edits"]] == [(7, "web: ^2.0.0  # keep")]
    number = shop.install(trial)
    after = shop.files()
    assert after["pubspec.yaml"] == before["pubspec.yaml"].replace(b"web: ^1.0.0", b"web: ^2.0.0") and set(after) == set(before)
    assert dart.versions(shop.folder / "pubspec.lock") == {"web": "2.0.0", "other": "1.0.0", "lints": "1.0.0", "fresh": "1.0.0"} and change.guide(shop.folder, trial)["done"]
    change.undo(shop.store, shop.folder, shop.number, number)
    assert shop.files() == before


def test_other_versions_than_in_the_test_are_put_back(shop):
    before, trial = shop.files(), shop.tested()
    shop.pub.also = {"lints": "1.0.5"}
    with pytest.raises(CannotChange, match="lints 1.0.5.*Everything was put back"):
        shop.install(trial)
    assert shop.files() == before


def test_stopping_puts_everything_back(shop):
    before, trial = shop.files(), shop.tested()
    shop.pub.stop = cancel = threading.Event()
    with pytest.raises(Cancelled):
        shop.install(trial, cancel)
    assert shop.files() == before


def test_undo_after_a_power_cut_and_later_work(shop):
    before, trial = shop.files(), shop.tested()
    number = shop.install(trial)
    (shop.folder / "pubspec_overrides.yaml").write_text("# Made by StackBOM for a moment\n")
    (shop.store.folder / "undo" / str(number) / "after.json").unlink()
    shop.store.end_update(number, "running")
    shop.store.interrupted()
    (shop.folder / "pubspec.yaml").write_text((shop.folder / "pubspec.yaml").read_text() + "# mine\n")
    change.undo(shop.store, shop.folder, shop.number, number)
    assert shop.files() == {**before, "pubspec.yaml": before["pubspec.yaml"] + b"# mine" + before["pubspec.yaml"][-1:] if b"\r" not in before["pubspec.yaml"] else before["pubspec.yaml"] + b"# mine\r\n"}


def test_undo_does_not_lose_a_newer_lockfile(shop):
    number = shop.install(shop.tested())
    (shop.folder / "pubspec.lock").write_text(lock(web="2.0.0", mine="1.0.0"))
    with pytest.raises(CannotChange, match="pubspec.lock was changed after"):
        change.undo(shop.store, shop.folder, shop.number, number)


@pytest.mark.parametrize("text, reason", [
    (PUBSPEC + "dependency_overrides:\n  web: 1.0.0\n", "rule of its own"), (PUBSPEC.replace("  web: ^1.0.0  # keep", "  web:\n    version: ^1.0.0"), "by hand")])
def test_cases_that_are_left_to_the_user(shop, text, reason):
    trial = shop.tested()
    (shop.folder / "pubspec.yaml").write_text(text)
    steps = change.guide(shop.folder, trial)
    assert not steps["install"] and reason in steps["problem"] and steps["commands"]


def test_a_file_of_the_users_own_is_kept(shop):
    trial = shop.tested()
    (shop.folder / "pubspec_overrides.yaml").write_text("dependency_overrides:\n  other: 1.0.0\n")
    assert "rule of its own" in change.guide(shop.folder, trial)["problem"] and (shop.folder / "pubspec_overrides.yaml").exists()


def test_the_projects_own_packages_are_changed_too(tmp_path):
    for name, text in {"pubspec.yaml": "name: a\ndependencies:\n  web: ^1.0.0\n  b:\n    path: packages/b\n", "packages/b/pubspec.yaml": "name: b\ndev_dependencies:\n  web: '1.0.0'\n"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(text.encode())
    found = pubspec_edits(dart.Copy(Project(tmp_path), "", [], Outcome()), "web", "2.0.0")
    assert [(e.file, e.new) for e in found.lines] == [("pubspec.yaml", "web: ^2.0.0"), ("packages/b/pubspec.yaml", "web: '2.0.0'")]


def test_reading_the_results():
    def event(**more):
        return json.dumps(more)
    text = "\n".join([event(suite={"id": 0, "path": "C:\\x\\test\\a_test.dart"}, type="suite"), event(suite={"id": 1, "path": "/x/test/b_test.dart"}, type="suite"),
                      event(test={"id": 1, "name": "loading C:/x/test/a_test.dart", "suiteID": 0}, type="testStart"), event(testID=1, result="success", hidden=True, type="testDone"),
                      event(test={"id": 2, "name": "adds", "suiteID": 0}, type="testStart"), event(testID=2, result="success", skipped=False, hidden=False, type="testDone"),
                      event(test={"id": 3, "name": "later", "suiteID": 0}, type="testStart"), event(testID=3, result="success", skipped=True, hidden=False, type="testDone"),
                      event(test={"id": 4, "name": "loading /x/test/b_test.dart", "suiteID": 1}, type="testStart"), event(testID=4, error="does not compile", type="error"),
                      event(testID=4, result="error", hidden=False, type="testDone"), '{"broken', "noise", '[{"event":"x"}]'])
    assert list(dart.results(text, "")) == [("test/a_test.dart::adds", "passed", ""), ("test/a_test.dart::later", "skipped", ""), ("test/b_test.dart", "failed", "does not compile")]


def test_what_flutter_builds_is_not_copied(shop, tmp_path):
    for name in ("build/app/big.apk", "android/app/build.gradle.kts", "android/app/build/x.dex", "lib/main.dart", "tools/build/keep.dart"):
        (shop.folder / name).parent.mkdir(parents=True, exist_ok=True)
        (shop.folder / name).write_text("x")
    from stackbom.trial import Session
    suite._copy(Project(shop.folder), "", tmp_path / "copy", Outcome(), Session(Lookups(shop.store)))
    assert {p.relative_to(tmp_path / "copy").as_posix() for p in (tmp_path / "copy").rglob("*") if p.is_file()} == {"pubspec.yaml", "pubspec.lock", "android/app/build.gradle.kts", "lib/main.dart", "tools/build/keep.dart"}
