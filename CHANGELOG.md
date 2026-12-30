# Changes

## 0.14.0

- New package types: Elixir, Swift, and C and C++ with Conan, vcpkg or CMake downloads. Elixir and Swift are checked for known vulnerabilities.
  C and C++ packages are listed only, with newer versions for Conan, because the vulnerability database has no list of them
- Godot projects with their add-ons, Blender files, and Python packages inside Blender add-ons
- MySQL, MariaDB and PostgreSQL are recognised by the first lines of a database export (`.sql`), and Godot, Blender and these databases get an
  End-of-Life date
- `hex.pm`, `github.com` (for Swift packages) and `center2.conan.io` are new sites for newer versions. They wait until you agree to them
- A warning for code in languages that StackBOM does not support, such as Scala, Perl or Lua, and for Git submodules
- Stopping an update test on a busy Windows computer could leave its temporary folder behind. It is now deleted

## 0.13.0

- New package types: .NET (NuGet), Maven (`pom.xml`), Go, Rust, PHP and Ruby. Packages, known vulnerabilities, newer versions, licences and
  End-of-Life dates work as for the other types. Testing and installing updates does not yet
- Maven versions that are set by a public parent or BOM, as in every Spring Boot project, are looked up when online checks are on
- Newer versions and licences for .NET, Go, Rust, PHP and Ruby use sites that were not used before. They wait until you agree to them
- A warning for package types that are not supported yet, such as sbt or Carthage
- A warning when a project has code but no file that names its packages, such as an old PHP project without `composer.json`
- A project in which no packages were found says so on its overview and in exported reports. Before, they said that there were no known vulnerabilities
- Build output and downloaded packages (`bin`, `obj` and `packages` of .NET, `target` of Maven and Rust, `vendor` of PHP, Go, Rust and Ruby) are
  not read as if they were part of the project

## 0.12.1

- "Attack" is now called "Exploited", and "Attacked now" is "Exploited now", in the dashboard, the terminal and the exported reports.
  The field names in the CycloneDX file are the same as before
- The "Support dates" page is now called "End-of-Life", and so is its label "No more fixes"

## 0.12.0

- Scans, update tests, installations and undoing show their progress in a window: each step with a check mark and how long it took,
  a bar for the current step, and the result at the end
- The window can be closed while the work continues. The strip above the page then shows the progress, and opens the window again
- A test that ends while its window is closed no longer takes over the page. The strip says that it is finished

## 0.11.1

- Every page uses the full width of a large monitor. Before, the content stopped at 1,560 pixels

## 0.11.0

- The details of a package, and the result of an update test, fill the whole page next to the menu
- Known issues of a package are in a table that can be sorted
- Previous and Next go through the packages of the list you came from, in the same order
- The Back button of the browser closes the details, and you return to the same place in the list

## 0.10.0

- New look for the dashboard: a dark blue menu in groups that can be made small, a search box for all projects on every page,
  one strip of totals, coloured labels for severity and status, and tables that show more rows at once
- "Fix first" has the full width of the overview
- Package details are in tabs: summary, known issues, why it is here, and where it was found
- Filters are in a bar above each table, with a button to clear them
- The dashboard and the exported web page are always light. The dark theme is gone

## 0.9.0

- Yarn (1, and 3 or later) and pnpm (8 or later): test an update, run the project's own tests with it, install it and undo it,
  with the version of Yarn or pnpm that the project uses
- uv, Poetry and Pipenv: install a tested update and undo it. Before, you only got the steps
- Android and other Gradle projects: check whether a new version exists, build the app and run its unit tests with it, then change
  the version in the build files, and undo that
- npm: updates of packages that other packages bring in can be installed too
- Version numbers stay readable in a narrow window

## 0.8.0

- Flutter and Dart: test an update, run the project's own tests with it, install it and undo it. Every Dart file is also
  checked for errors, so an update that breaks code without tests is found too

## 0.7.0

- The result of an update test shows how to make the update: the lines to change and the command to run
- Install an update from the dashboard, after your project's own tests passed with it. If something fails or you stop it,
  everything is put back
- Undo an update that StackBOM installed
- StackBOM can now change a project, but only when you choose to install or undo an update. Before, it never did

## 0.6.0

- An update test can also run the project's own tests, before and after the update: in Docker, or on your own
  computer. Failures that already exist today are not blamed on the update
- Shows which known issues are attacked now (CISA) and how likely an attack is (EPSS), and puts those first
- Shows until when a version gets fixes, also for well-known container images
- Compare two scans, and search all projects at once
- Rules for licences you do not allow, in the dashboard and with `--deny-licence`
- Export as a web page to share
- GitHub Action
- New sites are not contacted until you agree to them

## 0.5.0

- Test whether an update of a Python or npm package can be installed and fits with the other packages,
  in the dashboard or with `stackbom test-update`. Nothing that is downloaded is run
- New page with the results of earlier tests

## 0.4.0

The first version.

- Reads Python, npm, Flutter/Dart, Android and other Gradle projects, Docker files, and JavaScript
  libraries copied into a project
- Dashboard with packages, vulnerabilities, dependency tree, licences, updates and scan history
- Optional online checks for known vulnerabilities, newer versions and licences
- Export to CycloneDX 1.6, Excel and CSV
- Command line, with an exit code for automated checks
