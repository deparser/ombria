"""Tests for the sandbox (they need macOS ``sandbox-exec``)."""

import sys

import pytest

from ombria.execution import sandbox
from ombria.execution.sandbox import SandboxUnavailableError, glob_filter, run_python, run_sandboxed, run_shell

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="sandbox-exec is macOS only")


@pytest.fixture(autouse=True)
def require_working_sandbox(tmp_path_factory):
    """
    Skip the tests when the sandbox cannot be applied, e.g. when already running inside another sandbox.

    Without this, the "must fail" tests would pass for the wrong reason.

    :param tmp_path_factory: factory for temporary folders
    :return: nothing
    """
    # run a trivial command and skip when the profile cannot be applied
    probe = run_shell("true", tmp_path_factory.mktemp("probe"))
    if "sandbox_apply" in probe.stderr:
        pytest.skip("sandbox-exec cannot be applied here (nested sandbox)")


@pytest.fixture
def workdir(tmp_path):
    """
    Create a working directory next to a sibling folder.

    :param tmp_path: the temporary folder
    :return: the working directory
    """
    # the sibling lives outside the working directory
    work = tmp_path / "work"
    work.mkdir()
    return work


def test_echo_works(workdir):
    """A plain command runs and returns its output."""
    result = run_shell("echo hello", workdir)
    assert result.exit_code == 0
    assert result.stdout.strip() == "hello"
    assert not result.timed_out and not result.truncated


def test_write_inside_workdir_and_report(workdir):
    """Writing in the working directory works and the file is reported."""
    result = run_shell("echo data > out.txt", workdir)
    assert result.exit_code == 0
    assert (workdir / "out.txt").read_text() == "data\n"
    assert result.changed_files == ["out.txt"]
    assert not (workdir / sandbox.TEMP_DIR_NAME).exists()


def test_write_outside_workdir_fails(workdir):
    """Writing outside the working directory is denied."""
    target = workdir.parent / "outside.txt"
    result = run_shell(f"echo x > {target}", workdir)
    assert result.exit_code != 0
    assert "Operation not permitted" in result.stderr
    assert not target.exists()


def test_network_is_blocked(workdir):
    """Opening a connection fails with a sandbox error."""
    code = "import socket; socket.create_connection(('1.1.1.1', 443), timeout=3)"
    result = run_sandboxed([sys.executable, "-c", code], workdir)
    assert result.exit_code != 0
    assert "Operation not permitted" in result.stderr


def test_denied_path_is_unreadable(workdir):
    """A denied file cannot be read, while a normal one can."""
    secret = workdir.parent / "secrets"
    secret.mkdir()
    (secret / "key.txt").write_text("fake-secret")
    result = run_shell(f"cat {secret / 'key.txt'}", workdir, denied_paths=[secret])
    assert result.exit_code != 0
    assert "Operation not permitted" in result.stderr
    assert "fake-secret" not in result.stdout


def test_timeout_kills_process_group(workdir):
    """A long command is killed, children included."""
    result = run_shell("sleep 30 & sleep 30", workdir, timeout=1)
    assert result.timed_out


def test_output_is_truncated(workdir):
    """Large output is cut with a marker."""
    result = run_shell("yes x | head -c 5000", workdir, max_output=100)
    assert result.truncated
    assert result.stdout.endswith(sandbox.TRUNCATION_MARKER)
    assert len(result.stdout) == 100 + len(sandbox.TRUNCATION_MARKER)


