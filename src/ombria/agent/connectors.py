"""Connect to MCP servers (Gmail, Calendar, ...) started on this computer, and offer their tools to the model.

The servers are listed in ``~/.ombria/mcp.json``, never in a project folder, because every entry is a program that
is started with the rights of the user. What a tool returns goes to the model like any other result, so it is masked,
unless the user gives the server a level: ``hidden`` starts nothing and offers nothing, ``masked`` is the default, and
``clear`` masks only the secrets, for a server whose answers hold nothing private. A server with ``folders`` is
offered only to the sessions whose working folder is one of them or inside one, so a server made for a project does
not appear in the others. An entry with ``"enabled": false`` is kept in the file but not started.

The user adds a server by hand, with ``ombria new-connector`` (a small server made from a safe skeleton, inside the
project and protected from the model), or from the app. The model never changes this file: it is outside every
project, and the sandbox cannot write it.
"""

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import sys
import threading
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ombria.agent.connector_review import review_script
from ombria.config.files import CONFIG_DIR
from ombria.policy.rules import PATH_KEYS, Level, RulesError, add_protected_path, load_rules

CONNECTORS_ENV = "OMBRIA_MCP_CONFIG"
CONNECTORS_PATH = CONFIG_DIR / "mcp.json"

# seconds allowed to start one server and list its tools, and to run one call
START_TIMEOUT = 40.0
CALL_TIMEOUT = 90.0

# a result is cut after this many characters, like a file read
MAX_RESULT_CHARS = 20_000

# the name of a tool as the model sees it: server and tool, joined, in the characters every provider accepts
UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_-]")
MAX_NAME_CHARS = 64

# the name of a server written by the user: short, so the names of its tools stay readable
SERVER_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")

# arguments that, as free text, could let the model choose a command, a file or an address: worth a look
RISKY_ARGUMENTS = frozenset(
    {"argv", "args", "cmd", "code", "command", "exec", "file", "filename", "path", "script", "shell", "sql", "url"}
)

# the files of an entry that are programs the user may want to protect: scripts, not interpreters
SCRIPT_SUFFIXES = frozenset({".js", ".mjs", ".py", ".rb", ".sh", ".ts"})

# where ``new-connector`` puts a new server, inside the project
NEW_CONNECTOR_FOLDER = "scripts"

# the virtual environment next to a script, used when it exists, for a connector that needs packages
SCRIPT_VENV = ".venv"

# the documents about connectors shipped with this program, shown in the app
CONNECTOR_DOCUMENTS = {"brief": "connector_brief.md", "recipes": "connector_recipes.md"}

log = logging.getLogger(__name__)


class ConnectorError(Exception):
    """Raised when a call to a server fails; the message may be shown to the model, so it holds no secrets."""


def connector_level(value: Any) -> Level:
    """
    Read the level of a server from its entry in the configuration.

    The levels are those of the files, but a result is a text with no structure to describe, so level 2 does not exist
    here.

    :param value: the ``level`` of the entry: ``hidden``, ``masked``, ``clear`` or 1, 3, 4; None means masked
    :return: the level
    :raises ConnectorError: if the value is not one of those, so a mistake never opens a server
    """
    # a missing value is the safe default, anything unknown is refused
    if value is None:
        return Level.MASKED
    key = f"level{value}" if isinstance(value, int) and not isinstance(value, bool) else str(value).strip().lower()
    level = PATH_KEYS.get(key)
    if level is None or level == Level.STRUCTURE:
        raise ConnectorError("the level of a server is hidden, masked or clear")
    return level


def connector_folders(value: Any) -> tuple[Path, ...]:
    """
    Read the folders of a server from its entry in the configuration.

    :param value: the ``folders`` of the entry: a list of paths, ``~`` allowed; None means every folder
    :return: the resolved folders, or nothing when the server is for every folder
    :raises ConnectorError: if the value is not a non-empty list of paths, so a mistake never opens a server everywhere
    """
    # a missing value is "everywhere", an empty or wrong one is refused
    if value is None:
        return ()
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item.strip() for item in value):
        raise ConnectorError("the folders of a server are a list of paths")
    return tuple(Path(item).expanduser().resolve() for item in value)


