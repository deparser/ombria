"""The small choices of the window that must survive a restart.

The web view of the window forgets its own storage when it closes, so these choices are kept here, in
``~/.ombria/preferences.json``, like the recent folders.
"""

import json
from collections.abc import Collection
from pathlib import Path

from ombria.config.files import CONFIG_DIR, write_private_file

PREFERENCES_PATH = CONFIG_DIR / "preferences.json"

# the choices the window may save, with their value until the user changes them
DEFAULTS: dict[str, bool | int | str] = {
    "show_walkthrough": True, "file_font": "system", "file_font_size": 13,
    "table_on_open": True, "freeze_first_column": False,
}

# the values each choice may have; the window has the same fonts and the same limits
ALLOWED: dict[str, Collection[bool | int | str]] = {
    "show_walkthrough": (True, False),
    "file_font": ("system", "menlo", "monaco", "courier", "sans", "serif"),
    "file_font_size": range(9, 33),
    "table_on_open": (True, False),
    "freeze_first_column": (True, False),
}


def _is_allowed(name: str, value: object) -> bool:
    """
    Tell whether a choice may have a value.

    :param name: the choice, one of ``DEFAULTS``
    :param value: the value to check
    :return: true when it has the right type and is one of the allowed values
    """
    # the type is compared too, because in Python ``True == 1``
    return type(value) is type(DEFAULTS[name]) and value in ALLOWED[name]


def load_preferences(path: Path = PREFERENCES_PATH) -> dict[str, bool | int | str]:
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
    return {name: found[name] if _is_allowed(name, found.get(name)) else default for name, default in DEFAULTS.items()}


def save_preference(name: str, value: bool | int | str, path: Path = PREFERENCES_PATH) -> dict[str, bool | int | str]:
    """
    Save one choice of the window, keeping the others.

    :param name: the choice, one of ``DEFAULTS``
    :param value: one of its values in ``ALLOWED``
    :param path: the file where they are kept
    :return: all the choices after the change
    :raises ValueError: if the name is unknown or the value is not allowed
    """
    # only the known names and values are saved
    if name not in DEFAULTS:
        raise ValueError(f"unknown preference: {name}")
    if not _is_allowed(name, value):
        raise ValueError(f"not a valid value for {name}")
    choices = {**load_preferences(path), name: value}
    write_private_file(path, json.dumps(choices, indent=2) + "\n")
    return choices
