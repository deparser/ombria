"""Remember what the analyzer found in each paragraph, and analyze the files of a project in the background.

Only the findings of the analyzer are remembered (where a value is, what kind it is, how sure the analyzer is), never
the masked text or the placeholders: those depend on the session and are assigned every time. By default everything
lives in memory and is never logged. If the user turns it on, ``FindingsStore`` also keeps the findings on disk, under a
key that exists only on this computer, so nothing in the file can be tied to a text without that key.
"""

import hashlib
import heapq
import hmac
import itertools
import json
import os
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from pathlib import Path

from ombria.config.files import make_private_dir

# A finding of the analyzer without its text: start, end, entity name, score. Offsets are relative to a paragraph.
Span = tuple[int, int, str, float]

MAX_CACHED_PARAGRAPHS = 20_000
MAX_PARAGRAPH_CHARS = 1500

# Priorities of the queue: a smaller number goes first.
PRIORITY_VISIBLE = 0
PRIORITY_CHANGED = 1
PRIORITY_BACKGROUND = 2

RESCAN_SECONDS = 5.0

# how often the worker looks again while its background files are held, and how often a held file looks again
HOLD_POLL_SECONDS = 0.5

# the file of findings keeps at most this many paragraphs; the least recently used ones are dropped first
MAX_STORED_PARAGRAPHS = 200_000


def split_paragraphs(text: str, max_chars: int = MAX_PARAGRAPH_CHARS) -> list[tuple[int, str]]:
    """
    Cut a text in the pieces that are analyzed and remembered one by one.

    A piece ends at a blank line. A piece longer than ``max_chars`` (code, tables, text without blank lines) is cut
    again at line ends. The pieces are exact slices of the text, so their offsets can be added back.

    :param text: the text to cut
    :param max_chars: the length after which a piece is cut at line ends
    :return: ``(offset, piece)`` pairs in reading order; blank pieces are left out
    """
    # collect the lines with their offsets and start a new piece after every blank line or when a piece is long
    pieces: list[tuple[int, str]] = []
    start = position = 0
    for line in text.splitlines(keepends=True):
        blank = not line.strip()
        too_long = position - start + len(line) > max_chars and position > start
        if blank or too_long:
            pieces.append((start, text[start:position]))
            start = position + (len(line) if blank else 0)
        position += len(line)
    pieces.append((start, text[start:position]))

    # drop the blank pieces
    return [(offset, piece) for offset, piece in pieces if piece.strip()]