@dataclass
class ConnectorTool:
    """
    One tool of one server.

    :ivar name: the name the model uses
    :ivar server: the name of the server in the configuration
    :ivar tool: the name of the tool on that server
    :ivar description: what it does
    :ivar parameters: the JSON schema of its arguments
    :ivar read_only: True when it only reads; any other tool is confirmed by the user before it runs
    :ivar level: what the model sees of a result: masked, or clear with only the secrets masked
    :ivar folders: the working folders it is offered in, each with what is inside it; empty for every folder
    """

    name: str
    server: str
    tool: str
    description: str
    parameters: dict[str, Any]
    read_only: bool
    level: Level = Level.MASKED
    folders: tuple[Path, ...] = ()

    def offered_in(self, root: Path) -> bool:
        """
        Tell whether the tool is offered to a session working in a folder.

        :param root: the resolved working folder of the session
        :return: True when the tool has no folders, or the working folder is one of them or inside one
        """
        # a project server is for its own folder and what is under it
        return not self.folders or any(root.is_relative_to(folder) for folder in self.folders)


@dataclass
class Connectors:
    """
    The servers of the user, started in a background thread with their own event loop.

    :ivar config: the ``servers`` of the configuration file
    :ivar tools: the tools found, after ``start``
    :ivar failed: the names of the servers that did not start
    :ivar hidden: the names of the servers the user set to level 1, which were not started
    """

    config: dict[str, dict[str, Any]]
    tools: list[ConnectorTool] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    hidden: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        """
        Prepare the loop; nothing is started yet.

        :return: nothing
        """
        # one thread runs every server, because the protocol library is asynchronous
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._closing: asyncio.Event | None = None
        self._lifetime: Any = None
        self._sessions: dict[str, Any] = {}
        self._by_name: dict[str, ConnectorTool] = {}

    def start(self) -> None:
        """
        Start every server and list its tools. A server that fails is skipped and its name is kept in ``failed``.

        :return: nothing
        """
        # run the loop in its own thread, then start the servers inside it
        if self._loop is not None:
            return
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="connectors", daemon=True)
        self._thread.start()
        ready = threading.Event()
        self._lifetime = asyncio.run_coroutine_threadsafe(self._live(ready), self._loop)
        ready.wait()
        self._by_name = {tool.name: tool for tool in self.tools}

    async def _live(self, ready: threading.Event) -> None:
        """
        Start the servers and keep them open until ``close``, all in one task.

        The protocol library closes a server only from the task that opened it, so the same task opens and closes.

        :param ready: set when every server has been tried
        :return: nothing
        """
        # open, tell the caller, then wait for the order to close; leaving the block stops every server
        self._closing = asyncio.Event()
        try:
            async with AsyncExitStack() as stack:
                await self._start_all(stack)
                ready.set()
                await self._closing.wait()
        finally:
            ready.set()

    async def _start_all(self, stack: AsyncExitStack) -> None:
        """
        Start each server in turn.

        :param stack: where the open servers are kept until they are closed
        :return: nothing
        """
        # a broken server must not stop the others; one set to hidden is not even started
        for server, entry in self.config.items():
            try:
                level = connector_level(entry.get("level"))
                folders = connector_folders(entry.get("folders"))
                if level == Level.HIDDEN or not connector_enabled(entry):
                    self.hidden.append(server)
                    continue
                async with asyncio.timeout(START_TIMEOUT):
                    await self._start_one(stack, server, entry, level, folders)
            except Exception as error:  # noqa: BLE001 - any failure of a server means "skip it"
                self.failed.append(server)
                log.warning("connector %s did not start (%s)", server, type(error).__name__)

    async def _start_one(
        self, stack: AsyncExitStack, server: str, entry: dict[str, Any], level: Level, folders: tuple[Path, ...]
    ) -> None:
        """
        Start one server, initialize the session and list its tools.

        :param stack: where the open server is kept until it is closed
        :param server: the name in the configuration
        :param entry: ``command``, ``args``, ``env``, and the optional ``read_only`` and ``blocked`` tool names
        :param level: the level of its results, never hidden here
        :param folders: the working folders it is offered in, or nothing for every folder
        :return: nothing
        """
        # imported here so the rest of the program does not need the library to be loaded
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        # start the program with its own variables added to the safe defaults of the library
        parameters = StdioServerParameters(
            command=entry["command"], args=list(entry.get("args", [])), env=entry.get("env")
        )
        read, write = await stack.enter_async_context(stdio_client(parameters))
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        listing = await session.list_tools()

        # keep the tools that are not blocked, and mark the ones that only read
        self._sessions[server] = session
        trusted_reads = set(entry.get("read_only", []))
        blocked = set(entry.get("blocked", []))
        for tool in listing.tools:
            if tool.name in blocked:
                continue
            hint = getattr(tool.annotations, "readOnlyHint", None) is True
            name = UNSAFE_NAME.sub("_", f"{server}__{tool.name}")[:MAX_NAME_CHARS]
            self.tools.append(
                ConnectorTool(
                    name,
                    server,
                    tool.name,
                    tool.description or "",
                    tool.inputSchema or {"type": "object"},
                    hint or tool.name in trusted_reads,
                    level,
                    folders,
                )
            )

    def describe(self, roots: tuple[Path, ...] = ()) -> list[dict[str, Any]]:
        """
        Describe the servers of the configuration and what each offers, by name only: no result, no description.

        :param roots: working folders whose rules are also checked for the scripts of a server, besides its folders; the
            first is the folder of the session
        :return: one entry per server, with ``server``, ``here`` (True when it is offered in the first of ``roots``, or
            in every folder), ``status`` (``ready``, ``failed``, ``hidden`` or ``off``),
            ``level`` (the number, or None when the entry is not valid), the number of its ``folders`` (0 for every
            folder), the ``command`` that starts it, its ``tools``, each with ``name`` and ``read_only``, and the
            ``warnings`` of :func:`connector_warnings`
        """
        # the status comes from the start, the level from the entry, and an entry with a wrong level has none
        rows = []
        for server, entry in self.config.items():
            try:
                level: int | None = int(connector_level(entry.get("level")))
            except ConnectorError:
                level = None
            status = "failed" if server in self.failed else "hidden" if server in self.hidden else "ready"
            if not connector_enabled(entry):
                status = "off"
            tools = [tool for tool in self.tools if tool.server == server]
            folders = entry.get("folders")
            try:
                scope = connector_folders(folders)
            except ConnectorError:
                scope = ()
            here = not scope or not roots or any(roots[0].is_relative_to(folder) for folder in scope)
            rows.append(
                {
                    "server": server,
                    "here": here,
                    "status": status,
                    "level": level,
                    "folders": len(folders) if isinstance(folders, list) else 0,
                    "command": connector_command(entry),
                    "tools": [{"name": tool.name, "read_only": tool.read_only} for tool in tools],
                    "warnings": connector_warnings(entry, tools, roots),
                }
            )
        return rows

    def call(self, name: str, arguments: dict[str, Any], cancel: threading.Event | None = None) -> str:
        """
        Run a tool and return its text.

        :param name: the name the model uses
        :param arguments: the arguments in clear text
        :param cancel: set by the user to stop waiting
        :return: the text of the result, cut when long
        :raises ConnectorError: if the tool is unknown, fails, times out or the user stops it
        """
        # send the call to the loop and wait in short steps, so the Stop button works
        tool = self._by_name.get(name)
        if tool is None or self._loop is None:
            raise ConnectorError(f"unknown connector tool '{name}'")
        future = asyncio.run_coroutine_threadsafe(
            self._sessions[tool.server].call_tool(tool.tool, arguments), self._loop
        )
        waited = 0.0
        while True:
            try:
                result = future.result(timeout=0.2)
                break
            except TimeoutError:
                waited += 0.2
                if cancel is not None and cancel.is_set():
                    future.cancel()
                    raise ConnectorError("stopped by the user") from None
                if waited >= CALL_TIMEOUT:
                    future.cancel()
                    raise ConnectorError("the server did not answer in time") from None
            except Exception as error:  # noqa: BLE001 - protocol errors become a message for the model
                raise ConnectorError(f"{tool.server} failed ({type(error).__name__})") from None

        # the text blocks are the answer; anything else is only mentioned
        parts = [
            block.text if getattr(block, "type", "") == "text" else f"[{block.type} omitted]"
            for block in result.content
        ]
        text = "\n".join(parts)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + f"\n... truncated, {len(text) - MAX_RESULT_CHARS} more characters"
        if result.isError:
            raise ConnectorError(text or f"{tool.server} reported an error")
        return text

    def close(self) -> None:
        """
        Stop every server.

        :return: nothing
        """
        # tell the task that opened the servers to close them, wait for it, then stop the loop
        if self._loop is None:
            return
        try:
            if self._closing is not None:
                self._loop.call_soon_threadsafe(self._closing.set)
            self._lifetime.result(timeout=10)
        except Exception:  # noqa: BLE001 - closing is best effort
            log.warning("connectors did not close cleanly")
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._loop = None


