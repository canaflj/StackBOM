# How StackBOM is designed, and what comes next

StackBOM is a free, local tool. You point it at a project folder, and it lists every
library, framework and dependency it finds, with known vulnerabilities, licences and
outdated versions, in a dashboard on your own computer.

Licence: Apache-2.0. All code is written from scratch.

## 1. Rules the design must keep

1. **Scanning never runs the project's code.** No `npm install`, no Gradle, no `setup.py`.
   StackBOM only reads files. Only an update test can run it (section 9), in a copy, and only if the user
   chooses that for that one test.
2. **"Unknown" is never shown as safe.** "No known vulnerabilities" appears only when the
   check really ran for that exact version. Otherwise the result says "not checked" and why.
3. **Offline by default.** No network calls until the user turns lookups on or starts an update test. No telemetry.
4. **Scans and tests never change the project.** Only installing or undoing an update does (section 10), after the user has seen
   what will change and agreed. Scan data is stored in the user's own app-data folder.
5. **Local only.** The dashboard listens on 127.0.0.1.

## 2. What it includes

- Scanning: Python, npm, Flutter/Dart, Android Gradle, Maven, .NET, Go, Rust, PHP, Ruby, Elixir, Swift, C and C++, Godot, Docker files
- Dashboard: projects, inventory, dependency tree, vulnerabilities, licences, outdated packages
- A confidence level on every component
- Export: CycloneDX JSON, web page, Excel, CSV
- Testing whether an update fits, for Python, npm, Yarn, pnpm, Flutter/Dart and Gradle, and running the project's own tests with it
- Showing how to make an update, installing it after its tests passed, and undoing it
- What to fix first: exploited now (CISA KEV), and chance of being exploited (EPSS)
- End-of-life dates, for packages and container images
- Comparing scans, searching all projects, licence rules
- A GitHub Action
- Command-line mode
- Install from GitHub on Windows, macOS and Linux

**Later:** testing updates of the newer types, CocoaPods, scheduled scans, container images.

## 3. What each ecosystem can really provide

Because StackBOM only reads files, results depend on which files the project has. The
dashboard shows these limits instead of hiding them.

| Ecosystem | Files read | Exact versions | Indirect packages | Full tree |
|---|---|---|---|---|
| Python | `poetry.lock`, `uv.lock` | Yes | Yes | Yes |
| Python | `requirements*.txt`, `pyproject.toml`, `Pipfile.lock` | Only if pinned (`Pipfile.lock`: yes) | Only if listed | No |
| Python | A `.venv` inside the project (metadata files only) | Yes, as installed | Yes | Yes |
| npm | `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml` | Yes | Yes | Yes |
| npm | `package.json` alone | No, ranges only | No | No |
| JavaScript | Libraries copied into the project; CDN links in web pages | If stated in the file, its name or the address | No | No |
| Any | Install scripts | No: a warning only | No | No |
| Flutter/Dart | `pubspec.lock` | Yes | Yes | No |
| Flutter/Dart | `.dart_tool/package_graph.json`, when present | With `pubspec.lock` | Yes | Yes |
| Android Gradle | `gradle.lockfile` | Yes | Yes | No |
| Android Gradle | `libs.versions.toml`, `build.gradle`, `build.gradle.kts` | Usually, for direct ones | No | No |
| Maven | `pom.xml` | Usually, for direct ones | No | No |
| .NET | `packages.lock.json`, `obj/project.assets.json` | Yes | Yes | Yes |
| .NET | Project files, `packages.config` | Usually, for direct ones (`packages.config`: yes) | Only in `packages.config` | No |
| Go | `go.mod` | Yes | Yes, from Go 1.17 | No |
| Rust, PHP, Ruby | `Cargo.lock`, `composer.lock`, `Gemfile.lock` | Yes | Yes | Yes |
| Elixir | `mix.lock` | Yes | Yes | Yes |
| Swift | `Package.resolved` | Yes | Yes | No |
| C and C++ | `conan.lock` | Yes | Yes | No |
| C and C++ | `conanfile.txt`, `conanfile.py`, `vcpkg.json`, CMake downloads | Only if pinned | No | No |
| Godot, Blender, databases | `project.godot`, `plugin.cfg`, `.blend`, `.sql` exports | The version of the program that made the file | No | No |
| Docker | `Dockerfile`, `compose.yaml` | Image tag or digest | No | No |