class FindingsStore:
    """
    Keep the findings of the analyzer on disk between sessions, without any text and under a secret key.

    Each entry is stored under an HMAC of the paragraph, so the file has no text, no hash of a text that could be
    tried against guesses, and nothing that links an entry to a paragraph without the key, which is a random file
    next to it. The folder and its files are private to the user. What remains readable is the kind and the position
    of the findings, which is also why this is off unless the user turns it on.

    :ivar folder: where the key and the database live
    """

    def __init__(self, folder: Path, version: str) -> None:
        """
        Open the store, creating the folder, the key and the database the first time.

        :param folder: the private folder of this project
        :param version: what decides the findings besides the text (detectors, rules); another version means other keys
        :return: nothing
        """
        # a folder only the user can open, then the random key, then the database
        self.folder = folder
        self._version = version.encode("utf-8")
        make_private_dir(folder)
        key_file = folder / "key"
        if not key_file.exists():
            descriptor = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(secrets.token_bytes(32))
        self._secret = key_file.read_bytes()
        self._lock = threading.Lock()
        self._db = sqlite3.connect(folder / "findings.sqlite", check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=OFF")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS findings (k BLOB PRIMARY KEY, spans TEXT NOT NULL, used REAL NOT NULL)"
        )
        for name in ("findings.sqlite", "findings.sqlite-wal", "findings.sqlite-shm"):
            if (folder / name).exists():
                os.chmod(folder / name, 0o600)

    def key(self, paragraph: str, scope: Hashable) -> bytes:
        """
        Compute the key of a paragraph.

        :param paragraph: the text of the paragraph
        :param scope: what else decides the findings, for example the entities and the minimum score
        :return: the HMAC of version, scope and text under the secret key
        """
        # the parts are separated, so one cannot be mistaken for another
        message = b"\0".join([self._version, repr(scope).encode("utf-8"), paragraph.encode("utf-8")])
        return hmac.new(self._secret, message, hashlib.sha256).digest()

    def get(self, key: bytes) -> list[Span] | None:
        """
        Read the findings of a paragraph.

        :param key: from ``key``
        :return: the spans, or None when this paragraph was not analyzed before
        """
        # a hit also refreshes its age, so what is used stays
        with self._lock:
            row = self._db.execute("SELECT spans FROM findings WHERE k = ?", (key,)).fetchone()
            if row is None:
                return None
            self._db.execute("UPDATE findings SET used = ? WHERE k = ?", (time.time(), key))
        return [(int(a), int(b), str(entity), float(score)) for a, b, entity, score in json.loads(row[0])]

    def put(self, key: bytes, spans: list[Span]) -> None:
        """
        Keep the findings of a paragraph.

        :param key: from ``key``
        :param spans: the findings, with offsets relative to the paragraph
        :return: nothing
        """
        # the oldest tenth goes when the file is too big
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO findings (k, spans, used) VALUES (?, ?, ?)",
                (key, json.dumps(spans), time.time()),
            )
            count = self._db.execute("SELECT COUNT(*) FROM findings").fetchone()[0]
            if count > MAX_STORED_PARAGRAPHS:
                self._db.execute(
                    "DELETE FROM findings WHERE k IN (SELECT k FROM findings ORDER BY used LIMIT ?)",
                    (MAX_STORED_PARAGRAPHS // 10,),
                )

    def count(self) -> int:
        """
        Count the paragraphs kept.

        :return: the number of entries
        """
        # all versions, including the ones that are no longer used
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM findings").fetchone()[0]

    def forget(self) -> None:
        """
        Delete everything: the entries and the key, so what could remain is unreadable too.

        :return: nothing
        """
        # close the database, then remove the files of the folder
        with self._lock:
            self._db.close()
            for file in self.folder.glob("*"):
                file.unlink(missing_ok=True)
            self.folder.rmdir()

    def close(self) -> None:
        """
        Close the database.

        :return: nothing
        """
        # the data is already written
        with self._lock:
            self._db.close()


class FindingsCache:
    """
    Remember the findings of the analyzer for each paragraph, with a bounded memory (least recently used first out).

    :ivar hits: how many paragraphs were found in the cache
    :ivar misses: how many paragraphs had to be analyzed
    """

    def __init__(self, max_paragraphs: int = MAX_CACHED_PARAGRAPHS) -> None:
        """
        Create an empty cache.

        :param max_paragraphs: how many paragraphs are remembered at most
        :return: nothing
        """
        # keep the limit, the entries and the counters
        self.max_paragraphs = max_paragraphs
        self.hits = 0
        self.misses = 0
        self._entries: OrderedDict[tuple[Hashable, bytes], list[Span]] = OrderedDict()
        self._lock = threading.Lock()
        self.store: FindingsStore | None = None
        self._work_done = 0
        self._work_total = 0

    def add_work(self, characters: int) -> None:
        """
        Announce a text that is about to be analyzed, so the window can show how far the masking is.

        :param characters: the length of the text
        :return: nothing
        """
        # a new batch starts from zero when the previous one is complete
        with self._lock:
            if self._work_done >= self._work_total:
                self._work_done = self._work_total = 0
            self._work_total += characters

    def finish_work(self, characters: int) -> None:
        """
        Count characters as analyzed (also when they were found in the cache).

        :param characters: how many characters are done
        :return: nothing
        """
        # the counters only grow until the batch is complete
        with self._lock:
            self._work_done = min(self._work_total, self._work_done + characters)

    def work(self) -> tuple[int, int]:
        """
        Tell how far the announced texts are.

        :return: the characters done and the characters announced in the present batch
        """
        # a complete batch reads as idle
        with self._lock:
            return (0, 0) if self._work_done >= self._work_total else (self._work_done, self._work_total)

    def use_store(self, store: "FindingsStore | None") -> None:
        """
        Start or stop keeping the findings on disk as well.

        :param store: the store, or None to keep them in memory only
        :return: nothing
        """
        # what is in memory stays; entries made before the store existed are written when they are used again
        self.store = store

    def get_or_compute(self, paragraph: str, scope: Hashable, compute: Callable[[], list[Span]]) -> list[Span]:
        """
        Return the findings of a paragraph, analyzing it only the first time.

        :param paragraph: the text of the paragraph
        :param scope: what else decides the findings, for example the entities and the minimum score
        :param compute: analyzes the paragraph when it is not in the cache
        :return: the spans of the paragraph, with offsets relative to it
        """
        # the paragraph is identified by a hash, so the cache keeps no copy of the text
        key = (scope, hashlib.blake2b(paragraph.encode("utf-8"), digest_size=16).digest())
        with self._lock:
            spans = self._entries.get(key)
            if spans is not None:
                self._entries.move_to_end(key)
                self.hits += 1
                return spans

        # the disk comes before the analysis, when it is on
        store = self.store
        stored_key = store.key(paragraph, scope) if store is not None else None
        spans = store.get(stored_key) if store is not None else None
        if spans is not None:
            with self._lock:
                self.hits += 1
                self._entries[key] = spans
                while len(self._entries) > self.max_paragraphs:
                    self._entries.popitem(last=False)
            return spans

        # analyze outside the lock, so a slow paragraph does not block the readers of other ones
        spans = compute()
        if store is not None:
            store.put(stored_key, spans)
        with self._lock:
            self.misses += 1
            self._entries[key] = spans
            while len(self._entries) > self.max_paragraphs:
                self._entries.popitem(last=False)
        return spans

    def clear(self) -> None:
        """
        Forget everything.

        :return: nothing
        """
        # drop the entries and the counters
        with self._lock:
            self._entries.clear()
            self.hits = self.misses = 0

    def __len__(self) -> int:
        """
        Count the remembered paragraphs.

        :return: the number of paragraphs
        """
        # the entries are shared with other threads
        with self._lock:
            return len(self._entries)


class AnalysisWorker:
    """
    Analyze files one after the other, the most urgent first, so their findings are in the cache when they are shown.

    A file is analyzed again only when its stamp (modification time and size) changed. The queue can be run by hand
    with ``run_pending`` (used by the tests) or by a daemon thread started with ``start``. While ``hold_background``
    says so (a chat turn is using the models), the files of ``PRIORITY_BACKGROUND`` wait and the others still run; a
    background file already started waits too, whenever its analysis calls ``wait_while_held`` (between paragraphs).
    """

    def __init__(
        self,
        analyze: Callable[[str], None],
        stamp: Callable[[str], Hashable | None],
        rescan: Callable[[], None] | None = None,
        rescan_seconds: float = RESCAN_SECONDS,
        hold_background: Callable[[], bool] | None = None,
    ) -> None:
        """
        Create an idle worker.

        :param analyze: fills the cache for a file, given its path
        :param stamp: returns what changes when the file changes (modification time, size), or None if it is gone
        :param rescan: called when the queue is empty, every ``rescan_seconds``, to enqueue the files that changed
        :param rescan_seconds: seconds between two rescans
        :param hold_background: tells whether the files of ``PRIORITY_BACKGROUND`` must wait now, or None to never
            hold them
        :return: nothing
        """
        # keep the callbacks; the queue is a heap of (priority, order, path) and stale entries are skipped
        self._analyze = analyze
        self._stamp = stamp
        self._rescan = rescan
        self._rescan_seconds = rescan_seconds
        self._hold_background = hold_background
        self._local = threading.local()
        self._heap: list[tuple[int, int, str]] = []
        self._pending: dict[str, int] = {}
        self._done: dict[str, Hashable] = {}
        self._order = itertools.count()
        self._total = 0
        self._finished = 0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None

    def enqueue(self, path: str, priority: int = PRIORITY_BACKGROUND) -> None:
        """
        Ask for a file to be analyzed, or move it forward when it is already waiting.

        :param path: the file, relative to the working folder
        :param priority: ``PRIORITY_VISIBLE``, ``PRIORITY_CHANGED`` or ``PRIORITY_BACKGROUND``
        :return: nothing
        """
        # a file already waiting with the same or a better priority stays where it is
        with self._lock:
            if self._pending.get(path, priority + 1) <= priority:
                return
            if path not in self._pending:
                self._total += 1
            self._pending[path] = priority
            heapq.heappush(self._heap, (priority, next(self._order), path))
        self._wake.set()

    def is_current(self, path: str) -> bool:
        """
        Tell whether a file was analyzed in its present version.

        :param path: the file, relative to the working folder
        :return: True when the stamp of the file is the one of its last analysis
        """
        # compare the present stamp with the one stored after the last analysis
        stamp = self._stamp(path)
        with self._lock:
            return stamp is None or self._done.get(path) == stamp

    def known(self) -> list[str]:
        """
        List the files analyzed so far.

        :return: their paths, relative to the working folder
        """
        # only files that were looked at once are kept up to date
        with self._lock:
            return list(self._done)

    def forget(self, path: str | None = None) -> None:
        """
        Make a file (or every file) analyzable again, for example after a change of the rules.

        :param path: the file, or None for all of them
        :return: nothing
        """
        # a file that is not marked as done is analyzed the next time it is enqueued
        with self._lock:
            if path is None:
                self._done.clear()
            else:
                self._done.pop(path, None)

    def ensure(self, path: str) -> None:
        """
        Analyze a file now, in the calling thread, unless it is already analyzed and unchanged.

        :param path: the file, relative to the working folder
        :return: nothing
        """
        # the window asks for a file it is about to show: do not wait for its turn in the queue
        self._process(path)

    def run_pending(self, limit: int | None = None) -> int:
        """
        Analyze the waiting files in order of priority.

        :param limit: the most files to analyze, or None for all of them
        :return: how many files were taken from the queue
        """
        # take the most urgent file again and again, noting whether it is a background one for ``wait_while_held``
        taken = 0
        while limit is None or taken < limit:
            entry = self._pop()
            if entry is None:
                break
            priority, path = entry
            self._local.background = priority >= PRIORITY_BACKGROUND
            try:
                self._process(path)
            finally:
                self._local.background = False
            taken += 1
            with self._lock:
                self._finished += 1
                if not self._pending:
                    self._total = self._finished = 0
        return taken

    def wait_while_held(self) -> bool:
        """
        Wait while the background is held, when the calling thread is analyzing a background file.

        The analysis of a file calls this between its paragraphs, so a chat turn that starts meanwhile is not slowed
        down by the rest of a big file. A thread that is not working on a background file never waits.

        :return: False when the worker was stopped meanwhile (the analysis should end), True otherwise
        """
        # only the background files are held, and only while the callback says so
        if not getattr(self._local, "background", False) or self._hold_background is None:
            return not self._stopped.is_set()
        while self._hold_background() and not self._stopped.is_set():
            self._stopped.wait(HOLD_POLL_SECONDS)
        return not self._stopped.is_set()

    def progress(self) -> tuple[int, int]:
        """
        Tell how far the background analysis is.

        :return: ``(finished, total)`` of the current batch, or ``(0, 0)`` when the worker is idle
        """
        # the counters restart at zero when the queue empties
        with self._lock:
            return self._finished, self._total

    def start(self) -> None:
        """
        Start the daemon thread that runs the queue, if it is not running.

        :return: nothing
        """
        # one thread only; it dies with the application
        if self._thread is None or not self._thread.is_alive():
            self._stopped.clear()
            self._thread = threading.Thread(target=self._loop, name="analysis", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """
        Ask the thread to stop and forget every file.

        :return: nothing
        """
        # wake the thread so it sees the request
        self._stopped.set()
        self._wake.set()
        with self._lock:
            self._heap.clear()
            self._pending.clear()
            self._done.clear()
            self._total = self._finished = 0

    def _pop(self) -> tuple[int, str] | None:
        """
        Take the most urgent path out of the heap.

        :return: its priority and the path, or None when the queue is empty or only held files remain
        """
        # skip the entries made stale by a later enqueue with a better priority; the heap is ordered, so when the best
        # entry is a background one and the background is held, nothing else is worth looking at
        held = self._hold_background is not None and self._hold_background()
        with self._lock:
            while self._heap:
                priority, _, path = self._heap[0]
                if self._pending.get(path) != priority:
                    heapq.heappop(self._heap)
                    continue
                if held and priority >= PRIORITY_BACKGROUND:
                    return None
                heapq.heappop(self._heap)
                del self._pending[path]
                return priority, path
        return None

    def _process(self, path: str) -> None:
        """
        Analyze a file when it changed since the last time.

        :param path: the file, relative to the working folder
        :return: nothing
        """
        # a file that is gone or unchanged needs nothing; the stamp is read before, so a change during the work
        # is seen the next time
        stamp = self._stamp(path)
        with self._lock:
            if stamp is None or self._done.get(path) == stamp:
                return
        self._analyze(path)
        with self._lock:
            self._done[path] = stamp

    def _loop(self) -> None:
        """
        Run the queue until stopped, and look for changed files while it is empty.

        :return: nothing
        """
        # work while there is work, then sleep until something is enqueued or it is time to rescan
        while not self._stopped.is_set():
            if self.run_pending(1):
                continue
            self._wake.clear()
            if self._rescan is not None:
                self._rescan()
            with self._lock:
                held = bool(self._pending)
            self._wake.wait(HOLD_POLL_SECONDS if held else self._rescan_seconds)