def connectors_config_path() -> Path:
    """
    Tell where the list of servers is.

    :return: ``~/.ombria/mcp.json``, or the file named by ``OMBRIA_MCP_CONFIG``
    """
    # the variable lets a test or a second setup use another file
    return Path(os.environ.get(CONNECTORS_ENV, CONNECTORS_PATH))


def connector_enabled(entry: dict[str, Any]) -> bool:
    """
    Tell whether a server is turned on.

    :param entry: its entry in the configuration
    :return: False only when the entry says ``"enabled": false``
    """
    # only an explicit false turns a server off, so the entries of other clients keep working
    return entry.get("enabled", True) is not False


def connector_command(entry: dict[str, Any]) -> str:
    """
    Write the command that starts a server, as the user would type it; its variables are never shown.

    :param entry: its entry in the configuration
    :return: the program and its arguments, quoted when needed
    """
    # quoted like a shell would need it, so the user can read and copy it
    return shlex.join([str(entry.get("command", "")), *(str(item) for item in entry.get("args", []))])


def connector_scripts(entry: dict[str, Any]) -> list[Path]:
    """
    Find the files a server runs: its program, and the files named in its arguments that are scripts.

    The folders are resolved but not the file itself, so the Python of a virtual environment, a link to the system
    one, keeps the path inside the project that can be protected.

    :param entry: its entry in the configuration
    :return: the paths of the files that exist
    """
    # the program always, an argument when it has the suffix of a script; an option such as --flag is skipped
    found = []
    for index, item in enumerate([entry.get("command"), *entry.get("args", [])]):
        if not isinstance(item, str) or item.startswith("-"):
            continue
        path = Path(item).expanduser()
        if (index == 0 or path.suffix.lower() in SCRIPT_SUFFIXES) and path.is_file():
            found.append(path.parent.resolve() / path.name)
    return found


