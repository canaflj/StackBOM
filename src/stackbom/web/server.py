"""The dashboard's server. It listens on this computer only.

Another website open in the same browser must not be able to use it, so every request must
be addressed to localhost, and every /api request needs a token that only our own page has.
"""
from __future__ import annotations

import logging
import os
import secrets
import string
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from stackbom import __version__, change, report
from stackbom.compare import compare
from stackbom.export import FORMATS, file_name
from stackbom.files import DOTNET_PROJECTS, MAX_FOLDERS
from stackbom.lookups import SITES
from stackbom.service import install_update, run_test, scan_project, show_update, undo_update
from stackbom.store import Store
from stackbom.trial import Cancelled, Update, places
from stackbom.trial import SITES as TEST_SITES
from stackbom.trial.suite import docker_problem

STATIC = Path(__file__).parent / "static"
PROJECT_FILES = {"package.json", "pyproject.toml", "requirements.txt", "pipfile", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                 "uv.lock", "poetry.lock", "pubspec.yaml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
                 "dockerfile", "compose.yaml", "docker-compose.yml", "packages.config", "pom.xml", "go.mod", "cargo.toml", "composer.json", "gemfile", "mix.exs",
                 "package.swift", "conanfile.txt", "conanfile.py", "vcpkg.json", "cmakelists.txt", "project.godot", "blender_manifest.toml"}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
                               "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class NewProject(BaseModel):
    folder: str = Field(min_length=1, max_length=4000)
    name: str = Field(default="", max_length=100)


class Settings(BaseModel):
    online: Optional[bool] = None
    exclude: Optional[list[str]] = Field(default=None, max_length=500)
    licence_deny: Optional[list[str]] = Field(default=None, max_length=200)
    licence_allow: Optional[list[str]] = Field(default=None, max_length=500)


class NewTest(BaseModel):
    ecosystem: str = Field(pattern="^(python|npm|dart|maven|gradle)$")
    name: str = Field(min_length=1, max_length=214)
    current: Optional[str] = Field(default=None, max_length=256)
    target: str = Field(min_length=1, max_length=256)
    place: str = Field(default="", max_length=4000)
    run: str = Field(default="", pattern="^(here|docker)?$")  # also run the project's own tests; the page asks for this each time


class NewInstall(BaseModel):
    seen: str = Field(pattern="^[0-9a-f]{24}$")  # the steps the user agreed to


MOST_STEPS = 40


class Jobs:
    """One kind of work, done one at a time in the background; the page asks how it is doing."""

    def __init__(self, what: str):
        self.what = what
        self.turn = threading.Lock()
        self.guard = threading.Lock()
        self.jobs: dict[int, dict[str, Any]] = {}

    def start(self, project: int, work: Callable[[Callable[[str, int, int], None]], int], **details: Any) -> bool:
        with self.guard:
            if self.running(project):
                return False
            self.jobs[project] = {**details, "state": "running", "stage": f"Waiting for another {self.what}", "done": 0, "total": 0, "steps": [], "started": time.time()}
        threading.Thread(target=self._run, args=(project, work, details), daemon=True).start()
        return True

    def _run(self, project: int, work: Callable[..., int], details: dict[str, Any]) -> None:
        steps: list[dict[str, Any]] = []  # every stage so far and when it began, so the page can show what is done
        started = self.jobs[project]["started"]

        def progress(stage: str, done: int, total: int) -> None:
            if not steps or steps[-1]["text"] != stage:
                steps.append({"text": stage, "at": time.time()})
            self.jobs[project] = {**details, "state": "running", "stage": stage, "done": done, "total": total, "steps": list(steps[-MOST_STEPS:]), "started": started}

        def end(state: str, **more: Any) -> None:
            self.jobs[project] = {**details, "state": state, **more, "steps": list(steps[-MOST_STEPS:]), "started": started, "ended": time.time()}

        with self.turn:
            try:
                end("done", **{self.what: work(progress)})
            except Cancelled:
                end("cancelled")
            except ValueError as error:
                end("failed", error=str(error))
            except Exception:
                logging.getLogger("stackbom").exception("The %s failed", self.what)
                end("failed", error=f"The {self.what} stopped because of an unexpected problem. Details are in the window where StackBOM is running.")

    def running(self, project: int) -> bool:
        return self.jobs.get(project, {}).get("state") == "running"


