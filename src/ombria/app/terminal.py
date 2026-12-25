"""
The user's own shell for the app's terminal panel: a real pseudo-terminal, so interactive programs work.

It runs on this computer, outside the sandbox, in the working folder. Nothing it prints is ever sent to the model: the
output only goes to the window.
"""

import codecs
import fcntl
import logging
import os
import signal
import struct
import subprocess
import termios
import threading
from pathlib import Path

from ombria.config.files import CONFIG_DIR, without_key_variables, write_private_file

log = logging.getLogger("ombria.terminal")

READ_BYTES = 65536
MAX_PENDING_CHARS = 1_000_000
DEFAULT_SIZE = (80, 24)

# a folder of small commands, added after the user's own PATH: macOS has `python3` but no `python`
SHIM_DIR = CONFIG_DIR / "bin"
PYTHON_SHIM = '#!/bin/sh\nexec python3 "$@"\n'


def _install_shims(folder: Path) -> None:
    """
    Write the ``python`` command that runs ``python3``.

    :param folder: the folder of the commands
    :return: nothing
    """
    # written once; the program is looked up on the PATH when it runs, so an activated environment still wins
    shim = folder / "python"
    if not shim.is_file() or shim.read_text() != PYTHON_SHIM:
        write_private_file(shim, PYTHON_SHIM)
    shim.chmod(0o700)


def _become_controlling_terminal() -> None:
    """
    In the child, start a new session and make the pseudo-terminal its controlling terminal, so job control and Ctrl+C
    work.

    :return: nothing
    """
    # standard input is already the terminal here
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


class Terminal:
    """
    One shell on a pseudo-terminal, read by a background thread.

    :ivar root: the folder the shell starts in
    :ivar shell: the shell program
    """

    def __init__(self, root: Path, shell: str | None = None) -> None:
        """
        Prepare a terminal; the shell starts on :meth:`open`.

        :param root: the folder the shell starts in
        :param shell: the shell program; the user's ``$SHELL`` by default
        """
        # nothing runs yet
        self.root = root
        self.shell = shell or os.environ.get("SHELL") or "/bin/zsh"
        self._process: subprocess.Popen | None = None
        self._master = -1
        self._pending: list[str] = []
        self._size = 0
        self._typed = False
        self._lock = threading.Lock()

    @property
    def alive(self) -> bool:
        """
        Whether the shell is running.

        :return: true while the shell runs
        """
        return self._process is not None and self._process.poll() is None

    @property
    def busy(self) -> bool:
        """
        Whether a program started from the shell has the terminal, so that keys go to it and not to the shell.

        :return: true while a program runs in the foreground
        """
        # a shell nothing was typed into may still be running its own startup files, which is not a user's program
        if not (self.alive and self._typed):
            return False
        try:
            return os.tcgetpgrp(self._master) != self._process.pid
        except OSError:
            return False

    def open(self, cols: int, rows: int) -> None:
        """
        Start the shell, unless it is already running.

        :param cols: the width in characters
        :param rows: the height in lines
        :return: nothing
        """
        # one shell at a time; a finished one is replaced
        if self.alive:
            self.resize(cols, rows)
            return
        self.close()

        # a pseudo-terminal of the right size, and a clean environment for the shell
        master, slave = os.openpty()
        self._master = master
        self.resize(cols, rows)
        env = without_key_variables(os.environ)
        env.update({"TERM": "xterm-256color", "COLORTERM": "truecolor"})

        # last on the PATH: it only answers when the computer has no `python` of its own
        try:
            _install_shims(SHIM_DIR)
            env["PATH"] = os.pathsep.join(filter(None, [env.get("PATH", os.defpath), str(SHIM_DIR)]))
        except OSError as error:
            log.warning("cannot write the python command: %s", error)
        self._typed = False

        # macOS has no thread-safe way to give the child a controlling terminal; the hook only makes two system
        # calls, with no Python lock involved, so it cannot deadlock in the child
        self._process = subprocess.Popen(
            [self.shell, "-l"],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=self.root,
            env=env,
            preexec_fn=_become_controlling_terminal,  # noqa: PLW1509
            close_fds=True,
        )
        os.close(slave)
        log.info("terminal started (pid %s)", self._process.pid)

        # the output is collected in the background until the window asks for it
        threading.Thread(target=self._read_loop, args=(master,), name="terminal-reader", daemon=True).start()

    def _read_loop(self, master: int) -> None:
        """
        Collect the output of the shell until it closes.

        :param master: the master side of the pseudo-terminal
        :return: nothing
        """
        # a character split between two reads is decoded once complete
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        while True:
            try:
                data = os.read(master, READ_BYTES)
            except OSError:
                break
            if not data:
                break
            text = decoder.decode(data)
            with self._lock:
                self._pending.append(text)
                self._size += len(text)

                # a window that stopped reading does not make memory grow without end
                while self._size > MAX_PENDING_CHARS and len(self._pending) > 1:
                    self._size -= len(self._pending.pop(0))

    def read(self) -> str:
        """
        Take the output printed since the last call.

        :return: the text, with its terminal escape sequences
        """
        # hand over everything collected and start again
        with self._lock:
            text = "".join(self._pending)
            self._pending.clear()
            self._size = 0
        return text

    def write(self, data: str) -> None:
        """
        Type into the shell.

        :param data: the keys, as the terminal emulator encodes them
        :return: nothing
        :raises ValueError: if the shell is not running
        """
        # all of it, even when the pseudo-terminal takes it in parts
        if not self.alive:
            raise ValueError("the terminal is not running")
        payload = data.encode("utf-8")
        self._typed = self._typed or bool(payload)
        while payload:
            written = os.write(self._master, payload)
            payload = payload[written:]

    def resize(self, cols: int, rows: int) -> None:
        """
        Tell the shell the new size of the panel.

        :param cols: the width in characters
        :param rows: the height in lines
        :return: nothing
        """
        # the kernel sends SIGWINCH to the programs on the terminal
        if self._master < 0:
            return
        cols = max(2, min(int(cols), 1000))
        rows = max(1, min(int(rows), 500))
        fcntl.ioctl(self._master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def close(self) -> None:
        """
        Stop the shell and release the pseudo-terminal.

        :return: nothing
        """
        # hang up the whole session of the shell, like closing a terminal window
        if self.alive:
            try:
                os.killpg(self._process.pid, signal.SIGHUP)
                self._process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                self._process.kill()
        if self._master >= 0:
            try:
                os.close(self._master)
            except OSError:
                pass
        self._master = -1
        self._process = None
