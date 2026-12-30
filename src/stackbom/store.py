"""Saved projects, scans and lookups: one SQLite file in the user's own app-data folder."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from stackbom.lookups import FIRST_SITES

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY, name TEXT NOT NULL, folder TEXT NOT NULL UNIQUE, added TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scans(id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
  finished TEXT NOT NULL, seconds REAL NOT NULL, version TEXT NOT NULL, online INTEGER NOT NULL, counts TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS components(id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL REFERENCES scans ON DELETE CASCADE,
  ecosystem TEXT, name TEXT, version TEXT, direct INTEGER, scope TEXT, confidence TEXT, origin TEXT, specs TEXT,
  licence TEXT, licence_kind TEXT, latest TEXT, latest_reason TEXT, update_kind TEXT, status TEXT, reason TEXT,
  fix TEXT, unfixed INTEGER, fix_issues INTEGER, summary TEXT, deprecated TEXT);
CREATE TABLE IF NOT EXISTS component_sources(component_id INTEGER NOT NULL REFERENCES components ON DELETE CASCADE, file TEXT, line INTEGER);
CREATE TABLE IF NOT EXISTS dependencies(scan_id INTEGER NOT NULL REFERENCES scans ON DELETE CASCADE, parent INTEGER, child INTEGER);
CREATE TABLE IF NOT EXISTS findings(scan_id INTEGER NOT NULL REFERENCES scans ON DELETE CASCADE, component_id INTEGER, advisory TEXT,
  aliases TEXT, severity TEXT, score REAL, summary TEXT, affected TEXT, fixed TEXT, confirmed INTEGER, published TEXT, malicious INTEGER);
CREATE TABLE IF NOT EXISTS inputs(scan_id INTEGER NOT NULL REFERENCES scans ON DELETE CASCADE, file TEXT, ecosystem TEXT, kind TEXT, has_tree INTEGER);
CREATE TABLE IF NOT EXISTS warnings(scan_id INTEGER NOT NULL REFERENCES scans ON DELETE CASCADE, file TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS trials(id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
  finished TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS updates(id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects ON DELETE CASCADE,
  finished TEXT NOT NULL, state TEXT NOT NULL, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lookup_cache(key TEXT PRIMARY KEY, fetched REAL NOT NULL, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS components_scan ON components(scan_id);
CREATE INDEX IF NOT EXISTS sources_component ON component_sources(component_id);
CREATE INDEX IF NOT EXISTS dependencies_scan ON dependencies(scan_id);
CREATE INDEX IF NOT EXISTS findings_scan ON findings(scan_id);
CREATE INDEX IF NOT EXISTS trials_project ON trials(project_id);
CREATE INDEX IF NOT EXISTS updates_project ON updates(project_id);
CREATE INDEX IF NOT EXISTS scans_project ON scans(project_id);
"""
# Added in later versions, so a database from before gets them when it is opened.
NEW_COLUMNS = (("components", "support TEXT"), ("components", "support_until TEXT"), ("components", "support_name TEXT"),
               ("findings", "exploited TEXT"), ("findings", "epss REAL"))


