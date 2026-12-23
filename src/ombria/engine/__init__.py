"""Headless Ombria agent engine built on top of the core library."""

from ombria.agent.connectors import (
    ConnectorError,
    Connectors,
    ConnectorTool,
    change_connector,
    connector_command,
    connector_document,
    connectors_config_path,
    new_connector,
    probe_connector,
    protect_connector,
    reset_shared_connectors,
    save_connector,
    script_entry,
    shared_connectors,
    try_connector_action,
)
from ombria.agent.gateway import Gateway, TurnCancelled
from ombria.agent.providers import (
    DEFAULT_PROVIDER,
    PRIVACY_PREFERENCES,
    Provider,
    build_client,
    describe_error,
)
from ombria.agent.session import assemble_gateway, format_request, summary_parts
from ombria.agent.tools import BINARY_SUFFIXES, Confirm, ShowLocal, ToolBox, ToolError

__all__ = [
    "BINARY_SUFFIXES",
    "DEFAULT_PROVIDER",
    "PRIVACY_PREFERENCES",
    "Confirm",
    "ConnectorError",
    "ConnectorTool",
    "Connectors",
    "Gateway",
    "Provider",
    "ShowLocal",
    "ToolBox",
    "ToolError",
    "TurnCancelled",
    "assemble_gateway",
    "build_client",
    "change_connector",
    "connector_command",
    "connector_document",
    "connectors_config_path",
    "describe_error",
    "format_request",
    "new_connector",
    "probe_connector",
    "protect_connector",
    "reset_shared_connectors",
    "save_connector",
    "script_entry",
    "shared_connectors",
    "summary_parts",
    "try_connector_action",
]
