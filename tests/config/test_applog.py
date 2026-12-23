"""Tests of the diagnostic log: what pywebview and errors in threads write never carries a text."""

import faulthandler
import logging
import signal
import sys
import threading

import pytest

from ombria.config import applog
from ombria.config.applog import LOGGER_NAME, PYWEBVIEW_LOGGER, log_uncaught, setup_logging

# An invented value, as the text of a file or an answer could hold it
VALUE = "Elena Fittizia, IBAN GB82 WEST 1234 5698 7654 32"


@pytest.fixture
def log_folder(tmp_path, monkeypatch):
    """
    Give a temporary folder for the log, and put back afterwards what ``setup_logging`` changes in the process.

    :param tmp_path: the temporary folder of the test
    :param monkeypatch: restores the hook of the threads
    :return: the folder for the log
    """
    # the hook of the threads and the state of both loggers, saved to be restored
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    saved = {}
    for name in (LOGGER_NAME, PYWEBVIEW_LOGGER):
        logger = logging.getLogger(name)
        saved[name] = (list(logger.handlers), logger.level, logger.propagate)
    yield tmp_path / "logs"

    # the handlers opened by the test are closed, and each logger gets back what it had
    for name, (handlers, level, propagate) in saved.items():
        logger = logging.getLogger(name)
        for handler in logger.handlers:
            if handler not in handlers:
                handler.close()
        logger.handlers = handlers
        logger.setLevel(level)
        logger.propagate = propagate

    # the stacks on demand point at the temporary folder: they are turned off with it
    if hasattr(signal, "SIGUSR1"):
        faulthandler.unregister(signal.SIGUSR1)
    if applog._stacks_file is not None:
        applog._stacks_file.close()
        applog._stacks_file = None


def test_a_record_of_pywebview_keeps_its_level_but_not_its_text(log_folder):
    path = setup_logging(log_folder)

    # pywebview quotes what a call returned to the window, and the log keeps only that something happened
    logging.getLogger(PYWEBVIEW_LOGGER).error(
        "Async function executed and callback is not callable. Returned value %s", VALUE
    )
    try:
        raise ValueError(VALUE)
    except ValueError:
        logging.getLogger(PYWEBVIEW_LOGGER).exception("Error occurred while evaluating function %s", VALUE)

    text = path.read_text(encoding="utf-8")
    assert "Elena" not in text and "GB82" not in text
    assert "ERROR [MainThread] pywebview: text withheld" in text
    assert "text withheld (ValueError)" in text


def test_an_error_that_escapes_a_thread_is_written_by_class_only(log_folder):
    path = setup_logging(log_folder)
    assert threading.excepthook is log_uncaught

    # the error that pywebview raises when an answer reaches a page that was replaced carries the answer
    try:
        raise RuntimeError(f"window.pywebview._returnValuesCallbacks({VALUE})")
    except RuntimeError:
        kind, error, trace = sys.exc_info()
    log_uncaught(threading.ExceptHookArgs((kind, error, trace, threading.current_thread())))

    text = path.read_text(encoding="utf-8")
    assert "Elena" not in text and "GB82" not in text
    assert "uncaught RuntimeError in thread MainThread" in text


def test_the_records_of_ombria_keep_their_text(log_folder):
    path = setup_logging(log_folder)

    # the filter rewrites only pywebview: the events of Ombria stay readable
    logging.getLogger(LOGGER_NAME + ".app").info("tool %s finished in %.1f s", "read", 0.2)
    assert "tool read finished in 0.2 s" in path.read_text(encoding="utf-8")
