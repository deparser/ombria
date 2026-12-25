"""
The tools of the user: scripts of a project offered to the model by name, next to the tools of this program.

A file has two separate settings. Its level says what the model may *see*. This one says whether a script is a *tool*:

* a script is not a tool until the user says so. The model may still run it like any other code, inside the sandbox;
* a tool runs in the sandbox too, unless the user gives it the internet. Then it runs with the rights of the user, so a
  calendar can be updated.

The model chooses the arguments, so a tool with internet must be safe by itself. The user sees the exact command before
each run, and can stop being asked for one command of it, such as ``scripts/calendar.py read``. Its folder must be
protected, or the model could change the code and have it run outside the sandbox.

The list is in ``~/.ombria/tools.json``, never in the project: a folder that was downloaded must not give itself tools.
"""

import ast
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ombria.config.files import CONFIG_DIR, without_key_variables, write_private_file
from ombria.policy.rules import Level, Rules, RulesError, add_protected_path, load_rules

TOOLS_ENV = "OMBRIA_TOOLS_CONFIG"
TOOLS_PATH = CONFIG_DIR / "tools.json"

# the program of each type of script
PROGRAMS = {".py": "python3", ".sh": "bash", ".js": "node", ".mjs": "node"}

# seconds a script may run, and seconds between two looks at the Stop button
RUN_TIMEOUT = 120.0
POLL_SECONDS = 0.2
FIND_TIMEOUT = 10.0

# limits of what the model may pass
MAX_ARGUMENTS = 40
MAX_ARGUMENT_CHARS = 2_000

# the name and the description of a tool, as the model gets them
UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_-]")
MAX_NAME_CHARS = 48
MAX_DESCRIPTION_CHARS = 600

# the Python of a project that has its own
VENV_PYTHON = ".venv/bin/python"

# a first argument that names a command, such as "read"; anything else may be a value, and is never remembered
COMMAND_WORD = re.compile(r"[a-z][a-z0-9_-]{0,31}")

# ends the name of a command that cannot be remembered
NOT_REMEMBERED = " …"

# a name no project has: if it would be protected, so is every file the model could add next to a script
NEW_FILE = "ombria-check-new-file.py"

_lock = threading.Lock()


class ToolScriptError(Exception):
    """Raised when a script cannot be a tool or cannot run; the message may reach the model, so it holds no output."""


def tools_config_path() -> Path:
    """
    Say where the list is kept.

    :return: the file of the environment variable ``OMBRIA_TOOLS_CONFIG``, or the one of the user
    """
    # read each time, so a demo can use a list of its own
    return Path(os.environ[TOOLS_ENV]) if os.environ.get(TOOLS_ENV) else TOOLS_PATH


