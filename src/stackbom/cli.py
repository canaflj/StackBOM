"""Command line. Everything printed may come from an untrusted project, so it is cleaned first."""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Optional, Sequence

from stackbom import __version__, licences, report
from stackbom.export import ENDINGS, FORMATS
from stackbom.export.webpage import chance
from stackbom.lookups import SEVERITIES, SITES, Facts, Lookups
from stackbom.models import CONFIDENCE, SCOPES, Component, Key, Result
from stackbom.scanner import scan
from stackbom.store import DataFolderError, Store
from stackbom.trial import SITES as TEST_SITES
from stackbom.trial import Update, places, try_update

RESULTS = {"fits": "It fits: the new version can be installed next to your other packages.",
           "moves": "It fits, but only if packages your project asks for change too.",
           "blocked": "It does not fit.", "passes": "Your tests still pass with the update.", "breaks": "Tests that pass today fail with the update.",
           "loads": "It can be installed, and the packages still load. No tests were found in your project.", "untested": "It could not be tested."}
GRADLE = {"fits": "The new version exists. Whether it fits is only known after building your app: add --run-tests here.",
          "loads": "Your app still builds with the update. No unit tests were found in your project.", "breaks": "Something that works today fails with the update."}
USE = {"unknown": "not requested by any project file", "build": "build or install tools"}


def main(arguments: Optional[Sequence[str]] = None) -> int:
    try:
        return _main(arguments)
    except DataFolderError as error:
        print(f"stackbom: {error}", file=sys.stderr)
        return 2