def create_app(store: Store, scan: Callable[..., int] = scan_project, test: Callable[..., int] = run_test, install: Callable[..., int] = install_update,
               undo: Callable[..., int] = undo_update) -> FastAPI:
    stop: dict[int, threading.Event] = {}
    stop_install: dict[int, threading.Event] = {}
    store.interrupted()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        for event in [*stop.values(), *stop_install.values()]:  # no test, and no temporary folder, outlives the dashboard
            event.set()
        tests.turn.acquire(timeout=15)
        updates.turn.acquire(timeout=180)  # an installation that was stopped is being put back

    app = FastAPI(title="StackBOM", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    token = secrets.token_urlsafe(32)
    jobs, tests, updates = Jobs("scan"), Jobs("test"), Jobs("update")

    def begin(project: int) -> None:
        jobs.start(project, lambda progress: scan(store, project, progress))

    def known(project: int) -> None:
        if store.project(project) is None:
            raise HTTPException(404, "This project no longer exists.")

    def not_updating(project: int) -> None:
        if updates.running(project):
            raise HTTPException(409, "An update of this project is being installed or undone. Wait until it is finished.")

    def change_project(project: int, work: Callable[[Callable[[str, int, int], None]], int], **details: Any) -> dict[str, bool]:
        if jobs.running(project) or tests.running(project):
            raise HTTPException(409, "Wait for the scan or test of this project to finish first.")

        def then_scan(progress: Callable[[str, int, int], None]) -> int:
            done = work(progress)
            begin(project)
            return done
        if not updates.start(project, then_scan, **details):
            not_updating(project)
        return {"started": True}

    app.state.token = token

    @app.middleware("http")
    async def protect(request: Request, call_next: Any) -> Any:
        host = request.headers.get("host", "").rpartition(":")[0] or request.headers.get("host", "")
        if host not in ("127.0.0.1", "localhost"):
            response = JSONResponse({"detail": "This address is not allowed."}, 403)
        elif (request.url.path.startswith("/api/") and request.url.path != "/api/ping"
              and not secrets.compare_digest(request.headers.get("x-stackbom-token", "").encode(), token.encode())):
            response = JSONResponse({"detail": "StackBOM was restarted. Reload this page."}, 403)
        else:
            response = await call_next(request)
        response.headers.update(HEADERS)
        return response

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (STATIC / "index.html").read_text("utf-8").replace("{{token}}", token).replace("{{version}}", __version__)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/api/ping")
    def ping() -> dict[str, str]:
        return {"app": "stackbom", "version": __version__}

    @app.get("/api/state")
    def state() -> dict[str, Any]:
        return {"projects": store.projects(), "jobs": jobs.jobs, "tests": tests.jobs, "updates": updates.jobs, "test_sites": TEST_SITES, "settings": store.settings(), "sites": SITES,
                "data_folder": str(store.folder), "version": __version__}

    @app.put("/api/settings")
    def save_settings(values: Settings) -> dict[str, Any]:
        changes = values.model_dump(exclude_none=True)
        for name in {"exclude", "licence_deny", "licence_allow"} & changes.keys():
            changes[name] = sorted({p.strip()[:200] for p in changes[name] if p.strip()})
        if changes.get("online"):  # the page has just shown every site
            changes["sites"] = [s["site"] for s in SITES]
        store.save_settings(changes)
        return store.settings()

    @app.delete("/api/lookups")
    def clear_lookups() -> dict[str, int]:
        return {"removed": store.clear_cache()}

    @app.get("/api/folders")
    def folders(path: str = "") -> dict[str, Any]:
        return list_folders(path)

    @app.post("/api/projects")
    def add_project(new: NewProject) -> dict[str, int]:
        try:
            folder = Path(os.path.realpath(Path(new.folder.strip().strip('"')).expanduser()))
            usable = folder.is_dir() and Path(new.folder.strip().strip('"')).expanduser().is_absolute()
        except (OSError, ValueError, RuntimeError):
            usable = False
        if not usable:
            raise HTTPException(400, "That folder was not found. Enter its full path, for example D:\\Projects\\my-app.")
        if folder == Path(folder.anchor):
            raise HTTPException(400, "Choose a project folder, not a whole drive.")
        project = store.add_project(folder, new.name)
        not_updating(project)
        begin(project)
        return {"id": project}

    @app.post("/api/projects/{project}/scan")
    def start_scan(project: int) -> dict[str, bool]:
        known(project)
        not_updating(project)
        begin(project)
        return {"started": True}

    @app.delete("/api/projects/{project}")
    def remove_project(project: int) -> dict[str, bool]:
        if jobs.running(project) or tests.running(project):
            raise HTTPException(409, "Wait for the scan or test to finish first.")
        not_updating(project)
        change.forget(store, project)
        updates.jobs.pop(project, None)
        jobs.jobs.pop(project, None)
        tests.jobs.pop(project, None)
        return {"removed": store.remove_project(project)}

    @app.get("/api/projects/{project}/scans")
    def scans(project: int) -> list[dict[str, Any]]:
        return store.scans(project)

    @app.post("/api/projects/{project}/tests")
    def start_test(project: int, new: NewTest) -> dict[str, bool]:
        known(project)
        not_updating(project)
        update = Update(new.ecosystem, new.name, new.current, new.target.strip(), new.place)
        cancel = threading.Event()
        if not tests.start(project, lambda progress: test(store, project, update, progress, cancel, new.run), name=update.name, target=update.target):
            raise HTTPException(409, "Another test of this project is still running.")
        stop[project] = cancel
        return {"started": True}

    @app.get("/api/docker")
    def docker() -> dict[str, Optional[str]]:
        return {"problem": docker_problem()}

    @app.delete("/api/projects/{project}/tests/running")
    def stop_test(project: int) -> dict[str, bool]:
        if project in stop:
            stop[project].set()
        return {"stopped": tests.running(project)}

    @app.get("/api/projects/{project}/tests")
    def all_tests(project: int) -> list[dict[str, Any]]:
        return store.trials(project)

    @app.get("/api/projects/{project}/tests/{trial}/steps")
    def steps(project: int, trial: int) -> dict[str, Any]:
        known(project)
        try:
            return show_update(store, project, trial)
        except ValueError as error:
            raise HTTPException(404, str(error)) from None

    @app.post("/api/projects/{project}/tests/{trial}/install")
    def start_install(project: int, trial: int, new: NewInstall) -> dict[str, bool]:
        known(project)
        found = store.trial(project, trial)
        if found is None:
            raise HTTPException(404, "This test no longer exists.")
        cancel = threading.Event()
        started = change_project(project, lambda progress: install(store, project, trial, new.seen, progress, cancel), action="install", ecosystem=found["ecosystem"], name=found["name"], target=found["to"])
        stop_install[project] = cancel
        return started

    @app.get("/api/projects/{project}/updates")
    def all_updates(project: int) -> list[dict[str, Any]]:
        return change.updates(store, project)

    @app.post("/api/projects/{project}/updates/{update}/undo")
    def start_undo(project: int, update: int) -> dict[str, bool]:
        known(project)
        found = next((u for u in change.updates(store, project) if u["id"] == update), None)
        if found is None or not found["can_undo"]:
            raise HTTPException(409, "This update cannot be undone. Only the last one can, and only while its saved copies are there.")
        stop_install.pop(project, None)
        return change_project(project, lambda progress: undo(store, project, update, progress), action="undo", ecosystem=found["ecosystem"], name=found["name"], target=found["from"])

    @app.delete("/api/projects/{project}/updates/running")
    def stop_update(project: int) -> dict[str, bool]:
        """Everything is then put back. Undoing cannot be stopped."""
        if project in stop_install:
            stop_install[project].set()
        return {"stopped": project in stop_install and updates.running(project)}

    @app.get("/api/scans/{scan}")
    def one_scan(scan: int) -> dict[str, Any]:
        found = store.scan(scan)
        if found is None:
            raise HTTPException(404, "This scan no longer exists.")
        settings = store.settings()
        report.apply_licence_rules(found, settings["licence_deny"], settings["licence_allow"])
        inputs = [(i["file"], i["ecosystem"], i["kind"]) for i in found["inputs"]]
        for c in found["components"]:  # where an update of it can be tested
            c["test_in"] = places(c["ecosystem"], c["origin"], inputs, [s["file"] for s in c["sources"]])
        return found

    @app.get("/api/compare/{old}/{new}")
    def compare_scans(old: int, new: int) -> dict[str, Any]:
        first, second = store.scan(old), store.scan(new)
        if first is None or second is None or first["project_id"] != second["project_id"]:
            raise HTTPException(404, "These scans no longer exist, or are not of the same project.")
        return compare(*sorted((first, second), key=lambda s: s["id"]))

    @app.get("/api/search")
    def search(q: str = Query(default="", max_length=200)) -> dict[str, Any]:
        return store.search(q)

    @app.get("/api/scans/{scan}/export/{format}")
    def export(scan: int, format: str) -> Response:
        if format not in FORMATS:
            raise HTTPException(404, "This file type is not supported.")
        found = one_scan(scan)
        name = store.project(found["project_id"])["name"]
        return Response(FORMATS[format].write(name, found), media_type=FORMATS[format].media_type,
                        headers={"Content-Disposition": f'attachment; filename="{file_name(name, found, format)}"'})

    return app


def list_folders(path: str) -> dict[str, Any]:
    """Folder names only, for the "Browse" window. File names and contents are never listed."""
    if not path and sys.platform == "win32":
        drives = [f"{letter}:\\" for letter in string.ascii_uppercase if os.path.isdir(f"{letter}:\\")]
        return {"path": "", "parent": None, "folders": [{"name": d, "path": d, "project": False} for d in drives]}
    folder = Path(path or "/")
    try:
        if not folder.is_absolute():
            raise OSError
        entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())[:MAX_FOLDERS]
    except (OSError, ValueError):
        raise HTTPException(400, "That folder could not be opened.") from None
    found = []
    for entry in entries:
        try:
            if entry.is_dir() and not entry.name.startswith((".", "$")) and entry.name != "node_modules":
                found.append({"name": entry.name, "path": str(folder / entry.name), "project": False})
        except OSError:
            continue
    for item in found[:300]:
        try:
            item["project"] = any(name.lower() in PROJECT_FILES or name.lower().endswith((*DOTNET_PROJECTS, ".sln", ".slnx", ".xcodeproj")) for name in os.listdir(item["path"]))
        except OSError:
            continue
    at_top = folder.parent == folder
    parent = None if at_top and sys.platform != "win32" else "" if at_top else str(folder.parent)
    return {"path": str(folder), "parent": parent, "folders": found}