def test_environment_does_not_leak(workdir, monkeypatch):
    """Secrets in the parent environment are not inherited."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-key")
    result = run_shell("env", workdir)
    assert "OPENROUTER_API_KEY" not in result.stdout
    assert "fake-key" not in result.stdout
    assert f"TMPDIR={workdir.resolve() / sandbox.TEMP_DIR_NAME}" in result.stdout


def test_python_script_uses_csv(workdir):
    """A Python script runs with the stdlib and writes its result."""
    (workdir / "data.csv").write_text("a,b\n1,2\n3,4\n")
    script = workdir / "job.py"
    script.write_text(
        "import csv\n"
        "rows = list(csv.DictReader(open('data.csv')))\n"
        "open('sum.txt', 'w').write(str(sum(int(r['b']) for r in rows)))\n"
    )
    result = run_python(script, workdir)
    assert result.exit_code == 0, result.stderr
    assert (workdir / "sum.txt").read_text() == "6"
    assert result.changed_files == ["sum.txt"]


def test_unavailable_sandbox_raises(workdir, monkeypatch):
    """A missing sandbox-exec raises instead of running unsandboxed."""
    monkeypatch.setattr(sandbox, "SANDBOX_EXEC", "/nonexistent/sandbox-exec")
    with pytest.raises(SandboxUnavailableError):
        run_shell("echo hi", workdir)


def test_restricted_writes_allow_only_data_files(workdir):
    """With ``write_allow`` a data file can be written and a text file cannot, as at level 3."""
    # the filter of the default data formats, as the tools build it
    allow = [glob_filter(workdir, "*.csv")]
    result = run_shell("echo a,b > out.csv; echo x > result.txt", workdir, write_allow=allow)

    # the table is there, the text file is not and the shell was told so
    assert (workdir / "out.csv").read_text() == "a,b\n"
    assert not (workdir / "result.txt").exists()
    assert "Operation not permitted" in result.stderr
    assert result.changed_files == ["out.csv"]


def test_write_deny_wins_over_the_data_filter(workdir):
    """A table with a secret-looking name is denied, while a normal table is still written."""
    # the data filter allows every csv, the denial covers names with "secret"
    allow = [glob_filter(workdir, "*.csv")]
    deny = [glob_filter(workdir, "*secret*")]
    result = run_shell("echo a > secrets.csv; echo b > out.csv", workdir, write_allow=allow, write_deny=deny)

    # only the normal table exists
    assert not (workdir / "secrets.csv").exists()
    assert (workdir / "out.csv").read_text() == "b\n"
    assert result.changed_files == ["out.csv"]


def test_a_denied_folder_cannot_be_written_deleted_renamed_or_filled(workdir):
    """A denial for a folder keeps its files as they are, whatever the command does, and the rest stays writable."""
    # a folder with a script, anchored at the working directory like the protected paths of a project
    (workdir / "scripts").mkdir()
    (workdir / "scripts/tool.py").write_text("print(1)\n")
    (workdir / "other").mkdir()
    (workdir / "other/scripts").mkdir()
    deny = [glob_filter(workdir, "scripts/**", anchored=True)]
    commands = [
        "echo x >> scripts/tool.py",
        "rm scripts/tool.py",
        "mv scripts/tool.py scripts/old.py",
        "echo x > scripts/new.py",
        "mv scripts scripts_old",
        "ln -sf /etc/hosts scripts/tool.py",
    ]
    for command in commands:
        run_shell(command, workdir, write_deny=deny)
        assert (workdir / "scripts/tool.py").read_text() == "print(1)\n", command
        assert sorted(item.name for item in (workdir / "scripts").iterdir()) == ["tool.py"], command

    # a folder with the same name deeper down is not covered, and neither is anything else
    result = run_shell("echo x > other/scripts/a.txt; echo y > free.txt", workdir, write_deny=deny)
    assert (workdir / "other/scripts/a.txt").exists() and (workdir / "free.txt").exists()
    assert sorted(result.changed_files) == ["free.txt", "other/scripts/a.txt"]


def test_restricted_writes_cannot_create_folders_and_keep_the_temporary_folder(workdir):
    """New folders are denied under the restriction, while the private temporary folder stays usable."""
    result = run_shell('mkdir sub; echo x > "$TMPDIR/scratch"', workdir, write_allow=[glob_filter(workdir, "*.csv")])
    assert not (workdir / "sub").exists()
    assert "scratch" not in result.stderr


def test_cancel_kills_a_running_command_at_once(workdir):
    # set the stop request shortly after the start of a command that would run for a minute
    import threading
    import time

    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    started = time.monotonic()
    result = run_shell("sleep 60", workdir, cancel=cancel, timeout=60)
    assert result.cancelled and not result.timed_out
    assert time.monotonic() - started < 10


# ----------------------------------------------------------------------------- escape attempts

PROBE = """
import sys, objc
from Foundation import NSBundle, NSURL
step = sys.argv[1]
NSBundle.bundleWithPath_("/System/Library/Frameworks/AppKit.framework").load()
if step == "clipboard":
    print("reached" if objc.lookUpClass("NSPasteboard").generalPasteboard() is not None else "blocked")
elif step == "launch services":
    url = objc.lookUpClass("NSWorkspace").sharedWorkspace().URLForApplicationToOpenURL_(
        NSURL.URLWithString_("https://example.com"))
    print("reached" if url is not None else "blocked")
elif step == "keychain":
    import ctypes
    security = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Security.framework/Security")
    print("reached" if security.SecKeychainCopyDefault(ctypes.byref(ctypes.c_void_p())) == 0 else "blocked")
"""


def test_files_outside_the_workdir_cannot_be_read(tmp_path, workdir):
    """A sibling folder of the working directory, like any personal folder, is not readable, not even listable."""
    # a fictional private note next to the working directory
    sibling = tmp_path / "private"
    sibling.mkdir()
    (sibling / "note.txt").write_text("Zelda Quartz")
    result = run_shell(f"cat {sibling / 'note.txt'}; ls {sibling}; ls {tmp_path}", workdir)
    assert (
        "Zelda" not in result.stdout and "note.txt" not in result.stdout and "Operation not permitted" in result.stderr
    )


def test_the_home_folder_and_the_shared_temporary_folders_are_closed(workdir):
    """The user's home, /tmp and the temporary folders of other programs are not listable; HOME is private."""
    from pathlib import Path

    result = run_shell(f"ls {Path.home()} /Users /private/tmp /private/var/folders; echo $HOME", workdir)
    assert result.stdout.strip().endswith(f"{sandbox.TEMP_DIR_NAME}/{sandbox.HOME_DIR_NAME}")
    assert result.stderr.count("Operation not permitted") == 4


