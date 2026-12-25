"""Tests of the Run menu and of the ``python`` command of the app's terminal."""

import shlex

import pytest

from ombria.app.runner import run_command


def make(root, name, text="print(1)\n"):
    """Write a file in the folder and return its path."""
    file = root / name
    file.write_text(text)
    return file


def test_a_name_is_one_argument_of_the_shell(tmp_path):
    """Spaces and shell characters in a name stay part of the name."""
    command = run_command(tmp_path, make(tmp_path, "my $(script).py"))
    assert shlex.split(command)[-2:] == ["python3", "my $(script).py"]


def test_the_environment_of_the_project_wins(tmp_path):
    """A ``.venv`` in the folder gives the Python."""
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    assert str(python) in run_command(tmp_path, make(tmp_path, "a.py"))


def test_debug_stops_at_the_breakpoints(tmp_path):
    """Each breakpoint is set before the program starts."""
    file = make(tmp_path, "a.py")
    words = shlex.split(run_command(tmp_path, file, True, {file: [3, 1, 3]}))
    real = file.resolve()
    assert words[-7:] == ["-c", f"b {real}:1", "-c", f"b {real}:3", "-c", "c", "a.py"]


@pytest.mark.parametrize(("name", "debug"), [("a.txt", False), ("a.sh", True), ("a\x03.py", False)])
def test_what_cannot_run_is_refused(tmp_path, name, debug):
    """Other types, debugging a shell script and control characters are errors."""
    with pytest.raises(ValueError):
        run_command(tmp_path, make(tmp_path, name), debug)
