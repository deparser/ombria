# Brief: write the actions of an Ombria connector

Give this page to a model (the settings of the app copy it, under Connectors), with the file made by
`ombria --new-connector NAME` and a description of what the connector
must do. The person who asked for it reads the result before adding it.

## Context

The file is a small MCP server (stdio, one JSON message per line) used by Ombria, a coding agent that masks personal
data before it reaches the model. Ombria starts this server **outside** its sandbox, with the rights of the user, and
offers its actions to the model. The model chooses the arguments. So the server must let the model do exactly the
listed actions and nothing else.

## What to change

Only the part under `# --- the actions ---`: the action functions and the `ACTIONS` list. Keep the checks
(`text`, `day`, `number`, `choice`), `run_program` and everything under `# --- the protocol ---` as they are. Add a
check next to the others when a new kind of value is needed. Start from the pattern that fits: `wrap_program` runs a
program that exists, `call_service` calls an API with a key. Use only the Python standard library, unless the person
says otherwise; a package goes in `scripts/.venv` (the docstring at the top says how), and the person installs it.

## Rules

1. **One function per action**, with a fixed name in `snake_case` and a one-sentence description for the model.
2. **Check every argument first**, with the check functions, before doing anything. Declare each argument in
   `properties` with its JSON type and, for a fixed set of values, `enum`.
3. **No argument may be** a command, a shell string, code, a free path, a file name, a URL, a SQL query or a list of
   program arguments. Use dates, numbers, values from a list, IDs that match a strict pattern, short texts.
4. **Run programs only with `run_program`**: a list of arguments, no shell, every value passed as `--option=value`.
   Give it `keep`, the patterns of the only lines that may go back, and `failure`, a fixed sentence for errors.
5. **Return only what the action is for.** Prefer counts and known lines to raw data. Never return tokens, keys,
   passwords, cookies or the content of configuration files.
6. **Set `read_only=False`** for every action that writes, sends, deletes, syncs or changes anything, here or in a
   service. Ombria asks the user before each such call.
7. **Never read or print** secrets in an answer. A key the connector needs is read from a file next to it with a name
   Ombria hides, such as `service.key` (see `KEY_FILE`), never written in the code. Do not log and do not `print`:
   standard output carries only the protocol.
8. **Paths are fixed in the code**, relative to `HERE` (the folder of the file), never taken from an argument.
9. **Network access** only to the service the action is for, with the narrowest permission it offers.

## Example of an action

```python
EVENT_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")


def read_calendar(arguments: dict[str, Any]) -> str:
    """Read the events of one day: time and title only."""
    when = day(arguments.get("day"), "day")
    return run_program(
        [sys.executable, str(HERE / "calendar_tool.py"), "list", f"--day={when}"],
        keep=[re.compile(r"\d{2}:\d{2} .{1,200}")],
        failure="the calendar could not be read",
    )


ACTIONS = [
    Action(
        name="read_calendar",
        description="List the events of one day, with their time and title.",
        run=read_calendar,
        properties={"day": {"type": "string", "description": "the day, YYYY-MM-DD"}},
        required=("day",),
        read_only=True,
    ),
]
```

## Before handing it back

- Every argument is checked, and unknown arguments are refused (the protocol part does that).
- No action takes free text that names a program, a file or an address.
- Every action that changes something has `read_only=False`.
- No shell, no `eval` or `exec`, no `print`, no key in the code: Ombria checks the code for these and shows them.
- Write a short list for the person: each action, its arguments, what it returns, and what it changes, and the command
  to test each one: `ombria --try-connector scripts/NAME_mcp.py ACTION '{"argument": "value"}'`.
