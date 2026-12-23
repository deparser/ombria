"""Command line interface: one question with ``-m``, or an interactive chat."""

import argparse
import dataclasses
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

from ombria.agent.connectors import (
    ConnectorError,
    connector_command,
    connectors_config_path,
    new_connector,
    probe_connector,
    protect_connector,
    save_connector,
    script_entry,
    shared_connectors,
    try_connector_action,
)
from ombria.agent.providers import BASE_URL_ENV, SetupError, load_provider_key
from ombria.agent.settings import PROVIDER_ENV, Settings, load_settings, save_settings
from ombria.core.config import migrate_legacy_key
from ombria.core.execution import UnsafeWorkdirError, check_workdir
from ombria.core.policy import Rules, RulesError, classify_tree, load_rules, set_path_level
from ombria.engine import (
    Gateway,
    assemble_gateway,
    build_client,
    describe_error,
    format_request,
    summary_parts,
)

STALE_SESSION_SECONDS = 24 * 3600
EXIT_COMMANDS = {"/exit", "/quit"}


def build_parser() -> argparse.ArgumentParser:
    """
    Build the argument parser.

    :return: the parser
    """
    # describe the program and its options
    parser = argparse.ArgumentParser(prog="ombria", description="Chat with a model while masking private data.")
    parser.add_argument("-m", "--message", help="ask one question and exit; without it, start an interactive chat")
    parser.add_argument(
        "--model", help="model name, as the provider writes it (default: OMBRIA_MODEL, then the saved settings)"
    )
    parser.add_argument(
        "--provider",
        help="provider to use: openrouter, openai, anthropic, gemini, mistral, ollama, lmstudio or one added in the app "
        "(default: OMBRIA_PROVIDER, then the saved settings)",
    )
    parser.add_argument(
        "--base-url",
        help="address of an OpenAI-compatible API to use for this run, with its key in OMBRIA_API_KEY "
        "(default: OMBRIA_BASE_URL)",
    )
    parser.add_argument(
        "--confirm-provider",
        action="store_true",
        help="confirm, once and for all, a provider for which Ombria cannot check what it keeps of your requests",
    )
    parser.add_argument("--effort", choices=["low", "medium", "high"], help="reasoning effort of the model")
    parser.add_argument("--workdir", default=".", help="folder the model may read with ls, read and grep (default: .)")
    parser.add_argument(
        "--classify",
        nargs="*",
        metavar="PATH",
        help="print the level of the files and folders under the workdir as JSON, without reading them, and exit",
    )
    parser.add_argument(
        "--set-level",
        nargs=2,
        metavar=("LEVEL", "PATH"),
        help="assign a level to a file or folder in the "
        "workdir's .ombria.toml (1 hidden, 2 structure, 3 masked, 4 clear), or 'auto' to remove "
        "the assignment, and exit",
    )
    parser.add_argument(
        "--connectors",
        action="store_true",
        help="start the MCP servers of ~/.ombria/mcp.json, list what each one offers and what to check, and exit; "
        "no result is shown",
    )
    parser.add_argument(
        "--new-connector",
        metavar="NAME",
        help="create scripts/NAME_mcp.py in the workdir, a small MCP server made from a safe skeleton, protect it from "
        "the model in .ombria.toml, and exit",
    )
    parser.add_argument(
        "--add-connector",
        metavar="SCRIPT",
        help="start a script of the workdir as an MCP server, show its tools, protect it and add it to "
        "~/.ombria/mcp.json, offered only in the workdir, and exit",
    )
    parser.add_argument(
        "--try-connector",
        nargs="+",
        metavar=("SCRIPT", "ACTION"),
        help="run one action of a script of the workdir as an MCP server, with its arguments as a JSON object after "
        "the action, print the answer here and exit; nothing is sent to the model",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="let the model write and edit files and run commands without asking for confirmation",
    )
    parser.add_argument("--verbose", action="store_true", help="show exactly what is sent and received")
    return parser


def resolve_rules(args: argparse.Namespace) -> Rules:
    """
    Resolve the rules of a session from the configuration files of the working folder and of the user.

    :param args: the parsed command line arguments
    :return: the rules
    :raises RulesError: if a configuration file is not valid
    """
    # the level of every file comes from the configuration files, never from an option
    return load_rules(Path(args.workdir))


