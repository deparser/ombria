"""Tests for the findings cache and the background analysis queue. All personal data here is fictional."""

import threading
import time

import pytest

from ombria.masking.analysis import (
    PRIORITY_BACKGROUND,
    PRIORITY_CHANGED,
    PRIORITY_VISIBLE,
    AnalysisWorker,
    FindingsCache,
    split_paragraphs,
)
from ombria.masking.masker import Masker
from ombria.masking.session import SessionStore

TEXTS = [
    "Mario Rossi abita a Torino e lavora per la Ferrari Impianti S.r.l.\nIBAN IT60X0542811101000000123456.",
    "Verbale del 12 marzo.\n\nPresenti: Anna Bianchi, Luca Verdi e ROSSI MARIO.\n\nContatto mario.rossi@example.com.",
    "def main():\n    token = 'sk-abcdefghijklmnop12345'\n    return call('Mario')\n\n\nCF RSSMRA85T10A562S, tel 333 1234567.",
    "Conte Basso incontra Bianchi Anna a Milano.\n\nMario Basso firma il contratto.\n\nSaluti, Anna Bianchi",
]


def test_split_paragraphs_keeps_offsets_and_cuts_long_blocks():
    text = "first block\nsecond line\n\n\nsecond block\n" + "x\n" * 10
    pieces = split_paragraphs(text, max_chars=8)

    # every piece is an exact slice of the text, and nothing but blanks is left out
    assert all(text[offset : offset + len(piece)] == piece for offset, piece in pieces)
    assert "".join(piece for _, piece in pieces).replace("\n", "") == text.replace("\n", "")
    assert all(piece.strip() for _, piece in pieces) and len(pieces) > 3

    # a text of blank lines has nothing to analyze
    assert split_paragraphs("\n\n  \n") == []


def test_cache_counts_hits_and_keeps_scopes_apart():
    cache = FindingsCache()
    calls = []

    def compute():
        calls.append(1)
        return [(0, 4, "PERSON", 0.9)]

    # the same paragraph is computed once for a scope, and again for another scope
    assert cache.get_or_compute("Mario", "a", compute) == cache.get_or_compute("Mario", "a", compute)
    cache.get_or_compute("Mario", "b", compute)
    assert (len(calls), cache.hits, cache.misses, len(cache)) == (2, 1, 2, 2)

    # clearing forgets everything
    cache.clear()
    assert len(cache) == 0 and cache.hits == 0


def test_cache_is_bounded_and_drops_the_least_recently_used():
    cache = FindingsCache(max_paragraphs=2)
    for paragraph in ("one", "two"):
        cache.get_or_compute(paragraph, None, list)

    # reading "one" makes "two" the oldest, so "three" pushes "two" out
    cache.get_or_compute("one", None, list)
    cache.get_or_compute("three", None, list)
    assert len(cache) == 2
    calls = []
    cache.get_or_compute("one", None, lambda: calls.append(1) or [])
    cache.get_or_compute("two", None, lambda: calls.append(1) or [])
    assert len(calls) == 1


@pytest.mark.parametrize("text", TEXTS + ["\n\n".join(TEXTS)])
def test_cached_masking_equals_uncached_masking(analyzer, text):
    plain = Masker(analyzer, SessionStore("plain"))
    cached = Masker(analyzer, SessionStore("cached"), cache=FindingsCache())

    # the first call fills the cache, the second one reads it: all three give the same text
    expected = plain.mask(text)
    assert cached.mask(text) == expected
    assert cached.mask(text) == expected
    assert cached.cache.hits > 0

    # and the same placeholders, so the preview equals what the gateway sends
    assert cached.counts() == plain.counts()


def test_editing_one_paragraph_analyzes_only_that_paragraph(analyzer):
    masker = Masker(analyzer, SessionStore("x"), cache=FindingsCache())
    text = "\n\n".join(TEXTS)
    masker.mask(text)
    misses = masker.cache.misses

    # one changed paragraph is one new analysis; the placeholders come from the session, not from the cache
    edited = text.replace("Verbale del 12 marzo.", "Verbale del 13 marzo.")
    masked = masker.mask(edited)
    assert masker.cache.misses - misses <= 2
    assert "<PERSON_1>" in masked and "Mario Rossi" not in masked


