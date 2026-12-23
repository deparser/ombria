#!/bin/sh
# Open the demo in the app. The demo is copied to a temporary folder first, so that levels, files and chats you change
# while trying it never touch the committed example. Run it from anywhere: ./demo/run.sh
set -e
here="$(cd "$(dirname "$0")" && pwd)"
copy="${TMPDIR:-/tmp}/ombria-demo"
config="$copy.mcp.json"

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

# the agenda server of the demo is offered only in this copy, through a configuration file of its own, so that
# ~/.ombria/mcp.json is not touched and your own servers do not appear in the demo
cd "$here/.."
uv run python - "$copy" "$config" <<'PY'
import json
import sys

folder, config = sys.argv[1:3]
entry = {"command": sys.executable, "args": [f"{folder}/scripts/agenda_server.py"], "folders": [folder], "level": "masked"}
with open(config, "w", encoding="utf-8") as file:
    json.dump({"servers": {"agenda": entry}}, file, indent=2)
PY
export OMBRIA_MCP_CONFIG="$config"

# open the app on the copy
exec uv run ombria-app --workdir "$copy"
