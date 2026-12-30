"""Updates of Android and other Gradle projects, with a pretend Gradle and pretend Maven repositories."""
import sys

import pytest

from stackbom import change
from stackbom.change import CannotChange, gradle as changing  # noqa: F401  (loaded before anything is guarded)
from stackbom.files import Project
from stackbom.lookups import Lookups
from stackbom.store import Store
from stackbom.trial import Update, gradle, places, try_update

CATALOG = """[versions]
agp = "9.1.1"
okio = "3.9.1"  # files
room = "2.6.1"
[libraries]
okio = { module = "com.squareup.okio:okio", version.ref = "okio" }
room-runtime = { group = "androidx.room", name = "room-runtime", version.ref = "room" }
room-compiler = { module = "androidx.room:room-compiler", version.ref = "room" }
gson = "com.google.code.gson:gson:2.10"
[plugins]
android = { id = "com.android.application", version.ref = "agp" }
"""
FILES = {
    "settings.gradle.kts": 'include(":app")\n', "build.gradle.kts": 'plugins { alias(libs.plugins.android) apply false }\n', "gradle/libs.versions.toml": CATALOG,
    "gradle.properties": "coilVersion=2.5.0\nother=2.5.0\n", "gradle/wrapper/gradle-wrapper.jar": "jar", "local.properties": "sdk.dir=/sdk\nMAPS_KEY=secret\n",
    "app/build.gradle.kts": """plugins { alias(libs.plugins.android) }
val junitVersion = "4.13.1"
// implementation("org.slf4j:slf4j-api:1.0")
dependencies {
    implementation(libs.okio)
    implementation(libs.room.runtime)
    kapt(libs.room.compiler)
    implementation(libs.gson)
    implementation("org.slf4j:slf4j-api:2.0.13")
    implementation(kotlin("reflect", "2.0.0"))
    testImplementation("junit:junit:$junitVersion")
}
""",
    "web/build.gradle": """ext.slfVersion = '1.7.0'
dependencies {
    implementation "io.coil-kt:coil:${coilVersion}"
    implementation group: 'org.assertj', name: 'assertj-core', version: '3.20.0'
}
""",
    "app/src/test/java/a/ATest.java": "class ATest {}", "app/src/androidTest/java/a/B.java": "class B {}"}
# What the pretend Gradle does: tests pass, unless the version in the catalog makes it fail.
GRADLE = """
import re, sys
from pathlib import Path
here = Path(sys.argv[1])
okio = re.search('okio = "([^"]+)"', (here / "gradle/libs.versions.toml").read_text())[1]
assert (here / "local.properties").read_text() == "sdk.dir=/sdk\\n"
def report(kind, bad):
    path = here / "app/build/test-results" / kind / "TEST-a.xml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'<testsuite><testcase classname="a.ATest" name="one"/><testcase classname="a.ATest" name="two">{"<failure message=no>why</failure>".replace("no", chr(34) + "no" + chr(34)) if bad else ""}</testcase></testsuite>')
if okio == "4.0.0":
    print("e: file:///copy/A.kt:3:5 Unresolved reference 'gone'.\\n\\nFAILURE: Build failed with an exception.\\n\\n* What went wrong:\\nExecution failed for task ':app:compileDebugKotlin'.\\n> Compilation error. See log for more details\\n\\n* Try:\\n> Run with --info")
    sys.exit(1)
report("testDebugUnitTest", okio == "3.5.0")
report("testReleaseUnitTest", False)
if okio == "3.5.0":
    print("* What went wrong:\\nExecution failed for task ':app:testDebugUnitTest'.\\n> There were failing tests. See the report\\n\\n* Try:")
    sys.exit(1)
"""


@pytest.fixture
def app(tmp_path, monkeypatch):
    folder, asked = tmp_path / "project", []

    def write(files):
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, newline="")

    def exists(lookups, group, artifact, file):
        asked.append(f"{group}:{artifact}/{file}")
        return None if file.startswith("9.9") or artifact == "room-compiler" and file.startswith("2.7") else object()
    monkeypatch.setattr(Lookups, "_maven_file", exists)
    monkeypatch.setattr(Lookups, "request", lambda *_, **__: None)
    script = tmp_path / "gradle.py"
    script.write_text(GRADLE)
    real = gradle.command
    monkeypatch.setattr(gradle, "command", lambda copy, plan: ([sys.executable, str(script), str(copy / plan.root)], {}))
    write(FILES)
    store = Store(tmp_path / "data")
    number = store.add_project(folder)

    def files():
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def attempt(name, current, target, run="", ecosystem="maven", place="app", exclude=()):
        before = files()
        result = try_update(folder, Update(ecosystem, name, current, target, place), Lookups(store), exclude, run=run)
        assert files() == before
        return result
    app = type("App", (), {})()
    app.folder, app.write, app.files, app.attempt, app.store, app.number, app.asked, app.command = folder, write, files, attempt, store, number, asked, real
    return app