def test_cache_does_not_remember_placeholders_or_text(analyzer):
    cache = FindingsCache()
    masker = Masker(analyzer, SessionStore("x"), cache=cache)
    masker.mask("Mario Rossi abita a Torino.")

    # the entries are only offsets, entity names and scores, never the words or a placeholder
    for spans in cache._entries.values():
        assert all(isinstance(start, int) and isinstance(end, int) for start, end, _, _ in spans)
    assert "Mario" not in repr(cache._entries) and "<PERSON" not in repr(cache._entries)

    # another session gets its own numbers from the same cache
    other = Masker(analyzer, SessionStore("y"), cache=cache)
    other.mask("Anna Bianchi scrive.")
    assert other.mask("Mario Rossi abita a Torino.").startswith("<PERSON_2>")


def make_worker(stamps, rescan=None):
    """
    Create a worker that records the files it analyzes, with stamps taken from a dictionary.

    :param stamps: dictionary from path to stamp, changed by the tests
    :param rescan: the rescan callback, or None
    :return: the worker and the list of analyzed paths
    """
    # the analysis only appends the path to a list
    done: list[str] = []
    return AnalysisWorker(done.append, stamps.get, rescan), done


def test_worker_runs_the_most_urgent_files_first():
    stamps = {name: (1, 1) for name in "abcd"}
    worker, done = make_worker(stamps)
    worker.enqueue("a")
    worker.enqueue("b")
    worker.enqueue("c", PRIORITY_CHANGED)
    worker.enqueue("d", PRIORITY_VISIBLE)

    # a later request with a better priority moves a waiting file forward
    worker.enqueue("b", PRIORITY_VISIBLE)
    assert worker.progress() == (0, 4)
    assert worker.run_pending(1) == 1 and worker.run_pending() == 3
    assert done == ["d", "b", "c", "a"]

    # the batch is over: nothing is reported
    assert worker.progress() == (0, 0) and worker.run_pending() == 0


def test_worker_holds_only_the_background_files_while_asked_to():
    stamps = {name: (1, 1) for name in "abc"}
    done: list[str] = []
    hold = [True]
    worker = AnalysisWorker(done.append, stamps.get, hold_background=lambda: hold[0])
    worker.enqueue("a")
    worker.enqueue("b", PRIORITY_CHANGED)
    worker.enqueue("c", PRIORITY_VISIBLE)

    # the urgent files run, the background one waits and stays in the queue
    assert worker.run_pending() == 2 and done == ["c", "b"]
    assert worker.progress() == (2, 3) and worker.run_pending() == 0

    # when the hold is released the file runs and the batch is over
    hold[0] = False
    assert worker.run_pending() == 1 and done == ["c", "b", "a"] and worker.progress() == (0, 0)


def test_a_background_file_waits_between_paragraphs_while_held_and_other_threads_never_wait():
    stamps = {"a": (1, 1)}
    hold = [False]
    log: list[str] = []
    entered = threading.Event()
    worker: AnalysisWorker

    def analyze(path: str) -> None:
        # three "paragraphs", with the question of the worker before each one
        for number in range(3):
            if not worker.wait_while_held():
                return
            log.append(f"{path}{number}")
            if number == 0:
                entered.set()
                hold[0] = True
                threading.Timer(0.3, lambda: hold.__setitem__(0, False)).start()

    worker = AnalysisWorker(analyze, stamps.get, hold_background=lambda: hold[0])
    worker.enqueue("a")

    # the file starts, the hold begins after its first paragraph, and the rest waits until the hold ends
    started = time.monotonic()
    assert worker.run_pending() == 1
    assert log == ["a0", "a1", "a2"] and time.monotonic() - started >= 0.3

    # a thread that is not working on a background file does not wait, even while the background is held
    hold[0] = True
    assert worker.wait_while_held() is True
    hold[0] = False


