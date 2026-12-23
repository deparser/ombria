"""Open the desktop window: ``ombria-app --workdir <folder>``."""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from ombria.agent.settings import SettingsError
from ombria.app.api import STATIC_DIR, AppApi, window_title
from ombria.app.recent import load_recent, remember_folder
from ombria.config.applog import setup_logging
from ombria.core.execution import UnsafeWorkdirError, check_workdir
from ombria.policy.rules import RulesError

WINDOW_SIZE = (1440, 900)
MIN_WINDOW_SIZE = (960, 600)
BACKGROUND_COLOR = "#202126"
APP_NAME = "Ombria"
ICON_PATH = STATIC_DIR / "icon.svg"


def set_app_identity() -> None:
    """
    Show the name and the icon of Ombria in the Dock and the menu bar of macOS, instead of those of Python.

    Elsewhere, or when AppKit is missing, nothing changes: the name and the icon are a courtesy, not a requirement.
    """
    # only macOS has a Dock, and AppKit comes with the window library there
    if sys.platform != "darwin":
        return
    try:
        import AppKit
    except ImportError:
        return

    # the menu bar reads the name from the bundle, which for a script is the one of Python
    bundle = AppKit.NSBundle.mainBundle()
    info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
    if info is not None:
        info["CFBundleName"] = APP_NAME

    # the Dock shows the icon of the application, read from the SVG of the pages
    image = AppKit.NSImage.alloc().initWithContentsOfFile_(str(ICON_PATH))
    if image is not None:
        AppKit.NSApplication.sharedApplication().setApplicationIconImage_(image)


def build_parser() -> argparse.ArgumentParser:
    """
    Build the argument parser.

    :return: the parser
    """
    # the same names as the command line program, for the options they share
    parser = argparse.ArgumentParser(prog="ombria-app", description="Desktop app of Ombria.")
    parser.add_argument("--workdir", default=".", help="project folder (default: .)")
    parser.add_argument(
        "--model", help="model name, as the provider writes it (default: OMBRIA_MODEL, then the saved settings)"
    )
    parser.add_argument(
        "--start",
        action="store_true",
        help="open the most recent folder, or the start screen when no folder was opened before",
    )
    parser.add_argument(
        "--install-launcher",
        action="store_true",
        help="install Ombria in ~/Applications and keep it in the Dock (macOS), then exit",
    )
    return parser


def install() -> int:
    """
    Install the application bundle and keep it in the Dock.

    :return: the exit code
    """
    # macOS only: the bundle, its icon and the Dock are things of macOS
    if sys.platform != "darwin":
        print("error: the launcher is for macOS only", file=sys.stderr)
        return 1
    from ombria.app.launcher import add_to_dock, install_launcher

    # the bundle points to this Python, so it must be installed again after the project moves
    app = install_launcher()
    print(f"installed: {app}")
    print("in the Dock: " + ("added" if add_to_dock(app) else "already there"))
    return 0


def _safe_project(folder: Path) -> bool:
    """
    Tell whether a folder may be opened as a project, see :func:`check_workdir`.

    :param folder: the folder
    :return: false when it is the home folder, its Library or a folder that holds them
    """
    # the same check as the sandbox, without the message
    try:
        check_workdir(folder)
    except UnsafeWorkdirError:
        return False
    return True


def main(argv: Sequence[str] | None = None) -> int:
    """
    Open the window and run until it is closed.

    :param argv: the command line arguments, or None to use ``sys.argv``
    :return: the exit code
    """
    # read the options and create the API, reporting configuration problems without a traceback
    args = build_parser().parse_args(argv)

    # installing the application only writes the bundle and the Dock entry: no window opens
    if args.install_launcher:
        return install()

    log_path = setup_logging()
    print(f"log: {log_path} (kill -USR1 {os.getpid()} writes the stacks of all threads next to it)", file=sys.stderr)
    # from the Dock the app reopens the most recent folder; with none, it shows the start screen
    last = load_recent()[:1] if args.start else []
    # a recent folder that is too broad to be a project is skipped, and the start screen shows instead
    if last and not _safe_project(Path(last[0])):
        last = []
    on_start_screen = args.start and not last

    # on the start screen no folder is open: the API stands on the home folder, closed, until one is chosen
    if last:
        folder = Path(last[0])
    elif args.start:
        folder = Path.home()
    else:
        folder = Path(args.workdir)
        try:
            check_workdir(folder)
        except UnsafeWorkdirError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
    try:
        api = AppApi(folder, model=args.model)
    except (RulesError, SettingsError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if on_start_screen:
        api._closed = True

    # the window library is needed only here, so the rest of the program works without it
    try:
        import webview
    except ImportError:
        print("error: pywebview is not installed: run `uv add pywebview` (or `uv sync`)", file=sys.stderr)
        return 1

    # the folder goes to the top of the recent ones, listed on the start screen, once the window can open
    if not on_start_screen:
        remember_folder(folder)

    # the page is a local file and loads nothing from the network
    window = webview.create_window(
        APP_NAME if on_start_screen else window_title(folder),
        str(STATIC_DIR / ("start.html" if on_start_screen else "index.html")),
        js_api=api,
        width=WINDOW_SIZE[0],
        height=WINDOW_SIZE[1],
        min_size=MIN_WINDOW_SIZE,
        background_color=BACKGROUND_COLOR,
    )
    # the shutdown method is private on purpose: the window exposes only public names
    window.events.closed += api._shutdown
    # the API opens dialogs through the window, for the folder choice
    api._window = window

    # run until the window is closed, and always remove the session mapping
    set_app_identity()
    try:
        webview.start()
    finally:
        api._shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