@pytest.mark.parametrize("name, current, target, file, new", [
    ("com.squareup.okio:okio", "3.9.1", "3.10.0", "gradle/libs.versions.toml", 'okio = "3.10.0"  # files'),
    ("com.google.code.gson:gson", "2.10", "2.11", "gradle/libs.versions.toml", 'gson = "com.google.code.gson:gson:2.11"'),
    ("junit:junit", "4.13.1", "4.13.2", "app/build.gradle.kts", 'val junitVersion = "4.13.2"'),
    ("org.slf4j:slf4j-api", "2.0.13", "2.0.17", "app/build.gradle.kts", 'implementation("org.slf4j:slf4j-api:2.0.17")'),
    ("org.jetbrains.kotlin:kotlin-reflect", "2.0.0", "2.1.0", "app/build.gradle.kts", 'implementation(kotlin("reflect", "2.1.0"))'),
    ("io.coil-kt:coil", "2.5.0", "2.6.0", "gradle.properties", "coilVersion=2.6.0"),
    ("org.assertj:assertj-core", "3.20.0", "3.21.0", "web/build.gradle", "implementation group: 'org.assertj', name: 'assertj-core', version: '3.21.0'")])
def test_the_version_is_found_wherever_it_is_written(app, read_only, name, current, target, file, new):
    assert app.attempt(name, current, target)["status"] == "fits"
    steps = change.guide(app.folder, {"ecosystem": "maven", "name": name, "from": current, "to": target, "place": "app", "status": "passes", "changes": [], "ran": "here"})
    assert [(e["file"], e["new"]) for e in steps["edits"]] == [(file, new)] and steps["install"] and steps["tool"] == "Gradle"


def test_a_plugin(app):
    assert app.attempt("com.android.application", "9.1.1", "9.2.1", ecosystem="gradle")["status"] == "fits"
    assert app.asked == ["com.android.application:com.android.application.gradle.plugin/9.2.1/com.android.application.gradle.plugin-9.2.1.pom"]


def test_packages_with_the_same_version_setting_change_too(app):
    result = app.attempt("androidx.room:room-runtime", "2.6.1", "2.8.0")
    assert result["status"] == "fits" and [(c["name"], c["from"], c["to"]) for c in result["changes"]] == [("androidx.room:room-compiler", "2.6.1", "2.8.0")]
    result = app.attempt("androidx.room:room-runtime", "2.6.1", "2.7.0")
    assert result["status"] == "blocked" and "there is no androidx.room:room-compiler 2.7.0" in result["reasons"][0]


def test_private_packages_are_never_sent(app):
    assert app.attempt("androidx.room:room-runtime", "2.6.1", "2.8.0", exclude=["androidx.room:room-compiler"])["status"] == "untested" and not app.asked


@pytest.mark.parametrize("name, current, target, files, reason", [
    ("com.squareup.okio:okio", "3.9.1", "9.9", {}, "was not found"), ("com.squareup.okio:okio", "3.0", "3.1", {}, "do not ask for"), ("com.squareup.okio:okio", "3.9.1", '3"; evil', {}, "not a valid"),
    ("../../x:y", "1", "2", {}, "not a valid"), ("org.slf4j:slf4j-api", "2.0.13", "2.0.17", {"web/build.gradle": "dependencies { implementation 'org.slf4j:slf4j-api:1.0' }"}, "more than one version"),
    ("com.squareup.okio:okio", "3.9.1", "3.10.0", {"gradle/verification-metadata.xml": "<x/>"}, "checksums"), ("com.squareup.okio:okio", "3.9.1", "3.10.0", {"app/gradle.lockfile": ""}, "dependency locking"),
    ("com.squareup.okio:okio", "3.9.1", "3.10.0", {"app/build.gradle.kts": 'plugins { id("dev.flutter.flutter-gradle-plugin") }\ndependencies { implementation(libs.okio) }'}, "Flutter app"),
    ("com.x:bom", "1", "2", {}, "not written in the build files")])
def test_no_answer(app, name, current, target, files, reason):
    app.write(files)
    result = app.attempt(name, current, target)
    assert result["status"] == "untested" and reason in result["reasons"][0]


def test_building_and_testing(app):
    result = app.attempt("com.squareup.okio:okio", "3.9.1", "3.10.0", run="here")
    assert result["status"] == "passes" and result["after"] == {"passed": 2, "failed": 0, "skipped": 0}
    assert any("androidTest" in n for n in result["notes"]) and any("local.properties" in n for n in result["notes"])
    result = app.attempt("com.squareup.okio:okio", "3.9.1", "3.5.0", run="here")  # one kind of build fails, the other does not
    assert result["status"] == "breaks" and [b["name"] for b in result["broken"]] == ["app: a.ATest::two"]
    result = app.attempt("com.squareup.okio:okio", "3.9.1", "4.0.0", run="here")
    assert result["status"] == "breaks" and [(b["name"], b["message"]) for b in result["broken"]] == [("Build the app", "copy/A.kt:3:5 Unresolved reference 'gone'.")]