def test_stopping_the_worker_ends_the_wait_of_a_held_file():
    worker = AnalysisWorker(lambda path: None, {"a": (1, 1)}.get, hold_background=lambda: True)
    results: list[bool] = []

    def wait_as_a_background_file() -> None:
        # the flag belongs to the thread that works on the file, as ``run_pending`` sets it
        worker._local.background = True
        results.append(worker.wait_while_held())

    waiter = threading.Thread(target=wait_as_a_background_file)
    waiter.start()

    # the wait does not end by itself; a stop ends it and tells the analysis to give up
    waiter.join(0.3)
    assert waiter.is_alive()
    worker.stop()
    waiter.join(2.0)
    assert results == [False]


def test_worker_skips_unchanged_files_and_analyzes_changed_ones_again():
    stamps = {"a": (1, 10), "gone": None}
    worker, done = make_worker(stamps)
    for path in ("a", "gone"):
        worker.enqueue(path)
    worker.run_pending()
    assert done == ["a"] and worker.is_current("a") and worker.is_current("gone")

    # the same stamp costs nothing; a new modification time means a new analysis
    worker.enqueue("a")
    worker.run_pending()
    assert done == ["a"]
    stamps["a"] = (2, 10)
    assert not worker.is_current("a")
    worker.enqueue("a", PRIORITY_CHANGED)
    worker.run_pending()
    assert done == ["a", "a"]

    # forgetting makes a file analyzable again even if it did not change
    worker.forget()
    worker.enqueue("a", PRIORITY_BACKGROUND)
    worker.run_pending()
    assert done == ["a", "a", "a"]


def test_worker_thread_runs_the_queue_and_stops():
    stamps = {"a": (1, 1), "b": (1, 1)}
    worker, done = make_worker(stamps)
    worker.start()
    worker.enqueue("a")
    worker.enqueue("b")

    # the daemon thread empties the queue by itself
    for _ in range(200):
        if len(done) == 2:
            break
        time.sleep(0.01)
    worker.stop()
    assert sorted(done) == ["a", "b"] and worker.progress() == (0, 0)


def test_store_keeps_findings_between_sessions_without_any_text(tmp_path):
    from ombria.masking.analysis import FindingsCache, FindingsStore

    folder = tmp_path / "f"
    calls = []

    def compute():
        calls.append(1)
        return [(0, 4, "PERSON", 0.9)]

    # first session: analyzed once, written to disk
    first = FindingsCache()
    first.use_store(FindingsStore(folder, "v1"))
    assert first.get_or_compute("Mario Rossi lives here", ("PERSON",), compute) == [(0, 4, "PERSON", 0.9)]
    assert len(calls) == 1 and first.store.count() == 1
    first.store.close()

    # second session: nothing is analyzed again
    second = FindingsCache()
    second.use_store(FindingsStore(folder, "v1"))
    assert second.get_or_compute("Mario Rossi lives here", ("PERSON",), compute) == [(0, 4, "PERSON", 0.9)]
    assert len(calls) == 1 and second.hits == 1

    # another version of the detectors, or another scope, does not reuse the entry
    second.get_or_compute("Mario Rossi lives here", ("LOCATION",), compute)
    third = FindingsCache()
    third.use_store(FindingsStore(folder, "v2"))
    third.get_or_compute("Mario Rossi lives here", ("PERSON",), compute)
    assert len(calls) == 3

    # the folder is private, the files hold no text, and forgetting removes them with the key
    assert (folder.stat().st_mode & 0o777) == 0o700 and ((folder / "key").stat().st_mode & 0o777) == 0o600
    raw = b"".join(file.read_bytes() for file in folder.glob("*") if file.is_file())
    assert b"Mario" not in raw and b"Rossi" not in raw
    third.store.forget()
    assert not folder.exists()