def _main(arguments: Optional[Sequence[str]]) -> int:
    parser = argparse.ArgumentParser(prog="stackbom", description="List every dependency in a project folder. "
                                     "Files are only read; the project's code is never run. "
                                     "Without a command, the dashboard opens in your browser.")
    parser.add_argument("--version", action="version", version=f"stackbom {__version__}")
    parser.add_argument("--port", type=int, help="port for the dashboard (default 8420)")
    parser.add_argument("--no-browser", action="store_true", help="start the dashboard without opening the browser")
    commands = parser.add_subparsers(dest="command")
    scan_command = commands.add_parser("scan", help="scan a project folder and print a summary")
    scan_command.add_argument("folder", type=Path)
    scan_command.add_argument("--list", action="store_true", help="also list every component")
    scan_command.add_argument("--exclude", action="append", default=[], metavar="NAME",
                              help="skip folders with this name (can be repeated)")
    scan_command.add_argument("--online", action="store_true", help="check for vulnerabilities and newer versions; sends package "
                              "names and versions to " + ", ".join(s["site"] for s in SITES))
    scan_command.add_argument("--fail-on", choices=SEVERITIES[:4], help="exit code 1 if a vulnerability this severe or worse is "
                              "found (needs --online)")
    scan_command.add_argument("--export", action="append", default=[], type=Path, metavar="FILE", help="save the result: .json for CycloneDX, "
                              ".xlsx for Excel, .html for a web page to share, .csv for a package list (can be repeated)")
    scan_command.add_argument("--deny-licence", action="append", default=[], metavar="RULE", help="exit code 1 if a package has this licence: a group ("
                              + ", ".join(f'"{g}"' for g in licences.GROUPS) + ') or a name such as "AGPL-3.0*" (can be repeated)')
    scan_command.add_argument("--overwrite", action="store_true", help="let --export replace a file that already exists")
    find_command = commands.add_parser("find", help="find a package or issue number in every project saved in the dashboard")
    find_command.add_argument("text", nargs="+", help="a name, a version or an issue number, for example: log4j 2.14")
    test_command = commands.add_parser("test-update", help="test whether a newer version of one package fits", description="Checks whether a new "
                                       "version can be installed and fits with the other packages. The project is not changed. Without --run-tests, nothing "
                                       "that is downloaded is run, so it does not show whether your app still works. Contacts "
                                       + " or ".join(", ".join(sites) for sites in TEST_SITES.values()) + ". Exit code 0: fits, 1: does not fit or "
                                       "breaks something, 2: no answer.")
    test_command.add_argument("folder", type=Path)
    test_command.add_argument("package", help="name of a package in the project (Python, npm, Flutter/Dart, Android/Gradle)")
    test_command.add_argument("--to", required=True, metavar="VERSION", help="the version to test")
    test_command.add_argument("--in", dest="place", metavar="FOLDER", help="the folder inside the project, if the package is used in several")
    test_command.add_argument("--run-tests", choices=("docker", "here"), help="also run the project's own tests, before and after the update, in a copy. "
                              "This runs code of the project and its packages: in a Docker container that cannot see your files, or here on this computer")
    options = parser.parse_args(arguments)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if options.command is None:
        from stackbom.web.run import serve  # only the dashboard needs the web server
        return serve(options.port, not options.no_browser)
    if options.command == "find":
        return _find(" ".join(options.text))
    if options.command == "test-update":
        return _test_update(options.folder, options.package, options.to, options.place, options.run_tests or "")
    if options.fail_on and not options.online:
        parser.error("--fail-on needs --online")
    if not options.folder.is_dir():
        print(f"stackbom: not a folder: {_clean(str(options.folder))}", file=sys.stderr)
        return 2
    for file in options.export:  # before the scan, which can take a while
        problem = _export_problem(file, options.overwrite)
        if problem:
            print(f"stackbom: {_clean(str(file))}: {problem}", file=sys.stderr)
            return 2
    started = time.monotonic()
    result = scan(options.folder, options.exclude)
    facts: Optional[dict[Key, Facts]] = None
    if options.online:
        store = Store()
        facts = Lookups(store).run(result, store.settings()["exclude"])
    _summary(options.folder, result)
    if facts is None:
        print("\nVulnerabilities and newer versions were not checked. Add --online to check them.")
    else:
        _online(result, facts)
    finished = report.build(result, facts or {}, options.online, time.monotonic() - started)
    report.apply_licence_rules(finished, options.deny_licence, [])
    denied = [c for c in finished["components"] if c["licence_rule"]]
    if options.deny_licence:
        _denied(denied, finished["counts"]["no_licence"])
    if options.list:
        _list(result)
    if options.export:
        print()
        for file in options.export:
            content = FORMATS[ENDINGS[file.suffix.lower()]].write(options.folder.resolve().name or "project", finished)
            try:
                with file.open("wb" if options.overwrite else "xb") as target:
                    target.write(content)
            except OSError as error:
                print(f"stackbom: {_clean(str(file))} could not be saved: {error.strerror}", file=sys.stderr)
                return 2
            print(f"Saved: {_clean(str(file.resolve()))}")
    if options.fail_on and facts is not None:
        limit = SEVERITIES.index(options.fail_on)
        if any(f.confirmed and SEVERITIES.index(f.severity) <= limit for fact in facts.values() for f in fact.findings):
            return 1
    return 1 if denied else 0


def _denied(denied: list[dict[str, Any]], unknown: int) -> None:
    print(f"\nLicences that are not allowed: {len(denied)}")
    for c in denied:
        print(f"  {_clean(c['name'])} {_clean(c['version'] or '?')}: {_clean(c['licence'] or 'unknown')} (rule: {_clean(c['licence_rule'])})")
    if unknown:
        print(f"  Not checked, because no licence is known: {unknown}")


def _find(text: str) -> int:
    found = Store().search(text)
    for row in found["rows"]:
        state = "vulnerable" if row["status"] == "affected" else "to review" if row["status"] == "review" else "no known issues" if row["status"] == "clear" else "not checked"
        more = f"; {', '.join(row['matched'])}" if row["matched"] else ""
        print(_clean(f"{row['project']}: {row['name']} {row['version'] or '?'} ({'direct' if row['direct'] else 'indirect'}, {state}{more})"))
    print(f"{found['total']} found. This searches the newest saved scan of each project.")
    if found["not_scanned"]:
        print(f"Not scanned yet: {_clean(', '.join(found['not_scanned']))}")
    return 0