def test_an_app_that_does_not_build_today(app):
    app.write({"gradle/libs.versions.toml": CATALOG.replace("3.9.1", "4.0.0")})
    result = app.attempt("com.squareup.okio:okio", "4.0.0", "3.10.0", run="here")
    assert result["status"] == "untested" and "could not be built as it is now" in " ".join(result["reasons"])


def test_without_tests_it_is_only_built(app):
    (app.folder / "app/src/test/java/a/ATest.java").unlink()
    result = app.attempt("com.squareup.okio:okio", "3.9.1", "3.10.0", run="here")
    assert result["status"] == "loads" and any("does the app still build" in n for n in result["notes"])


def test_docker_is_not_offered(app):
    assert "no official Docker image" in app.attempt("com.squareup.okio:okio", "3.9.1", "3.10.0", run="docker")["reasons"][0]


def test_the_projects_own_gradle_is_started(app, tmp_path, monkeypatch):
    java = tmp_path / "jdk/bin" / ("java.exe" if sys.platform == "win32" else "java")
    java.parent.mkdir(parents=True)
    java.write_text("")
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "jdk"))
    monkeypatch.setenv("MY_SECRET", "x")
    command, variables = app.command(app.folder, gradle.Plan("", {}, True, True))
    assert command[0] == str(java) and "org.gradle.wrapper.GradleWrapperMain" in command and command[command.index("assembleDebug") + 1] == "test"
    assert "MY_SECRET" not in variables and variables["GRADLE_USER_HOME"]


def test_install_and_undo(app, read_only):
    result = app.attempt("androidx.room:room-runtime", "2.6.1", "2.8.0", run="here")
    trial = app.store.trial(app.number, app.store.save_trial(app.number, result))
    before = app.files()
    with read_only():
        steps = change.guide(app.folder, trial)
    assert steps["install"] and steps["edits"] == [{"file": "gradle/libs.versions.toml", "line": 4, "old": 'room = "2.6.1"', "new": 'room = "2.8.0"'}] and steps["folder"] == str(app.folder)
    number = change.install(app.store, app.folder, app.number, trial, steps["id"])
    after = app.files()
    assert [k for k in after if after[k] != before[k]] == ["gradle/libs.versions.toml"] and change.guide(app.folder, trial)["done"]
    catalog = app.folder / "gradle/libs.versions.toml"
    catalog.write_bytes(catalog.read_bytes() + b"# mine\n")  # later work stays
    change.undo(app.store, app.folder, app.number, number)
    assert catalog.read_bytes() == before["gradle/libs.versions.toml"] + b"# mine\n"


def test_undo_does_not_lose_a_newer_version(app):
    trial = app.store.trial(app.number, app.store.save_trial(app.number, app.attempt("com.squareup.okio:okio", "3.9.1", "3.10.0", run="here")))
    number = change.install(app.store, app.folder, app.number, trial, change.guide(app.folder, trial)["id"])
    app.write({"gradle/libs.versions.toml": CATALOG.replace("3.9.1", "3.11.0")})
    with pytest.raises(CannotChange, match="changed after this update"):
        change.undo(app.store, app.folder, app.number, number)


def test_windows_line_endings_stay(app):
    app.write({"gradle/libs.versions.toml": CATALOG.replace("\n", "\r\n")})
    plan, _ = gradle.prepare(Project(app.folder), Update("maven", "com.squareup.okio:okio", "3.9.1", "3.10.0", ""))
    assert plan.files["gradle/libs.versions.toml"][1].decode() == CATALOG.replace("3.9.1", "3.10.0").replace("\n", "\r\n")


def test_places():
    inputs = [("gradle/libs.versions.toml", "maven", "version catalog"), ("app/build.gradle.kts", "maven", "build file"), ("app/libs/x.jar", "maven", "Local library")]
    assert places("maven", "registry", inputs, ["app/build.gradle.kts", "gradle/libs.versions.toml"]) == [""]
    assert places("maven", "private", inputs, ["app/build.gradle.kts"]) == places("maven", "registry", inputs, ["app/libs/x.jar"]) == []


def test_reading_what_went_wrong():
    text = "* What went wrong:\nA problem occurred configuring root project 'x'.\n> Could not resolve all files\n   > Could not find a:b:9.\n\n* Try:\n"
    assert gradle.why(text) == ["Could not resolve all files Could not find a:b:9."] and gradle.build_failed(text)
    assert not gradle.build_failed("Execution failed for task ':app:testDebugUnitTest'.") and gradle.why("fine") == []