def list_connectors(out: TextIO, root: Path | None = None) -> int:
    """
    Start the MCP servers of the user and print what each one offers: names only, never a description or a result.

    :param out: where to print
    :param root: the working folder, whose rules are also checked for the scripts of the servers
    :return: 0 when every server is ready, set to hidden or off, 1 when one did not start
    """
    # without a configuration there is nothing to start
    servers = shared_connectors()
    if servers is None:
        print(f"no MCP servers: add them to {connectors_config_path()}", file=out)
        return 0

    # one line per server with its level, then one per tool, saying whether the user is asked first
    code = 0
    level_names = {1: "hidden", 3: "masked", 4: "clear"}
    for row in servers.describe(roots=(root.resolve(),) if root is not None else ()):
        level = level_names.get(row["level"], "not valid")
        scope = f"  only in {row['folders']} folder(s)" if row["folders"] else ""
        print(f"{row['server']}  level {level}  {row['status']}{scope}", file=out)
        print(f"  runs: {row['command']}", file=out)
        for tool in row["tools"]:
            print(f"  {tool['name']}  {'reads' if tool['read_only'] else 'asks first'}", file=out)
        for warning in row["warnings"]:
            print(f"  check: {warning}", file=out)
        code = 1 if row["status"] == "failed" else code
    return code