def protection_target(file: Path, project: Path) -> Path:
    """
    Choose what to protect so the model cannot change a file a server runs: the file, or the whole virtual
    environment it belongs to, whose packages run too.

    :param file: a file of :func:`connector_scripts`, inside the project
    :param project: the resolved project
    :return: the file or the folder, relative to the project
    """
    # a file inside a .venv folder protects that folder
    relative = file.relative_to(project)
    for depth, part in enumerate(relative.parts[:-1]):
        if part == SCRIPT_VENV:
            return Path(*relative.parts[: depth + 1])
    return relative


def protect_connector(entry: dict[str, Any], project: Path) -> list[str]:
    """
    Protect, in the project, every file a server runs from there, so the model can read them but never change them.

    :param entry: the entry of the server
    :param project: the project
    :return: the globs that were added
    :raises RulesError: if ``.ombria.toml`` cannot be changed safely
    """
    # only the files inside the project; the others are not the model's to change anyway
    project = project.resolve()
    added = []
    for file in connector_scripts(entry):
        if file.is_relative_to(project):
            glob = add_protected_path(project, protection_target(file, project))
            if glob is not None:
                added.append(glob)
    return added


def connector_warnings(entry: dict[str, Any], tools: list[ConnectorTool], roots: tuple[Path, ...] = ()) -> list[str]:
    """
    List what the user should look at in a server: nothing here stops it, the user decides.

    The checks: a server offered in every project; a script inside a project that the model could change (it is not
    in ``[protected]``), which would let the model run its own code outside the sandbox; a tool that takes a command,
    a path, a URL or code as free text, which lets the model choose what it does.

    :param entry: its entry in the configuration
    :param tools: its tools, after the start; empty when it did not start
    :param roots: working folders whose rules are also checked for its scripts, besides its own folders
    :return: one short sentence per warning
    """
    # a server for every project sees every project
    warnings = []
    try:
        folders = connector_folders(entry.get("folders"))
    except ConnectorError:
        folders = ()
    if not folders:
        warnings.append("offered in every project: add folders to limit it")

    # a file inside a project must be protected, or the model could rewrite it and run its own code
    for script in connector_scripts(entry):
        for project in (*folders, *roots):
            if not script.is_relative_to(project):
                continue
            relative = script.relative_to(project).as_posix()
            try:
                protected = load_rules(project).is_protected(relative)
            except RulesError:
                protected = False
            if not protected:
                warnings.append(f"{relative} is not protected in {project.name}: the model could change it")
            break

    # what the code of a Python script does that is worth a look
    for script in connector_scripts(entry):
        if script.suffix == ".py":
            warnings.extend(f"{script.name}, {finding}" for finding in review_script(script))

    # an argument named like a command, a path or an address, written as free text, lets the model choose it
    for tool in tools:
        properties = tool.parameters.get("properties", {})
        risky = sorted(
            name
            for name, schema in (properties.items() if isinstance(properties, dict) else [])
            if name.lower() in RISKY_ARGUMENTS
            and isinstance(schema, dict)
            and "enum" not in schema
            and schema.get("type", "string") in ("string", "array")
        )
        if risky:
            warnings.append(f"{tool.tool} takes free text as {', '.join(risky)}: check what it lets the model reach")
    return warnings


