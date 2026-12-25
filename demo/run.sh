#!/bin/sh
# Open the demo in the app. The demo is copied to a temporary folder first, so that levels, files and chats you change
# while trying it never touch the committed example. Run it from anywhere: ./demo/run.sh
set -e
here="$(cd "$(dirname "$0")" && pwd)"
copy="${TMPDIR:-/tmp}/ombria-demo"
config="$copy.tools.json"

# start from a fresh copy every time
rm -rf "$copy" "$config"
mkdir -p "$copy"
cp -R "$here/second_brain/." "$copy/"

# the copy is a git repository of its own, so the git tool has something to show; nothing here reaches your own settings
git -C "$copy" init -q
git -C "$copy" config user.name "Demo"
git -C "$copy" config user.email "demo@example.invalid"
git -C "$copy" add -A
git -C "$copy" -c commit.gpgsign=false -c core.hooksPath=/dev/null commit -q -m "Demo folder"

# two scripts are tools only in this copy, through a list of its own, so your ~/.ombria/tools.json is not touched:
# the budget stays in the sandbox, the agenda has internet. expiries.py is left as an ordinary script
cd "$here/.."
export OMBRIA_TOOLS_CONFIG="$config"
uv run ombria --workdir "$copy" --add-tool scripts/budget.py
uv run ombria --workdir "$copy" --add-tool scripts/agenda.py --internet

# open the app on the copy
exec uv run ombria-app --workdir "$copy"
