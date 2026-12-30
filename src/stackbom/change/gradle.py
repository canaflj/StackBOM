"""Android and other Gradle projects: only the version in the build files changes. Gradle fetches the package with the next build."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional

from stackbom.change import CannotChange, write
from stackbom.change.edits import Text
from stackbom.files import Project
from stackbom.trial import Session, Update
from stackbom.trial.gradle import Plan, prepare, root_of, versions


def _plan(project: Project, trial: dict[str, Any]) -> tuple[Plan, list[dict[str, Any]]]:
    return prepare(project, Update(trial["ecosystem"], trial["name"], trial["from"], trial["to"], trial["place"]))


def _now(project: Project, trial: dict[str, Any]) -> set[str]:
    return versions(project, root_of(project, trial["place"])).get((trial["ecosystem"], trial["name"]), set())


def steps(project: Project, trial: dict[str, Any], guide: dict[str, Any]) -> None:
    root = root_of(project, trial["place"])
    guide["tool"], guide["folder"] = "Gradle", str(project.root / root)
    guide["packages"] = [{"name": trial["name"], "from": trial["from"], "to": trial["to"]}, *({k: c[k] for k in ("name", "from", "to")} for c in trial["changes"])]
    if _now(project, trial) == {trial["to"]}:
        guide["done"] = True
        return
    plan, changes = _plan(project, trial)
    if {(c["name"], c["to"]) for c in changes} != {(c["name"], c["to"]) for c in trial["changes"]}:
        raise CannotChange("Your build files changed since this test. Test again.")
    for path, (before, after) in sorted(plan.files.items()):
        old, new = Text(before).lines, Text(after).lines
        guide["edits"] += [{"file": path, "line": n, "old": a.strip(), "new": b.strip()} for n, (a, b) in enumerate(zip(old, new), 1) if a != b]
    guide["files"] = sorted(plan.files)
    guide["commands"] = [(".\\gradlew " if sys.platform == "win32" else "./gradlew ") + ("assembleDebug" if plan.android else "build")]
    guide["notes"].append("In Android Studio, select Sync Now instead of running the command." if plan.android else "Your own editor may ask to load the Gradle project again.")


class GradleTool:
    """The build files are all there is to change, so nothing is started."""

    def __init__(self, session: Session, project: Project, trial: dict[str, Any], backup: Path, work: Path):
        self.session, self.project, self.trial = session, project, trial
        self.files: dict[str, tuple[bytes, Optional[bytes]]] = {}
        if not (backup / "files.json").is_file():  # otherwise this is to undo it, with the files that were saved
            self.files = dict(_plan(project, trial)[0].files)

    def save(self) -> None:
        pass

    def apply(self) -> None:
        for path, (_, after) in self.files.items():
            if after is not None:
                write(self.project.root / path, after)
        if _now(Project(self.project.root), self.trial) != {self.trial["to"]}:
            raise CannotChange("The new version is not in the build files.")

    def restore(self) -> None:
        for path, (before, _) in self.files.items():
            write(self.project.root / path, before)

    def changed_since(self) -> Optional[str]:
        now = _now(self.project, self.trial)
        return None if now == {self.trial["to"]} else f"The version of {self.trial['name']} was changed after this update."