def load_connector_config(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """
    Read the list of servers.

    :param path: the file, or None for the one of ``connectors_config_path``
    :return: the servers by name; empty when the file is missing or not valid
    """
    # accept both the key used by this program and the one used by other MCP clients
    path = path or connectors_config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    servers = data.get("servers", data.get("mcpServers", {})) if isinstance(data, dict) else {}
    return {
        name: entry
        for name, entry in servers.items()
        if isinstance(entry, dict) and isinstance(entry.get("command"), str)
    }


def _read_config_file(path: Path) -> tuple[dict[str, Any], str]:
    """
    Read the whole configuration file, to change it.

    :param path: the file
    :return: its content, and the key that holds the servers (``servers``, or ``mcpServers`` when the file uses it)
    :raises ConnectorError: if the file exists but is not a valid JSON object, so it is never overwritten by mistake
    """
    # a missing file is an empty one; a broken one is left to the user
    if not path.exists():
        return {}, "servers"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConnectorError(f"{path} is not valid JSON: fix it by hand first") from None
    if not isinstance(data, dict):
        raise ConnectorError(f"{path} is not a JSON object: fix it by hand first")
    key = "mcpServers" if "mcpServers" in data and "servers" not in data else "servers"
    if not isinstance(data.get(key, {}), dict):
        raise ConnectorError(f"{path}: {key} is not an object: fix it by hand first")
    return data, key


def _write_config_file(path: Path, data: dict[str, Any]) -> None:
    """
    Write the configuration file whole, readable only by the user.

    :param path: the file
    :param data: its new content
    :return: nothing
    """
    # a temporary file next to it, then a rename, so a crash never leaves half a file
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, path)