def test_names_resolution_and_unix_sockets_are_closed(workdir):
    """DNS would let a command leak data in a host name; it goes through a socket that is denied."""
    script = "import socket\ntry:\n    socket.gethostbyname('probe.example.com')\n    print('resolved')\nexcept OSError:\n    print('blocked')"
    (workdir / "dns.py").write_text(script)
    assert run_python(workdir / "dns.py", workdir).stdout.strip() == "blocked"


@pytest.mark.parametrize("step", ["clipboard", "launch services", "keychain"])
def test_services_that_act_outside_the_sandbox_are_closed(workdir, step):
    """The clipboard, Launch Services (open, URL handlers) and the keychain cannot be reached, even from Python."""
    pytest.importorskip("Foundation")
    (workdir / "probe.py").write_text(PROBE)
    result = run_shell(f"{sys.executable} probe.py '{step}'", workdir)
    assert "reached" not in result.stdout


def test_apple_events_and_their_tools_are_refused(workdir):
    """osascript is refused by name, and an in-process Apple Event cannot be sent either."""
    result = run_shell("osascript -e 'return 1'; open -g /tmp; pbpaste; security list-keychains", workdir)
    assert result.stderr.count("Operation not permitted") == 4 and result.stdout == ""


def test_other_processes_cannot_be_inspected(workdir):
    """The command lines and environments of other programs may hold secrets: ps sees only the sandbox."""
    lines = run_shell("ps -axo pid,command", workdir).stdout.strip().splitlines()
    assert len(lines) <= 4


def test_the_child_runs_with_limits(workdir):
    """CPU time, file size, core dumps and processes are limited."""
    result = run_shell("ulimit -t; ulimit -f; ulimit -c; ulimit -u", workdir, timeout=10)
    cpu, blocks, core, processes = result.stdout.split()
    assert int(cpu) == 10 + sandbox.CPU_MARGIN_SECONDS and int(blocks) == sandbox.MAX_FILE_BYTES // 512
    assert core == "0" and int(processes) > sandbox.EXTRA_PROCESSES


def test_the_interpreter_and_the_project_code_still_work(workdir):
    """The strict profile must not break the scripts: the project helpers import and the temporary folder works."""
    (workdir / "ok.py").write_text(
        "import os, tempfile, sqlite3\nimport ombria.formats\ntempfile.mkstemp()\nprint(os.getcwd())"
    )
    result = run_python(workdir / "ok.py", workdir)
    assert result.exit_code == 0, result.stderr


@pytest.mark.parametrize("first", ["/", "home"])
def test_the_folder_the_app_starts_from_never_opens_the_home_folder(workdir, monkeypatch, first):
    """
    Started from the Dock, ``python -m`` puts ``/`` first on the import path; from a terminal, often the home folder.
    Neither may become readable, and neither may a relative or too broad entry of PATH.
    """
    from pathlib import Path

    # the import path and PATH as a careless start would leave them
    start = "/" if first == "home" else str(Path.home())
    monkeypatch.setattr(sys, "path", ["/" if first == "/" else str(Path.home()), *sys.path[1:], start])
    monkeypatch.setenv("PATH", f".:/Users:{Path.home()}:/usr/bin:/bin")
    allowed = sandbox.default_read_allow()
    home = Path.home().resolve()
    assert not any(folder == home or home.is_relative_to(folder) for folder in allowed)
    result = run_shell(f"ls {Path.home()} /Users", workdir)
    assert result.stderr.count("Operation not permitted") == 2


def test_the_preferences_of_other_apps_cannot_be_read_or_written(workdir):
    """The preferences service would change the settings of any app, and show them, on behalf of the sandbox."""
    import subprocess

    # a fictional domain, removed whatever happens
    domain = "com.ombria.sandbox-test"
    try:
        result = run_shell(f"defaults write {domain} probe yes; defaults read {domain} probe", workdir)
        landed = subprocess.run(["defaults", "read", domain, "probe"], capture_output=True, check=False).returncode
    finally:
        subprocess.run(["defaults", "delete", domain], capture_output=True, check=False)
    assert landed != 0 and "yes" not in result.stdout


def test_what_a_command_leaves_running_is_killed_when_it_ends(workdir):
    """A background job would change files after the list of changes is made, and outlive the stop button."""
    import time

    result = run_shell("(sleep 1; echo late > late.txt) >/dev/null 2>&1 &\necho started", workdir)
    time.sleep(2)
    assert result.stdout.strip() == "started" and not (workdir / "late.txt").exists()
