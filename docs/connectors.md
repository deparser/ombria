# Connectors

The model in Ombria cannot reach the network: its code runs in a sandbox. A **connector** is how it can still read your
calendar, download a file from a service or sync a device. It is a small program on your computer (an MCP server) that
offers the model a few fixed actions. Ombria starts it **outside** the sandbox, with your rights.

So a connector is as safe as the program you add. This page says how to choose one and how to make one.

## The rules of a safe connector

1. **Fixed actions.** It offers named actions, such as `calendar_read` or `garmin_sync`, never "run this command".
2. **Checked arguments.** Every argument has a type and a range: a date, a number, a value from a list, a short text.
   No argument is a command, a piece of code, a free path or a URL.
3. **Controlled output.** It returns only what the action is for: counts, a few known lines, the events of a day.
   An error is a short fixed sentence, never the raw output of a program.
4. **The user confirms changes.** An action that sends, writes or deletes is not marked as read-only, so Ombria asks
   you before each call. Only reading actions run at once.
5. **The model cannot change it.** If its script is inside a project, it is listed in `[protected]` of
   `.ombria.toml`: the model can read it but never edit, move or replace it, even with code.
6. **The narrowest access.** Give the service only the permission the actions need: for mail, read-only.

What a connector returns goes to the model masked, like a file at level 3. Choose `clear` only for a server whose
answers hold nothing private.

## Make one

From the folder of your project:

```sh
ombria --new-connector notes
```

This creates `scripts/notes_mcp.py` from a safe skeleton and protects it in `.ombria.toml`. The skeleton needs only
Python: it has the checks for the arguments, a helper that runs a program without a shell and keeps only the lines you
expect, an example action, `say_hello`, and two patterns to copy: `wrap_program`, for a program you already have, and
`call_service`, for the API of a service with a key. The rules are at the top of the file.

In the app: **Settings → Connectors → New from the safe skeleton…** does the same and opens the file.

You can ask a model to write the actions. Give it [the brief for a model](../src/ombria/agent/connector_brief.md) (the
app copies it for you) and say what the connector must do. **Read what it wrote before you add it**: it will run with
your rights. The [recipes](../src/ombria/agent/connector_recipes.md) (also in the app) say which actions and which
permissions fit a calendar, mail, files from a service, a health device or a message to yourself.

**Keys** go in a file next to the script whose name Ombria hides from the model, such as `service.key` or `.env`;
never in the code. **Packages** go in a virtual environment next to the script:

```sh
python3 -m venv scripts/.venv
scripts/.venv/bin/pip install NAME
```

Ombria then starts the script with that Python, and protects the `.venv` folder too, so the model cannot change the
packages it runs.

## Test an action

```sh
ombria --try-connector scripts/notes_mcp.py say_hello '{"name": "Ada"}'
```

The answer is printed here and never sent to the model: it is what the model would get, before masking. An action that
is not read-only asks before it runs, because the test is real. In the app, after **Try it**, each action has a
**Test** button with a field per argument.

## Add one

```sh
ombria --add-connector scripts/notes_mcp.py
```

Ombria protects the script, starts it once to list its actions, and adds it to `~/.ombria/mcp.json`, offered only in
this project, with masked results. It prints the command it will run, each action with "reads" or "asks first", and
what to check.

In the app: **Settings → Connectors**, choose a script of the project, **Try it**, read the command and the actions,
choose a name and a level, then **Add…** and confirm.

## Check them

`ombria --connectors`, or the Connectors section of the settings, lists every server with the command it runs, its
actions and what to check:

| Check | What it means |
|---|---|
| offered in every project | the server has no `folders`: every project can use it |
| `script` is not protected | the model could rewrite the program that runs outside the sandbox: protect it |
| takes free text as `command`, `path`, `url`… | the model chooses what the action reaches: make it a fixed list or a checked value |
| runs a shell | a text from the model could become a command: run programs with a list of arguments |
| runs code or imports a module chosen while it runs | `eval`, `exec` or a dynamic import: write the code instead |
| loads pickled data | loading it can run code: use JSON |
| has a key or a password in the code | move it to a hidden file such as `service.key` |
| writes, moves or deletes files | the action that does it must ask first |
| prints to the output that carries the protocol | `print` breaks the connection: return the text from the action |

The last five come from reading the code of a Python script, without running it. They point at what to look at; they
cannot prove a connector safe.

A server can be turned off (it stays in the file with `"enabled": false`) or removed. The model can never change this
list: the file is outside every project, and the sandbox cannot write it.

## Servers made by others

Any MCP server that runs on your computer (stdio) can be added by hand to `~/.ombria/mcp.json`. Before you do:

- read which permissions it asks the service for, and choose the narrowest (many mail servers can be started read-only);
- list in `blocked` the actions you do not want offered, such as sending or deleting;
- list in `read_only` only actions you know do not change anything;
- set `folders` to the projects that need it.

```json
{
  "servers": {
    "mail": {
      "command": "npx",
      "args": ["some-mail-server", "--read-only"],
      "level": "masked",
      "folders": ["~/Documents/notes"],
      "blocked": ["send_email", "delete_email"]
    }
  }
}
```