def save_connector(name: str, entry: dict[str, Any], path: Path | None = None) -> None:
    """
    Add a server to the configuration, or replace the one with the same name; the other servers are kept.

    :param name: the name of the server, which starts the names of its tools
    :param entry: ``command``, ``args`` and the optional keys of an entry
    :param path: the file, or None for the one of ``connectors_config_path``
    :return: nothing
    :raises ConnectorError: if the name, the entry or the file is not valid
    """
    # check what is written, so the file never holds an entry that cannot start
    if not SERVER_NAME.fullmatch(name):
        raise ConnectorError("the name of a server is a letter, then letters, digits, - or _, at most 32")
    if not isinstance(entry.get("command"), str) or not entry["command"]:
        raise ConnectorError("a server needs a command")
    connector_level(entry.get("level"))
    connector_folders(entry.get("folders"))

    # change only this entry
    path = path or connectors_config_path()
    data, key = _read_config_file(path)
    data.setdefault(key, {})[name] = entry
    _write_config_file(path, data)


def connector_document(kind: str) -> str:
    """
    Give a document about connectors shipped with this program: the brief for a model that writes the actions of one,
    or the recipes for the common services.

    :param kind: ``brief`` or ``recipes``
    :return: the text, in Markdown
    :raises ConnectorError: if the kind is not one of those
    """
    # files of the package, so the app and the documentation show the same text
    name = CONNECTOR_DOCUMENTS.get(kind)
    if name is None:
        raise ConnectorError(f"no document named {kind}")
    return Path(__file__).with_name(name).read_text(encoding="utf-8")


def change_connector(name: str, enabled: bool | None = None, remove: bool = False, path: Path | None = None) -> None:
    """
    Turn a server on or off, or remove it from the configuration.

    :param name: the name of the server
    :param enabled: True or False to turn it on or off; None to leave it
    :param remove: True to remove the entry
    :param path: the file, or None for the one of ``connectors_config_path``
    :return: nothing
    :raises ConnectorError: if the server is not in the file, or the file is not valid
    """
    # the server must be there
    path = path or connectors_config_path()
    data, key = _read_config_file(path)
    servers = data.get(key, {})
    if not isinstance(servers.get(name), dict):
        raise ConnectorError(f"no server named {name} in {path}")

    # off is written as false; on removes the key, the default
    if remove:
        del servers[name]
    elif enabled is False:
        servers[name]["enabled"] = False
    elif enabled is True:
        servers[name].pop("enabled", None)
    _write_config_file(path, data)


def script_entry(script: Path, root: Path) -> dict[str, Any]:
    """
    Write the entry of a server that is a script of a project, offered only in that project, with masked results.

    :param script: the script
    :param root: the project
    :return: the entry, to save with :func:`save_connector`
    """
    # a Python script runs with the virtual environment next to it when there is one, for its packages; otherwise with
    # the python3 of the user, not the one inside the environment of this program, which may be removed with it;
    # other scripts run with their own first line
    script = script.resolve()
    command, args = str(script), []
    if script.suffix == ".py":
        venv = script.parent / SCRIPT_VENV / "bin" / "python"
        found = shutil.which("python3")
        if venv.is_file():
            found = str(venv)
        elif found is None or Path(found).resolve().is_relative_to(Path(sys.prefix).resolve()):
            found = getattr(sys, "_base_executable", sys.executable)
        command, args = found, [str(script)]
    return {"command": command, "args": args, "folders": [str(root.resolve())], "level": "masked"}