def create_connector(root: Path, name: str, out: TextIO) -> int:
    """
    Create a small MCP server in the project from the safe skeleton, protect it, and say what to do next.

    :param root: the project
    :param name: the name of the server
    :param out: where to print
    :return: 0 when it was created, 1 otherwise
    """
    # the file is created and protected; nothing is started and nothing is added to mcp.json yet
    try:
        script = new_connector(root.resolve(), name)
    except (ConnectorError, RulesError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    relative = script.relative_to(root.resolve()).as_posix()
    print(f"created {relative}, protected in .ombria.toml: the model can read it but not change it", file=out)
    print(
        f"next: write its actions (read the rules at the top of the file), then: ombria --add-connector {relative}",
        file=out,
    )
    return 0


def add_connector(root: Path, script_path: str, out: TextIO) -> int:
    """
    Start a script of the project as an MCP server, show what it offers, protect it and add it to the configuration.

    :param root: the project, the only folder where the server is offered
    :param script_path: the script, relative to the project or absolute
    :param out: where to print
    :return: 0 when it was added, 1 otherwise
    """
    # the script must be a file of the project, so it can be protected there
    root = root.resolve()
    script = (root / script_path).resolve()
    if not script.is_file() or not script.is_relative_to(root):
        print(f"error: not a file of {root}: {script_path}", file=sys.stderr)
        return 1

    # protect it first, then try it: a server that does not start is not added
    entry = script_entry(script, root)
    try:
        protect_connector(entry, root)
        trial = probe_connector(entry)
    except (ConnectorError, RulesError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if trial["status"] != "ready":
        print("error: the server did not start: run the script by hand to see why", file=sys.stderr)
        return 1

    # the name is the one of the file, without the suffix that new-connector adds
    name = script.stem.removesuffix("_mcp").replace("_", "-") or "connector"
    try:
        save_connector(name, entry)
    except ConnectorError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"added {name} to {connectors_config_path()}, offered only in {root.name}, results masked", file=out)
    print(f"  runs: {connector_command(entry)}", file=out)
    for tool in trial["tools"]:
        print(f"  {name}__{tool['name']}  {'reads' if tool['read_only'] else 'asks first'}", file=out)
    for warning in trial["warnings"]:
        print(f"  check: {warning}", file=out)
    return 0


def try_connector(root: Path, values: Sequence[str], out: TextIO) -> int:
    """
    Run one action of a script of the project with the arguments typed by the user, and print the answer.

    The answer stays on this terminal: nothing is sent to the model. An action that is not read-only does what it
    does, so the user is asked first.

    :param root: the project
    :param values: the script, the action, and optionally the arguments as a JSON object
    :param out: where to print
    :return: 0 when the action answered, 1 otherwise
    """
    # read the script, the action and the arguments
    if len(values) not in (2, 3):
        print("error: give the script, the action and optionally the arguments as JSON", file=sys.stderr)
        return 1
    root = root.resolve()
    script = (root / values[0]).resolve()
    if not script.is_file() or not script.is_relative_to(root):
        print(f"error: not a file of {root}: {values[0]}", file=sys.stderr)
        return 1
    try:
        arguments = json.loads(values[2]) if len(values) == 3 else {}
    except ValueError:
        arguments = None
    if not isinstance(arguments, dict):
        print('error: the arguments are a JSON object, such as \'{"day": "2030-01-31"}\'', file=sys.stderr)
        return 1

    # an action that changes something runs only after a yes
    entry = script_entry(script, root)
    tools = {tool["name"]: tool for tool in probe_connector(entry)["tools"]}
    tool = tools.get(values[1])
    if tool is not None and not tool["read_only"]:
        answer = input(f"{values[1]} may change something: run it for real? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            return 1

    # the answer, or the error, as the model would get it before masking
    result = try_connector_action(entry, values[1], arguments)
    print(result["text"], file=out if result["ok"] else sys.stderr)
    return 0 if result["ok"] else 1


def confirm_on_terminal(action: str, path: str, preview: str) -> bool:
    """
    Ask the user on the terminal to confirm a change or a command. The preview is in clear text and stays on this computer.

    :param action: ``create``, ``overwrite``, ``edit`` or ``run``
    :param path: the file, relative to the working folder, or the tool that runs the code
    :param preview: a short diff of the change, or the code to run
    :return: True only when the user answers yes; no answer means no
    """
    # show the change on the standard error, which is never sent to the model
    print(f"--- the model wants to {action} {path} ---\n{preview}", file=sys.stderr)

    # the default is no, also when there is no terminal to answer on
    try:
        return input("apply this change? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def show_on_terminal(title: str, text: str) -> None:
    """
    Show the full output of a command to the user only: it goes to the standard error, never to the model.

    :param title: what the output is
    :param text: the output, in clear text
    :return: nothing
    """
    # mark it as local-only, so nobody mistakes it for what the model received
    print(f"--- {title} (local only, not sent to the model) ---\n{text}", file=sys.stderr)


def build_gateway(args: argparse.Namespace) -> Gateway:
    """
    Create the gateway of a new session, with its own masker and session file.

    :param args: the parsed command line arguments
    :return: the gateway
    """
    # the options of this run choose the provider and the model; the saved settings give the rest
    rules = resolve_rules(args)
    env = dict(os.environ)
    if args.provider:
        env[PROVIDER_ENV] = args.provider
    if args.base_url:
        env[BASE_URL_ENV] = args.base_url
    settings = load_settings(env=env)
    if args.model:
        settings = dataclasses.replace(settings, model=args.model)
    provider = settings.active_provider(env)

    # a provider that cannot promise zero data retention needs the user's agreement, given once
    if args.confirm_provider:
        settings = confirm_provider(settings, provider.id)
    settings.check_ready(provider)

    # connect to the provider with its own key
    migrate_legacy_key()
    client = build_client(provider, load_provider_key(provider, env=env))

    # wire everything, asking on the terminal unless --yes; the options of this run win over the saved settings
    gateway = assemble_gateway(
        Path(args.workdir),
        rules,
        client,
        settings.model,
        settings.effort,
        (lambda *_: True) if args.yes else confirm_on_terminal,
        show_on_terminal,
        provider=provider,
    )
    settings.apply(gateway)
    gateway.effort = args.effort or gateway.effort
    return gateway


def confirm_provider(settings: Settings, provider_id: str) -> Settings:
    """
    Remember that the user agreed to use a provider, in the saved settings and in those of this run.

    :param settings: the settings of this run
    :param provider_id: the provider the user agreed to
    :return: the settings of this run, with the agreement
    """
    # the saved file is changed alone, so the options of this run are not saved with it
    saved = load_settings(env={})
    confirmed = sorted({*saved.privacy_confirmed, provider_id})
    save_settings(dataclasses.replace(saved, privacy_confirmed=confirmed))
    return dataclasses.replace(settings, privacy_confirmed=sorted({*settings.privacy_confirmed, provider_id}))


def format_summary(gateway: Gateway) -> str:
    """
    Summarize, by level and category, what was protected in the session. Counts only, never values.

    :param gateway: the gateway of the session
    :return: a text with the number of masked values per category and of files withheld
    """
    # one line per level
    lines = ["--- local summary: counts only ---"]
    for level, parts in summary_parts(gateway).items():
        lines.append(f"level {int(level)}: {', '.join(parts) or 'nothing'}")
    return "\n".join(lines)


def format_verbose(gateway: Gateway) -> str:
    """
    Describe what the last call sent to the provider and what it received.

    :param gateway: the gateway that made the call
    :return: a text with the masked request, the raw response and any unknown placeholder
    """
    # show the request, then the response before unmasking
    lines = [f"--- sent to {gateway.model} ---", *format_request(gateway)]
    lines += ["--- received ---", gateway.last_response]

    # warn about placeholders that the model invented
    if gateway.last_unknown:
        lines.append(f"--- unknown placeholders: {', '.join(gateway.last_unknown)} ---")
    lines.append("--- answer ---")
    return "\n".join(lines)


def ask(gateway: Gateway, message: str, verbose: bool, out: TextIO) -> None:
    """
    Send one message and print the answer, with the details when verbose.

    :param gateway: the gateway of the session
    :param message: the user message in clear text
    :param verbose: whether to print what was sent and received
    :param out: where to print
    :return: nothing
    """
    # send the message
    answer = gateway.send(message)

    # print the details first, then the answer
    if verbose:
        print(format_verbose(gateway), file=out)
    print(answer, file=out)
    if verbose:
        print(format_summary(gateway), file=out)


def chat(gateway: Gateway, verbose: bool, out: TextIO) -> None:
    """
    Run an interactive chat until the user leaves.

    :param gateway: the gateway of the session
    :param verbose: whether to print what was sent and received
    :param out: where to print
    :return: nothing
    """
    # read messages until the user leaves with /exit, an empty line or end of input
    while True:
        try:
            message = input("you> ").strip()
        except EOFError:
            break
        if not message or message in EXIT_COMMANDS:
            break

        # a failed call must not end the chat
        try:
            ask(gateway, message, verbose, out)
        except Exception as error:  # noqa: BLE001 - a failed call must not end the chat
            print(f"error: {describe_error(error, gateway.provider)}", file=sys.stderr)


def main(
    argv: Sequence[str] | None = None,
    gateway_builder: Callable[[argparse.Namespace], Gateway] = build_gateway,
    out: TextIO | None = None,
) -> int:
    """
    Run the program.

    :param argv: the command line arguments, or None to use ``sys.argv``
    :param gateway_builder: function that creates the gateway, replaceable in tests
    :param out: where to print, or None for the standard output
    :return: the exit code
    """
    # read the options
    args = build_parser().parse_args(argv)
    out = out or sys.stdout

    # classifying needs no session, no key and no network
    if args.classify is not None:
        try:
            print(json.dumps(classify_tree(resolve_rules(args), Path(args.workdir), args.classify), indent=2), file=out)
        except RulesError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        return 0

    # listing the connectors needs no key either: it starts the servers and asks them what they offer
    if args.connectors:
        return list_connectors(out, Path(args.workdir))

    # making and adding a connector change only the project file, a new script and ~/.ombria/mcp.json
    if args.new_connector is not None:
        return create_connector(Path(args.workdir), args.new_connector, out)
    if args.add_connector is not None:
        return add_connector(Path(args.workdir), args.add_connector, out)
    if args.try_connector is not None:
        return try_connector(Path(args.workdir), args.try_connector, out)

    # setting a level edits the project file only, with no session, no key and no network
    if args.set_level is not None:
        try:
            glob = set_path_level(Path(args.workdir), args.set_level[1], args.set_level[0])
        except RulesError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        print(json.dumps({"path": args.set_level[1], "level": args.set_level[0], "rule": glob}), file=out)
        return 0

    # create the session, and report configuration problems without a traceback; the home folder and the folders that
    # hold it cannot be a project, because the sandbox could not keep their contents apart
    try:
        check_workdir(Path(args.workdir))
        gateway = gateway_builder(args)
    except (FileNotFoundError, PermissionError, RulesError, SetupError, UnsafeWorkdirError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    # run one question or the chat, and always remove the session mapping at the end
    try:
        if args.message:
            ask(gateway, args.message, args.verbose, out)
        else:
            chat(gateway, args.verbose, out)
    except Exception as error:  # noqa: BLE001 - report any failure as a message, not a traceback
        print(f"error: {describe_error(error, gateway.provider)}", file=sys.stderr)
        return 1
    finally:
        gateway.masker.store.delete()
    return 0


if __name__ == "__main__":
    sys.exit(main())
