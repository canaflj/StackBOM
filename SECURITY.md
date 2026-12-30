# Security

## Reporting a problem

Please do not open a public issue. On the repository's **Security** tab, choose **Report a
vulnerability** to send a private report. Say which version you used and how to repeat the problem.

Fixes are made for the newest version only.

## What counts

StackBOM reads projects that may have been made to cause harm. These are security problems:

- a scan runs code from the project, changes it, or reads files outside it
- an update test changes the project, or runs code from it or from a package when the user did not choose that
- the project is changed without the user choosing "Install this update" or "Undo this update", or in another way than was shown
- a failed or stopped installation leaves the project changed without saying so
- code that runs in a Docker test can reach the user's files, or the network during the tests
- a project's contents run as code in the dashboard or an exported web page, or as a formula in an exported file
- another website or computer can use the dashboard
- an update test uses a password, or runs a program from the project's settings, before the user chose to run the project's code
- a private package name, file path or password is sent online or saved where it should not be

Tests that run on your own computer have your rights. That choice is only meant for projects you trust, so what their
code can do there is not a security problem in StackBOM.

A missing or wrong package is an ordinary bug, so an issue is fine for that.
