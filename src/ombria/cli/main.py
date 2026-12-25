"""Command line interface: one question with ``-m``, or an interactive chat."""

import argparse
import dataclasses
import functools
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

from ombria.agent.providers import BASE_URL_ENV, SetupError, load_provider_key
from ombria.agent.scripts import ToolScriptError, add_tool, describe_user_tools, is_allowed, remove_tool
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
        "--tools", action="store_true", help="list the scripts of the workdir that are tools of the model, then exit"
    )
    parser.add_argument(
        "--add-tool",
        metavar="SCRIPT",
        help="make a script of the workdir a tool of the model, run in the sandbox unless --internet is given",
    )
    parser.add_argument(
        "--internet",
        action="store_true",
        help="with --add-tool: run it outside the sandbox, with the network, and protect its folder from the model",
    )
    parser.add_argument("--remove-tool", metavar="SCRIPT", help="make a script an ordinary file again")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="let the model write and edit files, run commands and read their output without asking for confirmation; "
        "a tool of yours with internet still asks",
    )
    parser.add_argument(
        "--allow-missing-models",
        action="store_true",
        help="send messages even when the models that find names are not installed: names then leave in clear",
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


def change_tools(args: argparse.Namespace, out: TextIO) -> int:
    """
    Make a script a tool, or an ordinary file again, then list the tools of the user.

    :param args: the parsed command line arguments
    :param out: where to write
    :return: the exit code
    """
    # change first, then show the list as it is now
    root = Path(args.workdir).resolve()
    try:
        if args.add_tool is not None:
            for glob in add_tool(root, args.add_tool, args.internet):
                print(f"protected {glob}: the model can read it but not change it", file=out)
        if args.remove_tool is not None:
            remove_tool(root, args.remove_tool)
    except (ToolScriptError, RulesError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    rows = describe_user_tools(root)
    if not rows:
        print("no tool of yours: the model has only the tools of Ombria", file=out)
    for row in rows:
        where = f"with internet, run by {row['program']}" if row["internet"] else "in the sandbox"
        print(f"{row['path']}  {where}", file=out)
        for command in row["commands"]:
            print(f"  without asking: {command}", file=out)
        if row["problem"]:
            print(f"  does not run: {row['problem']}", file=out)
    return 0


def confirm_action(root: Path, always: bool, action: str, path: str, preview: str) -> bool:
    """
    Answer for the user when the user already said yes, else ask on the terminal.

    :param root: the working folder
    :param always: the option ``--yes``
    :param action: the action, as in :func:`confirm_on_terminal`
    :param path: what it is about
    :param preview: what the user sees
    :return: True when it may go on
    """
    # a tool with internet leaves the sandbox, so --yes is not enough: only its own commands are remembered
    if action == "tool":
        return is_allowed(root, path) or confirm_on_terminal("run", "outside the sandbox", preview)
    return always or confirm_on_terminal(action, path, preview)


def confirm_on_terminal(action: str, path: str, preview: str) -> bool:
    """
    Ask the user on the terminal to confirm a change or a command. The preview is in clear text and stays on this computer.

    :param action: ``create``, ``overwrite``, ``edit``, ``run`` or ``output``
    :param path: the file, relative to the working folder, or the tool that runs the code
    :param preview: a short diff of the change, the code to run, or the output that would go to the model
    :return: True only when the user answers yes; no answer means no
    """
    # show the change on the standard error, which is never sent to the model
    title = (
        f"send to the model what code wrote ({path})?" if action == "output" else f"the model wants to {action} {path}"
    )
    print(f"--- {title} ---\n{preview}", file=sys.stderr)

    # the default is no, also when there is no terminal to answer on
    try:
        return input("allow? [y/N] ").strip().lower() in ("y", "yes")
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
        functools.partial(confirm_action, Path(args.workdir), args.yes),
        show_on_terminal,
        provider=provider,
    )
    settings.apply(gateway)
    gateway.effort = args.effort or gateway.effort

    # without the models that find names nothing is sent, unless this run says so
    gateway.ask_unmasked = lambda _: args.allow_missing_models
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

    # the list of the tools is local too
    if args.tools or args.add_tool is not None or args.remove_tool is not None:
        return change_tools(args, out)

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
