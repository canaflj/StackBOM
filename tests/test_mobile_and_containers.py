"""Flutter, Gradle and Docker: online checks, privacy and files made to cause trouble."""
import time

import httpx
import pytest

from stackbom.export.cyclonedx import purl
from stackbom.lookups import Lookups
from stackbom.models import Component, Result
from stackbom.parsers.gradle import without_comments
from stackbom.store import Store
from test_safety import names, write


def metadata(release, *versions):
    return f"<metadata><versioning><release>{release}</release><versions>{''.join(f'<version>{v}</version>' for v in versions)}</versions></versioning></metadata>"


@pytest.fixture
def web(tmp_path):
    """A pretend internet: address -> text (or data). Remembers what it was asked."""
    pages, sent = {}, []

    def answer(request):
        sent.append(str(request.url) + " " + request.content.decode())
        if request.url.path == "/v1/querybatch":
            import json
            return httpx.Response(200, json={"results": [{} for _ in json.loads(request.content)["queries"]]})
        page = pages.get(str(request.url))
        return httpx.Response(404) if page is None else httpx.Response(200, text=page) if isinstance(page, str) else httpx.Response(200, json=page)

    def check(*components):
        result = Result()
        for c in components:
            result.add(c)
        return {k[1]: f for k, f in Lookups(Store(tmp_path / "data"), httpx.Client(transport=httpx.MockTransport(answer)), retry_wait=0).run(result).items()}
    check.pages, check.sent = pages, sent
    return check


def test_dart_facts(web):
    api = "https://pub.dev/api/packages/"
    web.pages.update({f"{api}http": {"latest": {"version": "1.2.0", "pubspec": {"description": "Web calls"}}, "versions": [{"version": "1.0.0", "retracted": True}, {"version": "1.2.0"}]},
                      f"{api}http/versions/1.0.0/score": {"tags": ["license:bsd-3-clause", "license:osi-approved"]},
                      f"{api}old": {"latest": {"version": "2.0.0"}, "isDiscontinued": True, "replacedBy": "new"}, f"{api}old/versions/1.0.0/score": {"tags": ["is:obsolete"]},
                      f"{api}old/score": {"tags": ["license:mit"]}})
    facts = web(Component("dart", "http", "1.0.0"), Component("dart", "old", "1.0.0"), Component("dart", "flutter", None, origin="sdk"))
    assert (facts["http"].latest, facts["http"].licence, facts["http"].summary, facts["http"].deprecated) == ("1.2.0", "BSD-3-Clause", "Web calls", "Withdrawn by its authors")
    assert (facts["old"].licence, facts["old"].deprecated) == ("MIT (stated by the latest version)", "Discontinued by its authors. Use new instead")
    assert facts["flutter"].reason == "Comes with the SDK" and not any("flutter" in s for s in web.sent)


def test_maven_facts(web):
    central, google = "https://repo1.maven.org/maven2/", "https://dl.google.com/android/maven2/"
    web.pages.update({
        f"{central}org/x/lib/maven-metadata.xml": metadata("3.0.0-beta1", "1.0", "2.0", "2.10", "3.0.0-beta1", "20040101"),
        f"{central}org/x/lib/1.0/lib-1.0.pom": '<project xmlns="http://maven.apache.org/POM/4.0.0"><parent><groupId>org.x</groupId><artifactId>top</artifactId><version>7</version></parent><description>A lib</description></project>',
        f"{central}org/x/top/7/top-7.pom": "<project><licenses><license><name>The Apache Software License, Version 2.0</name></license></licenses></project>",
        f"{google}androidx/a/b/maven-metadata.xml": metadata("1.1", "1.0", "1.1"),
        f"{central}com/google/guava/guava/maven-metadata.xml": metadata("33.0-jre", "33.0-jre", "33.0-android", "32.0-android"),
        f"{google}com/android/application/com.android.application.gradle.plugin/maven-metadata.xml": metadata("9.0-alpha1", "8.0", "9.0-alpha1")})
    facts = web(Component("maven", "org.x:lib", "1.0"), Component("maven", "androidx.a:b", "1.0"), Component("maven", "com.google.guava:guava", "32.0-android"),
                Component("gradle", "com.android.application", "8.0"), Component("maven", "org.x:none", "1.0"))
    assert (facts["org.x:lib"].latest, facts["org.x:lib"].licence, facts["org.x:lib"].summary) == ("2.10", "The Apache Software License, Version 2.0", "A lib")
    assert facts["androidx.a:b"].latest == "1.1" and facts["com.google.guava:guava"].latest == "33.0-android"
    plugin = facts["com.android.application"]
    assert (plugin.latest, plugin.status, plugin.reason) == ("8.0", "unchecked", "Build plugins cannot be checked for vulnerabilities")
    assert facts["org.x:none"].latest_reason == "Not in the public registry" and facts["org.x:none"].status == "clear"
    assert not any("dl.google.com" in s and "org/x" in s for s in web.sent)


