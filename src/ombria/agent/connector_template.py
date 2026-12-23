"""A connector for Ombria: a small MCP server that runs on this computer and gives the model a few fixed actions.

Made with ``ombria new-connector``. Ombria starts it outside the sandbox, so it can use the network, the files and the
programs of the user: that is why it must stay small and fixed. Keep these rules when you change it:

- every action is written below, with a fixed list of arguments, and each argument is checked before anything runs;
- no argument is ever a command, a piece of code, a free path or a URL: use names, dates, numbers and lists of values;
- a program is run without a shell, with a time limit, and only the lines you expect go back (``keep``);
- an error becomes a short fixed sentence, never the raw output of a program;
- an action that changes something (sends, writes, deletes) has ``read_only=False``: Ombria asks the user each time.

Keep this file in ``[protected]`` of ``.ombria.toml`` (``ombria new-connector`` does it), so the model can read it but
never change it.

Two patterns are ready below, ``wrap_program`` and ``call_service``: copy the one you need, then list your action in
``ACTIONS``. Try each action before adding the connector: ``ombria --try-connector`` or "Test" in the settings.

Keys and passwords: never in this file. Write them in a file next to it whose name Ombria hides from the model, such as
``service.key`` or ``.env`` (see ``KEY_FILE``).

Packages: this file uses only the standard library. If an action needs a package, make a virtual environment next to
this file and install it there::

    python3 -m venv scripts/.venv
    scripts/.venv/bin/pip install NAME

When you add the connector, Ombria starts it with that Python and protects the ``.venv`` folder too, so the model can
never change the code it runs.
"""

import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# the name the server gives itself; Ombria uses the name of its entry in mcp.json
SERVER_NAME = "example"

# the folder of this file, where the programs it runs are looked for
HERE = Path(__file__).resolve().parent

# Ombria stops waiting after 90 seconds: answer before, with a clear error
TIMEOUT_SECONDS = 80

# a longer answer is cut, and a text argument cannot be longer than this
MAX_ANSWER_CHARS = 20_000
MAX_TEXT_CHARS = 2_000

PROTOCOL_VERSION = "2025-03-26"

DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class ArgumentError(Exception):
    """An argument is not valid; the message is read by the model, so it holds only the name of the argument."""


class RunError(Exception):
    """An action failed; the message is a fixed sentence that may reach the model."""


# --- checks for the arguments ----------------------------------------------------------------------------------------


def text(value: Any, name: str, limit: int = MAX_TEXT_CHARS) -> str:
    """
    Check a short text on one line.

    :param value: the value sent by the model
    :param name: the name of the argument, for the error
    :param limit: the longest text accepted
    :return: the text, without spaces at the ends
    :raises ArgumentError: if it is not a text, is empty, too long or on more lines
    """
    # one line, so it cannot smuggle more lines into a program or a file
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\n" in value or "\r" in value:
        raise ArgumentError(f"{name}: a text on one line, at most {limit} characters")
    return value.strip()


def day(value: Any, name: str) -> str:
    """
    Check a date written as YYYY-MM-DD.

    :param value: the value sent by the model
    :param name: the name of the argument, for the error
    :return: the date
    :raises ArgumentError: if it is not such a date
    """
    # the form only; the program that receives it checks the calendar
    if not isinstance(value, str) or not DATE.fullmatch(value):
        raise ArgumentError(f"{name}: a date written as YYYY-MM-DD")
    return value


def number(value: Any, name: str, lowest: int, highest: int) -> int:
    """
    Check a whole number in a range.

    :param value: the value sent by the model
    :param name: the name of the argument, for the error
    :param lowest: the smallest value accepted
    :param highest: the largest value accepted
    :return: the number
    :raises ArgumentError: if it is not a whole number in the range
    """
    # True and False are numbers for Python, not here
    if isinstance(value, bool) or not isinstance(value, int) or not lowest <= value <= highest:
        raise ArgumentError(f"{name}: a whole number from {lowest} to {highest}")
    return value


