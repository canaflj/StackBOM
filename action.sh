#!/usr/bin/env bash
# Runs a scan inside a GitHub workflow. See action.yml.
set -euo pipefail

python=""
for name in python3 python; do
  if "$name" -c 'import sys; sys.exit(sys.version_info < (3, 11))' > /dev/null 2>&1; then python="$name"; break; fi
done
if [ -z "$python" ]; then
  echo "StackBOM needs Python 3.11 or later. Add a setup-python step before it."
  exit 2
fi

place="${RUNNER_TEMP:?}/stackbom"
"$python" -m venv "$place"
bin="$place/bin"
[ -d "$bin" ] || bin="$place/Scripts"
"$bin/python" -m pip install --quiet --disable-pip-version-check "$ACTION_FOLDER"
export STACKBOM_DATA="$place/data"

arguments=(scan "$INPUT_FOLDER")
add() {  # one argument for each line that is not empty
  local line
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    if [ -n "${line// /}" ]; then arguments+=("$1=$line"); fi
  done <<< "$2"
}
add --exclude "$INPUT_EXCLUDE"
add --deny-licence "$INPUT_DENY"
add --export "$INPUT_EXPORT"
add --fail-on "$INPUT_FAIL_ON"
if [ "$INPUT_ONLINE" = "true" ]; then arguments+=(--online); fi

# Names in a project are not trusted, so nothing that is printed may be read as a command for GitHub.
pause=$("$python" -c 'import secrets; print(secrets.token_hex(16))')
echo "::stop-commands::$pause"
code=0
"$bin/stackbom" "${arguments[@]}" > "$place/result.txt" || code=$?
cat "$place/result.txt"
echo "::$pause::"

if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then  # indented text is shown exactly as it is
  { echo "### StackBOM"; echo; sed 's/^/    /' "$place/result.txt"; } >> "$GITHUB_STEP_SUMMARY"
fi
exit "$code"
