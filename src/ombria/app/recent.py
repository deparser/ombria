"""The folders opened recently, shown on the start screen of the app."""

import json
from pathlib import Path

from ombria.config.files import CONFIG_DIR, write_private_file

RECENT_PATH = CONFIG_DIR / "recent.json"
MAX_RECENT = 10


def load_recent(path: Path = RECENT_PATH) -> list[str]:
    """
    Read the recent folders that still exist.

    :param path: the file where they are kept
    :return: the folders, the most recent first; empty when the file is missing or not valid
    """
    # a damaged file is not worth an error: the list is only a convenience
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(found, list):
        return []
    return [item for item in found if isinstance(item, str) and Path(item).is_dir()][:MAX_RECENT]


def remember_folder(folder: Path, path: Path = RECENT_PATH) -> None:
    """
    Put a folder at the top of the recent folders.

    :param folder: the folder that was opened
    :param path: the file where they are kept
    :return: nothing
    """
    # the folder moves to the top, and the list stays short
    name = str(folder.resolve())
    items = [name] + [item for item in load_recent(path) if item != name]
    # the paths of the folders tell something about the user: the file is private like the rest
    try:
        write_private_file(path, json.dumps(items[:MAX_RECENT]))
    except OSError:
        return
