# Changes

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
