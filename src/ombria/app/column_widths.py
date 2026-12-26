"""The widths the user gave to the columns of the tables.

They are kept by Python in ``~/.ombria/columns.json``, because the web view of the window forgets its own storage.
They are saved by project folder, file and sheet, with the names of the columns: no value of a cell is kept.
"""

import json
from pathlib import Path

from ombria.config.files import write_private_file

# a column is never narrower or wider than this, in pixels; the window has the same limits
MIN_WIDTH = 40
MAX_WIDTH = 1600


def _read(path: Path) -> dict:
    """
    Read the whole file.

    :param path: the file where the widths are kept
    :return: the widths by project; empty when the file is missing or not valid
    """
    # a damaged file is not worth an error: the widths are only a convenience
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _clean(widths: object) -> dict[str, int]:
    """
    Keep the widths that are numbers inside the limits.

    :param widths: the widths by column
    :return: the valid ones
    """
    if not isinstance(widths, dict):
        return {}
    return {name: value for name, value in widths.items()
            if isinstance(name, str) and type(value) is int and MIN_WIDTH <= value <= MAX_WIDTH}


def load_column_widths(project: str, path: Path) -> dict[str, dict[str, int]]:
    """
    Read the widths of the tables of a project.

    :param project: the project folder
    :param path: the file where the widths are kept
    :return: the widths by column, for each table
    """
    tables = _read(path).get(project)
    if not isinstance(tables, dict):
        return {}
    return {table: _clean(widths) for table, widths in tables.items()}


def save_column_widths(project: str, table: str, widths: dict[str, int], path: Path) -> None:
    """
    Save the widths of one table, keeping the others.

    :param project: the project folder
    :param table: the file and the sheet
    :param widths: the widths by column; empty to forget those of the table
    :param path: the file where the widths are kept
    :raises ValueError: if a width is not a whole number inside the limits
    """
    if not isinstance(table, str) or not isinstance(widths, dict) or len(_clean(widths)) != len(widths):
        raise ValueError("not valid column widths")

    saved = _read(path)
    tables = saved.get(project) if isinstance(saved.get(project), dict) else {}
    if widths:
        tables[table] = widths
    else:
        tables.pop(table, None)
    saved[project] = tables
    write_private_file(path, json.dumps(saved, indent=2) + "\n")