What this means in practice:

- **Android Gradle is the weakest.** Build files are code, and StackBOM will not run them.
  Without a lockfile it finds only directly declared packages, and a warning says so.
- **`package_graph.json` is generated on the developer's machine**, so a fresh clone of a
  Flutter project often won't have it.
- **Docker images are listed, not opened.** Packages inside an image are not checked.
- **Gradle plugins are listed but not checked.** The vulnerability database does not know them by their plugin name.
- **Versions set by a platform (BOM)**, common with Jetpack Compose and Spring Boot, are shown as unknown.
- When there is no tree, the page shows a flat list with the reason.

**Confidence levels**

| Level | Meaning |
|---|---|
| High | Exact version from a lockfile or installed metadata |
| Medium | Exact version pinned in a manifest |
| Low | A version range, a value read from build code, or a Docker image tag |
| Unknown | Component found, version not determined |

## 4. Online lookups

Turned on by the user. The first time, a screen lists exactly which sites are contacted and what is sent.

| Data | Source |
|---|---|
| Vulnerabilities | OSV (`api.osv.dev`) for all package types except images, Gradle plugins, and C and C++ |
| Latest version and licence | Each type's own registry, and `api.deps.dev` for licences of Go, Rust and Ruby. Swift packages have no registry, so the tags of their repository on `github.com` are read. For example `pypi.org`, `registry.npmjs.org`, `pub.dev` |
| Latest version and licence, Android | Google Maven and Maven Central (licence from the package's POM file) |
| Issues that are exploited now | CISA's list (`www.cisa.gov`), downloaded whole |
| Chance of being exploited in the next 30 days | EPSS (`api.first.org`), by CVE number |
| End-of-life dates | `endoflife.date`, by product name |

- Only package names and versions, and CVE numbers, are sent. Never file paths, project names or source code.
- **Private packages:** anything from a private registry, Git URL or local path is not sent,
  and shows "not checked: private source". Users can also list name patterns to exclude.
- Only exact versions are checked for vulnerabilities. A range shows "not checked: no exact version".
- The sites a user agreed to are saved. A site added in a later version is not used until the user has seen it.
- `endoflife.date` publishes which packages it knows. Matching happens on the user's computer, so it is only asked
  about products it knows, never about other packages.
- No date is not the same as supported, and an issue without a CVE number has no known chance of being exploited. Both say so.
- Latest versions are kept for one day. Vulnerabilities are checked again on every scan.
- If a lookup fails, the result is "not checked", never "clean".
- The same issue under several ids (CVE, GHSA, PYSEC) is shown once.

## 5. Architecture

Python 3.11 or later, FastAPI with Uvicorn, SQLite, and a page in plain
JavaScript with no build step. Users don't need Node.js, a separate web server or a database server.

```
src/stackbom/
  cli.py          commands
  scanner.py      walks the folder, picks parsers, merges results
  parsers/        one file per ecosystem, all with the same interface
  versions.py     version comparison: each package type has its own rules
  lookups.py      OSV and registry clients
  exploits.py     attacked issues and chance of attack
  support.py      end-of-life dates
  licences.py     licence groups and the user's licence rules
  compare.py      what changed between two scans
  report.py       the finished scan, used by the dashboard, the database and the exports
  store.py        SQLite
  trial/          testing an update: python.py, npm.py, managers.py (Yarn, pnpm), dart.py and gradle.py; suite.py runs the project's own tests
  change/         making an update for real: the steps, installing, undoing; edits.py changes version numbers in files
  export/         CycloneDX, web page, Excel, CSV
  web/            FastAPI routes and the page
tests/
  fixtures/       small sample projects
```

Each parser takes a folder and returns components, links between them and warnings. A parser
that fails on one file reports a warning, and the scan continues.

**Commands**

```
stackbom                                      start the dashboard and open the browser
stackbom scan <folder>                        scan and print a summary
stackbom scan <folder> --online               include lookups for this scan
stackbom scan <folder> --export sbom.json     write CycloneDX (also .html, .xlsx and .csv)
stackbom scan <folder> --fail-on high         exit code 1 if a high or critical issue is found
stackbom test-update <folder> <package> --to <version>   test whether an update fits
stackbom find <name>                          which saved projects use a package
```

With `--fail-on`, components that could not be checked are always reported in the output.

## 6. Data stored

| Table | Holds |
|---|---|
| `projects` | Name, folder, date added |
| `scans` | Project, date, StackBOM version, online or offline, totals |
| `components` | Scan, ecosystem, name, version, direct or indirect, runtime or dev, licence, confidence, support date |
| `component_sources` | Component, file and line where it was found |
| `dependencies` | Which component brought in which |
| `inputs` | Files the results were read from |
| `findings` | Component, advisory id, aliases, severity, summary, affected and fixed versions, attacked since, chance of attack |
| `warnings` | Files that could not be read, and why |
| `trials` | Project, date and result of each update test |
| `updates` | Each installed update: what changed, and whether it is installed, undone or stopped halfway |
| `lookup_cache` | Saved registry responses and their date |
| `settings` | Online on/off, sites agreed to, excluded name patterns, licence rules |

Each scan is kept. Licence rules are applied when a scan is shown, so a changed rule also applies to earlier scans.

## 7. Screens

1. **Projects:** every project, last scan, component count, vulnerabilities by severity, number not checked. Buttons to add and scan.
2. **Project overview:** totals, scan warnings, ecosystems found.
3. **Inventory:** searchable table. Clicking a row shows the source file, licence, advisories and what brought it in.
4. **Dependency tree:** expandable, with a "why is this here?" path.
5. **Vulnerabilities:** severity, affected package, fixed version, and a plain-language suggestion.
6. **Licences:** grouped by licence, with unknown listed first.
7. **Outdated:** current and latest version, marked major, minor or patch.
8. **End-of-Life:** until when each version gets fixes, ended ones first.
9. **Update tests:** every update that was tested, with the result and the reason, and how to make it. Installed updates, with Undo.
10. **Scan history:** every earlier scan, which can be opened again or compared with another.
11. **Export:** CycloneDX, web page, Excel and CSV.
12. **Search all projects:** by package, version or issue number.
13. **Settings:** online lookups, excluded packages, licence rules, clear saved answers.

## 8. Security

Scanned projects are untrusted input, so:

- Limits on file size, file count and folder depth. Links pointing outside the project are not followed.
- Safe parsers only for YAML and XML.
- Package names and descriptions are escaped in every page.
- Excel and CSV cells that look like formulas are neutralised.
- Passwords or tokens in registry URLs are removed before anything is stored or exported.
- The dashboard checks the Host header and needs a per-session token for all data, so another
  website open in the browser cannot control it.

## 9. Testing an update

The first question: can the new version be installed, and does it fit with the other packages? This runs nothing
that is downloaded. The second question is optional: do the project's own tests still pass?

**Python** starts no program. StackBOM reads the details PyPI publishes about each file, and searches for a
combination that fits with `resolvelib`, which pip uses too. The versions in use now are tried first, so only what
must change is reported. It uses the Python version of the project, and the files made for this computer.

**npm** is asked to work out the versions itself, because its rules are its own. It gets a new copy of the
`package.json` files and the lockfile, in a temporary folder that is deleted afterwards:

- no scripts, and every script turned off with `--ignore-scripts`
- no settings from the project or the user, except how strict npm must be about peer dependencies
- nothing that is private, or excluded by the user, so those names are not sent
- only versions are worked out (`--package-lock-only`); no package is installed

**Yarn and pnpm** work in the same way, in the version that the project uses: from its `packageManager` line, its settings or its
lockfile. npm fetches that program from the npm registry into StackBOM's data folder. It gets settings that decide which versions are
chosen, but none with an address, a password or a program in it. Projects with patches or a `.pnpmfile` of their own are not tested,
because the result would be about something else.

**Flutter and Dart** updates are worked out by pub, in the same way: a new copy of the `pubspec.yaml` files and the lockfile,
without private packages. pub downloads packages into the user's own pub cache, because it is made to be shared and a second
one would be large. It compares each file with pub.dev's checksum, and runs nothing.

**Gradle** build files are programs, and nothing but a build shows whether a version fits. So the first question gets a smaller
answer: does the version exist, where is it written, and which packages share that setting? The changed files are read again
in the way a scan does, to be sure that nothing was missed. Everything else is known after building.

All but Gradle are run once for today's versions as well, so problems that already exist are not blamed on the update.
The new files are then downloaded, compared with the registry's checksums and thrown away.

A test that cannot be done is "no answer", never "fits". It ends after 10 minutes, and the user can stop it.

**The project's own tests** run code, so the user chooses this for every single test. The project is copied without
files that may hold passwords, and the copy is deleted afterwards. Today's versions are installed and tested first, then
the update. A failure that is there today is not blamed on the update, and a new one is tried again once.
Without tests, StackBOM only checks that the packages install and load. Dart code is always checked for errors as well, with
`dart analyze`, because an app usually has more code than tests.
For Gradle, the app is built with the project's own `gradlew`, and its unit tests are run. A build that breaks counts as one failure.

- **In Docker:** nothing of the computer is shared with the container. Files are copied in, all extra rights are
  removed, memory is limited, and the network is disconnected before the tests start.
  Python packages are worked out for Linux there, whatever the user's own system is. Flutter and Gradle have no official
  image with their tools, so those run on this computer only.
- **On this computer:** with the user's own rights, and without the user's other environment variables. Everything it
  started is ended with it. This protects against leftovers, not against harmful code, so the page asks for trust.

This ends after 40 minutes.

## 10. Making an update

The only part that changes a project. It is offered when the project's own tests passed with that version, for every
package tool above. Where it cannot be done safely, the user gets the reason and the steps to do by hand.

- **Shown first.** The page shows each line and package that will change. If the project changed since then, nothing happens.
- **Only what was tested.** The versions are worked out again just before. If other packages would change than in the test, it
  stops. pip gets the exact versions and nothing else; what npm did is compared with the test afterwards.
- **The way back comes first.** Old and new pip files, and copies of the project's own files, are saved in the data folder before
  anything changes. Installing and going back with pip then need no internet. npm and pub go back with the old lockfile.
- **uv, Poetry and Pipenv** only update the lockfile. pip installs the packages, so they are the tested ones, and going back needs
  neither the program nor the internet. A lockfile with other versions than in the test is a failure.
- **Yarn and pnpm** run in the version that the project uses, and go back with the old lockfile.
- **Gradle** is not started. Only the version in the build files changes.
- **pub gets the tested versions** through a `pubspec_overrides.yaml` that is there for a moment. After that, `pubspec.yaml` has the new
  range, and pub leaves the versions alone because they fit.
- **All or nothing.** After any failure or stop, everything is put back and checked. The database records each step, so after a
  power cut the update shows as not finished, and can be undone.
- **Undo** works for the last installed update, and then for the one before it. If a file was edited since, only StackBOM's own lines
  go back. If that is not possible, or a package was changed since, nothing is undone.