def choice(value: Any, name: str, allowed: Sequence[str]) -> str:
    """
    Check a value taken from a fixed list.

    :param value: the value sent by the model
    :param name: the name of the argument, for the error
    :param allowed: the values accepted
    :return: the value
    :raises ArgumentError: if it is not one of them
    """
    # the list is also in the schema, so the model knows it
    if value not in allowed:
        raise ArgumentError(f"{name}: one of {', '.join(allowed)}")
    return value


# --- running a program -----------------------------------------------------------------------------------------------


def run_program(command: Sequence[str], keep: Sequence[re.Pattern[str]], failure: str) -> str:
    """
    Run a program without a shell and give back only the lines that match ``keep``.

    :param command: the program and its arguments, each already checked; pass a value as ``--option=value``, so a
        text that starts with ``-`` never becomes an option
    :param keep: the lines that may go back; anything else the program prints is dropped
    :param failure: the sentence given back when the program fails, instead of its output
    :return: the lines kept, or a note that there were none
    :raises RunError: if the program cannot start, fails or takes too long
    """
    # no shell, no input, a time limit, and the folder of this file as the working folder
    try:
        result = subprocess.run(
            list(command),
            check=False,
            cwd=HERE,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise RunError(f"no answer after {TIMEOUT_SECONDS} seconds") from None
    except OSError:
        raise RunError("the program cannot be started") from None
    if result.returncode != 0:
        raise RunError(failure)

    # only the expected lines go back, so a program that prints too much does not leak it
    lines = [line for line in result.stdout.splitlines() if any(pattern.fullmatch(line) for pattern in keep)]
    return "\n".join(lines) if lines else "no result"


# --- the actions -----------------------------------------------------------------------------------------------------


@dataclass
class Action:
    """
    One action offered to the model.

    :ivar name: the name the model uses, in letters, digits and ``_``
    :ivar description: what it does, for the model
    :ivar run: checks the arguments and does the work; returns the text for the model
    :ivar properties: the JSON schema of each argument
    :ivar required: the arguments that must be given
    :ivar read_only: True when it only reads; False makes Ombria ask the user before each call
    """

    name: str
    description: str
    run: Callable[[dict[str, Any]], str]
    properties: dict[str, Any] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    read_only: bool = True


def say_hello(arguments: dict[str, Any]) -> str:
    """
    The example action: greet someone. Replace it with your own.

    :param arguments: ``name``, a short text
    :return: the greeting
    """
    # check every argument first, then do the work
    name = text(arguments.get("name"), "name", limit=100)
    return f"Hello, {name}!"


# --- two patterns to copy: they are not offered until you list them in ACTIONS -------------------------------------------


def wrap_program(arguments: dict[str, Any]) -> str:
    """
    Pattern 1: run a program you already have, and give back only the lines you expect.

    Here, ``calendar_tool.py list --day=YYYY-MM-DD``, next to this file, prints one event per line as ``HH:MM title``.

    :param arguments: ``day``, a date
    :return: the events of the day
    """
    # check the argument, pass it as --option=value, and keep only the lines that look like an event
    when = day(arguments.get("day"), "day")
    return run_program(
        [sys.executable, str(HERE / "calendar_tool.py"), "list", f"--day={when}"],
        keep=[re.compile(r"\d{2}:\d{2} .{1,200}")],
        failure="the calendar could not be read",
    )


# where the key of the service is kept: a file next to this one, hidden from the model because of its name
KEY_FILE = HERE / "service.key"

# the address of the service, fixed here: never taken from an argument
SERVICE_URL = "https://api.example.com/v1"


def read_key() -> str:
    """
    Read the key of the service from its file; the key is never returned to the model.

    :return: the key
    :raises RunError: if the file is missing or empty
    """
    # a missing key is a clear sentence, without the content of anything
    try:
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        key = ""
    if not key:
        raise RunError(f"no key: write it in {KEY_FILE.name}, next to the connector")
    return key


def call_service(arguments: dict[str, Any]) -> str:
    """
    Pattern 2: call the API of a service with a key, and give back only the fields you need.

    :param arguments: ``count``, how many items, 1 to 20 (5 when not given)
    :return: one line per item: its date and title
    """
    # check the argument, build the address from fixed parts only
    count = number(arguments.get("count", 5), "count", 1, 20)
    request = urllib.request.Request(
        f"{SERVICE_URL}/items?limit={count}", headers={"Authorization": f"Bearer {read_key()}"}
    )

    # a failure of the network or of the service becomes a fixed sentence
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            data = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise RunError("the service did not answer") from None

    # only two fields of each item, cut short, whatever else the service sends
    items = data.get("items", []) if isinstance(data, dict) else []
    lines = [
        f"{str(item.get('date', '?'))[:20]} {str(item.get('title', '?'))[:200]}"
        for item in items[:count]
        if isinstance(item, dict)
    ]
    return "\n".join(lines) or "no result"


ACTIONS = [
    Action(
        name="say_hello",
        description="Greet someone by name. An example: replace it with the actions you need.",
        run=say_hello,
        properties={"name": {"type": "string", "description": "the name to greet"}},
        required=("name",),
        read_only=True,
    ),
]


# --- the protocol: nothing to change below ---------------------------------------------------------------------------


def answer(message: str, error: bool = False) -> dict[str, Any]:
    """
    Build the result of a tool call.

    :param message: the text for the model
    :param error: True when the call failed
    :return: the result
    """
    # one text block, cut when long
    if len(message) > MAX_ANSWER_CHARS:
        message = message[:MAX_ANSWER_CHARS] + "\n[... cut]"
    return {"content": [{"type": "text", "text": message}], "isError": error}


def call(name: Any, arguments: Any) -> dict[str, Any]:
    """
    Run an action; every failure becomes a result with ``isError``, never a crash of the server.

    :param name: the name of the action
    :param arguments: its arguments
    :return: the result
    """
    # an unknown action, or arguments that are not an object or have unknown names, run nothing
    action = next((item for item in ACTIONS if item.name == name), None)
    if action is None:
        return answer("unknown action", error=True)
    arguments = {} if arguments is None else arguments
    if not isinstance(arguments, dict):
        return answer("the arguments are an object", error=True)
    unknown = sorted(set(arguments) - set(action.properties))
    if unknown:
        return answer(f"unknown arguments: {', '.join(unknown)}", error=True)

    # the messages of these errors are written to be read; any other error is named only by its kind
    try:
        return answer(action.run(arguments))
    except (ArgumentError, RunError) as error:
        return answer(f"{action.name}: {error}", error=True)
    except Exception as error:  # noqa: BLE001 - nothing of an unexpected error reaches the model but its kind
        return answer(f"{action.name} failed ({type(error).__name__})", error=True)


def handle(message: Any) -> dict[str, Any] | None:
    """
    Answer one JSON-RPC message.

    :param message: the message read from Ombria
    :return: the answer, or None for a notification, which has none
    """
    # a notification has no id and gets no answer
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    if "id" not in message:
        return None
    method, ident, params = message["method"], message["id"], message.get("params") or {}
    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "invalid parameters"}}

    # the four methods Ombria uses
    if method == "initialize":
        version = params.get("protocolVersion")
        result: dict[str, Any] = {
            "protocolVersion": version if isinstance(version, str) else PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": action.name,
                    "description": action.description,
                    "inputSchema": {
                        "type": "object",
                        "properties": action.properties,
                        "required": list(action.required),
                        "additionalProperties": False,
                    },
                    "annotations": {"readOnlyHint": action.read_only},
                }
                for action in ACTIONS
            ]
        }
    elif method == "tools/call":
        result = call(params.get("name"), params.get("arguments"))
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "unknown method"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def main() -> int:
    """
    Read one JSON message per line and write each answer on one line; nothing else is printed.

    :return: the exit code
    """
    # stdout carries only the protocol, so a print anywhere else would break it
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            reply = handle(json.loads(line))
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "invalid JSON"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
