import pytest

from stackbom import licences
from stackbom.versions import DartVersion, MavenVersion, SemVer, check_ranges, update_kind


def test_npm_order_follows_the_semver_rules():
    order = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta", "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0", "1.2.0", "1.10.0"]
    assert sorted(reversed(order), key=SemVer) == order
    assert SemVer("1.0.0+build1") == SemVer("1.0.0+build2")


@pytest.mark.parametrize("ecosystem,current,latest,expected", [
    ("npm", "1.2.3", "2.0.0", "major"), ("npm", "1.2.3", "1.3.0", "minor"), ("npm", "1.2.3", "1.2.4", "patch"), ("npm", "1.2.3", "1.2.3", "current"),
    ("npm", "2.0.0-beta.1", "1.9.0", "current"), ("python", "1.0", "1.0.0", "current"), ("python", "1.9", "1.10", "minor"),
    ("python", None, "1.0", None), ("npm", "not-a-version", "1.0.0", None)])
def test_update_kind(ecosystem, current, latest, expected):
    assert update_kind(ecosystem, current, latest) == expected


def advisory(*events, kind="ECOSYSTEM", versions=()):
    return {"ranges": [{"type": kind, "events": list(events)}], "versions": list(versions)}


@pytest.mark.parametrize("version,inside,fixed", [("0.9", False, None), ("1.0", True, "1.5"), ("1.4.9", True, "1.5"), ("1.5", False, None),
                                                  ("2.0", True, "2.3"), ("2.3", False, None), ("1.5rc1", True, "1.5")])
def test_ranges_with_two_affected_branches(version, inside, fixed):
    data = advisory({"introduced": "1.0"}, {"fixed": "1.5"}, {"introduced": "2.0"}, {"fixed": "2.3"})
    assert check_ranges("python", version, data)[:2] == (inside, fixed)


def test_ranges_that_cannot_be_judged_are_not_called_safe():
    assert check_ranges("npm", "1.0.0", advisory({"introduced": "0"}, {"fixed": "abc123"}, kind="GIT"))[0] is None
    assert check_ranges("npm", "strange", advisory({"introduced": "0"}, {"fixed": "2.0.0"}))[0] is None
    assert check_ranges("npm", "1.0.0", advisory({"introduced": "0"}, {"last_affected": "1.0.0"}))[0] is True
    assert check_ranges("npm", "1.0.1", advisory({"introduced": "0"}, {"last_affected": "1.0.0"}))[0] is False
    assert check_ranges("npm", "3.0.0", {"versions": ["3.0.0"]})[0] is True


@pytest.mark.parametrize("name,kind", [
    ("MIT", "permissive"), ("MIT License", "permissive"), ("(MIT OR GPL-3.0)", "permissive"), ("MIT AND GPL-3.0-only", "strong copyleft"),
    ("AGPL-3.0", "strong copyleft"), ("LGPL-2.1-or-later", "weak copyleft"), ("GNU Lesser General Public License v3 (LGPLv3)", "weak copyleft"),
    ("MPL-2.0", "weak copyleft"), ("Custom terms", "other"), ("BSD License / Apache Software License", "permissive"),
    ("MIT License / Custom terms", "other"), (None, "unknown"), ("", "unknown"), ("BSD-3-Clause", "permissive")])
def test_licence_groups(name, kind):
    assert licences.kind(licences.tidy(name)) == kind


def test_dart_build_numbers_count():
    order = ["1.0.0-dev.1", "1.0.0", "1.0.0+1", "1.0.0+2", "1.0.0+10", "1.0.1"]
    assert sorted(reversed(order), key=DartVersion) == order


def test_maven_order_follows_its_specification():
    order = ["1-alpha-1", "1-beta-1", "1-milestone-1", "1-rc-1", "1-snapshot", "1", "1-sp", "1-abc", "1-foo2", "1-foo10", "1-1", "1-2", "1.0.1",
             "1.1-rc1", "1.1", "1.2", "1.10", "2"]
    assert sorted(reversed(order), key=MavenVersion) == order
    for a, b in (("1.ga", "1"), ("1.0.0", "1"), ("1-a1", "1-alpha-1"), ("1.0-rc1", "1-rc-1"), ("1.0.RC2", "1.0-rc2"), ("4.1.0.Final", "4.1"), ("1.0.0-FINAL", "1")):
        assert MavenVersion(a) == MavenVersion(b) and hash(MavenVersion(a)) == hash(MavenVersion(b)), (a, b)
    assert MavenVersion("4.1.0.CR1") < MavenVersion("4.1.0.Final") and update_kind("maven", "28.1-android", "33.0-android") == "major"
    assert update_kind("maven", "unspecified", "1.0") is None