@pytest.mark.parametrize("page", ['<!DOCTYPE x [<!ENTITY a "aaaa">]><metadata>&a;</metadata>', "<metadata", "{}"])
def test_odd_answers_are_a_failed_check(web, page):
    web.pages["https://repo1.maven.org/maven2/org/x/lib/maven-metadata.xml"] = page
    assert web(Component("maven", "org.x:lib", "1.0"))["org.x:lib"].latest_reason == "The version check failed"


def test_private_gradle_packages_are_never_sent(tmp_path, scan, web):
    write(tmp_path / "p", {
        "build.gradle": "repositories { mavenCentral()\n maven { url = uri('https://u:s3cret@nexus.corp.example/x') } }\n"
                        "dependencies { implementation 'corp.hidden:kit:1.0'\n implementation 'com.squareup.okio:okio:3.0.0' }",
        "q/settings.gradle": "", "q/build.gradle": "repositories { maven { url 'https://nexus.corp.example'\n content { includeGroup 'corp.other' } } }\n"
                                                   "dependencies { implementation 'corp.other:kit:1.0'\n implementation 'org.open:thing:1.0' }",
        "r/settings.gradle.kts": "", "r/build.gradle.kts": 'repositories { maven("https://nexus.corp.example") }\ndependencies { implementation("corp.third:kit:1.0") }',
        "s/settings.gradle.kts": "", "s/build.gradle.kts": 'repositories { mavenLocal() }\ndependencies { implementation("corp.fourth:kit:1.0") }',
        "s/libs/corp-secret-1.0.aar": "x"})
    result = scan(tmp_path / "p")
    assert "s3cret" not in repr(result) and "nexus" not in repr(result)
    assert {c.name for c in result.components.values() if c.origin == "registry"} == {"com.squareup.okio:okio", "org.open:thing"}
    web(*result.components.values())
    assert any("okio" in s for s in web.sent) and not any("corp" in s for s in web.sent)


@pytest.mark.parametrize("name", ["../../etc:passwd", "a:b/../c", "a..b:c", "a:b?x=1", "a", ":", "a:b:c", "a.b:c d"])
def test_odd_maven_names_are_not_sent(web, name):
    assert web(Component("maven", name, "1.0"))[name].status == "unchecked" or name == "a"
    assert not any(".." in s or "?x" in s for s in web.sent)


def test_images_are_listed_but_say_they_were_not_checked(web):
    fact = web(Component("docker", "python", "3.12"))["python"]
    assert (fact.status, fact.reason) == ("unchecked", "Container images are listed, but not opened or checked") and [s.strip() for s in web.sent] == ["https://endoflife.date/api/v1/identifiers/purl"]


@pytest.mark.parametrize("name", ["pubspec.lock", "pubspec.yaml", "gradle.lockfile", "build.gradle", "build.gradle.kts", "gradle/libs.versions.toml", "Dockerfile", "docker-compose.yml",
                                  ".dart_tool/package_graph.json"])
@pytest.mark.parametrize("content", [b"", b"{", b"[]", b"\x00\xff\xfe", b"packages: 3\nservices: [1]\ndependencies: x", b"packages:\n  a: 1\n  b:\n    description: [1]\n    dependency: [2]\n",
                                     b"[libraries]\na = 3\nb = {module = 4}\n[plugins]\nx = 1\n[bundles]\ny = 2\n", b'{"roots": 1, "packages": [1, {"name": 2}]}',
                                     b"services:\n  a: &a\n    <<: *b\n  c:\n    image: [1]\n", b"FROM\nFROM $\nFROM ${A\nCOPY --from= x\nARG\n"],
                         ids=["empty", "cut", "list", "binary", "types", "lock-types", "catalog-types", "graph-types", "compose-types", "docker-odd"])
