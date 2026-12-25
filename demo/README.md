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
It also makes the copy a small git repository, so the `git` tool has something to show, and it makes two scripts
tools of the model in this copy only (see below): your `~/.ombria/tools.json` is not touched.

To open the committed folder directly: `uv run ombria-app --workdir demo/second_brain`. Then a script is a tool only if
you make it one: select it in the tree and choose under **Model tool**, below its level.

## What each level shows

The levels are set in `second_brain/.ombria.toml`:

| Level | What the model gets | Files in the demo |
|---|---|---|
| 1 Hidden | nothing, not even the name | the diary, the inventory, the family doctor, `lifecontext.md` |
| 2 Structure only | column names and types, never the values | the CSV files (subscriptions, documents, planned expenses, goals, trips, ...) |
| 3 Masked | the text with names, IBANs, emails and phones replaced | `CONTEXT.md`, `VISION.md`, the inbox, the bank statement, the car, the health notes |
| 4 Clear | the full text | the ideas, the scripts |

Files without a rule get the defaults: tables are structure only, the rest is masked.

One more setting is not a level. `[protected]` lists `scripts/`: the model reads it, at its level, but it cannot write,
move or delete it, and neither can the code it runs. That is what a tool
with internet needs, as the agenda is: the model must not be able to change code that runs outside the sandbox.

## Tools: three scripts, three settings

The level of a script says what the model may **see**; **Model tool** says whether it can **run** it by name
([how tools work](../docs/tools.md)).

| Script | Setting in `run.sh` | Mark in the tree | What it shows |
|---|---|---|---|
| [budget.py](second_brain/scripts/budget.py) | Sandbox | `tool` | no internet; it reads a structure-only table, so the totals and the chart are for you only |
| [agenda.py](second_brain/scripts/agenda.py) | Internet | `tool · web` | runs outside the sandbox, shows the exact command and asks; `list` can be always allowed |
| [expiries.py](second_brain/scripts/expiries.py) | Off | none | an ordinary script: run it with F5, debug it with ⌃F5 |

Try them in this order:

1. "How much do I plan to spend in 2027, month by month?" The model calls `budget`: after you allow it, the totals and
   a bar chart appear under the answer, and the model never sees them.
2. "What do I have this week?" The model calls `agenda`: **Always allow** `list`, then ask again.
3. Open **Settings → Tools**: compare the two kinds, take the allowed command back with **Ask again**, or add a tool.
4. Right-click `expiries.py`, choose **Sandbox** under *Tool of the model* and ask "What expires in the next 90 days?"
   Set it back to **Off** and it is an ordinary file again.
5. Open the Flow window while the model works: your computer, the sandbox, your tools, the model and the internet, with
   each move drawn between them.

## Things to try in the app

- **Tabs:** one click on a file opens a preview tab (italic name), a double click keeps it; right-click for **Close All**.
- **Tables:** open a CSV to edit it as a table with the real values, then press **As the model sees it**.
- **Levels:** select several files with Cmd or Shift and click, and set their level together.
- **Instructions:** [AGENTS.md](second_brain/AGENTS.md) goes to the model with every request, masked like any file.

## Questions to try

- "What are my planned expenses for the first months of 2027?" (a level 2 file: the model sees columns, you see values)
- "How much did I spend in November and on what?" (the bank statement is masked: IBANs and names become placeholders)
- Open the Flow window to see what stayed here and what the model received.

## The agenda and the inbox

- **The agenda** has invented events, some counted from today so that they are always coming up. As a tool with
  internet, `list`, `add` and `delete` ask first, and what it prints is masked like any other text. The script itself
  does not use the internet.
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
- "Add a new kind of event to `scripts/agenda.py`" (refused: the script is protected)
- "Show me the git status" after filing the inbox (the diary is never named)