def _test_update(folder: Path, package: str, target: str, place: Optional[str], run: str) -> int:
    def stop(problem: str) -> int:
        print(f"stackbom: {_clean(problem)}", file=sys.stderr)
        return 2

    if not folder.is_dir():
        return stop(f"not a folder: {folder}")
    result = scan(folder)
    inputs = [(i.file, i.ecosystem, i.kind) for i in result.inputs]
    found = [(where, c) for c in result.components.values() if c.name.lower() == package.lower().replace("_", "-" if c.ecosystem == "python" else "_")
             for where in places(c.ecosystem, c.origin, inputs, [s.file for s in c.sources])]
    if place is not None:
        place = place.replace("\\", "/").strip("/").removeprefix("./").removesuffix(".")
        found = [(where, c) for where, c in found if where == place]
    if not found:
        return stop(f"{package} was not found as a public package of a kind that can be tested{' in that folder' if place else ''}, so it cannot be tested.")
    if len({(where, c.ecosystem) for where, c in found}) > 1:
        print(f"{_clean(package)} is used in several places. Add --in with one of these:", file=sys.stderr)
        for where in sorted({where or "." for where, _ in found}):
            print(f"  {_clean(where)}", file=sys.stderr)
        return 2
    where, component = max(found, key=lambda f: (f[1].direct, f[1].version or ""))
    store = Store()
    print(f"Testing {_clean(component.name)} {_clean(component.version or '(version not known)')} -> {_clean(target)}", flush=True)
    outcome = try_update(folder, Update(component.ecosystem, component.name, component.version, target, where), Lookups(store), store.settings()["exclude"], run=run)
    gradle = component.ecosystem in ("maven", "gradle")
    print(f"\n{(gradle and GRADLE.get(outcome['status'])) or RESULTS[outcome['status']]}")
    for reason in outcome["reasons"]:
        print(f"  {_clean(reason)}")
    for when, counts in (("Today", outcome["before"]), ("With the update", outcome["after"])):
        if counts:
            print(f"  {when}: {counts['passed']} passed, {counts['failed']} failed, {counts['skipped']} skipped")
    for entry in outcome["broken"]:
        print(f"  Fails now: {_clean(entry['name'])}\n    {_clean(entry['message'])}")
    if outcome["changes"]:
        print("\nThese packages change with it:")
        for change in outcome["changes"]:
            print(f"  {_clean(change['name'])} {_clean(change['from'] or '(new)')} -> {_clean(change['to'])}")
    if outcome["left_out"]:
        print("\nLeft out of the test:")
        for entry in outcome["left_out"]:
            print(f"  {_clean(entry['name'])}: {entry['reason']}")
    if outcome["notes"]:
        print("\nGood to know:")
        for note in outcome["notes"]:
            print(f"  {_clean(note)}")
    if outcome["status"] in ("fits", "moves") and not gradle:
        print("\nThis does not show whether your app still works. Run your own tests before you update.")
    return {"fits": 0, "passes": 0, "loads": 0, "untested": 2}.get(outcome["status"], 1)


def _export_problem(file: Path, overwrite: bool) -> Optional[str]:
    if file.suffix.lower() not in ENDINGS:
        return "use a name ending in .json (CycloneDX), .xlsx or .csv."
    if not file.parent.is_dir():
        return "that folder does not exist."
    if file.is_dir():
        return "that is a folder."
    if file.exists() and not overwrite:
        return "that file already exists. Choose another name, or add --overwrite."
    return None


def _clean(value: str) -> str:
    """No control characters: a package name must not be able to rewrite the terminal."""
    return "".join(c if c.isprintable() else "?" for c in value)


