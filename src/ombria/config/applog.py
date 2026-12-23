"""A local diagnostic log: what happened and how long it took, never a text, a value or the session mapping.

The log is ``~/.ombria/logs/app.log``, readable only by the user, rotated at 1 MB. Each line names an event (a call
to the model, a tool, an error) with durations, model ids, tool names and error classes. Messages, file contents, tool
arguments and answers are never written. ``kill -USR1 <pid>`` writes the stack of every thread to the same folder, to
see where a window that seems frozen is waiting.

pywebview and errors that escape a thread would otherwise print to the terminal, and their text can hold what a call
returned to the window, so the text of a file: they come to this log too, as a level, a class and code lines only.
"""

import faulthandler
import logging
import logging.handlers
import os
import signal
import threading
import traceback
from pathlib import Path

from ombria.config.files import CONFIG_DIR, make_private_dir

LOG_DIR = CONFIG_DIR / "logs"
LOG_NAME = "app.log"
STACKS_NAME = "stacks.log"
MAX_LOG_BYTES = 1_000_000
LOG_BACKUPS = 3

# The logger of the whole package; modules use ``logging.getLogger(__name__)`` below it.
LOGGER_NAME = "ombria"

# The logger of pywebview: its records can quote what a call returned to the window.
PYWEBVIEW_LOGGER = "pywebview"

# The open file that receives the thread stacks; it must stay open for faulthandler.
_stacks_file = None


class WithholdText(logging.Filter):
    """Let a record of pywebview reach the log with its level and the class of its error, never with its text."""

    def filter(self, record: logging.LogRecord) -> bool:
        """
        Replace the text of a record of pywebview; the records of Ombria pass as they are.

        :param record: a record on its way to the log
        :return: always True, so the record is written
        """
        # the message, its arguments and a traceback can hold values; the class of the error cannot
        if record.name == PYWEBVIEW_LOGGER or record.name.startswith(PYWEBVIEW_LOGGER + "."):
            kind = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else ""
            record.msg = "text withheld" + (f" ({kind})" if kind else "")
            record.args = None
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


def log_uncaught(args: threading.ExceptHookArgs) -> None:
    """
    Write an error that escaped a thread as its class and its code lines, never its message.

    :param args: what Python passes to ``threading.excepthook``
    :return: nothing
    """
    # a thread that asked to exit is not an error, as for the default hook
    if args.exc_type is SystemExit:
        return

    # the message can hold a value (pywebview puts the answer for the window in it); the frames are lines of code
    name = args.thread.name if args.thread is not None else "unknown"
    frames = "".join(traceback.format_tb(args.exc_traceback))
    logging.getLogger(LOGGER_NAME).error("uncaught %s in thread %s\n%s", args.exc_type.__name__, name, frames)


def setup_logging(folder: Path = LOG_DIR) -> Path:
    """
    Start writing the diagnostic log, and let ``SIGUSR1`` dump the stacks of all threads.

    :param folder: where the log files go
    :return: the path of the log
    """
    # a private folder and files only the user can read
    global _stacks_file
    make_private_dir(folder)
    path = folder / LOG_NAME
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=MAX_LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(name)s: %(message)s"))
    os.chmod(path, 0o600)

    # one handler on the package logger, even if the app starts twice in one process
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.handlers = [handler]
    logger.propagate = False

    # pywebview writes here instead of the terminal, without its text; set before it is imported, it keeps this
    handler.addFilter(WithholdText())
    webview_logger = logging.getLogger(PYWEBVIEW_LOGGER)
    webview_logger.setLevel(logging.WARNING)
    webview_logger.handlers = [handler]
    webview_logger.propagate = False

    # an error that escapes a thread is written by class, instead of being printed with its message
    threading.excepthook = log_uncaught

    # the stacks of every thread on demand: code lines only, no variables
    if hasattr(signal, "SIGUSR1"):
        _stacks_file = (folder / STACKS_NAME).open("a", encoding="utf-8")
        os.chmod(folder / STACKS_NAME, 0o600)
        faulthandler.register(signal.SIGUSR1, file=_stacks_file, all_threads=True)
    logger.info("log started, pid %s", os.getpid())
    return path
