# StackBOM

StackBOM lists every library and dependency in a project folder, in a dashboard on your own
computer. It shows known vulnerabilities, newer versions, licences and which package brought
in which, what is being exploited right now, and until when a version still gets fixes. You can also test
an update, install it, and undo it. A scan never runs the project's code or changes the project. StackBOM only changes a
project when you choose to install or undo an update.

![The dashboard, showing one project's packages, vulnerabilities and what to fix first](docs/dashboard.png)

**Early version.** See [what it supports](#what-it-supports) and its [limitations](#limitations). How it works and what comes next is in [docs/PLAN.md](docs/PLAN.md).

## What it supports

StackBOM has no fixed list of libraries. It lists every package that your project files name. The frameworks below are examples.

### Languages and frameworks

| Platform | Frameworks and libraries, for example | Found from |
|---|---|---|
| **Python** | Django, Flask, FastAPI, SQLAlchemy, NumPy, Pandas, PyTorch | pip, uv, Poetry and Pipenv files, or a virtual environment |
| **JavaScript and TypeScript** | React, SolidJS, Next.js, Vue, Angular, Svelte, Express, NestJS, Electron, React Native | npm, Yarn and pnpm files |
| **JavaScript without a package file** | jQuery, Bootstrap, Chart.js | Files copied into the project, and web pages that load them from a CDN |
| **Flutter and Dart** | Flutter, Riverpod, Bloc, Dio | `pubspec.lock`, `pubspec.yaml` |
| **Android** (Android Studio) | AndroidX, Jetpack Compose, Retrofit, OkHttp, Room | Gradle files |
| **Java and Kotlin** | Spring Boot, Hibernate, Jackson, Log4j, Ktor, JUnit | Gradle files or `pom.xml` (Maven) |
| **.NET**: C#, Visual Basic, F# | Packages in ASP.NET Core, Blazor, WPF, Windows Forms and MAUI projects, such as Entity Framework Core and Serilog | Project files and NuGet files |
| **PHP** | Laravel, Symfony, Guzzle, Monolog, PHPUnit | Composer files |
| **Ruby** | Rails, Sinatra, Nokogiri, Puma, RSpec | Bundler files, `*.gemspec` |
| **Go** | Gin, Echo, gRPC, Cobra, GORM | `go.mod` |
| **Rust** | Tokio, Serde, Actix Web, Axum, Tauri | Cargo files |
| **Elixir** | Phoenix, Ecto, Plug, Jason | `mix.lock`, `mix.exs` |
| **Swift**: iOS, macOS and server | Alamofire, SwiftNIO, Vapor | Swift Package Manager files, also inside Xcode projects |
| **C and C++** | OpenSSL, zlib, Boost, fmt, GoogleTest | Conan and vcpkg files, and what CMake downloads |

### Programs, databases and containers

| Platform | What is listed | Found from |
|---|---|---|
| **Godot** | The Godot version, and add-ons | `project.godot`, `addons/*/plugin.cfg` |
| **Blender** | The Blender version, and Python packages inside add-ons | `.blend` files that are not compressed, `blender_manifest.toml` |
| **MySQL, MariaDB, PostgreSQL** | The version of the database server | An export in the project (`.sql`), or a Docker image |
| **Docker** | Images, such as `python`, `node`, `nginx` and `postgres` | `Dockerfile`, Compose files |

### What is checked for each

The first four need online checks to be on.

| Platform | Known vulnerabilities | Newer versions | Licences | End-of-Life date | Test and install updates |
|---|---|---|---|---|---|
| Python | Yes | Yes | Yes | Well-known ones | Yes |
| JavaScript and TypeScript | Yes | Yes | Yes | Well-known ones | Yes |
| JavaScript without a package file | Well-known ones | Well-known ones | Well-known ones | Well-known ones | No |
| Flutter and Dart | Yes | Yes | Yes | No | Yes |
| Android, Java and Kotlin with Gradle | Yes, except build plugins | Yes | Yes | Well-known ones | Yes |
| Java and Kotlin with Maven | Yes | Yes | Yes | Well-known ones | No |
| .NET, PHP, Ruby, Go, Rust, Elixir | Yes | Yes | Yes | Well-known ones | No |
| Swift | Yes | Yes | No | Well-known ones | No |
| C and C++ | No | Conan only | No | No | No |
| Godot, Blender, databases | No | No | No | Yes | No |
| Godot add-ons | No | No | No | No | No |
| Docker images | No | No | No | Well-known ones | No |

Some projects of a supported type cannot be updated by StackBOM. It then says why. See [Testing an update](#testing-an-update).

### Not supported yet

StackBOM shows a warning when it finds the package files of one of these, or more than a few code files, so the list is not mistaken for a complete one:

- **iOS:** CocoaPods and Carthage
- **Languages:** Scala (sbt), Clojure, Haskell, Erlang, Perl, Lua, R, Visual Basic 6, Pascal and Delphi
- **Package tools:** Conda, PDM and `pylock.toml` (Python), the lockfile of Bun (JavaScript), Paket (.NET), Ivy (Java), Bazel

Unity and Unreal Engine packages are not supported either, and have no warning of their own yet.

### Where StackBOM itself runs

Windows, macOS and Linux, with Python 3.11 or later. See [Limitations](#limitations) for what it was tested on.

## Install

Needs [Python](https://www.python.org/downloads/) 3.11 or later, on Windows, macOS or Linux.

Download this repository (**Code**, then **Download ZIP**) or clone it with Git. Then open a terminal in
its folder and run:

```
python -m venv .venv
.venv\Scripts\python -m pip install .        (Windows)
.venv/bin/python -m pip install .            (macOS, Linux)
```

Or, with [pipx](https://pipx.pypa.io): `pipx install .`

## Use

If you used a virtual environment, run it as `.venv\Scripts\stackbom` or `.venv/bin/stackbom`.

```
stackbom                                   open the dashboard at http://127.0.0.1:8420
stackbom scan <folder>                     summary and warnings, in the terminal
stackbom scan <folder> --list              also list every component
stackbom scan <folder> --exclude examples  skip folders with this name
stackbom scan <folder> --online            also check for vulnerabilities and newer versions
stackbom scan <folder> --online --fail-on high   exit code 1 if a high or critical issue is found
stackbom scan <folder> --export sbom.json  save the result (.json, .html, .xlsx or .csv; can be repeated)
stackbom scan <folder> --deny-licence "strong copyleft"   exit code 1 if a licence is not allowed
stackbom find log4j 2.14                   which saved projects use a package
stackbom test-update <folder> flask --to 3.1.1   test whether a newer version of one package fits
stackbom test-update <folder> flask --to 3.1.1 --run-tests docker   also run the project's own tests
```

Keep the terminal window open while you use the dashboard, and press Ctrl+C there to stop it.

## Testing an update

Open a package and select **Test an update**, or use the **Updates** page. StackBOM checks whether the
new version can be installed and fits with your other packages:

| Result | Meaning |
|---|---|
| Fits | It can be installed. Packages in between that change with it are listed |
| Fits with other changes | Only if other packages that your project asks for change too |
| Does not fit | Something does not accept the new version. The result says what |
| No answer | It could not be tested, with the reason |

This compares versions, downloads the new files and checks them against the registry's checksums. It does
not run them or your code, so it does not show whether your app still works. For that, let the test **also run
your project's own tests**. StackBOM asks this every time:

| Choice | What happens |
|---|---|
| In Docker | The safer choice. Everything runs in a container that cannot see your files, and is offline during the tests. Needs [Docker](https://docs.docker.com/get-started/get-docker/), and downloads a Python or Node.js image the first time |
| On this computer | No Docker needed. The code of your project and its packages runs with your own rights, so choose this **only for projects you trust** |

The tests run twice in a temporary copy: with today's versions, and with the update. Only what works today and
fails with the update counts against it. The result is **Tests pass**, **Tests fail** with a list, or, for a project
without tests, whether its packages still install and load. Files that may hold passwords, such as `.env`, are not copied, so tests that need them can fail.

| Project | Its tests are run with | Needed on your computer |
|---|---|---|
| Python: pip, uv, Poetry, Pipenv | `pytest`, or `manage.py test` for Django | Nothing more, or the project's Python version for tests on this computer |
| npm, Yarn 1 and 3 or later, pnpm 8 or later | The `test` script in `package.json` | Node.js with npm 7 or later. Yarn or pnpm is fetched for you, in the version that the project uses |
| Flutter and Dart | `flutter test` or `dart test` | Flutter or Dart |
| Android and other Gradle projects | The project's own `gradlew`: it builds the app and runs the unit tests | Java, and the Android SDK for an Android app |

- **Android and Gradle:** build files are programs, so without building, StackBOM only checks that the new version exists and
  finds where to change it. The result is then **Exists, not built**. Building can take several minutes, and runs on this computer only.
  Tests that need a phone or emulator are not run. Projects that use dependency locking or a list of checksums
  (`verification-metadata.xml`) cannot be tested yet.
- Flutter and Dart tests run on this computer only, because there is no official Docker image with Flutter. Every Dart file is
  also checked for errors, so an update that breaks code without tests is found too. New versions are kept in the cache that
  pub uses for all your projects.
- Your project is not changed. Python tests save no package files. For npm, Yarn and pnpm, StackBOM makes a copy of the package files
  in a temporary folder, without scripts, passwords or private packages, and deletes it afterwards.
- The answer is for your own kind of computer. A server with another system can need other files.
  A test in Docker uses Linux: packages made only for Windows or macOS are left out of it, and the ones only Linux needs
  are added. The result names them.
- Without a lockfile or virtual environment, the test can only use the ranges in your project files.

## Making the update

The result of a test shows **How to update**: which lines to change, and the command to run, with a copy button.

If your project's own tests passed with the new version, there is also **Install this update**. This is the only part of
StackBOM that changes your project. It shows exactly what will change and asks first. Then it:

1. checks again that the update still fits, and stops if other packages would change than in the test
2. saves the versions and files you have now, so there is always a way back. If it cannot, it changes nothing
3. installs the tested versions, changes the version in your project files, and scans again

If something fails, or you select **Stop**, everything is put back as it was. **Undo this update** on the **Update tests** page
puts the old versions back later. Work you did in the meantime stays: if undoing would lose it, StackBOM says so and changes nothing.

- **pip** needs a virtual environment inside the project.
- **uv, Poetry and Pipenv** must be installed on your computer. They update the lockfile, and pip then installs exactly the versions that were tested.
- **npm, Yarn, pnpm, Flutter and Dart** change the project themselves, and StackBOM compares what they did with the test.
- **Android and Gradle:** only the version in your build files changes. Gradle fetches the package when you build your app again. An
  app without unit tests cannot pass a test, so you get the steps only.
- Where StackBOM cannot do it, for example because your project has a rule of its own for that package, it says why and shows the steps.
- Close your app first. Files that are in use cannot be replaced.
- npm, Yarn and pnpm can run the installation scripts of packages and of your project, as they always do, so only install updates in projects you trust.
- The last update can be undone first, then the one before it, up to five per project. The saved copies are in StackBOM's own data folder.

## What to fix first

With online checks on, the overview lists vulnerable packages in this order: malicious packages, issues that are
**exploited now** (on [CISA's list](https://www.cisa.gov/known-exploited-vulnerabilities-catalog)), then by severity.
The percentage next to an issue is the chance that someone exploits it in the next 30 days
([EPSS](https://www.first.org/epss/)). It is a general estimate, not about your project.

**End-of-Life** shows until when the version you use gets fixes, from [endoflife.date](https://endoflife.date).
It also covers well-known container images, such as `python:3.8`. Only well-known products have such a date.

## Across scans and projects

- **Scan history**, then **What changed**: packages and known issues that came, went or changed between two scans.
  An issue only counts as gone if the package was really checked again.
- **Search all projects**: which of your projects use a package, or have an issue such as `CVE-2021-44228`.
- **Settings**, then **Licence rules**: licences you do not allow, as a group or by name, with exceptions by package.
  Where a package offers a choice of licences, one that is allowed is enough. If it only lists several without
  saying "or", all of them count. This is a guide, not legal advice.

## Export

From the **Export** page of the dashboard, or with `--export` on the command line:

| File | For |
|---|---|
| CycloneDX 1.6 (`.json`) | Other security and compliance tools, or a customer who asks for an SBOM |
| Web page (`.html`) | A report to send to someone. It opens in any browser, without internet or scripts |
| Excel (`.xlsx`) | Reading and sharing: summary, packages, vulnerabilities, files read and warnings |
| CSV (`.csv`) | One plain list of packages |

- If online checks were off, or a package could not be checked, the file says so.
- Files hold the project name, package names and the files they were found in, but no code and not
  the full path of the project folder. Look through a file before you share it.
- `--export` never replaces an existing file unless you add `--overwrite`.

## In GitHub Actions

This repository is also an action. It installs StackBOM on the workflow's own machine and scans there. Nothing is
uploaded, and online checks are off unless you turn them on.

```yaml
- uses: actions/checkout@v7
- uses: canaflj/StackBOM@VERSION      # VERSION: a release of this repository
  with:
    online: "true"
    fail-on: high
    deny-licence: |
      strong copyleft
      BUSL-1.1
    export: sbom.json
```

| Input | Meaning |
|---|---|
| `folder` | The folder to scan. Without it, the whole repository |
| `exclude` | Folder names to skip, one per line |
| `online` | `"true"` to check for vulnerabilities, newer versions and support dates |
| `fail-on` | Fail at `critical`, `high`, `medium` or `low`. Needs `online` |
| `deny-licence` | Licence groups or names that are not allowed, one per line |
| `export` | Files to save, one per line. Add your own step if you want to keep them |

The result is also shown on the workflow's summary page. It needs Python 3.11 or later, which GitHub's own machines have.

## Privacy

- **Online checks are off until you turn them on.** Without them, StackBOM makes no network calls,
  except when you start an update test yourself.
- When on, it sends package names and versions to `api.osv.dev`, `pypi.org`, `registry.npmjs.org`,
  `pub.dev`, `dl.google.com` and `repo1.maven.org`. File paths, project names and code are never sent.
- For the other types it uses `api.nuget.org` (.NET), `proxy.golang.org` (Go), `index.crates.io` (Rust), `repo.packagist.org` (PHP) and
  `rubygems.org` (Ruby), `hex.pm` (Elixir), `github.com` (Swift packages), `center2.conan.io` (Conan), and `api.deps.dev` for the licences of Go, Rust and Ruby packages.
- It also downloads the list of exploited issues from `www.cisa.gov`, sends numbers of public issues (CVE) to
  `api.first.org`, and asks `endoflife.date` about well-known products by name, such as `django`. If you turned
  online checks on in an earlier version, these sites are not used until you agree to them.
- Installing an update uses the same sites. The package tools then use your own settings, so they can also contact your private registry.
- An update test contacts `pypi.org` and `files.pythonhosted.org`, `registry.npmjs.org`, `pub.dev`, or for Gradle `dl.google.com`,
  `repo1.maven.org` and, for plugins, `plugins.gradle.org`. It sends the
  names and versions of your public packages. npm, Yarn and pnpm also look up what those packages ask for themselves. Running tests in Docker can
  also download an image from Docker Hub. Building a Gradle project can contact every source in its build files. Tests that run on this computer can go online themselves.
- Packages from a private registry, Git, a web address or a local folder are never sent. You can
  exclude more by name in Settings. StackBOM knows a registry is private from the project's own
  files, not from settings elsewhere on your computer, so exclude those packages by name.
- A Gradle project does not say which source each package comes from. If it uses a private source,
  only packages from well-known public groups (such as `androidx`) are sent. The same goes for Maven, and for .NET unless `nuget.config`
  says which package comes from which source.
- Go does not write down where a package comes from. Names on servers that look internal, such as `gitlab.example.com` or `host.corp`, are not
  sent. A private repository on `github.com` looks like a public one, so exclude it by name.
  The same goes for Swift packages, unless their address starts with `git@` or `ssh://`.
- Anything that was not checked says so, with the reason. It is never shown as safe.
- Scans are saved only on your computer. Settings shows the folder.
- The dashboard accepts connections only from your own computer. StackBOM has no login, because it is made for one
  person on their own computer. Do not make it available to other computers. On a computer shared with other people,
  anyone signed in at the same time could open it, see your scans and change your projects.

## What it reads

| Files | Exact versions | Which package brought in which |
|---|---|---|
| `uv.lock`, `poetry.lock` | Yes | Yes |
| A virtual environment inside the project | Yes, as installed | Yes |
| `Pipfile.lock` | Yes | No |
| `requirements*.txt`, `pyproject.toml`, `Pipfile` | Only if pinned | No |
| `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock` | Yes | Yes |
| `package.json` alone | Only if pinned | No |
| `pubspec.lock` | Yes | With `.dart_tool/package_graph.json`, which `flutter pub get` creates |
| `pubspec.yaml` alone | Only if pinned | No |
| `gradle.lockfile` | Yes | No |
| `build.gradle`, `build.gradle.kts`, `libs.versions.toml` | Usually, for the packages they name | No |
| `pom.xml` | Usually, for the packages they name. With online checks on, also versions set by a public parent or BOM | No |
| `packages.lock.json`, `obj/project.assets.json` (after `dotnet restore`) | Yes | Yes |
| `.csproj`, `.vbproj`, `.fsproj`, `Directory.*.props` | Usually, for the packages they name | No |
| `packages.config`, `dotnet-tools.json` | Yes | No |
| `go.mod` | Yes | No |
| `Cargo.lock`, `composer.lock`, `Gemfile.lock` | Yes | Yes |
| `Cargo.toml`, `composer.json`, `Gemfile`, `*.gemspec` alone | Only if pinned | No |
| `mix.lock` | Yes | Yes |
| `Package.resolved`, `conan.lock` | Yes | No |
| `mix.exs`, `Package.swift`, `conanfile.txt`, `conanfile.py`, `vcpkg.json` alone | Only if pinned | No |
| `CMakeLists.txt`, `*.cmake` (`FetchContent`, `ExternalProject`, CPM) | Only if pinned | No |
| `project.godot`, `plugin.cfg`, `blender_manifest.toml`, `.blend` | Usually | No |
| `.sql` exports | The version of the server that the export came from | No |
| `Dockerfile`, Compose files | Image tag or digest | No |
| JavaScript libraries copied into the project, such as `vendor/jquery.min.js` | If the file or its name states it | No |
| Web pages that load libraries from a CDN | If the address states it | No |

**Confidence:** *high* = exact version from a lockfile or installed package; *medium* = exact
version stated in a project file; *low* = a version range, a value
worked out from build code, the program that a file was made with, or an image tag that can change; *unknown* = no version.

## Limitations

What is not supported at all is listed under [Not supported yet](#not-supported-yet).

**Tested on:** Windows 10, and Debian Linux except for npm, Yarn and pnpm updates. It is made for macOS too, but has not been tested there yet.

- **No lockfile:** some versions are unknown, and packages that your packages bring in can be missing. A package without an
  exact version cannot be checked for vulnerabilities.
- **Gradle:** build files are programs, and StackBOM does not run them to scan. Without a `gradle.lockfile`, only the packages they name are
  found, and a warning says so. Turning on Gradle's
  [dependency locking](https://docs.gradle.org/current/userguide/dependency_locking.html) creates that file.
- **Versions set by a platform (BOM)** in a Gradle project, common with Jetpack Compose and Spring Boot, are unknown.
- **Maven** has no lockfile, so only the packages that `pom.xml` names are found, not those they bring in.
- **.NET** projects without `packages.lock.json` need one `dotnet restore` or build on this computer. Otherwise only the packages that the
  project files name are found.
- **Go** projects set to a version before 1.17 do not name every package that other packages bring in.
- **C and C++** packages are not checked for vulnerabilities. Libraries that CMake takes from the computer (`find_package`), and code from Git
  submodules, are named in a warning without a version.
- **Databases** are only found by a Docker image or an export in the project. An export says which version it came from, and your
  server can be newer by now.
- **Blender** files that are saved compressed are not listed, because their version cannot be read. Godot 3 projects do not state one.
- **.NET, Maven, Go, Rust, PHP, Ruby, Elixir, Swift, C and C++** updates cannot be tested or installed by StackBOM yet.
- **Gradle plugins** are listed, but cannot be checked for vulnerabilities.
- **Docker images** are listed, but not opened or checked for vulnerabilities.
- **Private packages** are listed, but not checked online. StackBOM only knows that a package is private if the project's own files
  show it, so exclude others by name in Settings. See [Privacy](#privacy).
- **JavaScript libraries copied into the project** are recognised by file name or first comment. Only well-known public ones, such as
  jQuery, Bootstrap and Chart.js, are checked online. Any other file in a `vendor` folder is listed as a local file and never sent.
- **Code without a package file:** StackBOM reads the files that name packages, not the code itself. An old PHP project without `composer.json`, for
  example, gives an empty list, and a warning that says why.
- **Install scripts** (`.sh`, `.ps1`, `.bat`, `Dockerfile`) that install packages by name are reported as warnings. What they install is not listed.
- **End-of-Life dates** exist only for well-known products.
- **Built-in modules**, such as `os` in Python or `fs` in Node.js, are part of the language and are not listed.

Files it finds but cannot read are listed as warnings, so a short list is never mistaken for a complete one.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to report a problem, run the tests or add a package
type, and [SECURITY.md](SECURITY.md) for security problems. Changes are listed in
[CHANGELOG.md](CHANGELOG.md).

## Licence

[Apache-2.0](LICENSE)
