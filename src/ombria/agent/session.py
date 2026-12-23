"""Session assembly and descriptions: what every frontend needs to start a chat and to report on it."""

import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from presidio_analyzer import AnalyzerEngine

from ombria.agent.connectors import Connectors, shared_connectors
from ombria.agent.gateway import Gateway
from ombria.agent.providers import DEFAULT_PROVIDER, Provider
from ombria.agent.tools import Confirm, ShowLocal, ToolBox
from ombria.core.masking import (
    DEFAULT_BASE_DIR,
    FindingsCache,
    Masker,
    SessionStore,
    build_analyzer,
    missing_detectors_message,
    purge_stale,
)
from ombria.core.policy import Level, Rules, summarize_counts

# A session mapping left by a window that did not close is deleted once it is this old.
STALE_SESSION_SECONDS = 24 * 3600


def assemble_gateway(
    workdir: Path,
    rules: Rules,
    client: Any,
    model: str,
    effort: str | None,
    confirm: Confirm,
    show_local: ShowLocal,
    analyzer: AnalyzerEngine | None = None,
    base_dir: Path | None = DEFAULT_BASE_DIR,
    tools_factory: Callable[[Path, Rules, Confirm, ShowLocal], ToolBox] = ToolBox,
    cache: FindingsCache | None = None,
    connectors: Connectors | None = None,
    provider: Provider = DEFAULT_PROVIDER,
) -> Gateway:
    """
    Wire a masker, the tools and a client into the gateway of a new session. Shared by the CLI and the desktop app.

    :param workdir: the working folder
    :param rules: the resolved rules of the session
    :param client: an OpenAI-compatible client, see ``build_client``
    :param model: the model name, as the provider writes it
    :param effort: reasoning effort, or None for the model default
    :param confirm: asked before every change or command
    :param show_local: receives the output of commands, for the user only
    :param analyzer: the Presidio analyzer, or None to build one
    :param base_dir: where the session mapping is saved, or None to keep it in memory
    :param tools_factory: creates the tools from ``(workdir, rules, confirm, show_local)``
    :param cache: where the masker remembers the findings of the analyzer, shared with the window, or None
    :param connectors: the MCP servers to offer, or None for the ones in ``~/.ombria/mcp.json``
    :param provider: the service the client talks to
    :return: the gateway
    """
    # remove the mapping of sessions that ended badly, then create the masker of this session
    if base_dir is not None:
        purge_stale(base_dir, STALE_SESSION_SECONDS)
    store = SessionStore(uuid.uuid4().hex, base_dir)
    analyzer = analyzer or build_analyzer()
    warning = missing_detectors_message(analyzer)
    if warning:
        print(f"warning: {warning}", file=sys.stderr)
    masker = Masker(analyzer, store, cache=cache, **rules.masker_options())

    # connect the masker, the tools and the client
    tools = tools_factory(workdir, rules, confirm, show_local)
    servers = connectors if connectors is not None else shared_connectors()
    if servers is not None:
        tools.add_connectors(servers)
    return Gateway(masker, client, model, effort=effort, provider=provider, tools=tools)


def summary_parts(gateway: Gateway) -> dict[Level, list[str]]:
    """
    List, by level, what was protected in the session. Counts only, never values.

    :param gateway: the gateway of the session
    :return: for each of the levels 1 to 3, the number of masked values per category and of files withheld
    """
    # group the masked values by level, and add the files that were hidden or only described
    summary = summarize_counts(gateway.masker.counts())
    withheld = gateway.tools.withheld if gateway.tools is not None else {}
    parts: dict[Level, list[str]] = {}
    for level in (Level.HIDDEN, Level.STRUCTURE, Level.MASKED):
        parts[level] = [f"{label} {number}" for label, number in summary.get(level, {}).items()]
        if withheld.get(level):
            parts[level].append(f"files {'hidden' if level == Level.HIDDEN else 'described only'} {withheld[level]}")
    return parts


def format_request(gateway: Gateway) -> list[str]:
    """
    Describe the messages of the last call to the provider, exactly as they left the computer.

    :param gateway: the gateway that made the call
    :return: one line per message and per tool call
    """
    # show every message as it was sent
    lines = []
    for message in gateway.last_request:
        lines.append(f"[{message['role']}] {message['content']}")
        lines += [
            f"  tool call: {call['function']['name']} {call['function']['arguments']}"
            for call in message.get("tool_calls", [])
        ]
    return lines