def probe_connector(entry: dict[str, Any]) -> dict[str, Any]:
    """
    Start a server once, list its tools and stop it: what the user sees before adding it.

    :param entry: the entry to try
    :return: ``status`` (``ready`` or ``failed``), and ``tools``, each with ``name``, ``read_only``,
        ``description`` and ``parameters`` (the JSON schema of its arguments); also the ``warnings`` of
        :func:`connector_warnings`
    """
    # the level and the folders do not change what the server offers, so they are left out of the trial
    trial = {key: value for key, value in entry.items() if key not in ("level", "folders", "enabled")}
    connectors = Connectors({"probe": trial})
    try:
        connectors.start()
    finally:
        connectors.close()
    tools = [
        {"name": tool.tool, "read_only": tool.read_only, "description": tool.description, "parameters": tool.parameters}
        for tool in connectors.tools
    ]
    return {
        "status": "failed" if connectors.failed else "ready",
        "tools": tools,
        "warnings": connector_warnings(entry, connectors.tools),
    }


def try_connector_action(entry: dict[str, Any], action: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """
    Start a server once, run one of its actions with the arguments the user typed, and stop it.

    The answer is for the user only: it is never sent to the model, so it is not masked.

    :param entry: the entry of the server
    :param action: the name of the action on the server
    :param arguments: its arguments
    :return: ``ok`` (False when the action failed or does not exist) and ``text``, the answer or the error
    """
    # the same trial server as for listing; the call has the usual limits of time and length
    trial = {key: value for key, value in entry.items() if key not in ("level", "folders", "enabled")}
    connectors = Connectors({"probe": trial})
    try:
        connectors.start()
        tool = next((item for item in connectors.tools if item.tool == action), None)
        if connectors.failed:
            return {"ok": False, "text": "the server did not start"}
        if tool is None:
            return {"ok": False, "text": f"no action named {action}"}
        try:
            return {"ok": True, "text": connectors.call(tool.name, arguments)}
        except ConnectorError as error:
            return {"ok": False, "text": str(error)}
    finally:
        connectors.close()


def new_connector(root: Path, name: str) -> Path:
    """
    Create a small server in the project from the safe skeleton, and protect it from the model.

    :param root: the project
    :param name: the name of the server; the file is ``scripts/<name>_mcp.py``
    :return: the new file
    :raises ConnectorError: if the name is not valid or the file exists
    :raises RulesError: if ``.ombria.toml`` cannot be changed safely
    """
    # the name becomes a file name, so the same rule as a server name applies
    if not SERVER_NAME.fullmatch(name):
        raise ConnectorError("the name of a server is a letter, then letters, digits, - or _, at most 32")
    target = root / NEW_CONNECTOR_FOLDER / f"{name.replace('-', '_')}_mcp.py"
    if target.exists():
        raise ConnectorError(f"{target.relative_to(root).as_posix()} exists already")

    # the skeleton is a module of this package, so it is tested like the rest
    from ombria.agent import connector_template

    source = Path(connector_template.__file__).read_text(encoding="utf-8")
    source = source.replace('SERVER_NAME = "example"', f'SERVER_NAME = "{name}"', 1)
    source = "#!/usr/bin/env python3\n" + source
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    target.chmod(0o755)
    add_protected_path(root, target.relative_to(root))
    return target


# one set of servers for the whole program, started when first needed
_shared: Connectors | None = None
_shared_lock = threading.Lock()


def shared_connectors() -> Connectors | None:
    """
    Return the servers of the user, starting them the first time.

    :return: the connectors, or None when no server is configured
    """
    # start once, and stop the servers when the program ends
    global _shared
    with _shared_lock:
        if _shared is None:
            config = load_connector_config()
            if not config:
                return None
            import atexit

            _shared = Connectors(config)
            _shared.start()
            atexit.register(_shared.close)
        return _shared


def reset_shared_connectors() -> None:
    """
    Stop the servers of the program, so the next session starts them again from the configuration.

    A session already open keeps the tools it had; their calls fail until a new session is started.

    :return: nothing
    """
    # stop outside the lock is not needed: closing is quick and nothing else starts them meanwhile
    global _shared
    with _shared_lock:
        if _shared is not None:
            _shared.close()
        _shared = None
