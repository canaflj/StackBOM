# Contributing to StackBOM

Bug reports, ideas and pull requests are welcome.

## Reporting a problem

Open an issue with:

- what you did, what you expected and what happened
- the StackBOM version (`stackbom --version`), your system and your Python version
- if a package is missing or wrong: the few lines of the lockfile or build file that name it

**Remove anything private first**, such as company names, internal addresses and tokens. For a
security problem, follow [SECURITY.md](SECURITY.md) instead.

## Setting up

You need Python 3.11 or later. In your copy of the project:

```
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"      (Windows)
.venv/bin/python -m pip install -e ".[dev]"          (macOS, Linux)
```

Run the tests with `python -m pytest`, using the Python in `.venv`. They take about a minute and do not go online.
The npm update tests are skipped if npm is not installed.

The tests with the real Yarn and pnpm are skipped unless `STACKBOM_TEST_TOOLS` names a folder to keep those programs in. The first
time, they are fetched from the npm registry (several versions, so this needs some space):

```
STACKBOM_TEST_TOOLS=/path/to/a/folder python -m pytest tests/test_managers.py
```

## Rules every change must keep

1. **Never run the scanned project's code, or a downloaded package, without asking.** A scan only reads files and starts
   no programs. An update test may start npm, Yarn, pnpm or pub, on a cleaned copy with scripts turned off. Only `trial/suite.py` runs
   the project's code, in a copy, when the user chose that for that one test.
2. **Never change the scanned project.** Only `change/` does, after the user saw what will change and chose "Install" or "Undo".
3. **Unknown is never shown as safe.** If something was not read or not checked, say so and why.
4. **Nothing goes online unless the user turned it on, or started an update test.** Then only names and
   versions of public packages, and numbers of public issues, are sent. A new site must be added to `SITES` in `lookups.py`, so users see it first.
5. **Everything in a scanned project is untrusted.** Do not show it as HTML, print it unfiltered,
   put it in a spreadsheet as a formula, or let it lead outside the project folder.

The tests check most of these. During a test scan, going online, starting a program or writing a file is an error.

## Where things are

| Place | What it does |
|---|---|
| `src/stackbom/parsers/` | One file per package type. Each reads a folder and returns packages, links and warnings |
| `src/stackbom/lookups.py` | Online checks |
| `src/stackbom/versions.py` | Which version is newer, for each package type |
| `src/stackbom/exploits.py`, `support.py` | What is exploited, and until when versions are supported |
| `src/stackbom/trial/` | Testing an update. `managers.py` is for Yarn and pnpm. `suite.py` runs the project's own tests |
| `src/stackbom/change/` | Installing and undoing an update |
| `src/stackbom/compare.py`, `licences.py` | What changed between scans, and licence rules |
| `src/stackbom/report.py`, `export/` | The finished scan, and the files it can be saved as |
| `src/stackbom/web/` | The dashboard: plain JavaScript, with no build step |
| `action.yml`, `action.sh` | The GitHub Action |
| `tests/fixtures/` | Small sample projects, each with a hand-written `expected.json` |

## Adding or fixing a package type

1. Add a small sample project in `tests/fixtures/<name>/project/`. Use made-up private names, never real ones.
2. Write `expected.json` by hand, from what the files say. Do not copy StackBOM's own output.
3. Change the parser until the sample passes, then run all the tests.

## Pull requests

Keep each one to a single change, include a test for it, and describe what a user will notice.
Contributions are accepted under the project's [Apache-2.0 licence](LICENSE).
