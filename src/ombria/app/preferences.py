"""The small choices of the window that must survive a restart.

The web view of the window forgets its own storage when it closes, so these choices are kept here, in
``~/.ombria/preferences.json``, like the recent folders.
"""

import json
from pathlib import Path

from ombria.config.files import CONFIG_DIR, write_private_file

PREFERENCES_PATH = CONFIG_DIR / "preferences.json"

# the choices the window may save, with their value until the user changes them
DEFAULTS: dict[str, bool] = {"show_walkthrough": True}


def load_preferences(path: Path = PREFERENCES_PATH) -> dict[str, bool]:
    """
    Read the saved choices of the window.

    :param path: the file where they are kept
    :return: every known choice; the default when the file is missing, not valid or lacks the choice
    """
    # a damaged file is not worth an error: the choices are only a convenience
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        found = {}
    if not isinstance(found, dict):
        found = {}
    return {name: found[name] if isinstance(found.get(name), bool) else default for name, default in DEFAULTS.items()}


def save_preference(name: str, value: bool, path: Path = PREFERENCES_PATH) -> dict[str, bool]:
    """
    Save one choice of the window, keeping the others.

    :param name: the choice, one of ``DEFAULTS``
    :param value: true or false
    :param path: the file where they are kept
    :return: all the choices after the change
    :raises ValueError: if the name is unknown or the value is not a boolean
    """
    # only the known names and real booleans are saved
    if name not in DEFAULTS:
        raise ValueError(f"unknown preference: {name}")
    if not isinstance(value, bool):
        # the window turns a ValueError into an error message, so a wrong type raises it too
        raise ValueError(f"{name} must be true or false")  # noqa: TRY004
    choices = {**load_preferences(path), name: value}
    write_private_file(path, json.dumps(choices, indent=2) + "\n")
    return choices
