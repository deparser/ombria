"""
The command lines behind the Run menu of the app: run a file, or debug a Python file with ``pdb``.

The command is typed into the user's own terminal, so it runs on this computer, outside the sandbox, on the real files.
Nothing it prints is ever sent to the model.
"""

import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path

from ombria.agent.scripts import PROGRAMS

# the keys typed to pdb by the debug entries of the menu; Ctrl+C stops a running program at the line it has reached,
# and has no Enter, because an empty line would repeat the last command
DEBUG_COMMANDS = {"continue": "c\r", "over": "n\r", "into": "s\r", "out": "r\r", "pause": "\x03"}


def python_program(root: Path) -> str:
    """
    Choose the Python that runs the files of a folder.

    :param root: the working folder
    :return: the Python of the folder's ``.venv`` when there is one, else ``python3``
    """
    # like an editor, a virtual environment of the project wins over the Python of the computer
    local = root / ".venv" / "bin" / "python"
    return str(local) if local.is_file() else "python3"


def run_command(
    root: Path, file: Path, debug: bool = False, breakpoints: Mapping[Path, Sequence[int]] | None = None
) -> str:
    """
    Build the shell line that runs or debugs a file from the working folder.

    :param root: the working folder
    :param file: the file to run, inside it
    :param debug: true to run it under ``pdb``
    :param breakpoints: the lines to stop at, by file; only used to debug
    :return: the command line, without the final newline
    :raises ValueError: if the file cannot be run or debugged, or a name has control characters
    """
    # a control character in a name would act on the terminal instead of being part of the name
    breakpoints = breakpoints or {}
    if not all(str(path).isprintable() for path in (root, file, *breakpoints)):
        raise ValueError("a file name has control characters")
    program = PROGRAMS.get(file.suffix.lower())
    if program is None:
        raise ValueError(f"only {', '.join(PROGRAMS)} files can be run")
    if debug and program != PROGRAMS[".py"]:
        raise ValueError("only Python files can be debugged")
    command = [python_program(root) if program == PROGRAMS[".py"] else program]

    # with breakpoints the program runs to the first one; without, pdb stops at its first line
    if debug:
        command += ["-m", "pdb"]
        # pdb knows a file by its real path: a breakpoint given through a link is never reached
        stops = [f"b {path.resolve()}:{line}" for path, lines in breakpoints.items() for line in sorted(set(lines))]
        for stop in [*stops, "c"] if stops else []:
            command += ["-c", stop]

    # a name starting with a dash is given in full, so it is not read as an option
    command.append(str(file) if file.name.startswith("-") else str(file.relative_to(root)))
    return f"cd {shlex.quote(str(root))} && {shlex.join(command)}"