def test_damaged_files_do_not_stop_the_scan(tmp_path, scan, name, content):
    write(tmp_path, {"pubspec.lock": "packages:\n", "settings.gradle": "", "z/requirements.txt": "good==1.0\n", name: content})
    assert "good" in names(scan(tmp_path))


@pytest.mark.parametrize("piece", ["/*", "'", '"""', "dependencies {", "dependencies { implementation(", "id ", "implementation 'a:b:$c'\n", "plugins { ", "$", " " * 50 + "x", "\n", "kotlin(", "group: 'a', ", "maven {", "((", "a=", "${"])
def test_build_files_made_to_be_slow(tmp_path, scan, piece):
    write(tmp_path, {"build.gradle": "ext.c = '$c'\ndependencies {\n" + piece * (300_000 // len(piece))})
    started = time.monotonic()
    scan(tmp_path)
    assert time.monotonic() - started < 10


def test_comments_keep_their_place():
    text = 'a // "x\nb /* \'\n */ "http://c" \'/*\' """//""" d'
    clean = without_comments(text)
    assert len(clean) == len(text) and clean.count("\n") == 2 and '"http://c"' in clean and "'/*'" in clean and '"""//"""' in clean and "x" not in clean


def test_catalog_is_shared_with_the_builds_own_code(tmp_path, scan):
    write(tmp_path, {"settings.gradle.kts": "", "gradle/libs.versions.toml": '[libraries]\nhilt = "com.google.dagger:hilt-android:2.50"\nlint-x = "org.x:lint:1.0"\n',
                     "build-logic/settings.gradle.kts": "", "build-logic/src/main/kotlin/P.kt": 'add("implementation", libs.findLibrary("hilt").get())',
                     "build-logic/build.gradle.kts": 'fun lib(a: String) = 1\ndependencies { implementation(lib("lint-x")) }'})
    found = {c.name: c.scope for c in scan(tmp_path).components.values()}
    assert found == {"com.google.dagger:hilt-android": "runtime", "org.x:lint": "build"}


@pytest.mark.parametrize("component, expected", [
    (Component("maven", "com.x:y", "1.0"), "pkg:maven/com.x/y@1.0"), (Component("dart", "http", "1.0.0+1"), "pkg:pub/http@1.0.0%2B1"),
    (Component("gradle", "com.x", "1.0"), "pkg:maven/com.x/com.x.gradle.plugin@1.0"), (Component("docker", "bitnami/redis", "7"), "pkg:docker/bitnami/redis@7"),
    (Component("docker", "ghcr.io/a/b", "sha256:ab"), "pkg:docker/a/b@sha256:ab?repository_url=ghcr.io"), (Component("dart", "flutter", origin="sdk"), None)])
def test_package_addresses(component, expected):
    assert purl(vars(component)) == expected


def test_build_steps_chosen_by_a_value_are_not_images(tmp_path, scan):
    write(tmp_path, {"Dockerfile": "ARG DEVICE=cpu\nFROM python:3.12 AS builder-cpu\nFROM builder-${DEVICE} AS builder\nFROM debian:12\nCOPY --from=builder-$DEVICE /a /a\n"})
    assert {(c.name, c.scope) for c in scan(tmp_path).components.values()} == {("python", "build"), ("debian", "runtime")}


@pytest.mark.parametrize("image, name, version, origin", [
    ("debian:12", "debian", "12", "registry"), ("debian", "debian", None, "registry"), ("debian:latest", "debian", None, "registry"),
    ("a/b:9", "a/b", "9", "registry"), ("localhost:5000/a:9", "localhost:5000/a", "9", "private"), ("corp.example/a/b", "corp.example/a/b", None, "private"),
    ("docker.io/library/redis:7", "redis", "7", "registry"), ("quay.io/a/b:v1", "quay.io/a/b", "v1", "registry"), ("node:22@sha256:ab12", "node", "22", "registry")])
def test_image_names(tmp_path, scan, image, name, version, origin):
    write(tmp_path, {"Dockerfile": f"FROM {image}\n", "compose.yaml": f"services:\n  a:\n    image: {image}\n"})
    (found,) = scan(tmp_path).components.values()
    assert (found.name, found.version, found.origin, {s.line for s in found.sources}) == (name, version, origin, {1, 3})
