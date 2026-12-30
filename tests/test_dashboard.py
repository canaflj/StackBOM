"""The dashboard's server: who may use it, what it saves and what it never does."""
import json
import re
import time

import pytest
from fastapi.testclient import TestClient

from stackbom.lookups import Lookups
from stackbom.store import Store
from stackbom.trial import Cancelled
from stackbom.web.server import create_app


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "my app"
    folder.mkdir()
    (folder / "requirements.txt").write_text("web==1.0\nother>=2\n")
    return folder


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "data")


@pytest.fixture
def client(store):
    app = create_app(store)
    return TestClient(app, base_url="http://127.0.0.1:8420", headers={"X-StackBOM-Token": app.state.token})


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    def refuse(*_, **__):
        raise AssertionError("went online")
    monkeypatch.setattr(Lookups, "run", refuse)


def finish(client, project):
    for _ in range(200):
        job = client.get("/api/state").json()["jobs"][str(project)]
        if job["state"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError("scan did not finish")


def test_add_scan_and_read(client, project):
    number = client.post("/api/projects", json={"folder": f'"{project}"'}).json()["id"]
    job = finish(client, number)
    assert job["state"] == "done"
    scan = client.get(f"/api/scans/{job['scan']}").json()
    assert [(c["name"], c["version"], c["status"], c["reason"]) for c in scan["components"]] == [
        ("other", None, "unchecked", "Online checks are off"), ("web", "1.0", "unchecked", "Online checks are off")]
    assert scan["counts"]["unchecked"] == 2 and not scan["online"]
    assert client.post("/api/projects", json={"folder": str(project)}).json()["id"] == number  # not added twice


def test_every_api_route_needs_the_token(client):
    routes = [(m, r.path) for r in client.app.routes if r.path.startswith("/api/") and r.path != "/api/ping" for m in r.methods if m != "HEAD"]
    assert len(routes) == 21
    for method, path in routes:
        for token in ("", "wrong", "\u00e9"):
            answer = client.request(method, path.format(project=1, scan=1, format="csv", old=1, new=1, trial=1, update=1), headers={"X-StackBOM-Token": token.encode("latin-1")})
            assert answer.status_code == 403, (method, path)


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8420", "127.0.0.1.evil.example:8420", "0.0.0.0:8420", "[::1]:8420", ""])
def test_other_addresses_are_refused(client, host):
    for path in ("/", "/api/state", "/static/app.js"):
        answer = client.get(path, headers={"Host": host})
        assert answer.status_code == 403 and "stackbom-token" not in answer.text


def test_page_allows_only_its_own_scripts(client):
    answer = client.get("/")
    policy = answer.headers["content-security-policy"]
    assert "script-src 'self'" in policy and "unsafe" not in policy and "frame-ancestors 'none'" in policy
    assert "{{" not in answer.text and " style=" not in answer.text and "<script>" not in answer.text
    assert "access-control-allow-origin" not in answer.headers


def test_page_files_are_there_and_light_only(client):
    names = re.findall(r'(?:src|href)="(/static/[^"]+)"', client.get("/").text)
    assert {"/static/app.js", "/static/app.css", "/static/menu.js", "/static/icon.svg"} == set(names)
    for name in names:
        answer = client.get(name)
        assert answer.status_code == 200 and "prefers-color-scheme" not in answer.text and "data-theme" not in answer.text


@pytest.mark.parametrize("folder", ["", "missing", "relative/path", "..", "\x00", "Z:\\no\\such"])
def test_bad_folders_are_refused(client, folder):
    assert client.post("/api/projects", json={"folder": folder}).status_code in (400, 422)
    assert client.get("/api/state").json()["projects"] == []


def test_a_whole_drive_is_refused(client, project):
    assert "whole drive" in client.post("/api/projects", json={"folder": project.anchor}).json()["detail"]


def test_moved_folder_is_reported(client, project):
    number = client.post("/api/projects", json={"folder": str(project)}).json()["id"]
    finish(client, number)
    project.rename(project.with_name("moved"))
    client.post(f"/api/projects/{number}/scan")
    job = finish(client, number)
    assert job["state"] == "failed" and "could not be found" in job["error"]


def test_browsing_lists_folder_names_only(client, project):
    answer = client.get("/api/folders", params={"path": str(project.parent)}).json()
    assert {f["name"]: f["project"] for f in answer["folders"]} == {"data": False, "my app": True}
    assert client.get("/api/folders", params={"path": str(project)}).json()["folders"] == []
    assert client.get("/api/folders", params={"path": "relative"}).status_code == 400


def test_removing_forgets_the_scans_but_not_the_folder(client, project, store):
    number = client.post("/api/projects", json={"folder": str(project)}).json()["id"]
    scan = finish(client, number)["scan"]
    assert client.delete(f"/api/projects/{number}").json() == {"removed": True}
    assert client.get(f"/api/scans/{scan}").status_code == 404
    with store._open() as db:
        for table in ("scans", "components", "component_sources", "dependencies", "inputs", "warnings", "findings"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    assert (project / "requirements.txt").exists()


def test_settings(client):
    before = client.get("/api/state").json()["settings"]
    assert not before["online"] and before["exclude"] == before["licence_deny"] == []  # off until the user says so
    saved = client.put("/api/settings", json={"online": True, "exclude": [" a-* ", "", "a-*"]}).json()
    assert saved["online"] and saved["exclude"] == ["a-*"]
    assert client.put("/api/settings", json={"exclude": []}).json() == {**saved, "exclude": []}


def test_new_sites_wait_until_the_user_has_seen_them(client, store):
    """Someone who turned checks on in an earlier version agreed to fewer sites."""
    store.save_settings({"online": True})
    assert "endoflife.date" not in store.settings()["sites"] and len(store.settings()["sites"]) == 6
    client.put("/api/settings", json={"exclude": ["x"]})
    assert len(store.settings()["sites"]) == 6
    client.put("/api/settings", json={"online": True})
    assert store.settings()["sites"] == [s["site"] for s in client.get("/api/state").json()["sites"]]


def test_unexpected_problem_does_not_show_details(store, project):
    def broken(*_):
        raise RuntimeError("private detail")
    app = create_app(store, broken)
    client = TestClient(app, base_url="http://localhost:8420", headers={"X-StackBOM-Token": app.state.token})
    number = client.post("/api/projects", json={"folder": str(project)}).json()["id"]
    job = finish(client, number)
    assert job["state"] == "failed" and "private detail" not in json.dumps(job)


def outcome(**more):
    return {"ecosystem": "python", "name": "web", "from": "1.0", "to": "2.0", "place": "", "status": "fits", "reasons": [], "changes": [], "notes": [],
            "left_out": [], "compared": 1, "seconds": 0.1, **more}


def client_with(store, project, test):
    app = create_app(store, test=test)
    client = TestClient(app, base_url="http://127.0.0.1:8420", headers={"X-StackBOM-Token": app.state.token})
    number = client.post("/api/projects", json={"folder": str(project)}).json()["id"]
    return client, number, finish(client, number)["scan"]


def wait(client, project):
    for _ in range(200):
        job = client.get("/api/state").json()["tests"].get(str(project), {})
        if job.get("state") not in (None, "running"):
            return job
        time.sleep(0.02)
    raise AssertionError("test did not finish")


WANTED = {"ecosystem": "python", "name": "web", "current": "1.0", "target": " 2.0 ", "place": ""}


def test_an_update_test_runs_and_is_kept(store, project):
    seen = []

    def test(store, number, update, progress, cancel, run):
        seen.append(update)
        return store.save_trial(number, outcome())
    client, number, scan = client_with(store, project, test)
    assert {c["name"]: c["test_in"] for c in client.get(f"/api/scans/{scan}").json()["components"]} == {"web": [""], "other": [""]}
    assert client.post(f"/api/projects/{number}/tests", json=WANTED).json() == {"started": True}
    job = wait(client, number)
    assert job["state"] == "done" and job["name"] == "web" and seen[0].target == "2.0"
    (kept,) = client.get(f"/api/projects/{number}/tests").json()
    assert kept["id"] == job["test"] and kept["status"] == "fits" and kept["finished"]
    client.delete(f"/api/projects/{number}")
    assert store.trials(number) == []


def test_the_steps_of_the_work_are_kept(store, project):
    def test(store, number, update, progress, cancel, run):
        progress("Reading", 0, 0)
        for done in (0, 1, 2):
            progress("Downloading", done, 2)
        raise ValueError("The file is broken.")
    client, number, _ = client_with(store, project, test)
    scan = client.get("/api/state").json()["jobs"][str(number)]
    assert [s["text"] for s in scan["steps"]] == ["Reading project files", "Saving"] and scan["started"] <= scan["ended"]
    client.post(f"/api/projects/{number}/tests", json=WANTED)
    job = wait(client, number)
    assert job["state"] == "failed" and job["error"] == "The file is broken."
    assert [s["text"] for s in job["steps"]] == ["Reading", "Downloading"]
    assert job["started"] <= job["steps"][0]["at"] <= job["steps"][1]["at"] <= job["ended"]


def test_an_update_test_can_be_stopped(store, project):
    def test(store, number, update, progress, cancel, run):
        assert cancel.wait(5)
        raise Cancelled
    client, number, _ = client_with(store, project, test)
    client.post(f"/api/projects/{number}/tests", json=WANTED)
    assert client.post(f"/api/projects/{number}/tests", json=WANTED).status_code == 409  # one at a time
    assert client.delete(f"/api/projects/{number}").status_code == 409
    client.delete(f"/api/projects/{number}/tests/running")
    assert wait(client, number)["state"] == "cancelled" and client.get(f"/api/projects/{number}/tests").json() == []


def test_closing_the_dashboard_stops_a_running_test(store, project):
    stopped = []

    def test(store, number, update, progress, cancel, run):
        stopped.append(cancel.wait(5))
        raise Cancelled
    client, number, _ = client_with(store, project, test)
    with client:
        client.post(f"/api/projects/{number}/tests", json=WANTED)
    assert stopped == [True]


@pytest.mark.parametrize("change", [{"ecosystem": "docker"}, {"name": ""}, {"target": ""}, {"target": "1" * 300}])
def test_odd_update_tests_are_refused(store, project, change):
    client, number, _ = client_with(store, project, lambda *_: 1 / 0)
    assert client.post(f"/api/projects/{number}/tests", json={**WANTED, **change}).status_code == 422
    assert client.post("/api/projects/99/tests", json=WANTED).status_code == 404


def updating(store, project, install=None, undo=None):
    app = create_app(store, install=install or (lambda *_: 1 / 0), undo=undo or (lambda *_: 1 / 0))
    client = TestClient(app, base_url="http://127.0.0.1:8420", headers={"X-StackBOM-Token": app.state.token})
    number = client.post("/api/projects", json={"folder": str(project)}).json()["id"]
    finish(client, number)
    return client, number, store.save_trial(number, outcome(status="passes"))


def updated(client, project):
    for _ in range(250):
        job = client.get("/api/state").json()["updates"].get(str(project), {})
        if job.get("state") not in (None, "running"):
            return job
        time.sleep(0.02)
    raise AssertionError("update did not finish")


SEEN = {"seen": "a" * 24}


def test_installing_an_update_scans_again(store, project):
    asked = []

    def install(store, number, trial, seen, progress, cancel):
        asked.append((trial, seen))
        return 7
    client, number, trial = updating(store, project, install)
    steps = client.get(f"/api/projects/{number}/tests/{trial}/steps").json()
    assert not steps["install"] and steps["problem"] and len(steps["id"]) == 24
    assert client.post(f"/api/projects/{number}/tests/{trial}/install", json=SEEN).json() == {"started": True}
    job = updated(client, number)
    assert (job["state"], job["update"], job["action"], job["ecosystem"], asked) == ("done", 7, "install", "python", [(trial, "a" * 24)])
    finish(client, number)
    assert len(client.get(f"/api/projects/{number}/scans").json()) == 2


def test_nothing_else_happens_while_an_update_is_installed(store, project):
    def install(store, number, trial, seen, progress, cancel):
        assert cancel.wait(5)
        raise Cancelled
    client, number, trial = updating(store, project, install)
    client.post(f"/api/projects/{number}/tests/{trial}/install", json=SEEN)
    for answer in (client.post(f"/api/projects/{number}/tests/{trial}/install", json=SEEN), client.post(f"/api/projects/{number}/scan"), client.delete(f"/api/projects/{number}"),
                   client.post(f"/api/projects/{number}/tests", json=WANTED), client.post("/api/projects", json={"folder": str(project)})):
        assert answer.status_code == 409
    assert client.delete(f"/api/projects/{number}/updates/running").json() == {"stopped": True}
    assert updated(client, number)["state"] == "cancelled" and len(store.scans(number)) == 1


def test_closing_the_dashboard_waits_until_everything_is_put_back(store, project):
    put_back = []

    def install(store, number, trial, seen, progress, cancel):
        assert cancel.wait(5)
        time.sleep(0.5)
        put_back.append(True)
        raise Cancelled
    client, number, trial = updating(store, project, install)
    with client:
        client.post(f"/api/projects/{number}/tests/{trial}/install", json=SEEN)
    assert put_back == [True]


def test_undoing(store, project):
    client, number, trial = updating(store, project, undo=lambda store, number, update, progress: update)
    update = store.begin_update(number, {"trial": trial, "ecosystem": "python", "name": "web", "from": "1.0", "to": "2.0", "place": "", "changes": [], "edits": []})
    store.end_update(update, "installed")
    assert client.post(f"/api/projects/{number}/updates/{update}/undo").status_code == 409  # its saved copies are gone
    (store.folder / "undo" / str(update)).mkdir(parents=True)
    (store.folder / "undo" / str(update) / "files.json").write_text("{}")
    assert client.get(f"/api/projects/{number}/updates").json()[0]["can_undo"]
    assert client.post(f"/api/projects/{number}/updates/{update}/undo").json() == {"started": True}
    job = updated(client, number)
    assert (job["state"], job["action"], job["ecosystem"], job["target"]) == ("done", "undo", "python", "1.0")
    finish(client, number)
    client.delete(f"/api/projects/{number}")
    assert not (store.folder / "undo" / str(update)).exists()


def test_odd_installations_are_refused(store, project):
    client, number, trial = updating(store, project)
    assert client.post(f"/api/projects/{number}/tests/{trial}/install", json={"seen": "../x"}).status_code == 422
    assert client.post(f"/api/projects/{number}/tests/99/install", json=SEEN).status_code == 404
    assert client.post(f"/api/projects/99/tests/{trial}/install", json=SEEN).status_code == 404
    assert client.get(f"/api/projects/{number}/tests/99/steps").status_code == 404
    assert client.post(f"/api/projects/{number}/updates/99/undo").status_code == 409
    assert client.post(f"/api/projects/{number}/tests/{trial}/install", json=SEEN, headers={"X-StackBOM-Token": "wrong"}).status_code == 403
