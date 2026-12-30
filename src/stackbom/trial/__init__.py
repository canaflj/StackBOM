"""Testing one update: can the new version be installed, and does it fit with the other packages?

Together with stackbom.change, which makes an update for real, this is the only part of StackBOM that starts other
programs, and only when the user asks for it.
The project's folder is still only read. Unless the user also asks to run the project's own tests
(suite.py), nothing that is downloaded is ever run, and the answer is about versions only.
"""
from __future__ import annotations

import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import httpx

from stackbom.files import Project
from stackbom.lookups import LookupFailed, Lookups, Progress

LIMIT = 10 * 60          # seconds for one test
SUITE_LIMIT = 40 * 60    # the same, when it also runs the project's own tests
MAX_DOWNLOAD = 200 * 1024 * 1024
WORKERS = 12

# Inputs that say enough about a project to test an update with, best first.
KINDS = {"python": ("uv.lock", "poetry.lock", "Pipfile.lock", "virtual environment", "requirements", "pyproject.toml", "Pipfile"),
         "npm": ("npm-shrinkwrap.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "package.json"), "dart": ("pubspec.lock", "pubspec.yaml")}
SITES = {"python": ("pypi.org", "files.pythonhosted.org"), "npm": ("registry.npmjs.org",), "dart": ("pub.dev",),
         "maven": ("dl.google.com", "repo1.maven.org"), "gradle": ("dl.google.com", "repo1.maven.org", "plugins.gradle.org")}


class CannotTest(Exception):
    """There is no answer. The message says why, in words for the user."""


class Cancelled(Exception):
    pass


@dataclass
class Outcome:
    """fits; moves = it fits if other packages the project asks for change too; blocked = it does not fit; untested = no answer."""
    status: str = "untested"
    reasons: list[str] = field(default_factory=list)
    changes: list[dict[str, Any]] = field(default_factory=list)  # name, from (None = new), to, why
    notes: list[str] = field(default_factory=list)
    left_out: list[dict[str, str]] = field(default_factory=list)  # name, reason
    compared: int = 0  # packages it was compared with
    # Only when the project's own tests were run ("here" or "docker"). Then the status is passes, breaks or loads.
    ran: str = ""
    before: Optional[dict[str, int]] = None  # passed, failed, skipped
    after: Optional[dict[str, int]] = None
    broken: list[dict[str, str]] = field(default_factory=list)  # name, message
    output: str = ""

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def leave_out(self, name: str, reason: str) -> None:
        if not any(entry["name"] == name for entry in self.left_out):
            self.left_out.append({"name": name, "reason": reason})


@dataclass(frozen=True)
class Update:
    ecosystem: str
    name: str
    current: Optional[str]
    target: str
    place: str = ""  # the folder inside the project, "" for the project folder itself


class Session:
    """What every test needs: the internet, a time limit, and a way to stop."""

    def __init__(self, lookups: Lookups, progress: Progress = lambda *_: None, cancel: Optional[threading.Event] = None, limit: float = LIMIT):
        self.lookups = lookups
        self.progress = progress
        self.cancel = cancel or threading.Event()
        self.limit = limit
        self.deadline = time.monotonic() + limit

    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled
        if time.monotonic() > self.deadline:
            raise CannotTest(f"The test took longer than {self.limit / 60:.0f} minutes, so it was stopped.")

    def get(self, url: str, read: Callable[..., Any], **options: Any) -> Any:
        """The answer, or None if the site does not have it."""
        self.check()
        try:
            return self.lookups.request("GET", url, read=read, **options)
        except LookupFailed:
            raise CannotTest(f"{url.split('/')[2]} could not be reached. Check your internet connection and try again.") from None

    def each(self, title: str, wanted: Iterable[Any], action: Callable[[Any], Any]) -> None:
        wanted = list(wanted)
        self.progress(title, 0, len(wanted))
        with ThreadPoolExecutor(WORKERS) as pool:
            jobs = [pool.submit(action, item) for item in wanted]
            try:
                for done, job in enumerate(jobs, 1):
                    job.result()
                    self.progress(title, done, len(wanted))
            except BaseException:
                pool.shutdown(cancel_futures=True)
                raise

    def verify(self, files: list[tuple[str, str, str, bytes]], outcome: Outcome) -> None:
        """Download each (name, url, algorithm, digest) and compare it with the registry's checksum. Nothing is kept."""
        left = [MAX_DOWNLOAD]
        self.progress("Downloading the new files", 0, len(files))
        for done, (name, url, algorithm, digest) in enumerate(files, 1):
            self.check()
            found = hashlib.new(algorithm)
            try:
                with self.lookups.client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as answer:
                    if answer.status_code != 200:
                        raise CannotTest(f"The file of {name} could not be downloaded. Try again later.")
                    for part in answer.iter_bytes():
                        self.check()
                        found.update(part)
                        left[0] -= len(part)
                        if left[0] < 0:
                            outcome.note("The new files are large, so not all of them were downloaded to check them.")
                            return
            except httpx.HTTPError as error:
                raise CannotTest(f"The file of {name} could not be downloaded. Check your internet connection and try again.") from error
            if found.digest() != digest:
                outcome.status = "blocked"
                outcome.reasons.append(f"The downloaded file of {name} does not match the checksum in the registry. Do not install it for now.")
            self.progress("Downloading the new files", done, len(files))


def places(ecosystem: str, origin: str, inputs: Iterable[tuple[str, str, str]], files: Iterable[str]) -> list[str]:
    """The project folders where an update of a package can be tested, best first: (file, ecosystem, kind) and where it was found."""
    files = list(files)
    if ecosystem in ("maven", "gradle") and origin == "registry":  # the test finds the folder of the whole build from there
        found_in = [file.rpartition("/")[0] for file, kind_of, kind in inputs if kind_of == "maven" and kind not in ("Local library", "gradle.lockfile", "pom.xml") and file in files]
        return sorted({"" if f == "gradle" else f.removesuffix("/gradle") for f in found_in}, key=lambda f: (f.count("/"), f))[:1]
    if ecosystem not in KINDS or origin != "registry":
        return []
    found = sorted((KINDS[ecosystem].index(kind), file.rpartition("/")[0]) for file, kind_of, kind in inputs
                   if kind_of == ecosystem and kind in KINDS[ecosystem] and any(f == file or f.startswith(f"{file}/") for f in files))
    return list(dict.fromkeys(place for _, place in found))


def try_update(folder: Path, update: Update, lookups: Lookups, exclude: Iterable[str] = (), progress: Progress = lambda *_: None,
               cancel: Optional[threading.Event] = None, run: str = "") -> dict[str, Any]:
    """Runs one test. Always returns a result; raises only Cancelled. `run`: also run the project's own tests, "here" or in "docker"."""
    from stackbom.trial import dart, gradle, npm, python, suite
    started = time.monotonic()
    session = Session(lookups, progress, cancel, SUITE_LIMIT if run else LIMIT)
    outcome = Outcome()
    try:
        progress("Reading project files", 0, 0)
        project = Project(folder)
        if update.place not in project.folders:
            raise CannotTest("That folder is no longer in the project. Scan again, then retry.")
        test = {"python": python.test, "npm": npm.test, "dart": dart.test, "maven": gradle.test, "gradle": gradle.test}.get(update.ecosystem)
        if test is None:
            raise CannotTest("Updates of this kind of package cannot be tested yet.")
        if run == "docker" and update.ecosystem in ("dart", "maven", "gradle"):
            raise CannotTest(f"There is no official Docker image with {'Flutter' if update.ecosystem == 'dart' else 'the Android tools'}, so these tests can only run on this computer.")
        machine = suite.check(run) if run else None
        plan = test(session, project, update, list(exclude), outcome, **({"linux": machine} if machine and test is python.test else {}))
        if run and outcome.status in ("fits", "moves"):
            suite.run_tests(session, project, update, list(exclude), outcome, plan, run)
    except CannotTest as error:
        outcome.status, outcome.reasons = "untested", [str(error)]
    if outcome.status in ("blocked", "untested"):
        outcome.changes = []
    return {"ecosystem": update.ecosystem, "name": update.name, "from": update.current, "to": update.target, "place": update.place,
            **asdict(outcome), "seconds": round(time.monotonic() - started, 1)}