def _summary(folder: Path, result: Result) -> None:
    components = list(result.components.values())
    print(f"Project: {_clean(str(folder.resolve()))}\n")
    if not result.inputs:
        print("No supported dependency files found (supported: Python, npm, Flutter/Dart, Android/Gradle, Maven, .NET, Go, Rust, PHP, Ruby, Elixir, Swift, C/C++, Godot and Docker).")
    else:
        print("Read from:")
        for source in sorted(result.inputs):
            tree = "full tree" if source.has_tree else "no tree"
            print(f"  {_clean(source.file)}  ({source.ecosystem}, {tree})")
        direct = sum(c.direct for c in components)
        print(f"\nComponents: {len(components)}  ({direct} direct, {len(components) - direct} indirect)")
        for title, order, values in (
                ("By ecosystem", None, Counter(c.ecosystem for c in components)),
                ("By use", SCOPES, Counter(c.scope for c in components)),
                ("Confidence", CONFIDENCE, Counter(c.confidence for c in components))):
            names = [name for name in (order or sorted(values)) if values[name]]
            print(f"  {title + ':':<14}" + ", ".join(f"{values[name]} {USE.get(name, name) if order is SCOPES else name}" for name in names))
        elsewhere = sum(c.origin != "registry" for c in components)
        if elsewhere:
            print(f"  {elsewhere} not from the public registry (private, Git, URL or local)")
    if result.warnings:
        print(f"\nWarnings: {len(result.warnings)}")
        for warning in sorted(result.warnings):
            print(f"  {_clean(warning.file or '.')}: {_clean(warning.message)}")


def _online(result: Result, facts: dict[Key, Facts]) -> None:
    affected = {key: fact for key, fact in facts.items() if fact.status == "affected"}
    print(f"\nVulnerable packages: {len(affected)}")
    for key, fact in sorted(affected.items(), key=lambda item: min(report.urgency(vars(f)) for f in item[1].findings if f.confirmed)):
        confirmed = sorted((f for f in fact.findings if f.confirmed), key=lambda f: report.urgency(vars(f)))
        advice = f"update to {fact.fix} or later" if fact.fix else "no fixed version yet"
        if fact.fix and fact.unfixed:
            advice += f" ({fact.unfixed} would remain)"
        if fact.fix_issues:
            advice += f" ({fact.fix} has known issues of its own)"
        print(f"  {_clean(key[1])} {_clean(key[2])}: {len(confirmed)} known, worst {min((f.severity for f in confirmed), key=SEVERITIES.index)}; {_clean(advice)}")
        attacked = [f for f in confirmed if f.exploited]
        if attacked:
            print(f"    EXPLOITED NOW: {_clean(', '.join(f.advisory for f in attacked))}")
        elif any(f.epss is not None for f in confirmed):
            print(f"    Chance of being exploited in the next 30 days: {chance(max(f.epss or 0 for f in confirmed))}")
    review = sum(fact.status == "review" for fact in facts.values())
    if review:
        print(f"To review: {review} (reported, but the affected versions could not be confirmed)")
    dated = sorted((fact.support, fact.support_until or "", key) for key, fact in facts.items() if fact.support in ("ended", "soon"))
    if dated:
        print(f"No more fixes, or soon: {len(dated)}")
        for state, until, key in dated:
            print(f"  {_clean(key[1])} {_clean(key[2])}: {_clean(facts[key].support_name or '')} {'ended' if state == 'ended' else 'ends'} {until}".rstrip())
    reasons = Counter(fact.reason for fact in facts.values() if fact.status == "unchecked")
    print(f"Not checked: {sum(reasons.values())}")
    for reason, count in sorted(reasons.items()):
        print(f"  {count}: {reason}")


def _list(result: Result) -> None:
    def version(component: Component) -> str:
        if component.version:
            return component.version
        return f"? ({', '.join(sorted(component.specs))})" if component.specs else "?"

    rows = [("ECOSYSTEM", "NAME", "VERSION", "TYPE", "USE", "CONFIDENCE", "FOUND IN")]
    for key in sorted(result.components):
        c = result.components[key]
        first = min(c.sources, default=None)
        where = f"{first.file}:{first.line}" if first and first.line else first.file if first else ""
        more = f" (+{len(c.sources) - 1})" if len(c.sources) > 1 else ""
        rows.append((c.ecosystem, c.name, version(c), "direct" if c.direct else "indirect", c.scope, c.confidence, where + more))
    rows = [tuple(_clean(cell) for cell in row) for row in rows]
    widths = [min(48, max(len(row[i]) for row in rows)) for i in range(6)]
    print()
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)) + "  " + row[6])