def data_folder() -> Path:
    if os.environ.get("STACKBOM_DATA"):
        return Path(os.environ["STACKBOM_DATA"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "StackBOM"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "StackBOM"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "stackbom"


class DataFolderError(Exception):
    """The message says what is wrong and what to do about it."""


class Store:
    def __init__(self, folder: Optional[Path] = None):
        self.folder = folder or data_folder()
        self.path = self.folder / "stackbom.db"
        try:
            # On Windows, 0o700 would replace the permissions of the user's own app-data folder, which is private
            # already. Created from an administrator window, the folder would then be closed to normal windows.
            self.folder.mkdir(parents=True, exist_ok=True, mode=0o777 if sys.platform == "win32" else 0o700)
            os.listdir(self.folder)  # fails at once if access is refused; SQLite would keep retrying
            with self._open() as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(SCHEMA)
                for table, column in NEW_COLUMNS:
                    if column.split()[0] not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
        except (OSError, sqlite3.Error) as error:
            hint = (f'\nIf it was created from an administrator window, run this once in one:\n  icacls "{self.folder}" /reset /T'
                    if sys.platform == "win32" else "")
            raise DataFolderError(f"The data folder could not be opened: {self.folder}{hint}") from error

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    # -- settings and lookup cache --------------------------------------------

    def settings(self) -> dict[str, Any]:
        with self._open() as db:
            saved = {row["key"]: json.loads(row["value"]) for row in db.execute("SELECT * FROM settings")}
        return {"online": False, "exclude": [], "sites": list(FIRST_SITES), "licence_deny": [], "licence_allow": [], **saved}

    def save_settings(self, values: dict[str, Any]) -> None:
        with self._open() as db:
            db.executemany("INSERT OR REPLACE INTO settings VALUES(?,?)", [(k, json.dumps(v)) for k, v in values.items()])

    def cached(self, key: str, max_age: Optional[float]) -> Optional[dict[str, Any]]:
        with self._open() as db:
            row = db.execute("SELECT fetched, value FROM lookup_cache WHERE key=?", (key,)).fetchone()
        if row is None or (max_age is not None and time.time() - row["fetched"] > max_age):
            return None
        return json.loads(row["value"])

    def remember(self, key: str, value: dict[str, Any]) -> None:
        with self._open() as db:
            db.execute("INSERT OR REPLACE INTO lookup_cache VALUES(?,?,?)", (key, time.time(), json.dumps(value)))

    def clear_cache(self) -> int:
        with self._open() as db:
            return db.execute("DELETE FROM lookup_cache").rowcount

    # -- projects -------------------------------------------------------------

    def add_project(self, folder: Path, name: str = "") -> int:
        with self._open() as db:
            row = db.execute("SELECT id FROM projects WHERE folder=?", (str(folder),)).fetchone()
            if row:
                return row["id"]
            return db.execute("INSERT INTO projects(name, folder, added) VALUES(?,?,?)",
                              (name.strip()[:100] or folder.name or str(folder), str(folder), _now())).lastrowid

    def project(self, project: int) -> Optional[dict[str, Any]]:
        with self._open() as db:
            row = db.execute("SELECT * FROM projects WHERE id=?", (project,)).fetchone()
        return dict(row) if row else None

    def projects(self) -> list[dict[str, Any]]:
        with self._open() as db:
            found = [dict(row) for row in db.execute("SELECT * FROM projects ORDER BY name COLLATE NOCASE")]
            for project in found:
                row = db.execute("SELECT * FROM scans WHERE project_id=? ORDER BY id DESC LIMIT 1", (project["id"],)).fetchone()
                project["scan"] = _scan(row) if row else None
        return found

    def remove_project(self, project: int) -> bool:
        """Forgets the project and its scans. The folder itself is never touched."""
        with self._open() as db:
            return db.execute("DELETE FROM projects WHERE id=?", (project,)).rowcount > 0

    # -- scans ----------------------------------------------------------------

    def save_scan(self, project: int, report: dict[str, Any]) -> int:
        with self._open() as db:
            scan = db.execute("INSERT INTO scans(project_id, finished, seconds, version, online, counts) VALUES(?,?,?,?,?,?)",
                              (project, report["finished"], report["seconds"], report["version"], report["online"],
                               json.dumps(report["counts"]))).lastrowid
            ids: dict[int, int] = {}
            for c in report["components"]:
                row = {"scan_id": scan, **{name: value for name, value in c.items() if name not in ("id", "sources")}}
                ids[c["id"]] = db.execute(f"INSERT INTO components({','.join(row)}) VALUES({','.join('?' * len(row))})",
                                          tuple(row.values())).lastrowid
                db.executemany("INSERT INTO component_sources VALUES(?,?,?)", [(ids[c["id"]], s["file"], s["line"]) for s in c["sources"]])
            for f in report["findings"]:
                row = {**f, "scan_id": scan, "component_id": ids[f["component_id"]], "aliases": json.dumps(f["aliases"])}
                db.execute(f"INSERT INTO findings({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
            db.executemany("INSERT INTO dependencies VALUES(?,?,?)", [(scan, ids[a], ids[b]) for a, b in report["edges"]])
            db.executemany("INSERT INTO inputs VALUES(?,?,?,?,?)", [(scan, i["file"], i["ecosystem"], i["kind"], i["has_tree"]) for i in report["inputs"]])
            db.executemany("INSERT INTO warnings VALUES(?,?,?)", [(scan, w["file"], w["message"]) for w in report["warnings"]])
            return scan

    def scans(self, project: int) -> list[dict[str, Any]]:
        with self._open() as db:
            return [_scan(row) for row in db.execute("SELECT * FROM scans WHERE project_id=? ORDER BY id DESC LIMIT 200", (project,))]

    def scan(self, scan: int) -> Optional[dict[str, Any]]:
        """Everything a page needs about one scan."""
        with self._open() as db:
            row = db.execute("SELECT * FROM scans WHERE id=?", (scan,)).fetchone()
            if row is None:
                return None
            components = {r["id"]: {**dict(r), "direct": bool(r["direct"]), "sources": []}
                          for r in db.execute("SELECT * FROM components WHERE scan_id=? ORDER BY ecosystem, name, id", (scan,))}
            for r in db.execute("SELECT s.* FROM component_sources s JOIN components c ON c.id=s.component_id WHERE c.scan_id=?", (scan,)):
                components[r["component_id"]]["sources"].append({"file": r["file"], "line": r["line"]})
            findings = [{**dict(r), "aliases": json.loads(r["aliases"]), "confirmed": bool(r["confirmed"]), "malicious": bool(r["malicious"])}
                        for r in db.execute("SELECT * FROM findings WHERE scan_id=?", (scan,))]
            return {**_scan(row), "components": list(components.values()), "findings": findings,
                    "edges": [[r["parent"], r["child"]] for r in db.execute("SELECT * FROM dependencies WHERE scan_id=?", (scan,))],
                    "inputs": [{**dict(r), "has_tree": bool(r["has_tree"])} for r in db.execute("SELECT * FROM inputs WHERE scan_id=?", (scan,))],
                    "warnings": [dict(r) for r in db.execute("SELECT file, message FROM warnings WHERE scan_id=?", (scan,))]}

    def search(self, text: str) -> dict[str, Any]:
        """Packages in the newest scan of every project, by name, version or issue number. Every word must match."""
        words = text.lower().split()
        rows: list[dict[str, Any]] = []
        without = []
        for project in self.projects():
            if not project["scan"]:
                without.append(project["name"])
                continue
            scan = project["scan"]
            with self._open() as db:
                components = db.execute("SELECT id, ecosystem, name, version, specs, direct, scope, status, reason FROM components WHERE scan_id=?", (scan["id"],)).fetchall()
                issues: dict[int, list[str]] = {}
                for f in db.execute("SELECT component_id, advisory, aliases FROM findings WHERE scan_id=? AND confirmed", (scan["id"],)):
                    issues.setdefault(f["component_id"], []).append(" ".join([f["advisory"], *json.loads(f["aliases"])]))
            for c in components:
                label = f"{c['name']} {c['version'] or ''}".lower()
                rest = [word for word in words if word not in label]
                matched = [ids.split()[0] for ids in issues.get(c["id"], []) if all(word in ids.lower() for word in rest)] if rest else []
                if words and (not rest or matched):
                    rows.append({**dict(c), "direct": bool(c["direct"]), "issues": len(issues.get(c["id"], [])), "matched": matched[:5],
                                 "project_id": project["id"], "project": project["name"], "finished": scan["finished"], "online": scan["online"]})
        rows.sort(key=lambda r: (words[0] != r["name"].lower() if words else False, r["name"], r["project"].lower(), r["version"] or ""))
        return {"rows": rows[:1000], "total": len(rows), "not_scanned": without}

    # -- update tests -----------------------------------------------------------

    def save_trial(self, project: int, result: dict[str, Any]) -> int:
        with self._open() as db:
            return db.execute("INSERT INTO trials(project_id, finished, result) VALUES(?,?,?)", (project, _now(), json.dumps(result))).lastrowid

    def trials(self, project: int) -> list[dict[str, Any]]:
        with self._open() as db:
            return [{**json.loads(row["result"]), "id": row["id"], "finished": row["finished"]}
                    for row in db.execute("SELECT * FROM trials WHERE project_id=? ORDER BY id DESC LIMIT 200", (project,))]


    def trial(self, project: int, trial: int) -> Optional[dict[str, Any]]:
        with self._open() as db:
            row = db.execute("SELECT * FROM trials WHERE project_id=? AND id=?", (project, trial)).fetchone()
        return {**json.loads(row["result"]), "id": row["id"], "finished": row["finished"]} if row else None

    # -- installed updates ------------------------------------------------------
    # preparing (nothing changed yet), running, installed, undoing, undone, failed (put back), stuck (stopped halfway)

    def begin_update(self, project: int, details: dict[str, Any]) -> int:
        with self._open() as db:
            return db.execute("INSERT INTO updates(project_id, finished, state, details) VALUES(?,?,?,?)",
                              (project, _now(), "preparing", json.dumps(details))).lastrowid

    def end_update(self, update: int, state: str) -> None:
        with self._open() as db:
            db.execute("UPDATE updates SET state=?, finished=? WHERE id=?", (state, _now(), update))

    def updates(self, project: int) -> list[dict[str, Any]]:
        with self._open() as db:
            return [{**json.loads(row["details"]), "id": row["id"], "finished": row["finished"], "state": row["state"]}
                    for row in db.execute("SELECT * FROM updates WHERE project_id=? ORDER BY id DESC", (project,))]

    def interrupted(self) -> None:
        """At the start: what was still busy when StackBOM or the computer stopped."""
        with self._open() as db:
            db.execute("UPDATE updates SET state='failed' WHERE state='preparing'")
            db.execute("UPDATE updates SET state='stuck' WHERE state IN ('running', 'undoing')")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _scan(row: sqlite3.Row) -> dict[str, Any]:
    return {**dict(row), "online": bool(row["online"]), "counts": json.loads(row["counts"])}
