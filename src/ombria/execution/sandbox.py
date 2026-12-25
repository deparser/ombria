"""
Run shell commands and Python scripts under the macOS ``sandbox-exec`` sandbox (Seatbelt, enforced by the kernel).

Profile strategy: ``(allow default)`` followed by explicit denies, where the last matching rule wins. A ``(deny
default)`` profile was rejected because a Python interpreter, dyld and the system frameworks need a long and
OS-version-dependent list of allowances, which makes it fragile. Instead, every way out that matters is closed by name:

* **network**: every network operation is denied, Unix sockets and DNS included, so nothing can be sent anywhere;
* **writes**: denied everywhere except inside the working directory (and a few device files); with ``write_allow``
  only the matching paths and the private temporary folder; ``write_deny`` and the denied paths win over both;
* **reads**: the contents of the user folders (``/Users``), of external volumes (``/Volumes``) and of the temporary
  folders of other programs (``/private/tmp``, ``/private/var/folders``) are denied, except the working directory and
  the folders the interpreter needs (``read_allow``, never the home folder or a folder that holds it); the system
  (``/System``, ``/usr``, ``/Library``, ``/opt``) stays readable, because programs need it and it holds no personal
  data;
* **other programs**: the services that act outside the sandbox are denied: the clipboard, Apple Events
  (``osascript``), Launch Services (``open``, which could hand a URL to the browser), the keychain, the window server
  (screenshots), the notifications to other apps and the preferences service (which reads and writes the settings of
  every app); the tools that use them are refused by name too;
* **other processes**: their information (command lines, environment) cannot be read;
* **resources**: the child gets a CPU time, a file size and a process count limit (``ulimit``), no core dumps, a
  wall-clock timeout after which the whole process group is killed, and capped output; what it leaves running in its
  process group is killed when it ends;
* **environment**: only an allowlist of variables; ``HOME`` and ``TMPDIR`` point to a private folder in the working
  directory, which is deleted after the run.

Known limits: the system folders stay readable; ``write_allow`` cannot create new folders; a program installed in the
user folder outside ``read_allow`` cannot start; and macOS marks ``sandbox-exec`` as deprecated, although it is still
the mechanism of the system's own services, of browsers and of the other coding agents.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
DEFAULT_TIMEOUT = 30.0

# how often a running command checks the timeout and the stop request, in seconds
CANCEL_POLL_SECONDS = 0.1
DEFAULT_MAX_OUTPUT = 20_000
TRUNCATION_MARKER = "\n[output truncated]"
TEMP_DIR_NAME = ".ombria_tmp"
ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "LC_CTYPE")
HOME_DIR_NAME = "home"

# The folder, inside the private temporary one, where the code leaves pictures for the user: its path is in the
# environment variable ``OUTPUT_ENV``. They are read before the temporary folder is removed.
OUTPUT_DIR_NAME = "output"
OUTPUT_ENV = "OMBRIA_OUTPUT"
# the formats the window can show, and how many pictures of what size are kept
IMAGE_SUFFIXES = (".png", ".svg")
MAX_IMAGES = 6
MAX_IMAGE_BYTES = 2_000_000
DEVICE_FILES = ("/dev/null", "/dev/dtracehelper", "/dev/tty", "/dev/stdout", "/dev/stderr")

# Seatbelt ranks a rule on a named operation above a rule on a wildcard, whatever their order: the read rules name
# their operations, so a later deny on the same names always wins over an earlier allow.
READ_CONTENT = "file-read-data file-read-xattr"
READ_ALL = "file-read* file-read-data file-read-xattr file-read-metadata"

# The per-user temporary folder of macOS (``_CS_DARWIN_USER_TEMP_DIR``), and the cache that ``xcrun`` keeps there.
# The Xcode shims such as ``/usr/bin/python3`` write it whatever ``TMPDIR`` says, and print an error on every run when
# they cannot; the cache only lists the paths of developer tools, so it alone is opened.
DARWIN_USER_TEMP_DIR = 65537
XCRUN_CACHE_REGEX = r"xcrun_db(-[A-Za-z0-9]+)?"

# Folders whose contents are personal or belong to other programs: not readable, except what ``read_allow`` lists.
PRIVATE_READ_ROOTS = ("/Users", "/Volumes", "/private/tmp", "/private/var/folders", "/private/var/root")

# Services of the system that act outside the sandbox on behalf of the caller (by Mach name, exact or regex).
DENIED_SERVICES = (
    "com.apple.pasteboard.1",  # clipboard
    "com.apple.coreservices.appleevents",  # Apple Events: osascript, controlling other apps
    "com.apple.coreservices.launchservicesd",  # open: hand a file or a URL to another app
    "com.apple.SecurityServer",  # keychain
    "com.apple.securityd.xpc",  # keychain
    "com.apple.windowserver.active",  # screen capture and windows
    "com.apple.distributed_notifications@1v3",  # messages to other apps
    "com.apple.usernoted.client",  # notifications
    # preferences: the service reads and writes the real preferences of every app on behalf of the caller, outside the
    # file rules; without it the preferences are read from disk, where the rules on the user folder apply
    "com.apple.cfprefsd.agent",
    "com.apple.cfprefsd.daemon",
)
DENIED_SERVICE_PATTERNS = (r"^com\.apple\.lsd\.",)  # the Launch Services database: open, URL handlers

# Tools that only exist to reach those services; refused by name as well, so the error is clear.
DENIED_PROGRAMS = (
    "/usr/bin/osascript",
    "/usr/bin/open",
    "/usr/bin/pbcopy",
    "/usr/bin/pbpaste",
    "/usr/bin/security",
    "/usr/sbin/screencapture",
    "/bin/launchctl",
    "/usr/bin/sudo",
    "/usr/bin/shortcuts",
    "/usr/bin/automator",
)

# Limits of the child: CPU seconds beyond the timeout, the largest file it may write, and how many more processes.
CPU_MARGIN_SECONDS = 5
MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024
EXTRA_PROCESSES = 256


class SandboxUnavailableError(RuntimeError):
    """Raised when ``sandbox-exec`` is missing, so nothing is ever run unsandboxed."""


class UnsafeWorkdirError(ValueError):
    """Raised when a folder is too broad to be a project: code could read and change the whole user folder."""


@dataclass
class SandboxResult:
    """Outcome of a sandboxed run."""

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False
    changed_files: list[str] = field(default_factory=list)
    cancelled: bool = False
    images: list[tuple[str, bytes]] = field(default_factory=list)


def _quote(path: str) -> str:
    """
    Quote a path as an SBPL string literal.

    :param path: the path to quote
    :return: the quoted path
    """
    # escape backslashes and double quotes, then wrap in quotes
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


# Characters that are special in a regex and are written inside a bracket expression to match themselves
_REGEX_SPECIAL = ".+()|{}$*?"

# Characters that are never translated, because their escaping is ambiguous in an SBPL regex literal
_UNSUPPORTED_CHARS = '[]^\\"'


def _literal_regex(text: str, ignore_case: bool) -> str | None:
    """
    Translate a literal piece of text, with no wildcards, into regex text that has no backslash.

    :param text: the text to match
    :param ignore_case: whether letters match in both cases
    :return: the regex text, or None when the text has a character that cannot be expressed safely
    """
    # every character becomes itself, a bracket expression or a pair of cases
    parts = []
    for char in text:
        if char in _UNSUPPORTED_CHARS:
            return None
        if char in _REGEX_SPECIAL:
            parts.append(f"[{char}]")
        elif ignore_case and char.lower() != char.upper():
            parts.append(f"[{char.lower()}{char.upper()}]")
        else:
            parts.append(char)
    return "".join(parts)


def _glob_regex(pattern: str) -> str | None:
    """
    Translate a lowercase glob into case-insensitive regex text; ``*`` and ``?`` never cross a ``/``, ``**`` does.

    :param pattern: the glob, without folder markers
    :return: the regex text, or None when the glob cannot be expressed (it is then never allowed, the safe side)
    """
    # walk the glob, turning wildcards into regex and the rest into literal text
    parts = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**", index):
            parts.append(".*")
            index += 2
            continue
        char = pattern[index]
        literal = {"*": "[^/]*", "?": "[^/]"}.get(char) or _literal_regex(char, ignore_case=True)
        if literal is None:
            return None
        parts.append(literal)
        index += 1
    return "".join(parts)


def glob_filter(workdir: Path, glob: str, anchored: bool = False) -> str | None:
    """
    Build the SBPL filter for the paths of the working directory that a glob covers, as ``match_depth`` does.

    A match on a folder covers everything below it. Letters match in both cases. A glob without a slash floats at any
    depth unless ``anchored``; a leading ``**/`` always floats.

    :param workdir: the working directory, where the glob starts
    :param glob: the glob, for example ``*.csv``, ``private/**`` or ``**/notes.txt``
    :param anchored: whether a glob without a leading ``**/`` must match from the working directory
    :return: the filter, for example ``(regex #"...")``, or None when the glob cannot be expressed
    :raises ValueError: if the working directory has a character that cannot be written in the profile
    """
    # the working directory is matched literally and case-sensitively
    base = _literal_regex(str(workdir.resolve()), ignore_case=False)
    if base is None:
        raise ValueError("the working directory has a character that cannot be used in the sandbox profile")

    # same folder markers and floating rule as the classification
    pattern = glob.lower().removesuffix("/**").rstrip("/")
    floating = pattern.startswith("**/") or (not anchored and "/" not in pattern)
    body = _glob_regex(pattern.removeprefix("**/"))
    if body is None or not pattern:
        return None

    # a floating glob may start after any number of folders, and a folder match covers what is below it
    prefix = "(.*/)?" if floating else ""
    return f'(regex #"^{base}/{prefix}{body}(/.*)?$")'


def literal_filter(path: Path) -> str:
    """
    Build the SBPL filter for exactly one path.

    :param path: the file
    :return: the filter, for example ``(literal "/work/a.csv")``
    """
    # the path is matched as it is, without wildcards
    return f"(literal {_quote(str(path.resolve()))})"


def parent_filters(root: Path, paths: Iterable[Path]) -> list[str]:
    """
    Build the SBPL filters of the folders that hold some paths, so those folders cannot be renamed or moved.

    A rule names a path: without this, code could rename the folder above a closed file and read it under a path that
    no rule names. Only the folder itself is matched, so files can still be created inside it.

    :param root: the resolved working directory, which is left out
    :param paths: the closed or protected paths
    :return: one filter per folder between the working directory and each path
    """
    # every folder once, in a stable order
    folders = {
        parent for path in paths for parent in path.resolve().parents if parent != root and parent.is_relative_to(root)
    }
    return [literal_filter(folder) for folder in sorted(folders)]


def _too_broad(folder: Path) -> bool:
    """
    Tell whether reading a folder would open the private areas: the root, the home folder, or a folder that holds them.

    An allowance comes after the denials of the private areas and wins over them, so such a folder would make the
    whole user folder readable.

    :param folder: a resolved folder
    :return: true when the folder is one of the private areas, the home folder, or a parent of them
    """
    # a parent of the home folder, of its Library or of a private area contains them; the areas themselves are as broad
    home = Path.home().resolve()
    areas = (home, home / "Library", *map(Path, PRIVATE_READ_ROOTS))
    return any(item == folder or item.is_relative_to(folder) for item in areas)


def check_workdir(folder: Path) -> None:
    """
    Refuse a project folder that the sandbox cannot keep small: the home folder, its Library, or a folder holding them.

    The code of the model may read and write the whole project folder. In the home folder it could change
    ``~/.zshrc`` or add a launch agent, which run later outside the sandbox; in ``~/Library`` the settings of every app.

    :param folder: the project folder
    :return: nothing
    :raises UnsafeWorkdirError: if the folder is one of those
    """
    # the folder as the sandbox sees it, links resolved
    if _too_broad(folder.resolve()):
        raise UnsafeWorkdirError(
            f"{folder} is too broad to open as a project: code run by the model could read and change everything in "
            "it. Open the folder of one project instead"
        )


def default_read_allow() -> list[Path]:
    """
    List the folders in the user area that the sandboxed programs need to read: the interpreter and its packages.

    The first entry of the import path is left out unless Python was started with a safe path: it is the folder of
    the script or the current folder, which is ``/`` or the home folder when the app starts from the Dock or a
    terminal, and the code in the sandbox never imports from it.

    :return: the resolved folders of this interpreter, its environment, its import path and the programs on ``PATH``
    """
    # the interpreter, its virtual environment and the folders it imports from (the project's own code included)
    candidates = [Path(sys.executable).resolve().parent, Path(sys.prefix), Path(sys.base_prefix), Path(sys.exec_prefix)]
    import_path = sys.path if sys.flags.safe_path else sys.path[1:]
    candidates += [Path(item) for item in import_path if item]

    # the folders of PATH, so the tools installed there can start; a relative entry would mean the current folder
    candidates += [Path(item) for item in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(item)]

    # resolved and without repeats; a missing folder, and one that would open the private areas, are left out
    folders: list[Path] = []
    for candidate in candidates:
        try:
            folder = candidate.resolve()
        except OSError:
            continue
        if folder.exists() and folder not in folders and not _too_broad(folder):
            folders.append(folder)
    return folders


def build_profile(
    workdir: Path,
    denied_paths: list[Path],
    write_allow: list[str] | None = None,
    write_deny: list[str] | None = None,
    read_allow: list[Path] | None = None,
) -> str:
    """
    Build the SBPL profile for a working directory.

    :param workdir: the only folder where writes are allowed
    :param denied_paths: files or folders that can be neither read nor written
    :param write_allow: SBPL filters (for example from :func:`glob_filter`); when given, writes in the working
        directory are allowed only to the paths that match one of them, plus the private temporary folder
    :param write_deny: SBPL filters (``regex`` or ``literal``) of paths that cannot be written, even if a
        ``write_allow`` filter matches them
    :param read_allow: folders inside the private areas that may be read; None means :func:`default_read_allow`
    :return: the profile text
    """
    # start permissive, then deny network and all writes
    lines = ["(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)"]

    # the private areas are not readable, except the working directory and the folders of the interpreter
    root = workdir.resolve()
    lines.extend(f"(deny {READ_CONTENT} (subpath {_quote(item)}))" for item in PRIVATE_READ_ROOTS)
    allowed = [root, *(default_read_allow() if read_allow is None else read_allow)]
    lines.extend(f"(allow {READ_CONTENT} (subpath {_quote(str(folder))}))" for folder in allowed)

    # the services that act outside the sandbox, and the tools that exist to call them
    lines.extend(f"(deny mach-lookup (global-name {_quote(name)}))" for name in DENIED_SERVICES)
    lines.extend(f'(deny mach-lookup (global-name-regex #"{pattern}"))' for pattern in DENIED_SERVICE_PATTERNS)
    lines.append("(deny appleevent-send)")
    lines.extend(f"(deny process-exec (literal {_quote(program)}))" for program in DENIED_PROGRAMS)

    # other processes are not inspected: no command lines, no environments
    lines.append("(deny process-info* (target others))")

    # allow writes in the whole working directory, or only where the filters say
    if write_allow is None:
        lines.append(f"(allow file-write* (subpath {_quote(str(root))}))")
    else:
        lines.append(f"(allow file-write* (subpath {_quote(str(root / TEMP_DIR_NAME))}))")
        lines.extend(f"(allow file-write* {write_filter})" for write_filter in write_allow)

    # a few device files are always writable
    lines.extend(f"(allow file-write* (literal {_quote(device)}))" for device in DEVICE_FILES)

    # the cache of xcrun, and nothing else of the temporary folder of the user
    cache = xcrun_cache_filter()
    if cache:
        lines.append(f"(allow {READ_CONTENT} file-write* {cache})")

    # writes to the denied filters win over the allowances above
    lines.extend(f"(deny file-write* {write_filter})" for write_filter in write_deny or [])

    # the folders that hold a denied path stay where they are, or the path would change and the denial would miss it
    lines.extend(f"(deny file-write* {item})" for item in parent_filters(root, denied_paths))

    # deny the secret paths last, so they win over the allowances above
    for path in denied_paths:
        lines.append(f"(deny {READ_ALL} file-write* (subpath {_quote(str(path.resolve()))}))")
    return "\n".join(lines) + "\n"


def xcrun_cache_filter() -> str | None:
    """
    Build the SBPL filter of the files of the ``xcrun`` cache, in the temporary folder of the user.

    :return: the filter, or None when the system has no such folder or its path cannot be written in the profile
    """
    # the folder is asked to the system, not to TMPDIR, as xcrun does
    try:
        folder = os.confstr(DARWIN_USER_TEMP_DIR)
    except (ValueError, OSError):
        return None
    base = _literal_regex(str(Path(folder).resolve()), ignore_case=False) if folder else None
    if base is None:
        return None
    return f'(regex #"^{base}/{XCRUN_CACHE_REGEX}$")'


def _snapshot(workdir: Path) -> dict[str, tuple[int, int]]:
    """
    Record the modification time and size of every file in the working directory.

    :param workdir: the working directory
    :return: a map from relative path to (mtime in nanoseconds, size)
    """
    # walk the tree, skipping the private temporary folder
    snapshot = {}
    for root, dirs, files in os.walk(workdir):
        dirs[:] = [name for name in dirs if name != TEMP_DIR_NAME]
        for name in files:
            full = Path(root) / name
            try:
                stat = full.stat()
            except OSError:
                continue
            snapshot[str(full.relative_to(workdir))] = (stat.st_mtime_ns, stat.st_size)
    return snapshot


def _read_capped(handle, max_output: int) -> tuple[str, bool]:
    """
    Read a captured output file, keeping at most ``max_output`` bytes.

    :param handle: the open binary file, positioned anywhere
    :param max_output: maximum number of bytes to keep
    :return: the decoded text (with a marker if cut) and whether it was truncated
    """
    # read one byte more than the cap to detect truncation
    handle.seek(0)
    data = handle.read(max_output + 1)
    truncated = len(data) > max_output
    text = data[:max_output].decode("utf-8", errors="replace")
    return (text + TRUNCATION_MARKER if truncated else text), truncated


def _build_env(temp_dir: Path) -> dict[str, str]:
    """
    Build a minimal environment from an allowlist, with a private home and temporary folder.

    :param temp_dir: the private temporary folder of the run
    :return: the environment for the child process
    """
    # copy only the allowed variables; home and temporary files live in the private folder, deleted after the run
    env = {key: os.environ[key] for key in ENV_ALLOWLIST if key in os.environ}
    home = temp_dir / HOME_DIR_NAME
    home.mkdir(exist_ok=True)
    env.update({"HOME": str(home), "TMPDIR": str(temp_dir), "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"})

    # where the pictures for the user go
    output = temp_dir / OUTPUT_DIR_NAME
    output.mkdir(exist_ok=True)
    env[OUTPUT_ENV] = str(output)
    return env


def _read_images(temp_dir: Path) -> list[tuple[str, bytes]]:
    """
    Read the pictures the code left for the user.

    This runs outside the sandbox, so links are never followed: the code could point one at a file it cannot read.

    :param temp_dir: the private temporary folder of the run
    :return: ``(name, content)`` of each picture, by name; at most ``MAX_IMAGES``, none over ``MAX_IMAGE_BYTES``
    """
    # the folder itself must still be the one that was created, not a link put in its place
    output = temp_dir / OUTPUT_DIR_NAME
    if temp_dir.is_symlink() or output.is_symlink() or not output.is_dir():
        return []

    # regular files only, in a stable order
    images = []
    for file in sorted(output.iterdir()):
        if file.suffix.lower() not in IMAGE_SUFFIXES or file.is_symlink() or not file.is_file():
            continue
        if file.stat().st_size <= MAX_IMAGE_BYTES and len(images) < MAX_IMAGES:
            images.append((file.name, file.read_bytes()))
    return images


def _user_processes() -> int:
    """
    Count the processes of this user, so the limit on new processes leaves the rest of the computer alone.

    :return: the number of processes, or 0 when it cannot be counted
    """
    # ps is part of the system; a failure only means the limit is a little stricter
    try:
        listing = subprocess.run(
            ["/bin/ps", "-x", "-o", "pid="], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return 0
    return len(listing.stdout.split())


def _limited(command: list[str], timeout: float) -> list[str]:
    """
    Wrap a command so it starts with limits on CPU time, file size, processes and core dumps.

    :param command: the program and its arguments
    :param timeout: the wall-clock timeout of the run, in seconds
    :return: the command, started by ``/bin/sh`` after ``ulimit``
    """
    # the shell sets the limits for itself and then becomes the command, which inherits them
    cpu = int(timeout) + CPU_MARGIN_SECONDS
    blocks = MAX_FILE_BYTES // 512
    processes = _user_processes() + EXTRA_PROCESSES
    limits = f'ulimit -t {cpu} -f {blocks} -c 0 -u {processes} 2>/dev/null; exec "$@"'
    return ["/bin/sh", "-c", limits, "sandboxed", *command]


def _kill_group(group: int) -> None:
    """
    Kill what is left of the process group of a finished command.

    A program that leaves the group on purpose (``setsid``) is not reached; it keeps the profile of the sandbox.

    :param group: the process group, which is the pid of the command
    :return: nothing
    """
    # an empty group is the normal case
    try:
        os.killpg(group, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run_sandboxed(
    command: list[str],
    workdir: Path,
    denied_paths: list[Path] | None = None,
    write_allow: list[str] | None = None,
    write_deny: list[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_output: int = DEFAULT_MAX_OUTPUT,
    cancel: threading.Event | None = None,
) -> SandboxResult:
    """
    Run a command under ``sandbox-exec`` with no network and writes only in the working directory.

    :param command: the program and its arguments
    :param workdir: the working directory, where writes are allowed
    :param denied_paths: files or folders the command can neither read nor write
    :param write_allow: SBPL filters of the only paths of the working directory that can be written, or None to allow
        the whole directory; an empty list allows nothing but the private temporary folder
    :param write_deny: SBPL filters of paths that cannot be written even when a ``write_allow`` filter matches them
    :param timeout: seconds before the whole process group is killed
    :param max_output: maximum bytes kept for each of stdout and stderr
    :param cancel: set by another thread to kill the run at once
    :return: the result, including the files created or modified in the working directory
    :raises SandboxUnavailableError: if ``sandbox-exec`` is not available
    :raises UnsafeWorkdirError: if the working directory is the home folder or a folder that holds it
    """
    # refuse to run unsandboxed, or in a folder so broad that the sandbox would hold nothing back
    if not os.access(SANDBOX_EXEC, os.X_OK):
        raise SandboxUnavailableError(f"{SANDBOX_EXEC} is not available: refusing to run unsandboxed")
    check_workdir(workdir)

    # prepare the private temporary folder and the state before the run
    workdir = workdir.resolve()
    temp_dir = workdir / TEMP_DIR_NAME
    temp_dir.mkdir(exist_ok=True)
    before = _snapshot(workdir)
    profile = build_profile(workdir, denied_paths or [], write_allow, write_deny)
    timed_out = False

    # run in a new session, capturing output in files so that its size can be capped
    with tempfile.TemporaryFile() as out_file, tempfile.TemporaryFile() as err_file:
        process = subprocess.Popen(
            [SANDBOX_EXEC, "-p", profile, *_limited(command, timeout)],
            cwd=workdir,
            env=_build_env(temp_dir),
            stdin=subprocess.DEVNULL,
            stdout=out_file,
            stderr=err_file,
            start_new_session=True,
        )
        # wait in short steps, so a stop request or the timeout kills the whole process group
        deadline = time.monotonic() + timeout
        cancelled = False
        while process.poll() is None:
            if cancel is not None and cancel.is_set():
                cancelled = True
            elif time.monotonic() >= deadline:
                timed_out = True
            else:
                time.sleep(CANCEL_POLL_SECONDS)
                continue
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()

        # what the command left running in the background would change files after the list of changes is made
        _kill_group(process.pid)
        stdout, out_cut = _read_capped(out_file, max_output)
        stderr, err_cut = _read_capped(err_file, max_output)

    # keep the pictures, remove the temporary folder and list what changed in the working directory
    images = _read_images(temp_dir)
    shutil.rmtree(temp_dir, ignore_errors=True)
    after = _snapshot(workdir)
    changed = sorted(name for name, state in after.items() if before.get(name) != state)
    return SandboxResult(process.returncode, stdout, stderr, timed_out, out_cut or err_cut, changed, cancelled, images)


def run_shell(command: str, workdir: Path, **kwargs) -> SandboxResult:
    """
    Run a shell command line in the sandbox.

    :param command: the command line, interpreted by ``/bin/sh``
    :param workdir: the working directory
    :param kwargs: the other arguments of :func:`run_sandboxed`
    :return: the result of the run
    """
    # delegate to the generic runner through sh
    return run_sandboxed(["/bin/sh", "-c", command], workdir, **kwargs)


def run_python(script: Path, workdir: Path, **kwargs) -> SandboxResult:
    """
    Run a Python script with the project interpreter in the sandbox.

    :param script: the script path
    :param workdir: the working directory
    :param kwargs: the other arguments of :func:`run_sandboxed`
    :return: the result of the run
    """
    # delegate to the generic runner with the current interpreter
    return run_sandboxed([sys.executable, str(script)], workdir, **kwargs)
