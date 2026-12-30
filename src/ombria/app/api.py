"""The Python side of the desktop app: everything the window can ask for, with no GUI code, so it can be tested.

``AppApi`` is handed to the window as its ``js_api``. The window calls its public methods from JavaScript, so every
public method returns plain JSON data and never raises: a failure comes back as ``{"error": "..."}``. The state is
kept in private attributes, because the window exposes only the public ones.
"""

import base64
import functools
import hashlib
import itertools
import logging
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from presidio_analyzer import AnalyzerEngine

from ombria.agent.catalog import CatalogError, cached_context, key_policy, provider_models, usable_models
from ombria.agent.gateway import SUMMARY_HEADER
from ombria.agent.providers import (
    BUILTIN_PROVIDERS,
    ENV_PROVIDER_ID,
    LOCAL_KEY,
    PRESETS,
    Provider,
    ProviderError,
    check_connection,
    find_provider,
    load_provider_key,
    privacy_kind,
    provider_key_source,
)
from ombria.agent.scripts import (
    NOT_REMEMBERED,
    PROGRAMS,
    ToolScriptError,
    add_tool,
    allow_command,
    describe_user_tools,
    forget_commands,
    is_allowed,
    load_user_tools,
    remove_tool,
    tool_description,
    tools_config_path,
)
from ombria.agent.settings import (
    EFFORTS,
    SETTINGS_PATH,
    SORTS,
    Settings,
    SettingsError,
    load_settings,
    save_settings,
    validate,
)
from ombria.app.chats import CHATS_DIR, ChatStore, project_folder
from ombria.app.checkpoints import Checkpoints
from ombria.app.column_widths import load_column_widths, save_column_widths
from ombria.app.preferences import PREFERENCES_PATH, load_preferences, save_preference
from ombria.app.recent import RECENT_PATH, load_recent, remember_folder
from ombria.app.runner import DEBUG_COMMANDS, run_command
from ombria.app.terminal import Terminal
from ombria.core.config import (
    CONFIG_DIR,
    KEYS_DIR,
    key_path,
    migrate_legacy_key,
    move_to_trash,
    remove_api_key,
    save_api_key,
)
from ombria.core.execution import check_workdir
from ombria.core.formats import (
    EDITABLE_WORKBOOK_SUFFIX,
    TABLE_SUFFIXES,
    WORKBOOK_SUFFIXES,
    PreviewError,
    TableError,
    apply_edit,
    preview_kind,
    read_sheets,
    render_preview,
    why_read_only,
    workbook_bytes,
)
from ombria.core.masking import (
    DEFAULT_BASE_DIR,
    PRIORITY_CHANGED,
    PRIORITY_VISIBLE,
    AnalysisWorker,
    FindingsCache,
    FindingsStore,
    Masker,
    SessionStore,
    analysis_version,
    build_analyzer,
    missing_detectors_message,
    split_paragraphs,
)
from ombria.core.policy import (
    LABEL_LEVELS,
    LEVEL_MEANINGS,
    LEVEL_NAMES,
    NOISY_NAMES,
    PROJECT_CONFIG_NAME,
    SOURCE_DEFAULT_GLOB,
    Level,
    Rules,
    RulesError,
    classify_tree,
    folder_rule_level,
    load_rules,
    moved_rules,
    rename_path_levels,
    resolve_in_root,
    set_path_level,
)
from ombria.engine import (
    BINARY_SUFFIXES,
    PRIVACY_PREFERENCES,
    Confirm,
    Gateway,
    ShowLocal,
    ToolBox,
    ToolError,
    TurnCancelled,
    assemble_gateway,
    build_client,
    describe_error,
    format_request,
    summary_parts,
)
from ombria.execution.git import Git

CONFIRM_TIMEOUT_SECONDS = 300.0
# the flow view keeps the latest steps only
MAX_FLOW_STEPS = 500

# the group of the user's own tools with internet
TOOL_GROUP = "your tools"

PERMISSION_MODES = {
    "ask": frozenset(),
    "edits": frozenset({"file changes"}),
    "auto": frozenset({"file changes", "deletions", "code", "git actions"}),
    "readonly": frozenset(),
}

AUTO_GROUPS = {
    "run": "code",
    "create": "file changes",
    "overwrite": "file changes",
    "edit": "file changes",
    "move": "file changes",
    "copy": "file changes",
    # apart from the other changes: allowing edits does not allow deleting
    "trash": "deletions",
    "git": "git actions",
    # in no mode: these leave the sandbox, so each command is asked until the user stops the question for it
    "tool": TOOL_GROUP,
}
# what is kept with a chat to draw it again; the results of scripts too, cut to a size that keeps the file small
TRANSCRIPT_TYPES = ("assistant", "tool", "tool_end", "error", "stopped", "compacted", "local", "images")
MAX_SAVED_RESULT_CHARS = 20_000

# the events that mean a turn left nothing in the conversation
FAILED_TURN_EVENTS = ("error", "stopped")
MAX_EDITABLE_BYTES = 2_000_000

# the table view shows the first rows of a table, and reads no table bigger than this
MAX_TABLE_VIEW_ROWS = 1000
MAX_TABLE_VIEW_BYTES = 20_000_000

# limits of the search, so a huge project cannot freeze the window
MAX_SEARCH_BYTES = 1_000_000
MAX_SEARCH_RESULTS = 400
MAX_MATCHES_PER_FILE = 20
MAX_ANALYZED_BYTES = 1_000_000

# the background analysis of the whole project skips bigger files (they are masked when the chat reads them) and
# starts with the files that tell the model how the project works
MAX_BACKGROUND_BYTES = 200_000
# a pass over fewer files than this is too short to be worth a bar in the status line
MIN_FILES_WITH_PROGRESS = 5

# how long an interrupted program has to reach the prompt of the debugger before it is told to quit
STOP_PAUSE_SECONDS = 0.3
# how long a stopped program has to end, so that a restart finds the shell free
STOP_WAIT_SECONDS = 2.0
FIRST_ANALYZED_NAMES = ("AGENTS.md", "README.md")
MAX_SUMMARY_CHARS = 120
MAX_TREE_ENTRIES = 5000
NEVER_SENT_TEXT = "Never sent.\nThe model does not see this file or its content."

# the argument that best describes each tool call in the list of runs
SUMMARY_KEYS = {
    "ls": "path",
    "read": "path",
    "grep": "pattern",
    "write": "path",
    "edit": "path",
    "move": "source",
    "copy": "source",
    "bash": "command",
    "python": "script",
}
SANDBOXED_TOOLS = ("bash", "python")


def _guarded(method: Callable[..., Any]) -> Callable[..., Any]:
    """
    Make an API method return ``{"error": message}`` instead of raising, because the window cannot catch exceptions.

    :param method: a method of ``AppApi``
    :return: the wrapped method
    """

    # run the method and turn the expected failures into a message for the window
    @functools.wraps(method)
    def wrapper(self: "AppApi", *args: Any, **kwargs: Any) -> Any:
        try:
            return method(self, *args, **kwargs)
        except (RulesError, ValueError, CatalogError, PreviewError, ToolScriptError) as error:
            return {"error": str(error)}
        except OSError as error:
            return {"error": error.strerror or type(error).__name__}

    return wrapper


# The local page of the window and the start screen.
STATIC_DIR = Path(__file__).parent / "static"


def _as_text(data: bytes) -> str | None:
    """
    Read bytes as text.

    :param data: the content of a file
    :return: the text, or None when it is not UTF-8 text
    """
    # a zero byte is valid UTF-8, but no text file has one
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def window_title(root: Path) -> str:
    """
    Name the window after its folder.

    :param root: the working folder
    :return: the title
    """
    # the same title when the app starts and when the window opens another folder
    return f"Ombria - {root.resolve().name}"


# Logger of the app: events and durations only, never a text of the user or of a file.
log = logging.getLogger(__name__)


@dataclass
class PendingConfirmation:
    """
    A change or command that waits for the user, while the agent thread is blocked.

    :ivar event: set when the user answers
    :ivar allow: the answer, False until the user allows
    :ivar remember: true if the user allowed this kind of action for the rest of the session
    """

    event: threading.Event = field(default_factory=threading.Event)
    allow: bool = False
    remember: bool = False


class ObservedToolBox(ToolBox):
    """
    The tools of the model, reporting every call to an observer so that the window can list the runs.

    :ivar observer: has ``started(name, arguments) -> int`` and ``finished(run_id, name, arguments, output)``
    """

    def __init__(
        self,
        root: Path,
        rules: Rules,
        confirm: Confirm,
        show_local: ShowLocal,
        observer: "RunObserver",
        checkpoints: Checkpoints | None = None,
    ) -> None:
        """
        Create the tools.

        :param root: the working directory
        :param rules: the rules of the session
        :param confirm: asked before every change or command
        :param show_local: where the full output of a command goes for the user
        :param observer: told about every call
        :param checkpoints: keeps a copy of every file before the model changes it, or None to keep none
        :return: nothing
        """
        # build the ordinary tools, then remember who to tell
        super().__init__(root, rules, confirm, show_local)
        self.observer = observer
        self.checkpoints = checkpoints
        self.before_change = checkpoints.save if checkpoints is not None else None
        self.keep_copies = checkpoints.record if checkpoints is not None else None
        self.keep_moves = checkpoints.record_moves if checkpoints is not None else None

    def execute(self, name: str, arguments: dict[str, Any]) -> str:
        """
        Run a tool like ``ToolBox.execute``, telling the observer when it starts and when it ends.

        :param name: the name of the tool
        :param arguments: the arguments, already unmasked
        :return: the output of the tool, or an error message
        """
        # report the start, run the tool, report the end
        started = time.monotonic()
        log.info("tool %s started", name)
        run_id = self.observer.started(name, arguments)
        self.last_change = None
        output = super().execute(name, arguments)

        # a copy is kept only for a change that really happened
        change = self.last_change
        if change is not None and self.checkpoints is not None:
            if output.startswith("error:"):
                self.checkpoints.discard(change)
                change = None
            else:
                self.checkpoints.seal(change)
        self.observer.finished(run_id, name, arguments, output, change)
        log.info("tool %s finished in %.1f s, %d characters", name, time.monotonic() - started, len(output))
        return output


def _for_saving(event: dict[str, Any]) -> dict[str, Any]:
    """
    Prepare an event to be kept with the saved chat: the result of a script is cut to ``MAX_SAVED_RESULT_CHARS``.

    :param event: the event, as the window receives it
    :return: the event itself, or a copy with a shorter text
    """
    # only the results of scripts can be long; the window still gets the whole text
    text = event.get("text")
    if event.get("type") != "local" or not isinstance(text, str) or len(text) <= MAX_SAVED_RESULT_CHARS:
        return event
    note = f"\n… only the first {MAX_SAVED_RESULT_CHARS} characters are kept with the chat"
    return {**event, "text": text[:MAX_SAVED_RESULT_CHARS] + note}


class RunObserver:
    """
    Keep the list of the runs of the agent and the events for the window. Only masked text is stored.

    :ivar events: events waiting for the window, drained by ``drain``
    :ivar runs: the runs of the agent, oldest first
    """

    def __init__(self, mask: Callable[[str], str], rules: Callable[[], Rules]) -> None:
        """
        Create the observer.

        :param mask: masks a text with the masker of the session
        :param rules: returns the rules in force, to describe what each read returned
        :return: nothing
        """
        # keep the helpers and start with nothing
        self._mask = mask
        self._rules = rules
        self._counter = itertools.count(1)
        self._lock = threading.Lock()
        self.events: queue.Queue[dict[str, Any]] = queue.Queue()
        self.runs: list[dict[str, Any]] = []
        self.transcript: list[dict[str, Any]] = []

    def emit(self, event: dict[str, Any]) -> None:
        """
        Queue an event for the window.

        :param event: a JSON event with a ``type``
        :return: nothing
        """
        # the window drains the queue by polling; what it draws is kept to draw the chat again
        self.events.put(event)
        if event.get("type") in TRANSCRIPT_TYPES:
            self.transcript.append(_for_saving(event))

    def drain(self) -> list[dict[str, Any]]:
        """
        Take every queued event.

        :return: the events, oldest first
        """
        # empty the queue without blocking
        found = []
        while True:
            try:
                found.append(self.events.get_nowait())
            except queue.Empty:
                return found

    def started(self, name: str, arguments: dict[str, Any]) -> int:
        """
        Record that a tool call started.

        :param name: the name of the tool
        :param arguments: the arguments in clear text
        :return: the number of the run
        """
        # describe the call with its main argument, masked, because the list is also what the model was told
        raw = str(arguments.get(SUMMARY_KEYS.get(name, ""), ""))
        # a tool of the user is told apart by its command line, such as "add --day ..."
        if not raw and isinstance(arguments.get("args"), list):
            raw = " ".join(str(item) for item in arguments["args"])
        # several files at once are told by their old paths
        for key in ("moves", "paths"):
            if not raw and isinstance(arguments.get(key), list):
                raw = " ".join(
                    str(item.get("source", "") if isinstance(item, dict) else item) for item in arguments[key]
                )
        first_line = (raw.strip().splitlines() or [""])[0]
        summary = self._mask(first_line)[:MAX_SUMMARY_CHARS]
        run = {"id": next(self._counter), "kind": name, "cmd": summary, "status": "running", "note": ""}

        # keep it and tell the window
        with self._lock:
            self.runs.append(run)
        self.emit({"type": "tool", **run})
        return run["id"]

    def finished(
        self, run_id: int, name: str, arguments: dict[str, Any], output: str, change: int | None = None
    ) -> None:
        """
        Record that a tool call ended.

        :param run_id: the number given by ``started``
        :param name: the name of the tool
        :param arguments: the arguments in clear text
        :param output: what the tool returned to the model
        :param change: the number of the saved copy when the call changed a file, so the window can offer to undo
        :return: nothing
        """
        # classify the end of the call
        denied = output.startswith("error: user denied")
        status = "denied" if denied else "error" if output.startswith("error:") else "done"
        update = {"status": status, "note": self._note(name, arguments, status)}

        # store it and tell the window
        with self._lock:
            for run in self.runs:
                if run["id"] == run_id:
                    run.update(update)
        self.emit({"type": "tool_end", "id": run_id, **update, **({"change": change} if change else {})})

    def annotate(self, note: str) -> None:
        """
        Put a note on the run that is in progress, for example that it waits for the user.

        :param note: the text to show
        :return: nothing
        """
        # the call that waits is the latest one that is still running
        with self._lock:
            running = [run for run in self.runs if run["status"] == "running"]
            if running:
                running[-1]["note"] = note
                self.emit({"type": "tool_end", "id": running[-1]["id"], "status": "running", "note": note})

    def snapshot(self) -> list[dict[str, Any]]:
        """
        Copy the list of runs.

        :return: the runs, oldest first
        """
        # copy under the lock so the caller never sees a half updated run
        with self._lock:
            return [dict(run) for run in self.runs]

    def _note(self, name: str, arguments: dict[str, Any], status: str) -> str:
        """
        Say what the model got back from a tool call, without any value.

        :param name: the name of the tool
        :param arguments: the arguments in clear text
        :param status: ``done``, ``denied`` or ``error``
        :return: a short description
        """
        # a call that did not go through says so
        if status != "done":
            return {"denied": "denied by you", "error": "failed"}[status]

        # code runs in the sandbox; with structure-only files its output is only for the user
        rules = self._rules()
        if name in SANDBOXED_TOOLS:
            return "sandbox, no network, output only for you if there are structure-only files"

        # a read depends on the level of the file
        if name == "read":
            level = rules.classify_path(str(arguments.get("path", ""))).level
            if level == Level.STRUCTURE:
                return "structure only"
            return "secrets masked" if level == Level.CLEAR else "masked text"
        return "allowed by you" if name in ("write", "edit") else "names masked"


