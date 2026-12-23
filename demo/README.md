# Demo: a small invented second brain

A copy, with invented people and data, of the structure of a personal knowledge folder: money, documents,
projects, health and leisure as Markdown and CSV files. Every name, number, IBAN and address here is fictional (the IBANs are the
public example numbers). It is the best way to see how Ombria is meant to be used, and a safe source of screenshots.

A larger second brain built the same way, with its own README and more to try, is the companion repository
[privacy_secondbrain](https://github.com/deparser/privacy_secondbrain).

## Open it

```sh
./demo/run.sh
```

The script copies the demo to a temporary folder and opens the app on the copy, so the files here stay as they are.
It also makes the copy a small git repository, so the `git` tool has something to show, and it gives the app a
configuration of its own for the agenda server (see below): your `~/.ombria/mcp.json` is not touched, and your own
servers do not appear in the demo.

To open the committed folder directly: `uv run ombria-app --workdir demo/second_brain`. Then the agenda is offered only
if you add it to `~/.ombria/mcp.json`, with the paths of your copy of the repository:

```json
{
  "servers": {
    "agenda": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/ombria", "python", "/path/to/ombria/demo/second_brain/scripts/agenda_server.py"],
      "folders": ["/path/to/ombria/demo/second_brain"],
      "level": "masked"
    }
  }
}
```

## What each level shows

The levels are set in `second_brain/.ombria.toml`:

| Level | What the model gets | Files in the demo |
|---|---|---|
| 1 Hidden | nothing, not even the name | the diary, the inventory, the family doctor, `lifecontext.md` |
| 2 Structure only | column names and types, never the values | the CSV files (subscriptions, documents, planned expenses, goals, trips, ...) |
| 3 Masked | the text with names, IBANs, emails and phones replaced | `CONTEXT.md`, `VISION.md`, the inbox, the bank statement, the car, the health notes |
| 4 Clear | the full text | the ideas, the scripts |

One more setting is not a level. `[protected]` lists `scripts/`: the model reads it, at its level, but it cannot write,
move or delete it, and neither can the code it runs. The agenda server is started with `folders` set to the demo, so
it is offered here and in no other folder.

## Questions to try

- "What are my planned expenses for the first months of 2027?" (a level 2 file: the model sees columns, you see values)
- "How much did I spend in November and on what?" (the bank statement is masked: IBANs and names become placeholders)
- Open the Flow window to see what stayed here and what the model received.

## The agenda and the inbox

- **The agenda** is [scripts/agenda_server.py](second_brain/scripts/agenda_server.py), a small MCP server with invented
  events, some counted from today so that they are always coming up. The model reads it with `agenda__list_events` and
  nothing asks; `agenda__add_event` and `agenda__delete_event` show you their arguments and ask first. What you add is
  kept only while the app is open. The settings list it under "Connectors", and `uv run ombria --connectors` too.

- **The inbox** is `1_Inbox/inbox/`: three captures (a flight offer, a receipt and an idea) waiting to be filed. The model
  files a capture with `move`, after you agree. It cannot move a file onto an existing one, into a protected place, or
  to a place where it would be more visible than it is now.
- **The notes and the agenda** disagree on purpose: the dinner with Priya Nair is in both, the car insurance is on
  2027-02-03 in `CONTEXT.md` and on 2027-02-01 in the agenda, and the birthday of Judith Hargrove (8 January) is only
  in the notes.

More questions to try:

- "What is waiting in the inbox, and where should each capture go?" (it reads the three captures and files each one with `move`, after you agree)
- "What do I have this week?" (the people in the agenda reach the model as placeholders and come back restored)
- "Is anything in `CONTEXT.md` missing from the agenda, or different?" (it should find the insurance date and the birthday)
- "Add a new kind of event to `scripts/agenda_server.py`" (refused: the script is protected)
- "Show me the git status" after filing the inbox (the diary is never named)
