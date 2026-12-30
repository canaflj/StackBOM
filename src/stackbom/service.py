"""What the dashboard does with a saved project: scan it, or test, install or undo one update."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Optional

from stackbom import change, report
from stackbom.lookups import Lookups, Progress
from stackbom.scanner import scan
from stackbom.store import Store
from stackbom.trial import Update, try_update


def scan_project(store: Store, project: int, progress: Progress = lambda *_: None, lookups: Optional[Lookups] = None) -> int:
    """Read the files, check online if allowed, save."""
    folder = _folder(store, project)
    settings = store.settings()
    started = time.monotonic()
    progress("Reading project files", 0, 0)
    result = scan(folder)
    facts = {}
    if settings["online"]:
        facts = (lookups or Lookups(store)).run(result, settings["exclude"], progress, sites=settings["sites"])
    progress("Saving", 0, 0)
    return store.save_scan(project, report.build(result, facts, settings["online"], time.monotonic() - started))


def run_test(store: Store, project: int, update: Update, progress: Progress = lambda *_: None, cancel: Optional[threading.Event] = None,
             run: str = "", lookups: Optional[Lookups] = None) -> int:
    """Goes online even when online checks are off, because the user asked for this one test."""
    folder = _folder(store, project)
    return store.save_trial(project, try_update(folder, update, lookups or Lookups(store), store.settings()["exclude"], progress, cancel, run))


def show_update(store: Store, project: int, trial: int) -> dict[str, Any]:
    """The steps for making a tested update."""
    return change.guide(_folder(store, project), _trial(store, project, trial))


def install_update(store: Store, project: int, trial: int, seen: str, progress: Progress = lambda *_: None,
                   cancel: Optional[threading.Event] = None) -> int:
    return change.install(store, _folder(store, project), project, _trial(store, project, trial), seen, progress, cancel)


def undo_update(store: Store, project: int, update: int, progress: Progress = lambda *_: None) -> int:
    return change.undo(store, _folder(store, project), project, update, progress)


def _trial(store: Store, project: int, trial: int) -> dict[str, Any]:
    found = store.trial(project, trial)
    if found is None:
        raise ValueError("This test no longer exists.")
    return found


def _folder(store: Store, project: int) -> Path:
    details = store.project(project)
    if details is None:
        raise ValueError("This project no longer exists.")
    folder = Path(details["folder"])
    if not folder.is_dir():
        raise ValueError("The project folder could not be found. Was it moved or renamed?")
    return folder