# where the findings of the masking are kept when the user turns that on, one folder per project
FINDINGS_DIR = CONFIG_DIR / "findings"


class _NoKeyClient:
    """Stand in for the model client after the key was removed: every call fails with the reason."""

    def __init__(self, error: Exception) -> None:
        """
        Keep the reason there is no key.

        :param error: the error of the key loader, whose message tells the user what to do
        """
        # the same shape as the client, chat.completions.create, so the gateway needs no special case
        self.error = error
        self.chat = self
        self.completions = self

    def create(self, **_: Any) -> None:
        """
        Refuse the call.

        :raises Exception: the error of the key loader
        """
        # raise a copy, so the traceback of one turn is not kept for the next
        raise type(self.error)(str(self.error))


class AppApi:
    """
    What the window can do: browse and edit files, set levels, see the model's view, chat, and use a local terminal.

    All the state is private, because the window exposes only the public attributes of its ``js_api``.
    """

    def __init__(
        self,
        workdir: Path,
        model: str | None = None,
        client_factory: Callable[[], Any] | None = None,
        analyzer: AnalyzerEngine | None = None,
        base_dir: Path | None = DEFAULT_BASE_DIR,
        confirm_timeout: float = CONFIRM_TIMEOUT_SECONDS,
        background: bool = True,
        settings_path: Path = SETTINGS_PATH,
        chats_dir: Path | None = CHATS_DIR,
        findings_dir: Path = FINDINGS_DIR,
        recent_path: Path = RECENT_PATH,
        preferences_path: Path = PREFERENCES_PATH,
        keys_dir: Path = KEYS_DIR,
    ) -> None:
        """
        Create the API for a working folder. Nothing slow happens here: the analyzer and the client come later.

        :param workdir: the working folder; every path the window gives is confined to it
        :param model: the model name for this window, or None for the saved settings
        :param client_factory: creates the model client when the first message is sent, or None for the active
            provider of the settings
        :param analyzer: the Presidio analyzer, or None to build it when first needed
        :param base_dir: where the session mapping is saved, or None to keep it in memory
        :param confirm_timeout: seconds to wait for the user to allow a change before denying it
        :param background: False to keep the background analysis from starting, for the tests, which run it by hand
        :param settings_path: where the model settings are saved
        :param chats_dir: where the saved chats are, or None to keep none
        :param findings_dir: where the findings of the masking are kept when the user turns that on
        :param recent_path: where the recent folders are kept
        :param keys_dir: where the window saves the key of each provider
        :return: nothing
        :raises RulesError: if a configuration file is not valid
        :raises SettingsError: if the settings file is not valid, or names a provider that does not exist
        """
        # keep the settings; the folder is resolved once so every later check compares real paths
        self._root = workdir.resolve()
        self._git = Git(self._root)
        self._settings_path = settings_path
        self._recent_path = recent_path
        self._keys_dir = keys_dir
        if keys_dir == KEYS_DIR:
            migrate_legacy_key()
        self._settings = load_settings(settings_path)
        if model:
            self._settings = Settings(**{**asdict(self._settings), "model": model})
        self._model = self._settings.model
        self._provider = self._settings.active_provider()
        self._client_factory = client_factory or (
            lambda: build_client(self._provider, load_provider_key(self._provider, self._keys_dir))
        )
        self._analyzer = analyzer
        self._base_dir = base_dir
        self._confirm_timeout = confirm_timeout

        # resolve the rules and start with no conversation
        self._rules = load_rules(self._root)
        self._gateway: Gateway | None = None
        self._busy = False
        # set by Stop, also before the gateway exists (the first message waits for the models meanwhile)
        self._stop_requested = False
        self._lock = threading.RLock()
        self._pending: dict[str, PendingConfirmation] = {}
        self._pending_ids = itertools.count(1)
        self._auto_allow: set[str] = set()
        self._read_only = False
        self._detector_warning = ""
        self._loading_models = False
        self._flow: list[dict[str, Any]] = []
        self._flow_dropped = 0
        self._flow_generation = 0
        self._flow_window: Any = None
        self._checkpoints = Checkpoints(self._root.resolve())
        self._observer = RunObserver(self._mask_for_display, lambda: self._rules)
        self._preview: tuple[ToolBox, Masker] | None = None
        # the terminals of the window, by id; the default one is created on first use
        self._terminals: dict[str, Terminal] = {}
        self._window: Any = None
        # True once the folder is closed and the window shows the start screen
        self._closed = False

        # saved conversations: the current one has an id once its first message is sent
        self._chats = ChatStore(project_folder(self._root, chats_dir)) if chats_dir else None
        self._findings_dir = findings_dir
        self._chat_id: str | None = None
        self._resume: list[dict[str, Any]] | None = None

        # the findings of the analyzer are remembered by paragraph and filled in the background, the project's files
        # one after the other; while a chat turn runs, the files nobody asked for wait
        self._background = background
        self._analyzer_lock = threading.Lock()
        self._cache = FindingsCache()
        self._rules_version = 0
        self._worker_tools: ToolBox | None = None
        self._worker = AnalysisWorker(
            self._analyze_file, self._stamp, self._schedule_all, hold_background=lambda: self._busy
        )

        # the options are kept, so the same window can open another folder with them
        self._options: dict[str, Any] = {
            "model": model,
            "client_factory": client_factory,
            "base_dir": base_dir,
            "confirm_timeout": confirm_timeout,
            "background": background,
            "settings_path": settings_path,
            "chats_dir": chats_dir,
            "findings_dir": findings_dir,
            "recent_path": recent_path,
            "preferences_path": preferences_path,
            "keys_dir": keys_dir,
        }

        # an analyzer given ready (another folder opened in this window) comes with its warning and the kept findings
        if self._analyzer is not None:
            self._detector_warning = missing_detectors_message(self._analyzer)
            self._use_findings_store()

    # ------------------------------------------------------------------ project

    @_guarded
    def init(self) -> dict[str, Any]:
        """
        Describe the project for the first screen.

        :return: the folder name, the ``model``, its reasoning ``effort`` (None for the model default) and the
            ``efforts`` the provider accepts; it also starts the background analysis
        """
        # the worker finds the files of the project by itself, in its own thread, and analyzes them in the background
        if self._background:
            self._worker.start()

        # the window needs only these facts to draw itself
        return {
            "project": self._root.name,
            "model": self._model,
            "effort": self._settings.effort,
            "efforts": list(PRESETS[self._provider.preset].efforts),
        }

    @_guarded
    def levels(self) -> list[dict[str, Any]]:
        """
        Describe the four data levels, so the window shows the same names and meanings everywhere.

        :return: one item per level, with its ``level`` number, ``name`` and ``meaning``
        """
        # the names and meanings live in the rules, the window only displays them
        return [{"level": int(level), "name": LEVEL_NAMES[level], "meaning": LEVEL_MEANINGS[level]} for level in Level]

    @_guarded
    def tree(self) -> dict[str, Any]:
        """
        Classify the working folder and return it as a tree. No file content is read.

        Noisy folders such as ``.venv`` are left out, folders come before files and each group is sorted by name
        ignoring case. What is inside a level 1 folder is listed too: a level limits the model, not the user. A folder
        has no level, because its files can differ: it only says whether the user wrote a rule on it. At most
        ``MAX_TREE_ENTRIES`` entries are returned, the ones nearest to the root first.

        :return: the root, with nested ``children`` and ``more`` (entries not returned); each file has ``name``,
            ``path``, ``is_dir``, ``level``, ``source``, ``rule`` and ``locked`` (a default secret file, whose level
            cannot change), and a script also ``tool`` (``no``, ``sandbox`` or ``internet``); each folder has ``name``,
            ``path``, ``is_dir``, ``locked``, ``has_rule`` and ``rule_level`` (the level of the rule written for the
            folder, or None)
        """
        # classify everything below the root, parents before children, and cut what is too much
        root: dict[str, Any] = {"name": self._root.name, "path": "", "is_dir": True, "children": [], "more": 0}
        nodes: dict[str, dict[str, Any]] = {"": root}
        entries = classify_tree(self._rules, self._root, skip=NOISY_NAMES, enter_hidden=True)
        entries.sort(key=lambda entry: entry["path"].count("/"))
        root["more"] = max(0, len(entries) - MAX_TREE_ENTRIES)

        # attach each entry to its parent folder
        user_tools = load_user_tools(self._root)
        for entry in entries[:MAX_TREE_ENTRIES]:
            locked = entry["source"] == SOURCE_DEFAULT_GLOB
            node = {
                "path": entry["path"],
                "name": Path(entry["path"]).name,
                "is_dir": entry["is_dir"],
                "locked": locked,
            }
            if entry["is_dir"]:
                rule_level = folder_rule_level(self._rules, entry["path"])
                node.update(
                    children=[],
                    has_rule=rule_level is not None,
                    rule_level=None if rule_level is None else int(rule_level),
                )
            else:
                node.update(level=entry["level"], source=entry["source"], rule=entry["rule"])
                if Path(entry["path"]).suffix.lower() in PROGRAMS:
                    tool = user_tools.get(entry["path"])
                    node["tool"] = "no" if tool is None else "internet" if tool["internet"] else "sandbox"
            nodes[entry["path"]] = node
            parent_path = Path(entry["path"]).parent.as_posix()
            nodes.get("" if parent_path == "." else parent_path, root)["children"].append(node)

        # folders first, then files, each sorted by name ignoring case
        for node in nodes.values():
            if node["is_dir"]:
                node["children"].sort(key=lambda child: (not child["is_dir"], child["name"].casefold()))
        return root

    @_guarded
    def set_level(self, path: str | list[str], level: int | str) -> dict[str, Any]:
        """
        Assign a level to files or folders in the project file, or ``auto`` to remove the assignment.

        :param path: the file or folder, or a list of them, relative to the working folder
        :param level: 1, 2, 3, 4 or ``auto``
        :return: the ``rule``, the glob written, or the list of them
        """
        # write the rule, then use it from now on, also in the running conversation
        glob = set_path_level(self._root, path, level)
        self._apply_rules(load_rules(self._root))
        return {"rule": glob}

    @_guarded
    def set_tool(self, path: str, mode: str) -> dict[str, Any]:
        """
        Make a script a tool of the model, or an ordinary file again. Only the user calls this.

        :param path: the script, relative to the working folder
        :param mode: ``no``, ``sandbox`` or ``internet``, which also protects its folder from the model
        :return: ``protected``, the globs that were added to the project file
        :raises ValueError: if the mode is unknown
        """
        # the open conversation gets the new list at once, and the rules when the folder became protected
        if mode not in {"no", "sandbox", "internet"}:
            raise ValueError(f"unknown mode: {mode}")
        added: list[str] = []
        if mode == "no":
            remove_tool(self._root, path)
        else:
            added = add_tool(self._root, path, mode == "internet")
            if added:
                self._apply_rules(load_rules(self._root))
        with self._lock:
            if self._gateway is not None and self._gateway.tools is not None:
                self._gateway.tools.offer_user_tools()
        return {"protected": added}

    @_guarded
    def user_tools(self) -> dict[str, Any]:
        """
        List the scripts of the project the user made tools, for the settings.

        :return: ``tools``, as in :func:`ombria.agent.scripts.describe_user_tools` with the ``name`` the model uses and
            ``about``, what the script says of itself; and the ``path`` of the file that keeps the list
        """
        # the names come from the same code that offers them, so the window shows the ones the model gets
        box = ToolBox(self._root, self._rules, lambda *_: False)
        box.offer_user_tools()
        names = {path: name for name, path in box.user_tools.items()}
        rows = [
            {**row, "name": names.get(row["path"], ""), "about": tool_description(self._root / row["path"])}
            for row in describe_user_tools(self._root)
        ]
        return {"tools": rows, "path": str(tools_config_path())}

    @_guarded
    def ask_tool_again(self, path: str) -> dict[str, Any]:
        """
        Ask again before every command of a tool, also those the user stopped the question for.

        :param path: the script, relative to the working folder
        :return: the same as :meth:`user_tools`
        """
        # the list is read again at each call of the model, so this counts at once
        forget_commands(self._root, path)
        return self.user_tools()

    @_guarded
    def export_picture(self, name: str, data: str, open_it: bool = False) -> dict[str, Any]:
        """
        Open a picture of a chart in the viewer of the computer, or save it where the user chooses.

        Only PNG is accepted: the window draws an SVG into one first, because an SVG written by the code of the model
        could run a script, with the network, when a browser opens it. A picture saved inside the project holds values
        of the data, so it is hidden from the model (level 1).

        :param name: the name of the picture, which only suggests the file name
        :param data: the PNG as a ``data:`` URL
        :param open_it: true to open a temporary copy, false to ask where to save
        :return: ``{"ok": true}``, with ``path`` after a save and ``hidden`` when it is inside the project
        :raises ValueError: if the data is not a PNG
        """
        # the bytes must really be a PNG
        prefix = "data:image/png;base64,"
        content = base64.b64decode(data[len(prefix) :]) if data.startswith(prefix) else b""
        if not content.startswith(b"\x89PNG"):
            raise ValueError("only PNG pictures can be saved")
        filename = f"{Path(name).stem or 'chart'}.png"

        # a copy in a private temporary folder, opened by the viewer of the system
        if open_it:
            copy = Path(tempfile.mkdtemp(prefix="ombria-chart-")) / filename
            copy.write_bytes(content)
            subprocess.run(["/usr/bin/open", str(copy)], check=False)
            return {"ok": True}

        # the user chooses the place
        if self._window is None:
            raise ValueError("there is no window to choose a place from")
        import webview

        chosen = self._window.create_file_dialog(
            webview.FileDialog.SAVE, directory=str(Path.home() / "Downloads"), save_filename=filename
        )
        if not chosen:
            return {"ok": True}
        target = Path(chosen if isinstance(chosen, str) else chosen[0]).resolve()

        # inside the project the rule comes before the content, so the model never finds it readable
        hidden = target.is_relative_to(self._root.resolve())
        if hidden:
            target.touch()
            set_path_level(self._root, target.relative_to(self._root.resolve()).as_posix(), 1)
            self._apply_rules(load_rules(self._root))
        target.write_bytes(content)
        return {"ok": True, "path": str(target), "hidden": hidden}

    # ------------------------------------------------------------------ search and protection rules

    @_guarded
    def search(self, query: str, case: bool = False, regex: bool = False) -> dict[str, Any]:
        """
        Search the text files of the project for the user, whatever their level: the results stay in the window.

        :param query: the text, or a regular expression
        :param case: true to match the case
        :param regex: true to read the query as a regular expression
        :return: ``files`` (path, level, matching lines and whether the name matched), ``total`` and ``truncated``
        :raises ValueError: if the query is empty or the expression is not valid
        """
        # an empty query would match everything
        if not query.strip():
            raise ValueError("write something to search")
        try:
            pattern = re.compile(query if regex else re.escape(query), 0 if case else re.IGNORECASE)
        except re.error as error:
            raise ValueError(f"not a valid expression: {error}") from error

        # walk the project like the tree does, without the noise folders
        found: list[dict[str, Any]] = []
        total = 0
        truncated = False
        for path in sorted(self._root.rglob("*")):
            relative = path.relative_to(self._root)
            if any(part in NOISY_NAMES for part in relative.parts) or not path.is_file():
                continue
            name = relative.as_posix()
            level = self._rules.classify_path(name).level
            matches = [] if path.suffix.lower() in BINARY_SUFFIXES else self._search_file(path, pattern)
            by_name = bool(pattern.search(path.name))
            if not matches and not by_name:
                continue
            total += len(matches) or 1
            found.append(
                {"path": name, "level": int(level), "matches": matches[:MAX_MATCHES_PER_FILE], "name": by_name}
            )
            if total >= MAX_SEARCH_RESULTS:
                truncated = True
                break
        return {"files": found, "total": total, "truncated": truncated}

    @staticmethod
    def _search_file(path: Path, pattern: re.Pattern[str]) -> list[dict[str, Any]]:
        """
        Find the matching lines of one file, ignoring files that are large or not text.

        :param path: the file
        :param pattern: the compiled search
        :return: ``line`` and ``text`` of each matching line
        """
        # a file that is too large, unreadable or binary has no matches
        try:
            if path.stat().st_size > MAX_SEARCH_BYTES:
                return []
            raw = path.read_bytes()
        except OSError:
            return []
        if b"\0" in raw[:4096]:
            return []
        lines = raw.decode("utf-8", errors="replace").splitlines()
        return [
            {"line": number, "text": line.strip()[:200]}
            for number, line in enumerate(lines, start=1)
            if pattern.search(line)
        ]

    # ------------------------------------------------------------------ git

    @_guarded
    def git_status(self) -> dict[str, Any]:
        """
        Describe the repository of the project for the status bar and the source control panel.

        :return: the status of :meth:`ombria.execution.git.Git.status`, with each file's ``level`` and ``locked``
        """
        # the level of each file is added, so the panel can lock credentials and ask before staging a hidden file
        status = self._git.status()
        for key in ("staged", "changes"):
            for item in status.get(key, []):
                classification = self._rules.classify_path(item["path"])
                item["level"] = int(classification.level)
                item["locked"] = classification.source == SOURCE_DEFAULT_GLOB
        return status

    @_guarded
    def git_trust(self) -> dict[str, Any]:
        """
        Let git run the programs that this repository names in its own settings and hooks, as they are now.

        :return: the new status
        """
        # the window listed them to the user before this call
        self._git.trust()
        if self._gateway is not None and self._gateway.tools is not None:
            self._gateway.tools.offer_git()
        return self.git_status()

    @_guarded
    def git_stage(self, paths: list[str] | None = None, confirmed: bool = False) -> dict[str, Any]:
        """
        Stage files, or every changed file when no path is given.

        A commit can leave this computer with a push, so a credentials file is never staged, and a file the user hid is
        staged only by name and after a confirmation.

        :param paths: the files, or None for all, which leaves every level 1 file out
        :param confirmed: whether the user confirmed the level 1 files among ``paths``
        :return: the new status
        :raises ValueError: if a given file holds credentials, or is level 1 and not confirmed
        """
        # secrets and credentials must not end up in a commit by one click
        status = self._git.status()
        wanted = paths if paths is not None else [item["path"] for item in status.get("changes", [])]
        allowed = []
        for path in wanted:
            resolve_in_root(self._root, path, must_exist=False)
            classification = self._rules.classify_path(path)
            if classification.level == Level.HIDDEN:
                if paths is None:
                    continue
                if classification.source == SOURCE_DEFAULT_GLOB:
                    raise ValueError(f"credentials files are never staged: {path}")
                if not confirmed:
                    raise ValueError(f"level 1 files are staged only after a confirmation: {path}")
            allowed.append(path)
        self._git.stage(allowed)
        return self.git_status()

    @_guarded
    def git_unstage(self, paths: list[str] | None = None) -> dict[str, Any]:
        """
        Unstage files, or everything when no path is given.

        :param paths: the files, or None for all
        :return: the new status
        """
        # the same path check as for staging
        wanted = paths if paths is not None else [item["path"] for item in self._git.status().get("staged", [])]
        for path in wanted:
            resolve_in_root(self._root, path, must_exist=False)
        self._git.unstage(wanted)
        return self.git_status()

    @_guarded
    def git_commit(self, message: str) -> dict[str, Any]:
        """
        Commit what is staged.

        :param message: the commit message
        :return: ``commit`` with the short hash, and the new status
        """
        # the message is the user's own text, written for git only
        commit = self._git.commit(message)
        return {"commit": commit, **self.git_status()}

    @_guarded
    def git_branches(self) -> dict[str, Any]:
        """
        List the local branches and the current one.

        :return: ``branches`` and ``current``
        """
        # the current branch comes from the status
        return {"branches": self._git.branches(), "current": self._git.status().get("branch", "")}

    @_guarded
    def git_checkout(self, name: str, create: bool = False) -> dict[str, Any]:
        """
        Switch branch, or create one.

        :param name: the branch
        :param create: true to create it
        :return: the new status
        """
        # files change on disk: the window reloads the tree and the open tabs
        self._git.checkout(name, create)
        if self._background:
            self._schedule_all()
        return self.git_status()

    @_guarded
    def git_diff(self, path: str, staged: bool = False, untracked: bool = False) -> dict[str, Any]:
        """
        Show the changes of a file for the user, whatever its level.

        :param path: the file
        :param staged: true for the staged changes
        :param untracked: true for a file that git does not track yet
        :return: ``path`` and ``text``
        """
        # the text goes to the window only; the git tool of the model has its own, filtered by level
        resolve_in_root(self._root, path, must_exist=False)
        return {"path": path, "text": self._git.diff(path, staged, untracked)}

    @_guarded
    def git_discard(self, path: str) -> dict[str, Any]:
        """
        Throw away the changes of a file: a tracked file returns to the last commit, a new file goes to the Trash.

        :param path: the file
        :return: the new status
        """
        # a new file has no commit to return to, so it is moved to the Trash like any deleted file
        file = resolve_in_root(self._root, path, must_exist=False)
        status = self._git.status()
        if any(item["path"] == path and item["state"] == "?" for item in status.get("changes", [])):
            self.delete_entry(path)
        else:
            self._git.discard(path)
        if file.is_file():
            self._worker.enqueue(path, PRIORITY_CHANGED)
        return self.git_status()

    @_guarded
    def git_sync(self, action: str) -> dict[str, Any]:
        """
        Talk to the remote on the user's request: ``fetch``, ``pull`` or ``push``.

        :param action: the action
        :return: the new status
        :raises ValueError: if the action is unknown or git fails
        """
        # only these three exist; the model has no way to reach them
        actions = {"fetch": self._git.fetch, "pull": self._git.pull, "push": self._git.push}
        if action not in actions:
            raise ValueError(f"unknown action: {action}")
        actions[action]()
        if action == "pull" and self._background:
            self._schedule_all()
        return self.git_status()

    @_guarded
    def git_merge(self, name: str) -> dict[str, Any]:
        """
        Merge a branch into the current one.

        :param name: the branch
        :return: the new status
        """
        # files change on disk
        self._git.merge(name)
        if self._background:
            self._schedule_all()
        return self.git_status()

    @_guarded
    def git_delete_branch(self, name: str) -> dict[str, Any]:
        """
        Delete a merged branch.

        :param name: the branch
        :return: the new status
        """
        # git refuses the current branch and unmerged work
        self._git.delete_branch(name)
        return self.git_status()

    @_guarded
    def git_init(self) -> dict[str, Any]:
        """
        Create a repository in the project folder.

        :return: the new status
        """
        # nothing is staged or committed
        self._git.init()
        return self.git_status()

    # ------------------------------------------------------------------ settings

    @_guarded
    def create_entry(self, path: str, is_dir: bool = False) -> dict[str, Any]:
        """
        Create an empty file or a folder.

        :param path: the new path, relative to the working folder
        :param is_dir: true to create a folder
        :return: ``{"path": ...}`` of the new entry
        :raises ValueError: if it exists already, or its parent is missing
        """
        # the target must stay inside the folder, and never replace something
        target = resolve_in_root(self._root, path, must_exist=False)
        if target == self._root or target.exists():
            raise ValueError(f"already exists: {path}")
        if not target.parent.is_dir():
            raise ValueError(f"the folder does not exist: {target.parent.relative_to(self._root).as_posix()}")
        if is_dir:
            target.mkdir()
        else:
            target.touch()
        relative = target.relative_to(self._root).as_posix()
        if not is_dir:
            self._worker.enqueue(relative, PRIORITY_CHANGED)
        return {"path": relative}

    @_guarded
    def rename_entry(self, path: str, new_name: str) -> dict[str, Any]:
        """
        Rename a file or a folder in place, keeping the level the user chose for a file.

        :param path: the entry, relative to the working folder
        :param new_name: the new name, without any folder
        :return: ``{"path": ...}`` of the renamed entry
        :raises ValueError: if the name is not a plain name or the target exists
        """
        # a plain name only: moving elsewhere is not part of renaming
        source = resolve_in_root(self._root, path)
        if source == self._root:
            raise ValueError("the project folder cannot be renamed")
        if not new_name or "/" in new_name or new_name in {".", ".."}:
            raise ValueError("a name cannot be empty or contain '/'")
        target = source.with_name(new_name)
        if target.exists():
            raise ValueError(f"already exists: {new_name}")

        # the levels set by hand follow the entry, and everything inside a folder, so nothing loses its protection
        old = source.relative_to(self._root).as_posix()
        source.rename(target)
        new = target.relative_to(self._root).as_posix()
        if rename_path_levels(self._root, old, new):
            self._apply_rules(load_rules(self._root))
        return {"path": new}

    @_guarded
    def move_entry(self, path: str, folder: str, confirmed: bool = False) -> dict[str, Any]:
        """
        Move a file or a folder into another folder of the project, keeping the levels chosen by hand.

        A level or a protection that comes from a parent folder does not follow. When the move would make a file more
        visible to the model, or end its protection, nothing is moved until the user confirms.

        :param path: the entry, relative to the working folder
        :param folder: the folder it goes into, relative to the working folder; empty for the project folder
        :param confirmed: true when the user accepted that files become more open
        :return: ``{"path": ...}`` of the moved entry, or ``{"opens": n}`` with how many entries would be more open
        :raises ValueError: if the entry cannot go there
        """
        # the entry itself, not what a link points to, and a folder that exists inside the project
        source = resolve_in_root(self._root, path)
        parent = resolve_in_root(self._root, folder or ".")
        if source == self._root:
            raise ValueError("the project folder cannot be moved")
        if (self._root / path).is_symlink():
            raise ValueError("links cannot be moved from here")
        if not parent.is_dir():
            raise ValueError(f"not a folder: {folder}")
        if parent.is_relative_to(source):
            raise ValueError("a folder cannot be moved into itself")
        target = parent / source.name
        if target.exists() or target.is_symlink():
            raise ValueError(f"already exists: {target.relative_to(self._root).as_posix()}")

        # count what the model would see more of at the new place, before anything moves
        old = source.relative_to(self._root).as_posix()
        new = target.relative_to(self._root).as_posix()
        if not confirmed:
            opened = self._opened_by_move(source, old, new)
            if opened:
                return {"opens": opened}

        # move it and let the levels set by hand follow
        source.rename(target)
        if rename_path_levels(self._root, old, new):
            self._apply_rules(load_rules(self._root))
        return {"path": new}

    def _opened_by_move(self, source: Path, old: str, new: str) -> int:
        """
        Count the entries that a move would make more open: a higher level, or no more protection.

        :param source: the entry to move
        :param old: its path, relative to the working folder
        :param new: the path it would get
        :return: how many of the entry and of what is inside it would be more open
        """
        # compare every path before and after, by name only
        after = moved_rules(self._rules, old, new)
        inside = [Path(folder) / name for folder, folders, names in os.walk(source) for name in folders + names]
        opened = 0
        for item in [source, *inside]:
            before = item.relative_to(self._root).as_posix()
            moved = new + before[len(old) :]
            more_visible = after.classify_path(moved).level > self._rules.classify_path(before).level
            unprotected = self._rules.is_protected(before) and not after.is_protected(moved)
            opened += more_visible or unprotected
        return opened

    @_guarded
    def delete_entry(self, path: str) -> dict[str, Any]:
        """
        Move a file or a folder to the Trash, so it can still be recovered.

        :param path: the entry, relative to the working folder
        :return: ``{"ok": true}``
        :raises ValueError: if it is the project folder
        """
        # moved, never removed: the Trash keeps it
        entry = resolve_in_root(self._root, path)
        if entry == self._root:
            raise ValueError("the project folder cannot be deleted")
        move_to_trash(entry)
        return {"ok": True}

    def report_page_error(self, message: str, where: str) -> dict[str, Any]:
        """
        Write an error of the window's page in the log, so a broken window can be diagnosed.

        :param message: the message of the error, cut by the page
        :param where: the file and line, or the stack
        :return: ``ok``
        """
        # the page sends only the message and where it happened: code of the page, never the content of a file
        log.warning("page error: %s | %s", str(message)[:500], str(where)[:2000].replace("\n", " <- "))
        return {"ok": True}

    @_guarded
    def settings(self) -> dict[str, Any]:
        """
        Describe the model settings, the providers and the choices the window can offer.

        :return: the ``settings``, the accepted ``efforts`` and ``sorts``, the ``providers`` with what each can do, the
            ``active`` provider and the ``privacy`` of the active provider
        """
        # the privacy preferences of OpenRouter are shown, never edited
        log.info("settings opened")
        return {
            "settings": asdict(self._settings),
            "efforts": list(EFFORTS),
            "sorts": list(SORTS),
            "providers": [self._describe_provider(provider) for provider in self._all_providers()],
            "active": self._provider.id,
            "privacy": {
                "kind": privacy_kind(self._provider),
                "zdr": PRIVACY_PREFERENCES["zdr"],
                "data_collection": PRIVACY_PREFERENCES["data_collection"],
            },
        }

    def _all_providers(self) -> list[Provider]:
        """
        List the providers the window offers: the built-in ones, those the user added, and the one of this run.

        :return: the providers, in that order
        """
        # a saved provider whose address is no longer allowed is left out, so the list always opens
        providers = list(BUILTIN_PROVIDERS)
        for profile in self._settings.providers:
            try:
                providers.append(find_provider(profile["id"], self._settings.providers))
            except ProviderError:
                continue
        if self._provider.id == ENV_PROVIDER_ID:
            providers.append(self._provider)
        return providers

    def _describe_provider(self, provider: Provider) -> dict[str, Any]:
        """
        Describe a provider for the window: what it is, where requests go and what it can do. Never its key.

        :param provider: the provider
        :return: its fields, its ``host``, its ``efforts``, whether it has ``routing`` and the OpenRouter ``catalog``,
            its ``privacy`` kind and whether the user ``confirmed`` it
        """
        # the behaviour of its preset decides which choices the window shows
        preset = PRESETS[provider.preset]
        return {
            "id": provider.id,
            "name": provider.name,
            "base_url": provider.base_url,
            "host": provider.host,
            "key_env": list(provider.key_env),
            "needs_key": provider.needs_key,
            "key_url": provider.key_url,
            "custom": provider.custom,
            "efforts": list(preset.efforts),
            "routing": preset.routing,
            "catalog": preset.routing,
            "privacy": privacy_kind(provider),
            "confirmed": provider.id in self._settings.privacy_confirmed,
        }

    def _find_provider(self, provider_id: str | None) -> Provider:
        """
        Find a provider the window names, or the active one.

        :param provider_id: its identifier, or None for the active provider
        :return: the provider
        :raises ProviderError: if there is no such provider
        """
        # the active provider may be the one of this run, which only the environment knows
        if not provider_id or provider_id == self._provider.id:
            return self._provider
        return find_provider(provider_id, self._settings.providers)

    @_guarded
    def api_key_status(self, provider_id: str | None = None) -> dict[str, Any]:
        """
        Tell whether a provider has a key and where it comes from. The key itself is never returned.

        :param provider_id: the provider, or None for the active one
        :return: ``set`` (true or false), ``source`` (``environment``, ``key file``, ``secrets`` or ``none``),
            ``needs_key`` and the ``provider`` name
        """
        # only the place of the key, so the window can say what it uses without ever holding the key
        provider = self._find_provider(provider_id)
        source = provider_key_source(provider, self._keys_dir)
        return {"set": source != "none", "source": source, "needs_key": provider.needs_key, "provider": provider.name}

    @_guarded
    def provider_account(self, provider_id: str | None = None) -> dict[str, Any]:
        """
        Read what the account of the key allows, where the provider tells it: today only OpenRouter, for zero data
        retention per provider group, training, the credit limit and the expiry.

        :param provider_id: the provider, or None for the active one
        :return: ``supported`` false for another provider; ``set`` false when there is no key; otherwise ``set`` true
            and the fields of ``key_policy``
        :raises CatalogError: if OpenRouter refuses the key or cannot be reached
        """
        # only OpenRouter describes the account of a key
        provider = self._find_provider(provider_id)
        if not PRESETS[provider.preset].routing:
            return {"supported": False}

        # no key, nothing to ask; a key that cannot be read is reported like a missing one
        try:
            api_key = load_provider_key(provider, self._keys_dir)
        except (FileNotFoundError, PermissionError):
            return {"supported": True, "set": False}
        log.info("provider account read")
        return {"supported": True, "set": True, **key_policy(api_key)}

    @_guarded
    def save_api_key(self, key: str, provider_id: str | None = None) -> dict[str, Any]:
        """
        Save the key of a provider the user typed, and use it from the next message on when the provider is active.

        The key goes to the key file of the provider, readable only by this user. It is never logged and never returned.

        :param key: the key
        :param provider_id: the provider, or None for the active one
        :return: the same as ``api_key_status``; the source can still be ``environment``, which wins over the file
        :raises ValueError: if the text does not look like a key, or the model is answering
        """
        # a turn in progress keeps the key it started with
        provider = self._find_provider(provider_id)
        with self._lock:
            if self._busy:
                raise ValueError("wait for the model to finish before changing the key")
            save_api_key(key, key_path(provider.id, self._keys_dir))
            log.info("api key saved for %s", provider.id)
            if provider.id == self._provider.id:
                self._renew_client()
        return self.api_key_status(provider.id)

    @_guarded
    def remove_api_key(self, provider_id: str | None = None) -> dict[str, Any]:
        """
        Delete the key the window saved for a provider. A key from the environment is not touched.

        :param provider_id: the provider, or None for the active one
        :return: the same as ``api_key_status``
        :raises ValueError: if the model is answering
        """
        # the same rule as for saving: not while a turn is running
        provider = self._find_provider(provider_id)
        with self._lock:
            if self._busy:
                raise ValueError("wait for the model to finish before changing the key")
            remove_api_key(key_path(provider.id, self._keys_dir))
            log.info("api key removed for %s", provider.id)
            if provider.id == self._provider.id:
                self._renew_client()
        return self.api_key_status(provider.id)

    @_guarded
    def add_provider(self, name: str, base_url: str) -> dict[str, Any]:
        """
        Add a provider by its OpenAI-compatible address and save it. The active provider does not change.

        :param name: the name the user gave it
        :param base_url: its address: https, or http on this computer
        :return: the ``provider``, described as in ``settings``
        :raises SettingsError: if the name is empty or the address is not allowed
        """
        # an identifier made from the name, unique among the providers
        stem = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "provider"
        taken = {provider.id for provider in self._all_providers()} | {ENV_PROVIDER_ID}
        identifier = (
            stem if stem not in taken else next(f"{stem}-{n}" for n in range(2, 100) if f"{stem}-{n}" not in taken)
        )

        # the saved settings with one more provider, checked like any other change
        profile = {"id": identifier, "name": name, "base_url": base_url}
        settings = validate({**asdict(self._settings), "providers": [*self._settings.providers, profile]})
        with self._lock:
            save_settings(settings, self._settings_path)
            self._settings = settings
        log.info("provider added: %s", identifier)
        return {"provider": self._describe_provider(find_provider(identifier, settings.providers))}

    @_guarded
    def remove_provider(self, provider_id: str) -> dict[str, Any]:
        """
        Remove a provider the user added, with its saved key, its model and its confirmation.

        :param provider_id: the provider
        :return: ``ok`` true
        :raises SettingsError: if it is a built-in provider or the active one
        """
        # only an added provider, and not while it is in use
        if provider_id not in {profile["id"] for profile in self._settings.providers}:
            raise SettingsError("only a provider you added can be removed")
        if provider_id == self._provider.id:
            raise SettingsError("choose another provider and save before removing this one")

        # forget everything about it, its key file included
        data = asdict(self._settings)
        data["providers"] = [profile for profile in data["providers"] if profile["id"] != provider_id]
        data["models"] = {key: value for key, value in data["models"].items() if key != provider_id}
        data["privacy_confirmed"] = [item for item in data["privacy_confirmed"] if item != provider_id]
        settings = validate(data)
        with self._lock:
            save_settings(settings, self._settings_path)
            self._settings = settings
            remove_api_key(key_path(provider_id, self._keys_dir))
        log.info("provider removed: %s", provider_id)
        return {"ok": True}

    def _renew_client(self) -> None:
        """
        Give the session in progress a client for the active provider with its key now saved, for the next message.

        :return: nothing
        """
        # a session that has not started builds its client from the key when the first message is sent
        if self._gateway is None:
            return

        # with no key left, the session keeps a client that refuses, so the removed key is never used again
        self._gateway.provider = self._provider
        try:
            self._gateway.client = self._client_factory()
        except (FileNotFoundError, PermissionError) as error:
            self._gateway.client = _NoKeyClient(error)

    @_guarded
    def models(self, refresh: bool = False, provider_id: str | None = None) -> dict[str, Any]:
        """
        List the models of a provider: for OpenRouter those that call tools and have a zero-retention provider, from
        the public catalog; for another provider the names its ``/models`` address gives.

        :param refresh: fetch the list again even when the last one is recent
        :param provider_id: the provider, or None for the active one
        :return: the ``models``, and ``catalog`` true when they come with prices and providers
        :raises CatalogError: if the list cannot be fetched; the window shows the message and offers a text field
        """
        # the OpenRouter catalog is public: no key and nothing of the project
        provider = self._find_provider(provider_id)
        if PRESETS[provider.preset].routing:
            return {"models": usable_models(refresh), "catalog": True}

        # another provider is asked at its own address, with its key when it needs one
        try:
            api_key = load_provider_key(provider, self._keys_dir)
        except (FileNotFoundError, PermissionError):
            raise CatalogError(f"add the key of {provider.name} first, or type the model name") from None
        key = None if api_key == LOCAL_KEY else api_key
        return {"models": provider_models(provider.name, provider.base_url, key, refresh), "catalog": False}

    @_guarded
    def context_limit(self) -> dict[str, Any]:
        """
        Tell how many tokens the model of the settings takes in one request, when the provider says it.

        Only OpenRouter publishes it for every model, in its catalog; the other providers give ``None``.

        :return: ``limit``, a number of tokens or None
        """
        # the public catalog of OpenRouter, which is also read for the model list
        if not PRESETS[self._provider.preset].routing:
            return {"limit": None}
        try:
            usable_models()
        except CatalogError:
            return {"limit": None}

        # a conversation that is already running starts to use the limit at once
        limit = cached_context(self._settings.model)
        if self._gateway is not None:
            self._gateway.context_limit = limit
        return {"limit": limit}

    @_guarded
    def test_connection(self, provider_id: str | None = None, model: str = "") -> dict[str, Any]:
        """
        Try a provider with a model, with one tiny request of fixed text: nothing of the user or the project is sent.

        :param provider_id: the provider, or None for the active one
        :param model: the model to try, or empty for the model of the settings
        :return: see ``check_connection``
        """
        # the key of that provider, then one request
        provider = self._find_provider(provider_id)
        model = model.strip() or self._settings.models.get(provider.id, "")
        if not model:
            return {"ok": False, "error": f"choose a model for {provider.name} first"}
        try:
            client = build_client(provider, load_provider_key(provider, self._keys_dir))
        except (FileNotFoundError, PermissionError) as error:
            return {"ok": False, "error": str(error)}
        log.info("connection test: %s", provider.id)
        return check_connection(provider, client, model)

    @_guarded
    def save_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        """
        Check, save and use new model settings; a conversation in progress continues with them, also on another
        provider.

        :param data: the values by name, see ``Settings``
        :return: the saved ``settings`` and the ``active`` provider
        :raises SettingsError: if a value is not valid, or the provider cannot promise zero data retention and the
            user has not confirmed it
        :raises ValueError: if the model is answering
        """
        # validate first, so nothing changes on a mistake
        settings = validate(data)
        provider = settings.active_provider()
        if privacy_kind(provider) == "unverified" and provider.id not in settings.privacy_confirmed:
            raise SettingsError(f"confirm that you want to use {provider.name} first")
        with self._lock:
            if self._busy:
                raise ValueError("wait for the model to finish before changing the settings")

            # save, then use them from the next call on, with a new client when the provider changed
            save_settings(settings, self._settings_path)
            log.info("settings saved: provider %s, model %s", provider.id, settings.model)
            changed = provider != self._provider
            self._settings = settings
            self._provider = provider
            self._model = settings.model
            self._use_findings_store()
            if self._gateway is not None:
                settings.apply(self._gateway)
                if changed:
                    self._renew_client()
        return {"settings": asdict(settings), "active": provider.id}

    @_guarded
    def choose_model(self, model: str, effort: str | None = None) -> dict[str, Any]:
        """
        Change only the model and the reasoning effort, from the message box; every other setting stays as it is.

        :param model: the model of the active provider
        :param effort: the reasoning effort, or None for the model default
        :return: the same as ``save_settings``
        """
        # the same checks and the same saving as the settings sheet
        return self.save_settings({**asdict(self._settings), "model": model, "effort": effort})

    # ------------------------------------------------------------------ files

    @_guarded
    def open_file(self, path: str) -> dict[str, Any]:
        """
        Read a file for the local editor. The level limits the model, not you: only a file that is not text,
        or is too big for the editor, is read-only, and the window shows a preview of it or offers to open it elsewhere.

        :param path: the file, relative to the working folder
        :return: the path, level, source, ``locked``, ``text``, ``read_only``, ``binary``, a ``message``, the ``viewer``
            (``image``, ``pdf``, ``other`` for a file with no preview, or empty for the editor and the table view) and
            the ``version`` to give back to ``save_file``
        :raises ValueError: if the path is not a file
        """
        # find the file and its level
        file = self._file(path)
        classification = self._rules.classify_path(file.relative_to(self._root))
        viewer = preview_kind(file)
        text, message = "", ""

        # a picture or a PDF has a preview, and a big or binary file cannot be shown as text
        if viewer:
            message = "Preview: it cannot be edited as text here."
        elif file.stat().st_size > MAX_EDITABLE_BYTES:
            message = "This file is too big to edit here."
        else:
            decoded = _as_text(file.read_bytes())
            text = decoded or ""
            message = "Binary file: it cannot be edited as text here." if decoded is None else ""

        # a workbook has the table view, whatever its size
        if message and not viewer and file.suffix.lower() not in WORKBOOK_SUFFIXES:
            viewer = "other"

        # the file is about to be read: analyze it before the other ones
        self._worker.enqueue(file.relative_to(self._root).as_posix(), PRIORITY_VISIBLE)

        # every text can be changed by hand, whatever its level: nothing typed here is sent
        return {
            "path": file.relative_to(self._root).as_posix(),
            "level": int(classification.level),
            "source": classification.source,
            "locked": classification.source == SOURCE_DEFAULT_GLOB,
            "text": text,
            "read_only": bool(message),
            "binary": bool(message),
            "message": message,
            "viewer": viewer,
            "version": self._version(file),
        }

    @_guarded
    def preview(self, path: str, page: int = 0) -> dict[str, Any]:
        """
        Draw a picture or a page of a PDF for the window. Nothing of it reaches the model, whatever the level.

        :param path: the file, relative to the working folder
        :param page: the page of a PDF, counted from 0
        :return: ``image`` (a ``data:`` URL), ``width``, ``height`` and ``pages``
        :raises PreviewError: if it cannot be drawn
        """
        # drawn on this computer, from the real file
        return render_preview(self._file(path), page)

    @_guarded
    def open_outside(self, path: str, reveal: bool = False) -> dict[str, Any]:
        """
        Open a file with its app on this computer, or show it in the Finder.

        Only formats that hold no program are opened by their app. A text goes to the text editor of the system, so a
        script is shown and not run, and any other file is only shown in the Finder: the model may have written it.

        :param path: the file, or also a folder to show, relative to the working folder
        :param reveal: true to show it in the Finder
        :return: ``{"ok": true}`` and ``revealed``, whether the Finder was used
        :raises ValueError: if the system cannot open it
        """
        # a document opens with its app, a text with the text editor, and the rest is only shown
        target = resolve_in_root(self._root, path)
        options = ["-R"]
        if not reveal and target.is_file():
            if preview_kind(target) or target.suffix.lower() in BINARY_SUFFIXES:
                options = []
            elif target.stat().st_size > MAX_TABLE_VIEW_BYTES or b"\0" not in target.read_bytes():
                options = ["-t"]
        done = subprocess.run(["/usr/bin/open", *options, str(target)], capture_output=True, check=False)
        if done.returncode:
            raise ValueError(f"the system cannot open {path}")
        return {"ok": True, "revealed": options == ["-R"]}

    @_guarded
    def table_view(self, path: str, state: str | None = None) -> dict[str, Any]:
        """
        Read a table for the local table view: each sheet with its columns, their types and the first rows.

        The values are the real ones, for the window only: nothing of this reaches the model, whatever the level.

        :param path: the csv, tsv, xlsx or xls file, relative to the working folder
        :param state: the changes not saved yet (the text of a csv or tsv file, what ``edit_table`` returned for a
            workbook), or None for the file on disk
        :return: ``{"sheets": [...], "read_only": reason}``. There is one sheet for a text table, with an empty name;
            each has ``name``, ``columns`` (``name`` and ``type``), ``header`` (whether the first row of the file names
            the columns), ``rows`` (lists of cells), ``row_count`` and ``shown``. The reason is empty when the table
            can be changed
        :raises ValueError: if the file is not a table, is too big or cannot be read as a table
        """
        # each sheet with its columns and its first rows; the window learns when the table was cut
        file = self._table_file(path)
        try:
            found = read_sheets(file, state)
        except TableError as error:
            raise ValueError(f"cannot show {path} as a table: {error}") from error
        sheets = []
        for sheet in found:
            rows = sheet.rows[:MAX_TABLE_VIEW_ROWS]
            sheets.append(
                {
                    "name": sheet.name,
                    "columns": [{"name": item.name, "type": item.type} for item in sheet.schema.fields],
                    "header": sheet.schema.header,
                    "rows": rows,
                    "row_count": sheet.schema.row_count,
                    "shown": len(rows),
                }
            )

        # a table with unsaved changes was already found to be writable
        return {"sheets": sheets, "read_only": "" if state else why_read_only(file)}

    @_guarded
    def edit_table(self, path: str, state: str, edit: dict[str, Any]) -> dict[str, Any]:
        """
        Make one change to a table in the table view, without saving it: cells, rows, columns or their order.

        :param path: the csv, tsv or xlsx file, relative to the working folder
        :param state: the text of a csv or tsv file, or the changes of a workbook not saved yet (empty at first)
        :param edit: the change, see ``ombria.formats.edits``
        :return: the new ``state``, to give back here or to ``save_file``, and its ``view``, as ``table_view``
        :raises ValueError: if the change cannot be made
        """
        # the change is made in memory, on the table with its other unsaved changes
        file = self._table_file(path)
        try:
            changed = apply_edit(file, state, edit)
        except TableError as error:
            raise ValueError(str(error)) from error

        # the text is still open in the editor too, with its own limit
        if len(changed.encode("utf-8")) > MAX_EDITABLE_BYTES:
            raise ValueError("content too long")

        # show the result in the same answer; the call is guarded, so a failure comes back as an error
        view = self.table_view(path, changed)
        return view if "error" in view else {"state": changed, "view": view}

    @_guarded
    def save_file(self, path: str, text: str, version: str = "") -> dict[str, Any]:
        """
        Write the text of a file edited by the user, with the real values, whatever its level.

        The rules of the project (``.ombria.toml``) are checked before they are written, and used from then on: a
        mistake there would leave the project without its levels. A file that changed since it was opened, by the model or
        by another program, is not written: the window asks the user first.

        :param path: the file, relative to the working folder
        :param text: the new content, or for a workbook its changes, as ``edit_table`` returned them
        :param version: the version ``open_file`` gave, or an empty text to replace whatever is there
        :return: ``{"ok": true}`` with the new ``version``, or ``{"conflict": true}`` when nothing was written
        :raises ValueError: if the file is another binary format or the text is too long
        :raises RulesError: if the file holds the rules of the project and they are not valid
        """
        # a binary file is never rewritten from here, except a workbook
        file = self._file(path)
        is_workbook = file.suffix.lower() == EDITABLE_WORKBOOK_SUFFIX
        if file.suffix.lower() in BINARY_SUFFIXES and not is_workbook:
            raise ValueError(f"binary format: cannot edit {file.suffix.lower()} files as text")
        if len(text.encode("utf-8")) > MAX_EDITABLE_BYTES:
            raise ValueError("content too long")

        # what someone else wrote meanwhile is not lost silently
        if version and version != self._version(file):
            return {"conflict": True}

        # a workbook is built from its changes; a text is written as it is, with no newline translation
        try:
            content = workbook_bytes(file, text) if is_workbook else text.encode("utf-8")
        except TableError as error:
            raise ValueError(str(error)) from error

        # rules that cannot be read are refused while the old ones are still in the file
        holds_rules = file == self._root / PROJECT_CONFIG_NAME
        if holds_rules:
            with tempfile.TemporaryDirectory() as folder:
                (Path(folder) / PROJECT_CONFIG_NAME).write_bytes(content)
                load_rules(Path(folder))
        file.write_bytes(content)
        if holds_rules:
            self._apply_rules(load_rules(self._root))

        # the new content is analyzed again, and only its changed paragraphs cost time
        self._worker.enqueue(file.relative_to(self._root).as_posix(), PRIORITY_CHANGED)
        return {"ok": True, "version": self._version(file)}

    @_guarded
    def model_view(self, path: str, text: str | None = None) -> dict[str, Any]:
        """
        Show what the model would receive if it read a file now, at its current level.

        The decisions are those of the ``read`` tool: the level of the file decides, and level 4 files have only
        their secrets masked. The text is the one the model receives: each masked value is replaced by its
        placeholder, and the original value is only in a separate field for the window, never logged or sent.

        :param path: the file, relative to the working folder, which decides the level
        :param text: the text in the editor, not saved yet, or None to use the file on disk
        :return: ``{"kind": "never" | "error", "text"}`` or ``{"kind": "segments", "segments"}``, where
            each segment has ``text`` (the placeholder for a masked value) and, when it is masked, ``original``,
            ``placeholder``, ``label`` and ``level``
        """
        # level 1 files are invisible to the model
        file = self._file(path)
        relative = file.relative_to(self._root)
        level = self._rules.classify_path(relative).level
        if level == Level.HIDDEN:
            return {"kind": "never", "text": NEVER_SENT_TEXT}

        # the models load once, slowly, before the lock is taken, so the rest of the window is not blocked meanwhile
        self._analyzer_ready()

        # read it as the model would, with the text of the editor when there is one
        with self._lock:
            tools, masker = self._preview_tools()
            try:
                content, only = self._read_for_model(tools, relative.as_posix(), text)
            except ToolError as error:
                return {"kind": "error", "text": f"error: {error}"}

        # a structure card is masked too, like every result the gateway sends, so the view shows what really leaves
        # the slow part is the analyzer, which remembers the paragraphs already seen; it runs without the lock
        findings = masker.analyze(content, only)

        # the same masking as the gateway, which gives the placeholders of this session and leaves project paths clear
        with self._lock:
            masker.set_paths(tools.visible_paths())
            found = masker.mask_segments(content, only, findings)

        # the text of the model: plain pieces, and the placeholder in place of each masked value
        segments: list[dict[str, Any]] = []
        position = 0
        for item in found:
            if item["start"] > position:
                segments.append({"text": content[position : item["start"]]})
            segments.append(
                {
                    "text": item["placeholder"],
                    "original": item["original"],
                    "placeholder": item["placeholder"],
                    "label": item["label"],
                    "level": int(LABEL_LEVELS[item["label"]]),
                }
            )
            position = item["end"]
        segments.append({"text": content[position:]})
        return {"kind": "segments", "segments": segments}

    @_guarded
    def analysis_status(self) -> dict[str, Any]:
        """
        Tell what the masking is doing now, so the window can show it in the status bar.

        Three things can run, and the window shows one at a time: the models loading, a text that is being masked for
        the chat (counted in characters), and the background pass over the files of the project (counted in files).

        :return: ``finished`` and ``total`` characters of the text being masked for the chat (both 0 when none), and
            ``files_finished`` and ``files_total`` of the background pass (both 0 when idle or too short to show);
            ``paused``: the pass waits because the model is answering; ``loading``: the models are loading;
            ``warning``: a line when the detectors of names are missing, or an empty text
        """
        # the characters masked so far, from the cache: no file name and no value
        finished, total = self._cache.work()

        # the background pass counts files; a handful of files is over before anyone could read the bar
        files_finished, files_total = self._worker.progress()
        if files_total < MIN_FILES_WITH_PROGRESS:
            files_finished = files_total = 0
        return {
            "finished": finished,
            "total": total,
            "files_finished": files_finished,
            "files_total": files_total,
            "paused": bool(files_total) and self._busy,
            "warning": self._detector_warning,
            "loading": self._loading_models,
        }

    # ------------------------------------------------------------------ chat

    @_guarded
    def send(self, message: str, rewind: int = 0) -> dict[str, Any]:
        """
        Send a message to the model. The turn runs in a background thread: follow it with ``poll``.

        With ``rewind`` the conversation first goes back to before one of the user's messages, which is dropped with
        everything that followed: sending the same text again asks for another answer, and sending a changed text
        edits the message.

        :param message: the user message in clear text
        :param rewind: 0 to go on from the last answer; n to go back to before the n-th message of the user counting
            from the last one (1 is the last)
        :return: ``{"ok": true}``, and with ``rewind`` the ``events`` of the conversation that is left, to draw again
        :raises ValueError: if the message is empty, the previous one is still being processed, or the message to go
            back to is no longer there (it was summarized)
        """
        # one turn at a time
        if not message.strip():
            raise ValueError("write a message first")
        events = None
        with self._lock:
            if self._busy:
                raise ValueError("the model is still working on the previous message")
            if rewind:
                events = self._rewind(rewind)
            self._busy = True
            self._stop_requested = False

        # the chat gets an id with its first message, and the message is part of what is drawn again
        if self._chats is not None and self._chat_id is None:
            self._chat_id = self._chats.new_id()
        self._observer.transcript.append({"type": "user", "text": message})

        # the flow window moves with the chat, before the session is ready and the text is masked
        self._record_flow({"step": "message", "text": message})

        # run the whole turn away from the window thread
        threading.Thread(target=self._run_turn, args=(message,), daemon=True).start()
        return {"ok": True} if events is None else {"ok": True, "events": events}

    def _rewind(self, back: int) -> list[dict[str, Any]]:
        """
        Remove a message of the user, and everything after it, from the conversation and from what is drawn.

        Called with the lock held. A turn that failed or was stopped has its message in what is drawn but not in the
        conversation, so only the turns that were kept are counted in the conversation.

        :param back: which message of the user, counting from the last one (1 is the last)
        :return: the events that are left, to draw the chat again
        :raises ValueError: if there is no such message, or it was replaced by a summary
        """
        # the messages of the user in what is drawn, and which of their turns left something in the conversation
        transcript = self._observer.transcript
        starts = [index for index, event in enumerate(transcript) if event["type"] == "user"]
        if not 1 <= back <= len(starts):
            raise ValueError("that message is no longer in the conversation")
        ends = [*starts[1:], len(transcript)]
        kept = [
            not any(event["type"] in FAILED_TURN_EVENTS for event in transcript[start + 1 : end])
            for start, end in zip(starts, ends, strict=True)
        ]

        # the same number of kept turns, counted from the end, are cut from the conversation
        history = self._gateway.history if self._gateway is not None else self._resume
        kept_after = sum(kept[len(starts) - back :])
        if kept_after:
            own = [
                index
                for index, entry in enumerate(history or [])
                if entry["role"] == "user" and not str(entry.get("content", "")).startswith(SUMMARY_HEADER)
            ]
            if kept_after > len(own):
                raise ValueError("that message was summarized to keep the conversation small: it cannot be changed")
            del history[own[-kept_after] :]
            if self._gateway is not None:
                self._gateway.last_stats = {}

        # what is drawn goes back to the same point
        del transcript[starts[-back] :]
        return list(transcript)

    @_guarded
    def compact_chat(self) -> dict[str, Any]:
        """
        Summarize the older messages of the conversation now, to make the next requests smaller.

        :return: ``{"summarized": n}`` with how many messages were replaced, 0 when it is still short
        :raises ValueError: if the model is working, or there is nothing yet
        """
        # not while a turn runs, and not before a conversation exists
        with self._lock:
            if self._busy:
                raise ValueError("the model is still working")
            if self._gateway is None or not self._gateway.history:
                raise ValueError("there is nothing to summarize yet")
            self._busy = True
        try:
            # a Stop of an earlier turn does not apply here
            self._gateway.cancel.clear()
            count = self._gateway.compact()
            self._save_chat()
        finally:
            with self._lock:
                self._busy = False
        return {"summarized": count}

    # ------------------------------------------------------------------ saved chats

    @_guarded
    def chats(self, query: str = "") -> dict[str, Any]:
        """
        List the saved chats of this project.

        :param query: a text to look for in the titles and in the messages, or empty for every chat
        :return: ``chats`` (most recent first, with ``archived``) and the ``current`` id
        """
        # the current chat is listed once it has a message
        return {"chats": self._chats.summaries(query) if self._chats else [], "current": self._chat_id}

    @_guarded
    def rename_chat(self, chat_id: str, title: str) -> dict[str, Any]:
        """
        Give a saved chat a new title.

        :param chat_id: the chat
        :param title: the new title
        :return: the ``title`` as it was saved
        :raises ValueError: if the title is empty or the chat does not exist
        """
        # the title is cleaned by the store, which answers with what it kept
        if self._chats is None:
            raise ValueError("chats are not saved")
        self._chats.rename(chat_id, title)
        return {"title": self._chats.load(chat_id)["title"]}

    @_guarded
    def new_chat(self) -> dict[str, Any]:
        """
        Start an empty chat. The current one stays saved.

        :return: an empty result
        :raises ValueError: if the model is working
        """
        # the old chat is already saved after each turn
        self._leave_chat()
        return {}

    @_guarded
    def open_chat(self, chat_id: str) -> dict[str, Any]:
        """
        Switch to a saved chat.

        :param chat_id: the chat
        :return: the ``events`` to draw again
        :raises ValueError: if the model is working or the chat does not exist
        """
        # read first, so a missing chat changes nothing
        data = self._chats.load(chat_id) if self._chats else {}
        if not data:
            raise ValueError("chats are not saved")
        self._leave_chat()
        self._chat_id = chat_id
        self._resume = data["history"]
        self._observer.transcript = list(data["events"])

        # the masked form of the old messages went away with their session: the flow view says so, in its place
        messages = sum(1 for item in data["history"] if item.get("role") in ("user", "assistant"))
        if messages:
            self._record_flow({"step": "resumed", "messages": messages})
        return {"events": data["events"]}

    @_guarded
    def archive_chat(self, chat_id: str, archived: bool = True) -> dict[str, Any]:
        """
        Archive a chat, or restore it.

        :param chat_id: the chat
        :param archived: true to archive
        :return: an empty result
        :raises ValueError: if the chat does not exist
        """
        # the chat in use keeps going; its flag is only changed in the file
        if self._chats:
            self._chats.set_archived(chat_id, archived)
        return {}

    @_guarded
    def delete_chat(self, chat_id: str) -> dict[str, Any]:
        """
        Delete a chat for good. If it is the current one, an empty chat starts.

        :param chat_id: the chat
        :return: whether the window must show an empty chat (``reset``)
        :raises ValueError: if the model is working on the chat
        """
        # the chat being used cannot be deleted while the model writes in it
        current = chat_id == self._chat_id
        if current:
            self._leave_chat(save=False)
        if self._chats:
            self._chats.delete(chat_id)
        return {"reset": current}

    @_guarded
    def stop(self) -> dict[str, Any]:
        """
        Stop the turn that is running: a question waiting for the user is denied, a running command is killed and the
        answer of a model call already sent is not waited for.

        :return: ``{"ok": true}``
        """
        # tell the gateway, and wake up a question nobody will answer
        log.info("stop requested")
        with self._lock:
            self._stop_requested = True
            if self._gateway is not None:
                self._gateway.cancel.set()
            for pending in self._pending.values():
                pending.allow = False
                pending.event.set()
        return {"ok": True}

    @_guarded
    def poll(self) -> dict[str, Any]:
        """
        Collect what happened since the last call: answers, tool calls, questions for the user and errors.

        :return: ``events`` (oldest first) and whether the model is still ``busy``
        """
        # the events carry masked tool arguments, local outputs and the clear answer, all for the user's eyes
        return {"events": self._observer.drain(), "busy": self._busy}

    @_guarded
    def answer_confirm(self, confirm_id: str, allow: bool, remember: bool = False) -> dict[str, Any]:
        """
        Answer a question of the agent: allow or deny a change or a command.

        :param confirm_id: the ``id`` of the ``confirm`` event
        :param allow: True to allow
        :param remember: with ``allow``, also allow this kind of action until the window closes
        :return: ``{"ok": true}``
        :raises ValueError: if nothing is waiting with that id
        """
        # wake up the agent thread with the answer
        with self._lock:
            pending = self._pending.get(str(confirm_id))
        if pending is None:
            raise ValueError("this question is no longer waiting for an answer")
        pending.allow = bool(allow)
        pending.remember = bool(remember) and pending.allow
        pending.event.set()
        return {"ok": True}

    @_guarded
    def auto_allow(self, clear: bool = False) -> dict[str, Any]:
        """
        List the kinds of action the user allowed for this session, or take the permission back.

        :param clear: true to ask again from now on
        :return: the ``groups`` that are allowed
        """
        # the permission lives only in memory, for the life of the window
        if clear:
            self._auto_allow.clear()
        return {"groups": sorted(self._auto_allow), "mode": self._mode()}

    @_guarded
    def permission(self, mode: str | None = None) -> dict[str, Any]:
        """
        Read or choose how much the model may do without asking, for this session.

        :param mode: ``ask``, ``edits`` (file changes without asking), ``auto`` (also code) or ``readonly`` (nothing
            that changes files or runs code); None only reads it
        :return: the ``mode`` and the allowed ``groups``
        :raises ValueError: if the mode is unknown
        """
        # each mode is a set of allowed groups plus the read-only switch; it lives only in memory
        if mode is not None:
            if mode not in PERMISSION_MODES:
                raise ValueError(f"unknown mode: {mode}")
            self._read_only = mode == "readonly"
            self._auto_allow = set(PERMISSION_MODES[mode])
        return {"groups": sorted(self._auto_allow), "mode": self._mode()}

    def _mode(self) -> str:
        """
        Name the current permission mode.

        :return: ``readonly``, ``auto``, ``edits`` or ``ask``; a mix of groups counts as the nearest lower mode
        """
        # the strictest match wins, so a lone allowed group never looks like more than it is
        if self._read_only:
            return "readonly"
        if {"code", "file changes"} <= self._auto_allow:
            return "auto"
        return "edits" if "file changes" in self._auto_allow else "ask"

    @_guarded
    def flow(self, since: int = 0, generation: int = -1) -> dict[str, Any]:
        """
        Return the steps of the conversation for the flow view: what stayed here next to what the model got.

        The steps hold real values: they are only shown on this computer, like the chat.

        :param since: how many steps the view already has
        :param generation: the generation the view has; another one means the chat changed and it must start again
        :return: the ``generation``, the new ``steps``, ``next``, the number to ask from next time, ``local_model``, true
            when the model runs on this computer, and ``busy``, true while a turn is running
        """
        # a new chat resets the list, so the view asks again from the start
        with self._lock:
            if generation != self._flow_generation:
                since = 0
            return {
                "generation": self._flow_generation,
                "steps": self._flow[max(0, since - self._flow_dropped) :],
                "next": self._flow_dropped + len(self._flow),
                "local_model": privacy_kind(self._provider) == "local",
                "busy": self._busy,
            }

    @_guarded
    def open_flow(self) -> dict[str, Any]:
        """
        Open the flow view in a window of its own, or bring it to the front.

        :return: an empty result
        """
        # the window library is imported here, so the API can be tested without it
        import webview

        # one flow window at a time; closing it lets the next call open a new one
        if self._flow_window is not None:
            self._flow_window.show()
            return {}
        window = webview.create_window(
            "Ombria - flow",
            str(Path(__file__).parent / "static" / "flow.html"),
            js_api=self,
            width=1380,
            height=800,
            background_color="#0f1115",
        )
        window.events.closed += lambda: setattr(self, "_flow_window", None)
        self._flow_window = window
        return {}

    def _record_flow(self, step: dict[str, Any]) -> None:
        """
        Keep one step for the flow view.

        :param step: what was sent, received or shown only here
        :return: nothing
        """
        # the list is capped, so a long chat does not grow without end
        with self._lock:
            self._flow.append({"at": time.time(), **step})
            extra = max(0, len(self._flow) - MAX_FLOW_STEPS)
            del self._flow[:extra]
            self._flow_dropped += extra

    @_guarded
    def undo_change(self, change_id: int) -> dict[str, Any]:
        """
        Undo a change the model made to a file, if the file was not changed again.

        :param change_id: the number sent with the end of the tool call
        :return: the ``path`` that was restored
        :raises ValueError: if it can no longer be undone
        """
        # the copies live in memory, so only changes of this window can be undone
        path = self._checkpoints.undo(int(change_id))
        log.info("undid a change of the model")
        return {"path": path}

    @_guarded
    def forget_findings(self) -> dict[str, Any]:
        """
        Delete the findings kept on disk for this project, with their key.

        :return: the number of paragraphs that were kept
        """
        # the store may be off now, but a file from an earlier session can still exist
        folder = project_folder(self._root, self._findings_dir)
        kept = 0
        store = self._cache.store
        if store is None and folder.exists():
            store = FindingsStore(folder, "")
        if store is not None:
            kept = store.count()
            store.forget()
        self._cache.use_store(None)
        self._cache.clear()
        self._use_findings_store()
        log.info("findings kept on disk were deleted")
        return {"forgotten": kept}

    def _use_findings_store(self) -> None:
        """
        Keep the findings on disk when the user turned it on and the analyzer is ready, otherwise only in memory.

        :return: nothing
        """
        # the key of each entry includes the version of the detectors, so a change makes the old entries unused
        wanted = self._settings.persistent_cache and self._analyzer is not None
        if not wanted:
            if self._cache.store is not None:
                self._cache.store.close()
                self._cache.use_store(None)
            return
        if self._cache.store is None:
            version = analysis_version(self._analyzer)
            self._cache.use_store(FindingsStore(project_folder(self._root, self._findings_dir), version))
            log.info("findings are kept on disk")

    @_guarded
    def sent(self) -> dict[str, Any]:
        """
        Show what left the computer in the last call to the model, and how many values were protected.

        :return: the masked ``text`` as sent, the ``model`` and, per level, the ``parts`` of the counts
        """
        # nothing has been sent before the first message
        gateway = self._gateway
        levels = [{"level": 4, "label": LEVEL_NAMES[Level.CLEAR], "parts": []}]
        if gateway is None:
            return {"text": "", "model": self._model, "levels": levels}

        # the request is already masked; the counts are numbers only
        parts = summary_parts(gateway)
        levels = [{"level": int(level), "label": LEVEL_NAMES[level], "parts": items} for level, items in parts.items()]
        levels += [{"level": 4, "label": LEVEL_NAMES[Level.CLEAR], "parts": []}]
        messages = [
            {
                "role": item["role"],
                "content": item.get("content") or "",
                "tool_calls": [
                    {"name": call["function"]["name"], "arguments": call["function"]["arguments"]}
                    for call in item.get("tool_calls", [])
                ],
            }
            for item in gateway.last_request
        ]
        return {
            "text": "\n".join(format_request(gateway)),
            "model": self._model,
            "levels": levels,
            "messages": messages,
            "received": gateway.last_response,
            "stats": gateway.last_stats,
        }

    @_guarded
    def model_runs(self) -> list[dict[str, Any]]:
        """
        List the tool calls of the agent, with their status.

        :return: the runs, oldest first, with ``id``, ``kind``, masked ``cmd``, ``status`` and ``note``
        """
        # the list is already masked
        return self._observer.snapshot()

    # ------------------------------------------------------------------ terminal

    def _terminal(self, term_id: str, create: bool = False) -> Terminal:
        """
        Find a terminal of the window, creating it when asked.

        :param term_id: the id the window gave it
        :param create: true to create a terminal that does not exist yet
        :return: the terminal
        :raises ValueError: if the id is unknown and ``create`` is false
        """
        # the window names its terminals; an unknown id is an error, not a new shell, and so is a shell asked for
        # after the folder was closed, which nothing would ever close
        if term_id not in self._terminals:
            if not create or self._closed:
                raise ValueError(f"no such terminal: {term_id}")
            self._terminals[term_id] = Terminal(self._root)
        return self._terminals[term_id]

    @_guarded
    def term_open(self, cols: int, rows: int, term_id: str = "main") -> dict[str, Any]:
        """
        Start a shell in a terminal, or resize it if it already runs. This is the user's own shell on a real
        pseudo-terminal: it is not sandboxed and its output is never sent to the model.

        :param cols: the width in characters
        :param rows: the height in lines
        :param term_id: the terminal the window shows
        :return: ``alive``
        """
        # a shell that exited is started again
        terminal = self._terminal(term_id, create=True)
        terminal.open(cols, rows)
        return {"alive": terminal.alive}

    @_guarded
    def term_write(self, data: str, term_id: str = "main") -> dict[str, Any]:
        """
        Type into the shell.

        :param data: the keys, as the terminal emulator encodes them
        :param term_id: the terminal
        :return: an empty result
        """
        # the keys go to the shell as they are
        self._terminal(term_id).write(data)
        return {}

    @_guarded
    def term_read(self, term_id: str = "main") -> dict[str, Any]:
        """
        Take what the shell printed since the last call.

        :param term_id: the terminal
        :return: ``data`` and whether the shell is still ``alive``
        """
        # the output stays on this computer
        terminal = self._terminal(term_id)
        return {"data": terminal.read(), "alive": terminal.alive}

    @_guarded
    def term_resize(self, cols: int, rows: int, term_id: str = "main") -> dict[str, Any]:
        """
        Tell the shell the new size of its terminal.

        :param cols: the width in characters
        :param rows: the height in lines
        :param term_id: the terminal
        :return: an empty result
        """
        # full-screen programs redraw themselves
        self._terminal(term_id).resize(cols, rows)
        return {}

    @_guarded
    def run_file(
        self, path: str, term_id: str, debug: bool = False, breakpoints: dict[str, list[int]] | None = None
    ) -> dict[str, Any]:
        """
        Run or debug a file in one of the user's terminals. This is the Run menu: only the user starts it, it runs
        outside the sandbox, and its output is never sent to the model.

        :param path: the file, relative to the working folder
        :param term_id: a terminal that is already open
        :param debug: true to run a Python file under ``pdb``
        :param breakpoints: the lines to stop at, by file relative to the working folder
        :return: ``command``, the line typed into the terminal
        :raises ValueError: if the file cannot be run, or the terminal already runs a program
        """
        # the line would go to the running program, not to the shell
        terminal = self._terminal(term_id)
        if terminal.busy:
            raise ValueError("A program is still running in the Run terminal. Stop it first.")

        # breakpoints of files that are gone are dropped
        stops = {
            resolve_in_root(self._root, name): [int(line) for line in lines]
            for name, lines in (breakpoints or {}).items()
            if (self._root / name).is_file()
        }
        command = run_command(self._root, self._file(path), debug, stops)

        # Ctrl+U first, so keys already typed at the prompt are not glued to the command
        terminal.write(f"\x15{command}\r")
        return {"command": command}

    @_guarded
    def debug_step(self, step: str, term_id: str) -> dict[str, Any]:
        """
        Send a step of the debugger to the terminal that runs it.

        :param step: ``continue``, ``over``, ``into``, ``out`` or ``pause``
        :param term_id: the terminal
        :return: ``ok``
        :raises ValueError: if the step is unknown or no program runs in the terminal
        """
        # typed into a shell, a letter of pdb would run as a command
        terminal = self._terminal(term_id)
        if step not in DEBUG_COMMANDS:
            raise ValueError(f"unknown step: {step}")
        if not terminal.busy:
            raise ValueError("The debugger is not running.")
        terminal.write(DEBUG_COMMANDS[step])
        return {"ok": True}

    @_guarded
    def stop_run(self, term_id: str, debug: bool = False) -> dict[str, Any]:
        """
        Stop the program of a terminal, keeping the shell, and wait a moment for it to end.

        :param term_id: the terminal
        :param debug: true when it runs under ``pdb``, which must also be told to quit
        :return: ``ok``
        """
        # Ctrl+C interrupts the program; under pdb it only returns to the prompt, where ``q`` leaves
        terminal = self._terminal(term_id)
        if terminal.busy:
            terminal.write("\x03")
            if debug:
                time.sleep(STOP_PAUSE_SECONDS)
                if terminal.busy:
                    terminal.write("q\r")

        # a program may ignore the interruption: the wait has an end
        deadline = time.monotonic() + STOP_WAIT_SECONDS
        while terminal.busy and time.monotonic() < deadline:
            time.sleep(0.05)
        return {"ok": True}

    @_guarded
    def term_close(self, term_id: str) -> dict[str, Any]:
        """
        Close a terminal: its shell is hung up and the terminal forgotten. Closing a terminal that is gone does nothing.

        :param term_id: the terminal
        :return: an empty result
        """
        # like closing a terminal window: the shell ends with it
        terminal = self._terminals.pop(term_id, None)
        if terminal is not None:
            terminal.close()
        return {}

    @_guarded
    def pick_folder(self) -> dict[str, Any]:
        """
        Ask for a folder with the system dialog.

        :return: ``path``, empty when the user cancels
        :raises ValueError: if the window is not ready
        """
        # the dialog belongs to the window, which main gives to the API after creating it
        import webview

        if self._window is None:
            raise ValueError("the window is not ready")
        chosen = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        return {"path": chosen[0] if chosen else ""}

    @_guarded
    def open_folder(self, path: str) -> dict[str, Any]:
        """
        Open another project folder in a new window of the app. The current window stays as it is.

        :param path: the folder
        :return: an empty result
        :raises ValueError: if the path is not a folder
        """
        # the new window is a new process, so the rules, the mapping and the cache of each folder stay apart; the home
        # folder and the folders that hold it are refused, because the sandbox cannot keep their contents apart
        folder = Path(path).expanduser()
        if not folder.is_dir():
            raise ValueError(f"not a folder: {path}")
        check_workdir(folder)
        subprocess.Popen(
            [sys.executable, "-m", "ombria.app.main", "--workdir", str(folder.resolve())],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return {}

    @_guarded
    def switch_folder(self, path: str) -> dict[str, Any]:
        """
        Open a folder in this window, from the start screen, after the previous folder was closed.

        :param path: the folder
        :return: an empty result
        :raises ValueError: if the path is not a folder, the window is not ready or a folder is still open
        :raises RulesError: if the project file of the folder is not valid
        :raises SettingsError: if the settings file is not valid
        """
        # check the folder and its rules first, so a bad folder leaves the start screen as it is
        folder = Path(path).expanduser()
        if not folder.is_dir():
            raise ValueError(f"not a folder: {path}")
        check_workdir(folder)
        if self._window is None:
            raise ValueError("the window is not ready")
        if not self._closed:
            raise ValueError("close the open folder first")
        load_rules(folder.resolve())
        load_settings(self._options["settings_path"])

        # a load of the models still running is awaited, so the new folder shares the analyzer instead of loading it
        # again
        with self._analyzer_lock:
            analyzer = self._analyzer

        # start again on the new folder, keeping the window, the options and the analyzer, which is slow to build
        window = self._window
        self._shutdown()
        self.__init__(folder, analyzer=analyzer, **self._options)
        self._window = window
        remember_folder(folder, self._recent_path)

        # the page changes after a short wait, so this call can still return its answer to it
        timer = threading.Timer(0.2, self._show_page, args=("index.html", window_title(self._root)))
        timer.daemon = True
        timer.start()
        return {}

    @_guarded
    def preferences(self) -> dict[str, Any]:
        """
        Read the small choices of the window that survive a restart, such as showing the walkthrough at startup.

        :return: ``preferences``, every choice with its value
        """
        # the web view forgets its own storage, so the choices live in a file
        return {"preferences": load_preferences(self._options["preferences_path"])}

    @_guarded
    def set_preference(self, name: str, value: bool | int | str) -> dict[str, Any]:
        """
        Save one small choice of the window.

        :param name: the choice, for example ``show_walkthrough``
        :param value: the new value
        :return: ``preferences``, every choice after the change
        :raises ValueError: if the name is unknown or the value is not allowed
        """
        # the file keeps the other choices as they are
        return {"preferences": save_preference(name, value, self._options["preferences_path"])}

    def _column_widths_path(self) -> Path:
        """
        Locate the file of the column widths, next to the preferences.

        :return: the path of the file
        """
        return Path(self._options["preferences_path"]).with_name("columns.json")

    @_guarded
    def column_widths(self) -> dict[str, Any]:
        """
        Read the widths the user gave to the columns of the tables of this project.

        :return: ``widths``, by table and column
        """
        return {"widths": load_column_widths(str(self._root), self._column_widths_path())}

    @_guarded
    def set_column_widths(self, table: str, widths: dict[str, int]) -> dict[str, Any]:
        """
        Save the column widths of one table.

        :param table: the file and the sheet
        :param widths: the widths by column; empty to go back to the automatic ones
        :return: an empty answer
        :raises ValueError: if a width is not valid
        """
        save_column_widths(str(self._root), table, widths, self._column_widths_path())
        return {}

    @_guarded
    def recent_folders(self) -> dict[str, Any]:
        """
        List the folders opened recently, for the start screen.

        :return: ``folders``, the most recent first
        """
        # only folders that still exist are listed
        return {"folders": load_recent(self._recent_path)}

    @_guarded
    def close_folder(self) -> dict[str, Any]:
        """
        Close the working folder. The window stays open on the start screen, where another folder can be chosen.

        :return: an empty result
        :raises ValueError: if the window is not ready or the model is working
        """
        # never close under a running turn; the window is not ready before main gives it
        if self._window is None:
            raise ValueError("the window is not ready")
        with self._lock:
            if self._busy:
                raise ValueError("the model is working: press Stop first")
            # no message may start in the moment before the folder is forgotten: opening a folder clears this
            self._busy = True

        # the page changes after a short wait, so this call can still return its answer to it
        self._save_chat()
        timer = threading.Timer(0.2, self._show_start_screen)
        timer.daemon = True
        timer.start()
        return {}

    def _show_start_screen(self) -> None:
        """
        Forget the folder and show the start screen in the same window.

        :return: nothing
        """
        # the mapping and the findings of the folder end here, as when the window closes; no terminal starts after
        self._closed = True
        self._shutdown()
        self._show_page("start.html", "Ombria")

    def _show_page(self, page: str, title: str) -> None:
        """
        Load a local page in the window.

        :param page: the file in the static folder
        :param title: the title of the window
        :return: nothing
        """
        # the flow view belongs to the folder that was open, so it closes with it
        if self._flow_window is not None:
            self._flow_window.destroy()
            self._flow_window = None
        self._window.set_title(title)
        self._window.load_url((STATIC_DIR / page).as_uri())

    @_guarded
    def live_chat(self) -> dict[str, Any]:
        """
        Say which saved chat the model writes in now.

        :return: ``id``, None while the chat has no message yet
        """
        # the window keeps one live chat; the others are only read until they are opened
        return {"id": self._chat_id}

    def _leave_chat(self, save: bool = True) -> None:
        """
        Close the current conversation: the next message starts or resumes another one.

        :param save: whether to write the chat first
        :return: nothing
        :raises ValueError: if the model is working
        """
        # never change chat under a running turn
        with self._lock:
            if self._busy:
                raise ValueError("the model is working: press Stop first")
        if save:
            self._save_chat()

        # the flow view starts again with the next chat
        with self._lock:
            self._flow = []
            self._flow_dropped = 0
            self._flow_generation += 1

        # forget the old session: its mapping holds real values and goes away with it
        if self._gateway is not None:
            self._gateway.masker.store.delete()
        self._gateway = None
        self._chat_id = None
        self._resume = None
        self._observer.transcript = []

    def _save_chat(self) -> None:
        """
        Write the current chat, if it has a conversation. A failure is logged, never shown as a lost answer.

        :return: nothing
        """
        # nothing to save before the first answer
        if self._chats is None or self._chat_id is None or self._gateway is None or not self._gateway.history:
            return
        try:
            self._chats.save(self._chat_id, self._gateway.history, self._observer.transcript)
        except OSError as error:
            log.warning("chat not saved: %s", error.strerror or type(error).__name__)

    def _shutdown(self) -> None:
        """
        Delete the session mapping when the window closes.

        :return: nothing
        """
        # stop the analysis and forget the findings in memory; the copy on disk (if any) holds no text
        self._worker.stop()
        self._cache.clear()
        for terminal in list(self._terminals.values()):
            terminal.close()
        self._terminals.clear()

        # the mapping holds real values and must not outlive the window
        if self._gateway is not None:
            self._gateway.masker.store.delete()

    # ------------------------------------------------------------------ internals

    def _file(self, path: str) -> Path:
        """
        Resolve an existing file of the working folder.

        :param path: the file, relative to the working folder
        :return: the resolved path
        :raises RulesError: if the path is outside the working folder or does not exist
        :raises ValueError: if it is not a file
        """
        # the same check as the tools: links and '..' are resolved before comparing with the root
        file = resolve_in_root(self._root, path)
        if not file.is_file():
            raise ValueError(f"not a file: {path}")
        return file

    @staticmethod
    def _version(file: Path) -> str:
        """
        Describe the content of a file, to know later whether someone else changed it.

        :param file: the file
        :return: a digest of the content, or the time and the size of a file too big to be read for this
        """
        # the content says more than the time: a file written again with the same text did not change
        status = file.stat()
        if status.st_size > MAX_EDITABLE_BYTES:
            return f"{status.st_mtime_ns}-{status.st_size}"
        return hashlib.sha256(file.read_bytes()).hexdigest()

    def _table_file(self, path: str) -> Path:
        """
        Resolve a table of the working folder that the table view can show.

        :param path: the file, relative to the working folder
        :return: the resolved path
        :raises ValueError: if it is not a table, or is too big
        """
        # only the formats the readers know, and not so big that the window would wait for long
        file = self._file(path)
        if file.suffix.lower() not in TABLE_SUFFIXES:
            raise ValueError(f"not a table: {path}")
        if file.stat().st_size > MAX_TABLE_VIEW_BYTES:
            raise ValueError(f"table too big to show here: {path}")
        return file

    def _apply_rules(self, rules: Rules) -> None:
        """
        Use new rules in the preview and in the running conversation.

        :param rules: the resolved rules
        :return: nothing
        """
        # the tools of the conversation classify paths with the rules, so they take the new ones
        with self._lock:
            self._rules = rules
            self._preview = None
            self._worker_tools = None
            self._rules_version += 1
            if self._gateway is not None:
                self._gateway.tools.rules = rules
                # a tool whose script is now at level 1 must leave the list at once, name and description included
                self._gateway.tools.offer_user_tools()

        # the level of a file decides what is analyzed, so every file is looked at again
        if self._background:
            self._schedule_all()

    def _analyzer_ready(self) -> AnalyzerEngine:
        """
        Return the analyzer, building it the first time.

        :return: the shared Presidio analyzer
        """
        # building it loads the language model, which is slow, so it has its own lock and the window stays free
        with self._analyzer_lock:
            if self._analyzer is None:
                started = time.monotonic()
                log.info("loading the language model")
                self._loading_models = True
                try:
                    self._analyzer = build_analyzer()
                finally:
                    self._loading_models = False
                self._use_findings_store()
                self._detector_warning = missing_detectors_message(self._analyzer)
                if self._detector_warning:
                    log.warning(self._detector_warning)
                log.info("detectors %s ready in %.1f s", self._analyzer.active_detectors, time.monotonic() - started)
            return self._analyzer

    def _preview_tools(self) -> tuple[ToolBox, Masker]:
        """
        Return the tools and the masker used to show the model's view of a file. They keep no conversation.

        :return: a read-only toolbox and a masker, both with the current rules
        """
        # build them once for these rules; the masker lives in memory only
        if self._preview is None:
            masker = Masker(
                self._analyzer_ready(),
                SessionStore("preview"),
                cache=self._cache,
                report_work=False,
                **self._rules.masker_options(),
            )
            self._preview = (ToolBox(self._root, self._rules), masker)
        return self._preview

    @staticmethod
    def _read_for_model(tools: ToolBox, path: str, text: str | None) -> tuple[str, tuple[str, ...] | None]:
        """
        Read a file as the model would, and tell which entities are masked in it.

        :param tools: the toolbox to read with
        :param path: the file, relative to the working folder
        :param text: the text of the editor instead of the file, or None
        :return: the content, and ``("SECRET",)`` for a file sent clear except secrets or None for the usual masking
        :raises ToolError: if the file cannot be read as text
        """
        # the toolbox remembers whether the level of the file leaves only the secrets to mask
        tools.last_secrets_only = False
        content = tools.read_as_model(path, text)
        return content, ("SECRET",) if tools.last_secrets_only else None

    def _stamp(self, path: str) -> tuple[int, int, int] | None:
        """
        Describe the version of a file for the background analysis: it changes when the file or the rules change.

        :param path: the file, relative to the working folder
        :return: modification time, size and version of the rules, or None if the file is gone
        """
        # only the metadata is read, never the content
        try:
            status = (self._root / path).stat()
        except OSError:
            return None
        return status.st_mtime_ns, status.st_size, self._rules_version

    def _analyzable(self) -> list[str]:
        """
        List the files worth analyzing in the background, in tree order: the ones the model can read as text.

        :return: the paths relative to the working folder; level 1 and 2 files (hidden, structure only), noisy
            folders and files over ``MAX_ANALYZED_BYTES`` are left out
        """
        # classify the tree without reading it, then keep the files that the model may see
        paths: list[str] = []
        for entry in classify_tree(self._rules, self._root, skip=NOISY_NAMES):
            if entry["is_dir"] or entry["level"] == Level.HIDDEN:
                continue
            if entry["level"] == Level.STRUCTURE:
                continue
            paths.append(entry["path"])
        return paths

    def _background_rank(self, path: str, stamp: tuple[int, int, int]) -> tuple[int, int]:
        """
        Order the files of the background analysis: the instructions of the project first, then the most recent.

        :param path: the file, relative to the working folder
        :param stamp: what ``_stamp`` returned for it
        :return: a key that sorts the most useful file first
        """
        # a recent change is a good guess of what the model will read next
        return (0 if Path(path).name in FIRST_ANALYZED_NAMES else 1, -stamp[0])

    def _schedule_all(self) -> None:
        """
        Enqueue every file of the project that was not analyzed in its present version, the most useful first.
        Files over ``MAX_BACKGROUND_BYTES`` are left out: they are masked when the chat reads them. A file that is
        current costs one ``stat``, so a rescan every few seconds is cheap.

        :return: nothing
        """
        # find the files the model may read as text and still need an analysis, with their stamps
        try:
            waiting: list[tuple[str, tuple[int, int, int]]] = []
            for path in self._analyzable():
                stamp = self._stamp(path)
                if stamp is not None and stamp[1] <= MAX_BACKGROUND_BYTES and not self._worker.is_current(path):
                    waiting.append((path, stamp))
        except OSError:
            return

        # the queue keeps the order of arrival inside a priority, so the best file goes in first
        for path, _ in sorted(waiting, key=lambda item: self._background_rank(*item)):
            self._worker.enqueue(path)

    def _analyze_file(self, path: str) -> None:
        """
        Fill the cache with the findings of a file, as the model would read it. Files that are not text are skipped.

        :param path: the file, relative to the working folder
        :return: nothing
        """
        # big files and files that are not text are not analyzed; the folder is noted, because it can change meanwhile
        root = self._root
        file = root / path
        try:
            if file.stat().st_size > MAX_ANALYZED_BYTES:
                return
            if self._worker_tools is None:
                self._worker_tools = ToolBox(self._root, self._rules)
            content, only = self._read_for_model(self._worker_tools, path, None)
        except (OSError, ToolError):
            return

        # the analyzer keeps the findings by paragraph; the masker is the one of the preview, so the entities match;
        # the models load before the lock is taken, so the window is not blocked meanwhile
        self._analyzer_ready()
        with self._lock:
            if self._root != root:
                return
            masker = self._preview_tools()[1]

        # one paragraph at a time, the same pieces the masker caches, so a chat turn that starts meanwhile waits for at
        # most one paragraph instead of the rest of a big file
        for _, paragraph in split_paragraphs(content):
            if not self._worker.wait_while_held():
                return
            masker.analyze(paragraph, only)

    def _new_gateway(self, client: Any) -> Gateway:
        """
        Create the gateway of a session with the current rules, asking the user through the window.

        :param client: the model client
        :return: the gateway
        """
        # the confirmation and the local output go to the window; the tools tell the observer about each call
        gateway = assemble_gateway(
            self._root,
            self._rules,
            client,
            self._model,
            None,
            self._confirm,
            self._show_local,
            self._analyzer_ready(),
            self._base_dir,
            self._build_tools,
            self._cache,
            provider=self._provider,
        )

        # the model settings chosen in the window
        self._settings.apply(gateway)
        gateway.ask_continue = self._ask_continue
        gateway.ask_unmasked = lambda warning: self._confirm("unmasked", "names", warning)
        gateway.on_compact = self._compacted
        gateway.on_flow = self._record_flow
        return gateway

    def _build_tools(self, root: Path, rules: Rules, confirm: Any, show_local: Any) -> ObservedToolBox:
        """
        Create the tools of a conversation of the window.

        :param root: the working folder
        :param rules: the rules in force
        :param confirm: asks the user before an action
        :param show_local: where the full output of a command goes for the user
        :return: the tools, which show in the window the pictures that the code makes
        """
        tools = ObservedToolBox(root, rules, confirm, show_local, self._observer, self._checkpoints)
        tools.show_images = self._show_images
        return tools

    def _ask_continue(self, rounds: int) -> bool:
        """
        Ask the user whether the model may keep using tools after it used all its rounds for one message.

        :param rounds: the rounds used so far
        :return: true if the user allows another batch
        """
        # the same card as for a change, with its own text; it is never remembered for the session
        text = f"The model used {rounds} rounds of tools on this message and is not done yet.\nLet it continue?"
        return self._confirm("continue", "more tool rounds", text)

    def _compacted(self, count: int) -> None:
        """
        Tell the window that older messages were replaced by a summary.

        :param count: how many messages were summarized
        :return: nothing
        """
        # drawn as a note in the chat, and kept with the saved chat
        self._observer.emit({"type": "compacted", "count": count})

    def _mask_for_display(self, text: str) -> str:
        """
        Mask a text with the masker of the conversation, to show it in the list of runs.

        :param text: a text in clear text
        :return: the masked text
        """
        # before the first gateway exists there is nothing to mask with
        gateway = self._gateway
        return gateway.masker.mask(text) if gateway is not None else text

    def _confirm(self, action: str, path: str, preview: str) -> bool:
        """
        Ask the user, through the window, to allow a change or a command. The agent thread waits for the answer.

        :param action: ``create``, ``overwrite``, ``edit``, ``move``, ``copy``, ``trash``, ``run``, ``output``, ``tool``,
            ``git``, ``continue`` or ``unmasked``
        :param path: the file, or the tool that runs the code
        :param preview: a diff or the code, in clear text, for the user only
        :return: True only if the user allows before the timeout
        """
        # read-only mode refuses at once everything that changes files or runs code; the output of code and a send
        # without the detectors are in no group, so no mode allows them
        group = AUTO_GROUPS.get(action, action)
        if self._read_only and action in AUTO_GROUPS:
            self._observer.annotate("read-only mode")
            log.info("denied by read-only mode: %s", group)
            self._record_flow({"step": "asked", "group": group, "outcome": "read-only"})
            return False

        # a kind of action the user allowed for the session needs no question; the sandbox limits stay in force
        if group in self._auto_allow or (group == TOOL_GROUP and is_allowed(self._root, path)):
            log.info("allowed without asking: %s", group)
            self._record_flow({"step": "asked", "group": group, "outcome": "automatic"})
            return True

        # register the question and show it
        confirm_id = str(next(self._pending_ids))
        pending = PendingConfirmation()
        with self._lock:
            self._pending[confirm_id] = pending
        self._observer.annotate("waiting for you")
        self._record_flow({"step": "asked", "group": group, "outcome": "waiting"})
        event = {"type": "confirm", "id": confirm_id, "action": action, "path": path, "preview": preview}
        if group == TOOL_GROUP:
            event["can_remember"] = not path.endswith(NOT_REMEMBERED)
        self._observer.emit(event)

        # no answer in time means no
        started = time.monotonic()
        log.info("waiting for the user to allow: %s %s", action, "code" if action == "run" else "a file change")
        answered = pending.event.wait(self._confirm_timeout)
        with self._lock:
            self._pending.pop(confirm_id, None)
        outcome = ("allowed" if pending.allow else "denied") if answered else "no answer, denied"
        if answered and pending.allow and pending.remember:
            if group == TOOL_GROUP:
                allow_command(self._root, path)
                outcome += ", and this command from now on"
            else:
                self._auto_allow.add(group)
                outcome += f", and all {group} for this session"
        log.info("user answer after %.1f s: %s", time.monotonic() - started, outcome)
        allowed = answered and pending.allow
        self._record_flow({"step": "asked", "group": group, "outcome": "allowed" if allowed else "denied"})
        return answered and pending.allow

    def _show_local(self, title: str, text: str) -> None:
        """
        Show the full output of a command to the user only.

        :param title: what the output is
        :param text: the output in clear text
        :return: nothing
        """
        # a local event: it never enters the conversation
        self._observer.emit({"type": "local", "title": title, "text": text})
        self._record_flow({"step": "local", "title": title, "clear": text})

    def _show_images(self, images: list[tuple[str, bytes]]) -> None:
        """
        Show the pictures a command made to the user only.

        :param images: ``(name, content)`` of each picture, PNG or SVG
        :return: nothing
        """
        # data URLs: nothing is written to disk, and a picture in an <img> cannot run the script an SVG may hold
        found = []
        for name, content in images:
            kind = "image/svg+xml" if name.lower().endswith(".svg") else "image/png"
            found.append({"name": name, "src": f"data:{kind};base64,{base64.b64encode(content).decode('ascii')}"})
        self._observer.emit({"type": "images", "images": found})

    def _run_turn(self, message: str) -> None:
        """
        Run one conversation turn, reporting the answer or the failure as events. Runs in a background thread.

        :param message: the user message in clear text
        :return: nothing
        """
        # the gateway is created on the first message, which needs the API key
        log.info("message received, %d characters", len(message))
        try:
            if self._gateway is None:
                started = time.monotonic()
                self._settings.check_ready(self._provider)
                self._gateway = self._new_gateway(self._client_factory())
                if self._resume is not None:
                    self._gateway.history = self._resume
                    self._resume = None
                log.info("session ready in %.1f s", time.monotonic() - started)

            # a Stop pressed while the session was getting ready ends the turn before anything is sent
            with self._lock:
                if self._stop_requested:
                    raise TurnCancelled
            answer = self._gateway.send(message)
            if not answer.strip():
                answer = "The model sent an empty answer. Ask again, or choose another model in the settings."
            restored = self._gateway.last_restored
            self._observer.emit(
                {"type": "assistant", "text": answer, "restored": restored, "meta": self._gateway.last_stats}
            )
        except TurnCancelled:
            self._record_flow({"step": "ended", "outcome": "stopped"})
            self._observer.emit({"type": "stopped"})
        except Exception as error:  # noqa: BLE001 - any failure must reach the window as a message
            log.warning("turn failed: %s\n%s", type(error).__name__, "".join(traceback.format_tb(error.__traceback__)))
            provider = self._gateway.provider if self._gateway is not None else self._provider
            self._record_flow({"step": "ended", "outcome": "failed"})
            self._observer.emit({"type": "error", "text": describe_error(error, provider)})
        finally:
            self._save_chat()
            with self._lock:
                self._busy = False
            self._observer.emit({"type": "done"})
            log.info("turn closed")
