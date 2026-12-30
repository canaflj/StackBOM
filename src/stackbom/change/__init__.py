"""Making an update for real: the steps to do it yourself, installing it, and undoing it.

This is the only part of StackBOM that changes a project, and only when the user confirms it for one update.
What is needed to go back is saved before anything is changed. If a step fails, everything is put back.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional, Protocol

from stackbom.files import Project, UnreadableFile
from stackbom.lookups import Lookups, Progress
from stackbom.store import Store
from stackbom.trial import Cancelled, CannotTest, Session, Update, try_update

LIMIT = 20 * 60
KEEP = 5  # updates per project that can be undone
WORKED = ("fits", "moves", "loads", "passes")


class CannotChange(ValueError):
    """The message says what is wrong, and what state the project is in."""


class Tool(Protocol):
    """The package tool of one folder of one project."""
    files: dict[str, tuple[bytes, Optional[bytes]]]  # now, and after the update (None = the tool decides that)

    def save(self) -> None: ...                      # get everything that is needed to go back. Changes nothing
    def apply(self) -> None: ...
    def restore(self) -> None: ...
    def changed_since(self) -> Optional[str]: ...    # why undoing would now destroy something newer


def guide(folder: Path, trial: dict[str, Any]) -> dict[str, Any]:
    """How to make a tested update, and whether StackBOM can do it. Only reads; uses the files as they are now."""
    from stackbom.change import dart, gradle, npm, python
    steps: dict[str, Any] = {"edits": [], "commands": [], "notes": [], "packages": [], "files": [], "problem": None, "done": False, "folder": "", "tool": ""}
    try:
        project = Project(folder)
        if trial["status"] not in WORKED:
            raise CannotChange("This update did not pass its test.")
        if trial["place"] not in project.folders:
            raise CannotChange("That folder is no longer in the project. Scan again.")
        steps["folder"] = str(project.root / trial["place"])
        {"python": python, "npm": npm, "dart": dart, "maven": gradle, "gradle": gradle}[trial["ecosystem"]].steps(project, trial, steps)
    except (CannotChange, CannotTest, UnreadableFile) as error:
        steps["problem"] = str(error)
    if not steps["problem"] and trial["status"] != "passes":
        steps["problem"] = ("StackBOM only installs an update after your project's own tests passed with it, and no tests were found in this project."
                            if trial["status"] == "loads" else
                            "StackBOM can install this for you after your project's own tests passed with it. Test again, and choose to run them.")
    steps["install"] = not steps["problem"] and not steps["done"]
    steps["id"] = hashlib.sha256(json.dumps(steps, sort_keys=True).encode()).hexdigest()[:24]
    return steps


def install(store: Store, folder: Path, project: int, trial: dict[str, Any], seen: str, progress: Progress = lambda *_: None,
            cancel: Optional[threading.Event] = None, lookups: Optional[Lookups] = None) -> int:
    """`seen`: the id of the guide that the user agreed to. Raises CannotChange or Cancelled, and then the project is as it was."""
    lookups = lookups or Lookups(store)
    progress("Reading project files", 0, 0)
    steps = guide(folder, trial)
    if not steps["install"]:
        raise CannotChange(steps["problem"] or "Your project already has this version.")
    if steps["id"] != seen:
        raise CannotChange("Your project changed since this was shown. Nothing was changed. Open the test again to see the new steps.")

    def report(stage: str, done: int, total: int) -> None:
        progress(f"Checking that it still fits: {stage[0].lower()}{stage[1:]}", done, total)

    update = Update(trial["ecosystem"], trial["name"], trial["from"], trial["to"], trial["place"])
    fresh = try_update(folder, update, lookups, store.settings()["exclude"], report, cancel)
    if fresh["status"] not in ("fits", "moves"):
        raise CannotChange(f"The update does not fit any more, so nothing was changed. {' '.join(fresh['reasons'])}")
    if _versions(fresh["changes"]) != _versions(trial["changes"]):
        raise CannotChange("On this computer, other packages must change with it than in the test, so nothing was changed. "
                           "Test the update again" + (", and choose to run the tests on this computer." if trial["ran"] == "docker" else "."))

    number = store.begin_update(project, {"trial": trial["id"], "ecosystem": trial["ecosystem"], "name": trial["name"], "from": trial["from"], "to": trial["to"],
                                          "place": trial["place"], "changes": trial["changes"], "edits": steps["edits"]})
    backup = _backup(store, number)
    with tempfile.TemporaryDirectory(prefix="stackbom-", ignore_cleanup_errors=True) as work:
        session = Session(lookups, progress, cancel, LIMIT)
        try:
            backup.mkdir(parents=True, exist_ok=True)
            tool = _tool(session, Project(folder), trial, backup, Path(work))
            progress("Saving what is needed to go back", 0, 0)
            tool.save()
            _write_files(backup, tool.files)
            session.check()
        except BaseException as error:
            store.end_update(number, "failed")
            shutil.rmtree(backup, ignore_errors=True)
            if isinstance(error, (CannotTest, CannotChange, UnreadableFile, OSError)):
                raise CannotChange(f"{_text(error)} Nothing was changed.") from error
            raise
        store.end_update(number, "running")
        try:
            progress(f"Installing {trial['name']} {trial['to']}", 0, 0)
            tool.apply()
        except BaseException as error:
            progress("Putting everything back", 0, 0)
            tool.session = Session(lookups, progress, None, LIMIT)  # must not be stopped by what stopped the installation
            try:
                tool.restore()
            except Exception as second:
                store.end_update(number, "stuck")
                raise CannotChange(f"The update could not be installed: {_text(error)} Putting it back did not fully work either: {_text(second)} "
                                   "Close your app, then choose \"Undo this update\" on the Update tests page.") from error
            store.end_update(number, "failed")
            shutil.rmtree(backup, ignore_errors=True)
            if isinstance(error, (Cancelled, KeyboardInterrupt, SystemExit)):
                raise
            raise CannotChange(f"The update could not be installed: {_text(error)} Everything was put back as it was.") from error
        _write_after(backup, {path: _now(folder, path) for path in tool.files})
        store.end_update(number, "installed")
    for old in [u["id"] for u in store.updates(project) if u["state"] == "installed"][KEEP:]:
        shutil.rmtree(_backup(store, old), ignore_errors=True)
    return number


def undo(store: Store, folder: Path, project: int, number: int, progress: Progress = lambda *_: None, lookups: Optional[Lookups] = None) -> int:
    """Puts the files and packages back as they were before one update. Cannot be stopped halfway."""
    update = next((u for u in updates(store, project) if u["id"] == number), None)
    if update is None or not update["can_undo"]:
        raise CannotChange("This update cannot be undone. Only the last one can, and only while its saved copies are there.")
    progress("Reading project files", 0, 0)
    backup, state = _backup(store, number), update["state"]
    with tempfile.TemporaryDirectory(prefix="stackbom-", ignore_cleanup_errors=True) as work:
        session = Session(lookups or Lookups(store), progress, None, LIMIT)
        try:
            tool = _tool(session, Project(folder), update, backup, Path(work))
            tool.files = _read_files(backup)
            if state == "installed":
                if reason := tool.changed_since():
                    raise CannotChange(f"{reason} So this update was not undone, and nothing was changed.")
            _keep_later_changes(folder, tool, update, backup)
        except (CannotTest, UnreadableFile, OSError, KeyError) as error:
            raise CannotChange(f"{_text(error)} Nothing was changed.") from error
        newer = {path: _now(folder, path) for path in tool.files}
        store.end_update(number, "undoing")
        try:
            progress(f"Going back to {update['name']} {update['from']}", 0, 0)
            tool.restore()
        except Exception as error:
            if state != "installed":
                store.end_update(number, "stuck")
                raise CannotChange(f"It could not be undone completely: {_text(error)} Close your app, then try again.") from error
            try:  # never leave it in between
                for path, data in newer.items():
                    write(folder / path, data)
                tool.apply()
            except Exception as second:
                store.end_update(number, "stuck")
                raise CannotChange(f"It could not be undone completely: {_text(second)} Close your app, then try again.") from error
            store.end_update(number, "installed")
            raise CannotChange(f"It could not be undone: {_text(error)} You still have {update['name']} {update['to']}. Close your app, then try again.") from error
        store.end_update(number, "undone")
    shutil.rmtree(backup, ignore_errors=True)
    return number


def updates(store: Store, project: int) -> list[dict[str, Any]]:
    """Newest first. Only the newest one that is still there can be undone, because later ones build on it."""
    found = [u for u in store.updates(project) if u["state"] != "failed"]
    last = next((u for u in found if u["state"] != "undone"), None)
    for update in found:
        update["can_undo"] = update is last and update["state"] in ("installed", "stuck") and (_backup(store, update["id"]) / "files.json").is_file()
    return found


def forget(store: Store, project: int) -> None:
    for update in store.updates(project):
        shutil.rmtree(_backup(store, update["id"]), ignore_errors=True)


# -- what is needed to go back ---------------------------------------------------------

def _backup(store: Store, number: int) -> Path:
    return store.folder / "undo" / str(int(number))


def _write_files(backup: Path, files: dict[str, tuple[bytes, Optional[bytes]]]) -> None:
    names = {}
    for number, (path, (before, _)) in enumerate(files.items()):
        (backup / f"{number}.before").write_bytes(before)
        names[path] = number
    (backup / "files.json").write_text(json.dumps(names), "utf-8")


def _write_after(backup: Path, files: dict[str, bytes]) -> None:
    (backup / "after.json").write_text(json.dumps({path: hashlib.sha256(data).hexdigest() for path, data in files.items()}), "utf-8")


def _read_files(backup: Path) -> dict[str, tuple[bytes, Optional[bytes]]]:
    names = json.loads((backup / "files.json").read_text("utf-8"))
    return {path: ((backup / f"{number}.before").read_bytes(), None) for path, number in names.items()}


def _keep_later_changes(folder: Path, tool: Tool, update: dict[str, Any], backup: Path) -> None:
    """The user may have edited a file after the update. That must stay, so then only our own lines go back."""
    from stackbom.change.edits import put_back_lines
    finished = (backup / "after.json").is_file()  # otherwise it stopped halfway, and the files can be old or new
    after = json.loads((backup / "after.json").read_text("utf-8")) if finished else {}
    for path, (before, _) in tool.files.items():
        data = _now(folder, path)
        if data == before or hashlib.sha256(data).hexdigest() == after.get(path) or not finished and not any(e["file"] == path for e in update["edits"]):
            continue
        lines = [e for e in update["edits"] if e["file"] == path]
        merged = put_back_lines(data, lines) if lines and update["ecosystem"] != "npm" else None
        if merged is None:
            raise CannotChange(f"{path} was changed after this update, and undoing would lose that. Nothing was changed.")
        tool.files[path] = (merged, None)


# -- small pieces ------------------------------------------------------------------------

def _tool(session: Session, project: Project, trial: dict[str, Any], backup: Path, work: Path) -> Any:
    from stackbom.change import dart, gradle, npm, python
    return {"python": python.tool, "npm": npm.tool, "dart": dart.PubTool, "maven": gradle.GradleTool, "gradle": gradle.GradleTool}[trial["ecosystem"]](session, project, trial, backup, work)


def _versions(changes: Iterable[dict[str, Any]]) -> set[tuple[str, str]]:
    return {(c["name"], c["to"]) for c in changes}


def _now(folder: Path, path: str) -> bytes:
    return (folder / path).read_bytes()


def write(target: Path, data: bytes) -> None:
    """All or nothing: a file is never left half written."""
    target = Path(target).resolve()
    if target.is_file() and target.read_bytes() == data:
        return
    new = target.with_name(f"{target.name}.stackbom-new")
    try:
        new.write_bytes(data)
        if target.exists():
            shutil.copymode(target, new)
        for wait in (0.2, 0.5, 1, 0):  # an editor or virus scanner can hold it for a moment
            try:
                new.replace(target)
                return
            except PermissionError:
                if not wait or sys.platform != "win32":
                    raise
                time.sleep(wait)
    finally:
        new.unlink(missing_ok=True)


def _text(error: BaseException) -> str:
    if isinstance(error, PermissionError):
        return f"{Path(str(error.filename)).name if error.filename else 'A file'} is in use or may not be changed."
    if isinstance(error, (Cancelled, KeyboardInterrupt, SystemExit)):
        return "It was stopped."
    if isinstance(error, (CannotTest, CannotChange, UnreadableFile)):
        text = str(error).strip()
        return text if text.endswith((".", "!", "?")) else f"{text}."
    return "There was an unexpected problem with the files."