def _read_all() -> dict[str, Any]:
    """
    Read the whole list.

    :return: the scripts of every project, by folder; empty when the file is missing or damaged, so nothing is allowed
    """
    # a damaged list gives no tool
    try:
        found = json.loads(tools_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def load_user_tools(root: Path) -> dict[str, dict[str, Any]]:
    """
    List the scripts of a project that are tools and still exist.

    :param root: the project
    :return: for each path, ``internet`` (true when it runs outside the sandbox), the ``program`` that runs it and the
        ``commands`` that need no question
    """
    # only complete entries count
    root = root.resolve()
    entries = _read_all().get(str(root))
    return {
        path: {
            "internet": item.get("internet") is True,
            "program": item["program"],
            "commands": [one for one in item.get("commands", []) if isinstance(one, str)],
        }
        for path, item in (entries.items() if isinstance(entries, dict) else [])
        if isinstance(item, dict) and isinstance(item.get("program"), str) and (root / path).is_file()
    }


def _write(root: Path, tools: dict[str, dict[str, Any]]) -> None:
    """
    Save the list of a project, keeping those of the others.

    :param root: the resolved project
    :param tools: its tools; empty removes the project from the list
    :return: nothing
    """
    # the whole file is written again, readable only by the user
    found = _read_all()
    found.pop(str(root), None)
    if tools:
        found[str(root)] = tools
    write_private_file(tools_config_path(), json.dumps(found, indent=2, ensure_ascii=False) + "\n")


def script_problem(root: Path, file: Path, rules: Rules) -> str:
    """
    Say why a script cannot be trusted now: the model could change the code it runs.

    The whole folder must be protected, not only the script: a script imports the files next to it, and a new file with
    the name of a module would be imported too.

    :param root: the resolved project
    :param file: the script
    :param rules: the rules of the project
    :return: a short sentence, or an empty text when there is no problem
    """
    # both the name in the project and the real file, when one is a link
    for path in {file, file.resolve()}:
        if not path.is_relative_to(root):
            if path == file:
                return f"{file.name} is outside the project"
            continue
        folder = path.parent.relative_to(root)
        if not (rules.is_protected(path.relative_to(root)) and rules.is_protected(folder / NEW_FILE)):
            if folder == Path("."):
                return f"{path.name} must be in a folder of its own, listed in [protected]"
            return f'{folder.as_posix()}/ is not protected: add "{folder.as_posix()}/**" to [protected]'
    return ""


def find_program(name: str) -> str:
    """
    Find a program the way the terminal of the user does.

    An app opened from the Dock has a short ``PATH``, where ``python3`` can be another Python, without the packages the
    scripts of the user need. So the login shell is asked, without the environment this program runs in.

    :param name: the program
    :return: its full path
    :raises ToolScriptError: if it is not found
    """
    # the Python of this program may lack the packages too, and may be removed with it
    own = Path(sys.prefix).resolve()
    env = {key: value for key, value in without_key_variables(os.environ).items() if key != "VIRTUAL_ENV"}
    folders = [item for item in env.get("PATH", os.defpath).split(os.pathsep) if item]
    env["PATH"] = os.pathsep.join(item for item in folders if not Path(item).resolve().is_relative_to(own))
    shell = os.environ.get("SHELL") or "/bin/zsh"
    try:
        result = subprocess.run(
            [shell, "-l", "-i", "-c", f"command -v {shlex.quote(name)}"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=FIND_TIMEOUT,
            start_new_session=True,
            check=False,
        )
        lines = result.stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        lines = []

    # the startup files of the shell may print too, so the last line that is a program counts
    for line in reversed(lines):
        if line.startswith("/") and os.access(line, os.X_OK):
            return line
    found = shutil.which(name, path=env["PATH"])
    if found is None:
        raise ToolScriptError(f"{name} is not installed")
    return found


def add_tool(root: Path, relative: str, internet: bool) -> list[str]:
    """
    Make a script a tool of the model.

    :param root: the project
    :param relative: the script, relative to the project
    :param internet: true to run it outside the sandbox, which also protects its folder from the model
    :return: the globs added to ``[protected]``
    :raises ToolScriptError: if it is not a script of the project, is hidden from the model or cannot be protected
    :raises RulesError: if ``.ombria.toml`` cannot be changed safely
    """
    # the file must be a script inside the project, that the model may know about
    root = root.resolve()
    file = Path(os.path.normpath(root / relative))
    if not file.is_relative_to(root) or not file.resolve().is_relative_to(root) or not file.is_file():
        raise ToolScriptError(f"not a script of this project: {relative}")
    path = file.relative_to(root)
    suffix = file.suffix.lower()
    if suffix not in PROGRAMS:
        raise ToolScriptError(f"only {', '.join(PROGRAMS)} files can be tools")
    if load_rules(root).classify_path(path).level == Level.HIDDEN:
        raise ToolScriptError(f"{path.name} is at level 1: the model must not know it exists. Change its level first.")

    # in the sandbox the script is run like the code of the model, so there is nothing to protect
    program, added = PROGRAMS[suffix], []
    if internet:
        if path.parent == Path("."):
            raise ToolScriptError(f"move {path.name} into a folder first, such as scripts/: its folder is protected")
        folders = [path.parent]
        local = root / VENV_PYTHON
        if suffix == ".py" and local.is_file():
            program, folders = str(local), [path.parent, Path(VENV_PYTHON).parents[1]]
        else:
            program = find_program(program)

        # protected first: if this fails, the script is not a tool
        added = [glob for glob in (add_protected_path(root, folder) for folder in folders) if glob]
        problem = script_problem(root, file, load_rules(root))
        if problem:
            raise ToolScriptError(problem)

    # what needed no question before is asked again when the script gets the internet
    with _lock:
        tools = load_user_tools(root)
        old = tools.get(path.as_posix())
        commands = old["commands"] if old and old["internet"] == internet else []
        _write(root, {**tools, path.as_posix(): {"internet": internet, "program": program, "commands": commands}})
    return added


def remove_tool(root: Path, relative: str) -> None:
    """
    Make a script an ordinary file again, and forget the commands that needed no question.

    :param root: the project
    :param relative: the script, relative to the project
    :return: nothing
    """
    # its folder stays protected: the user may want it for other reasons
    root = root.resolve()
    with _lock:
        tools = load_user_tools(root)
        if tools.pop(relative, None) is not None:
            _write(root, tools)


def tool_names(paths: Sequence[str], taken: Sequence[str]) -> dict[str, str]:
    """
    Name the tools after their files, in the characters every provider accepts.

    :param paths: the scripts
    :param taken: the names of the other tools
    :return: the path of each name
    """
    # calendar_io.py becomes calendar_io; a name used twice gets a number
    names: dict[str, str] = {}
    for path in sorted(paths):
        base = UNSAFE_NAME.sub("_", Path(path).stem)[:MAX_NAME_CHARS] or "script"
        name, number = base, 2
        while name in names or name in taken:
            name, number = f"{base}_{number}", number + 1
        names[name] = path
    return names


def tool_description(file: Path) -> str:
    """
    Say what a script does, in the words of its author: the first paragraph of its docstring or opening comment.

    :param file: the script
    :return: the text on one line, or an empty text
    """
    # only the syntax is read, nothing is imported or run
    try:
        text = file.read_text(encoding="utf-8")
        found = ast.get_docstring(ast.parse(text)) or "" if file.suffix.lower() == ".py" else ""
    except (OSError, ValueError, SyntaxError):
        return ""
    if file.suffix.lower() != ".py":
        lines = [line for line in text.splitlines() if not line.startswith("#!")]
        for line in lines:
            if not line.startswith(("#", "//")):
                break
            found += line.lstrip("#/ ") + "\n"
    return " ".join(found.strip().split("\n\n")[0].split())[:MAX_DESCRIPTION_CHARS]


def command_name(relative: str, arguments: Sequence[str]) -> str:
    """
    Name what a run does, as the user would remember it: the script and its command.

    :param relative: the script
    :param arguments: its arguments
    :return: ``path`` alone, ``path command``, or a name ending in ``NOT_REMEMBERED`` when the first argument may be a
        value, such as an option
    """
    # only a plain word is a command; with an option first, what the script will do is not clear from its name
    if not arguments:
        return relative
    return f"{relative} {arguments[0]}" if COMMAND_WORD.fullmatch(arguments[0]) else relative + NOT_REMEMBERED


def is_allowed(root: Path, name: str) -> bool:
    """
    Tell whether a command needs no question.

    :param root: the project
    :param name: the name given by :func:`command_name`
    :return: true when the user said so before
    """
    # read from the disk, so a tool taken away counts at once
    return any(name in item["commands"] for item in load_user_tools(root).values())


def allow_command(root: Path, name: str) -> None:
    """
    Stop asking for a command of a tool.

    :param root: the project
    :param name: the name given by :func:`command_name`
    :return: nothing
    """
    # kept with the script, so it goes away with the tool
    if name.endswith(NOT_REMEMBERED):
        return
    root = root.resolve()
    with _lock:
        tools = load_user_tools(root)
        for path, item in tools.items():
            if name == path or name.startswith(f"{path} "):
                item["commands"] = sorted({*item["commands"], name})
                _write(root, tools)
                return


def forget_commands(root: Path, relative: str) -> None:
    """
    Ask again before every command of a tool.

    :param root: the project
    :param relative: the script, relative to the project
    :return: nothing
    """
    # the tool stays, only the answers given before are forgotten
    root = root.resolve()
    with _lock:
        tools = load_user_tools(root)
        if relative in tools:
            tools[relative]["commands"] = []
            _write(root, tools)


def check_arguments(arguments: Any) -> list[str]:
    """
    Check the arguments chosen by the model.

    :param arguments: what it sent
    :return: the arguments
    :raises ToolScriptError: if they are not a list of short texts on one line
    """
    # an argument is shown to the user on one line, so it may not hide anything after a line break
    if arguments is None:
        return []
    if not isinstance(arguments, list) or len(arguments) > MAX_ARGUMENTS:
        raise ToolScriptError(f"args is a list of at most {MAX_ARGUMENTS} texts")
    for item in arguments:
        if not isinstance(item, str) or len(item) > MAX_ARGUMENT_CHARS or not item.isprintable():
            raise ToolScriptError("each argument is a short text on one line")
    return arguments


def run_program(
    command: Sequence[str], folder: Path, timeout: float, cancel: threading.Event | None = None
) -> tuple[int, str, str]:
    """
    Run a program of the user outside the sandbox: no shell, no input, and no API key of Ombria.

    :param command: the program and its arguments
    :param folder: where it runs
    :param timeout: seconds allowed
    :param cancel: set by the user to stop it
    :return: the exit code, the output and the errors
    :raises ToolScriptError: if it cannot start, takes too long or is stopped
    """
    # a process group of its own, so everything it starts stops with it
    try:
        process = subprocess.Popen(
            list(command),
            cwd=folder,
            env=without_key_variables(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        raise ToolScriptError("the program cannot be started") from None

    # wait in short steps, so the Stop button works
    deadline = time.monotonic() + timeout
    while True:
        try:
            output, errors = process.communicate(timeout=POLL_SECONDS)
            return process.returncode, output, errors
        except subprocess.TimeoutExpired:
            stopped = cancel is not None and cancel.is_set()
            if not stopped and time.monotonic() < deadline:
                continue
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
            process.communicate()
            raise ToolScriptError("stopped by the user" if stopped else "no answer in time") from None


def describe_user_tools(root: Path) -> list[dict[str, Any]]:
    """
    List the tools of the user in a project, for the user.

    :param root: the project
    :return: for each one the ``path``, ``internet``, the ``program``, the ``commands`` that need no question and the
        ``problem`` that stops it, or an empty text
    """
    # a script whose folder is no longer protected stays in the list, with the reason it does not run
    root = root.resolve()
    try:
        rules = load_rules(root)
    except RulesError:
        rules = None
    rows = []
    for path, item in sorted(load_user_tools(root).items()):
        problem = ""
        if rules is None:
            problem = "the rules of the project cannot be read"
        elif rules.classify_path(path).level == Level.HIDDEN:
            problem = "the script is at level 1, so the model does not get it"
        elif item["internet"]:
            problem = script_problem(root, root / path, rules)
        rows.append({"path": path, **item, "problem": problem})
    return rows
