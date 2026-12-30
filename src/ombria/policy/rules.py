"""Data levels and user rules: what the model sees of each path, and who wins when rules differ."""

import fnmatch
import json
import os
import re
import tomllib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import IntEnum
from glob import escape as glob_escape
from pathlib import Path, PurePosixPath
from typing import Any

from ombria.config.files import USER_CONFIG_PATH
from ombria.masking.masker import ENTITY_LABELS


class Level(IntEnum):
    """
    What the model sees of a file, from the most closed to the most open. The level is the treatment itself.

    A file takes its level from its type unless the user assigns one, to the file or to a folder above it.
    """

    HIDDEN = 1
    STRUCTURE = 2
    MASKED = 3
    CLEAR = 4


# The name of each level, shown next to its number in the window.
LEVEL_NAMES: dict[Level, str] = {
    Level.HIDDEN: "Hidden",
    Level.STRUCTURE: "Structure only",
    Level.MASKED: "Masked",
    Level.CLEAR: "Clear",
}

# One line that says what each level means for the model, shown under the level buttons.
LEVEL_MEANINGS: dict[Level, str] = {
    Level.HIDDEN: "Never read or listed. Invisible to the model.",
    Level.STRUCTURE: "Only fields, types and counts leave; the model works on it with scripts that run here.",
    Level.MASKED: "Read and masked: names, IBANs, phones and secrets become placeholders.",
    Level.CLEAR: "Sent as is, pages and pictures included. Secrets are still masked in the text, not in what is seen.",
}


class RulesError(ValueError):
    """A configuration file or option is not valid. The message says what to fix."""


# Name of the project configuration file, inside the working folder.
PROJECT_CONFIG_NAME = ".ombria.toml"

# Level of every entity found by the masker, to group the counts of a session: secrets are masked at every level,
# the other entities in masked files. A new entity is personal data until it is classified.
ENTITY_LEVELS: dict[str, Level] = {
    entity: Level.HIDDEN if entity == "SECRET" else Level.MASKED for entity in ENTITY_LABELS
}

# Level of every placeholder label, to group the counts of a session.
LABEL_LEVELS: dict[str, Level] = {ENTITY_LABELS[entity]: level for entity, level in ENTITY_LEVELS.items()}

# Entities of personal data that are not masked until a project file turns them on. Dates would hide every date from
# the model, and URLs also match code names such as `ombria.masking.masker.Masker`. Places and organizations are on.
DOUBTFUL_ENTITIES: frozenset[str] = frozenset({"DATE_TIME", "URL"})

# Files that are never read and never listed (hidden, level 1). The user can add globs, never remove or override these.
DEFAULT_SECRET_GLOBS: tuple[str, ...] = (
    ".env*",
    "*credential*",
    "*secret*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.kdbx",
    ".netrc",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "*service-account*.json",
    "*service_account*.json",
    ".git/",
    PROJECT_CONFIG_NAME,
)

# Folders and files that are noise for a person browsing a project: caches, environments and system files. They are
# only hidden from the tree of the app, the rules and the tools are not affected.
NOISY_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".DS_Store",
    }
)

# Files of data whose values never leave (structure only, level 2), recognized by their format.
DEFAULT_DATA_GLOBS: tuple[str, ...] = ("*.csv", "*.tsv", "*.xlsx", "*.xls", "*.sqlite", "*.sqlite3", "*.db")

# The level of a file that no rule matches: text that may hold personal data, so it is masked.
DEFAULT_PATH_LEVEL = Level.MASKED

# Where the classification of a path comes from. A content-based suggestion would add the source "content" here.
SOURCE_MANUAL = "manual"
SOURCE_DEFAULT_GLOB = "default-glob"
SOURCE_FORMAT = "format"
SOURCE_DEFAULT = "default"

# Keys of the ``[paths]`` table: key -> level. The names are aliases of the numbers, ``secret`` and ``data`` too.
PATH_KEYS: dict[str, Level] = {
    "level1": Level.HIDDEN,
    "hidden": Level.HIDDEN,
    "secret": Level.HIDDEN,
    "level2": Level.STRUCTURE,
    "structure": Level.STRUCTURE,
    "data": Level.STRUCTURE,
    "level3": Level.MASKED,
    "masked": Level.MASKED,
    "level4": Level.CLEAR,
    "clear": Level.CLEAR,
}

# Keys of the ``[lists]`` table: key -> field of ``Rules``.
LIST_KEYS: dict[str, str] = {
    "known_names": "known_names",
    "whitelist": "whitelist",
    "extra": "extra",
    "extra_secret": "extra_secret",
}

# The table that lists the paths the model may read, at their level, but never change: ``[protected] paths = [...]``.
PROTECTED_TABLE = "protected"
PROTECTED_KEY = "paths"


@dataclass(frozen=True)
class PathClassification:
    """
    The level of a path and why.

    :ivar level: the level of the path
    :ivar source: ``manual``, ``default-glob``, ``format`` or ``default``
    :ivar rule: the glob that matched, or None for ``default``
    """

    level: Level
    source: str
    rule: str | None = None

# the position of the project file among the layers ``load_rules`` reads, after the user file
PROJECT_LAYER = 1


@dataclass(frozen=True)
class PathRule:
    """
    A level assigned by the user to the paths that match a glob.

    :ivar glob: the glob, anchored at the working folder unless it starts with ``**/``, see ``match_depth``
    :ivar level: the level to assign
    :ivar layer: the position of the configuration layer it came from, higher is more specific
    """

    glob: str
    level: Level
    layer: int


def match_depth(parts: Sequence[str], glob: str, anchored: bool = False) -> int:
    """
    Tell how deep in a path a glob matches, ignoring case. A match on a folder applies to everything below it.

    By default a glob without a slash is compared with every name of the path, and a glob with a slash is anchored at
    the working folder. With ``anchored`` every glob is anchored at the working folder, unless it starts with ``**/``,
    which means "at any depth". A trailing ``/`` or ``/**`` means "this folder".

    :param parts: the names of the path, relative to the working folder
    :param glob: the glob, for example ``*.csv``, ``private/**`` or ``**/notes.txt``
    :param anchored: whether a glob without a leading ``**/`` must match from the working folder
    :return: the number of leading names that the glob covers, or 0 when it does not match
    """
    # drop the folder markers: matching a leading part already covers what is below it
    pattern = glob.lower().removesuffix("/**").rstrip("/")

    # a leading "**/" lets the glob float, and so does a bare default glob
    floating = pattern.startswith("**/") or (not anchored and "/" not in pattern)
    pattern = pattern.removeprefix("**/")

    # a bare pattern is compared with one name; an anchored one with the leading parts from the start point
    for start in range(len(parts)) if floating else [0]:
        for end in range(start + 1, len(parts) + 1):
            if "/" not in pattern:
                if not floating and end > 1:
                    break
                candidate = parts[end - 1]
            else:
                candidate = "/".join(parts[start:end])
            if fnmatch.fnmatchcase(candidate.lower(), pattern):
                return end
    return 0


@dataclass(frozen=True)
class Rules:
    """
    The resolved rules of a session.

    :ivar path_rules: the levels the user assigned to paths
    :ivar protected: globs of the paths the model may never change, anchored at the working folder
    :ivar known_names: names to always mask, in any form (level 2)
    :ivar whitelist: values to never mask
    :ivar extra: extra terms to always mask as level 2, for example a nickname or a reserved project
    :ivar extra_secret: extra terms to always mask as level 1
    :ivar enabled: placeholder labels of doubtful categories turned on, for example ``LOCATION``
    :ivar disabled: placeholder labels of level 2 categories turned off
    """

    path_rules: tuple[PathRule, ...] = ()
    protected: tuple[str, ...] = ()
    known_names: tuple[str, ...] = ()
    whitelist: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()
    extra_secret: tuple[str, ...] = ()
    enabled: frozenset[str] = frozenset()
    disabled: frozenset[str] = frozenset()

    @property
    def entities(self) -> frozenset[str]:
        """
        Return the entities to mask in masked text: all of them, minus dates and URLs unless a project file turns them on.

        :return: Presidio entity names, always including ``SECRET``
        """
        # keep every entity, honouring the project switches; a secret is always kept
        return frozenset(
            entity
            for entity, label in ENTITY_LABELS.items()
            if entity == "SECRET"
            or (label not in self.disabled and (entity not in DOUBTFUL_ENTITIES or label in self.enabled))
        )

    def known_values(self) -> dict[str, tuple[str, ...]]:
        """
        Return the values the masker must always mask, from entity name to values.

        :return: extra secrets, names and extra terms
        """
        # the lists of the user, by entity
        return {"SECRET": self.extra_secret, "PERSON": self.known_names, "CUSTOM_TERM": self.extra}

    def masker_options(self) -> dict[str, Any]:
        """
        Return the arguments that configure a masker, so the masker never reads the rules itself.

        :return: keyword arguments for ``Masker``
        """
        # hand over already resolved categories and lists
        return {"entities": self.entities, "whitelist": self.whitelist, "known": self.known_values()}

    def is_protected(self, relative: Path | str) -> bool:
        """
        Tell whether the model may not change a path, by its name only.

        A protected file keeps its level: the model reads it as usual, but cannot write, move onto or delete it, nor
        can the code it runs. It is meant for what the user runs outside the sandbox, such as scripts and build files.

        :param relative: the path relative to the working folder
        :return: True when a glob of ``protected`` covers the path or a folder above it
        """
        # the same matching as the levels: anchored at the working folder, a folder covers what is below it
        parts = PurePosixPath(Path(relative).as_posix()).parts
        return any(match_depth(parts, glob, anchored=True) for glob in self.protected)

    def classify_path(self, relative: Path | str) -> PathClassification:
        """
        Classify a path from its name only, without reading it.

        The default secret globs always win. Then the user rules: the deepest match wins, then the most specific
        configuration layer, then the lowest level. Then the format (data files), then the default level.

        :param relative: the path relative to the working folder
        :return: the level, the source and the matched glob
        """
        # the default secret globs cannot be overridden
        parts = PurePosixPath(Path(relative).as_posix()).parts
        for glob in DEFAULT_SECRET_GLOBS:
            if match_depth(parts, glob):
                return PathClassification(Level.HIDDEN, SOURCE_DEFAULT_GLOB, glob)

        # the user assignments: the deepest match, then the latest layer, then the safest level
        matches = [(match_depth(parts, rule.glob, anchored=True), rule) for rule in self.path_rules]
        matches = [(depth, rule) for depth, rule in matches if depth]
        if matches:
            _, best = max(matches, key=lambda item: (item[0], item[1].layer, -item[1].level))
            return PathClassification(best.level, SOURCE_MANUAL, best.glob)

        # data files are recognized by their format
        for glob in DEFAULT_DATA_GLOBS:
            if match_depth(parts, glob):
                return PathClassification(Level.STRUCTURE, SOURCE_FORMAT, glob)

        # TODO: a content-based suggestion would go here, with the source "content"
        return PathClassification(DEFAULT_PATH_LEVEL, SOURCE_DEFAULT)


def data_write_globs(rules: Rules) -> list[tuple[str, bool]]:
    """
    List the globs of the data files (level 2): the default formats and the paths the user assigned to level 2.

    :param rules: the resolved rules
    :return: ``(glob, anchored)`` pairs, in the sense of ``match_depth``
    """
    # the default formats float at any depth; the user globs are anchored at the working folder
    globs = [(glob, False) for glob in DEFAULT_DATA_GLOBS]
    return globs + [(rule.glob, True) for rule in rules.path_rules if rule.level == Level.STRUCTURE]


def resolve_in_root(root: Path, path: Path | str, must_exist: bool = True) -> Path:
    """
    Resolve a path, following links, and make sure it stays inside a working folder.

    :param root: the resolved working folder
    :param path: a path relative to the root, or absolute
    :param must_exist: whether the path must exist; False to resolve the target of a write
    :return: the resolved path
    :raises RulesError: if the path is outside the root, or does not exist when it must
    """
    # resolve links and '..' before comparing with the root
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root) or (must_exist and not resolved.exists()):
        raise RulesError(f"not inside the working folder: {path}")
    return resolved


def classify_tree(
    rules: Rules, root: Path, paths: Sequence[str] = (), skip: Collection[str] = (), enter_hidden: bool = False
) -> list[dict[str, Any]]:
    """
    Classify files and folders under a working folder, without reading any file content.

    Folders that are level 1 are listed but not entered: everything below them is level 1 too, and the default
    secret folders such as ``.git`` can be huge. The tree the user sees enters them too: a level limits the model only.

    :param rules: the resolved rules
    :param root: the working folder
    :param paths: files or folders to classify, relative to the root; empty for the whole root
    :param skip: names of files and folders to leave out, with everything below them, at any depth
    :param enter_hidden: whether to list what is inside level 1 folders; never for what the model receives
    :return: one dictionary per path with ``path``, ``is_dir``, ``level``, ``source`` and ``rule``
    :raises RulesError: if a path is outside the working folder or does not exist
    """
    # resolve every starting point inside the root
    root = root.resolve()
    entries: list[dict[str, Any]] = []
    for start in paths or ["."]:
        base = resolve_in_root(root, start)

        # list the starting point itself unless it is the root, then everything below it
        found = [base] if base != root else []
        entered = enter_hidden or rules.classify_path(base.relative_to(root)).level != Level.HIDDEN
        if base.is_dir() and entered:
            for folder, subfolders, names in os.walk(base):
                subfolders[:] = sorted(name for name in subfolders if name not in skip)
                names = sorted(name for name in names if name not in skip)
                found += [Path(folder) / name for name in [*subfolders, *names]]
                subfolders[:] = [
                    name
                    for name in subfolders
                    if enter_hidden
                    or rules.classify_path((Path(folder) / name).relative_to(root)).level != Level.HIDDEN
                ]

        # describe each path by its name, never by its content
        for item in found:
            relative = item.relative_to(root)
            result = rules.classify_path(relative)
            entries.append(
                {
                    "path": relative.as_posix(),
                    "is_dir": item.is_dir(),
                    "level": int(result.level),
                    "source": result.source,
                    "rule": result.rule,
                }
            )
    return entries


def folder_rule_level(rules: Rules, relative: Path | str) -> Level | None:
    """
    Return the level the user assigned to a folder itself, not the one it inherits from a parent folder.

    :param rules: the resolved rules
    :param relative: the folder, relative to the working folder
    :return: the level of the rule written for exactly this folder, or None when it has none
    """
    # a rule for a folder is the same glob that ``set_path_level`` writes: the most specific layer wins
    wanted = _normal_glob(glob_escape(Path(relative).as_posix()) + "/**")
    own = [rule for rule in rules.path_rules if _normal_glob(rule.glob) == wanted]
    return max(own, key=lambda rule: (rule.layer, -rule.level)).level if own else None


def _read_layer(path: Path) -> dict[str, Any]:
    """
    Read one configuration file.

    :param path: the TOML file
    :return: its content, or an empty dictionary when the file does not exist
    :raises RulesError: if the file is not valid TOML
    """
    # a missing file is an empty layer
    if not path.is_file():
        return {}

    # parse it, reporting the file but never its content
    try:
        layer = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise RulesError(f"{path} is not a valid TOML file") from error

    # return the parsed TOML layer
    return layer


def _string_list(layer: Mapping[str, Any], section: str, key: str) -> list[str]:
    """
    Read a list of strings from a configuration layer.

    :param layer: the parsed configuration
    :param section: the table name, for example ``paths``
    :param key: the key in the table, for example ``level1``
    :return: the strings, empty when the key is missing
    :raises RulesError: if the value is not a list of strings
    """
    # accept only a list of strings
    value = layer.get(section, {}).get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RulesError(f"[{section}] {key} must be a list of strings")
    return value


def merge_layers(layers: Sequence[Mapping[str, Any]]) -> Rules:
    """
    Merge configuration layers, from the most general to the most specific, on top of the built-in defaults.

    The category switches of a later layer win. Path rules, protected paths and lists add up, and the default secret globs
    always apply, so the hidden files can only grow. The ``SECRET`` category cannot be switched off.

    :param layers: parsed configuration, most specific last
    :return: the resolved rules
    :raises RulesError: if a value is not valid
    """
    # start from the built-in defaults
    path_rules: list[PathRule] = []
    protected: list[str] = []
    lists: dict[str, list[str]] = {field: [] for field in LIST_KEYS.values()}
    enabled: set[str] = set()
    disabled: set[str] = set()
    labels = set(ENTITY_LABELS.values())

    # apply the layers in order
    for position, layer in enumerate(layers):
        # the global protection level was replaced by the level of the working folder
        if "level" in layer:
            raise RulesError('"level" is no longer used: give a level to the folder in [paths], e.g. level3 = ["**"]')

        # path rules and lists add up
        for key, path_level in PATH_KEYS.items():
            path_rules += [PathRule(glob, path_level, position) for glob in _string_list(layer, "paths", key)]
        protected += [item for item in _string_list(layer, PROTECTED_TABLE, PROTECTED_KEY) if item not in protected]
        for key, field in LIST_KEYS.items():
            lists[field] += [item for item in _string_list(layer, "lists", key) if item not in lists[field]]

        # the most specific switch wins, and a secret can never be switched off
        turn_on = set(_string_list(layer, "categories", "enable"))
        turn_off = set(_string_list(layer, "categories", "disable"))
        unknown = (turn_on | turn_off) - labels
        if unknown:
            raise RulesError(f"unknown categories: {sorted(unknown)}")
        if "SECRET" in turn_off:
            raise RulesError("the SECRET category cannot be disabled")
        enabled = (enabled | turn_on) - turn_off
        disabled = (disabled | turn_off) - turn_on

    # return the immutable result
    return Rules(
        path_rules=tuple(path_rules),
        protected=tuple(protected),
        enabled=frozenset(enabled),
        disabled=frozenset(disabled),
        **{field: tuple(items) for field, items in lists.items()},
    )


def load_rules(workdir: Path, user_config: Path | None = None) -> Rules:
    """
    Resolve the rules: built-in defaults, then the user file, then the project file.

    :param workdir: the working folder, which may contain ``.ombria.toml``
    :param user_config: the user configuration file, or None for ``~/.ombria/config.toml``
    :return: the resolved rules
    :raises RulesError: if a file or an option is not valid
    """
    # read the files from the most general to the most specific
    layers = [_read_layer(USER_CONFIG_PATH if user_config is None else user_config)]
    layers.append(_read_layer(workdir / PROJECT_CONFIG_NAME))
    return merge_layers(layers)


def _normal_glob(glob: str) -> str:
    """
    Reduce a glob to the form that ``match_depth`` compares, so that ``a``, ``a/`` and ``A/**`` are the same rule.

    :param glob: a glob of the ``[paths]`` table
    :return: the glob in lower case without folder markers
    """
    # the same normalization as match_depth
    return glob.lower().removesuffix("/**").rstrip("/")


def _render_paths_table(keys: Mapping[str, list[str]]) -> str:
    """
    Write the ``[paths]`` table: one list per key, in the order of ``PATH_KEYS``.

    :param keys: key -> globs; empty lists are skipped, except that a table is always written
    :return: the TOML text of the table, ending with a newline
    """
    # strings are written as JSON strings, which are valid TOML basic strings
    lines = ["[paths]"]
    for key in PATH_KEYS:
        if keys.get(key):
            items = ", ".join(json.dumps(glob, ensure_ascii=False) for glob in keys[key])
            lines.append(f"{key} = [{items}]")
    return "\n".join(lines) + "\n"


def _edit_paths_section(
    text: str,
    header: re.Match[str],
    keys: Mapping[str, list[str]],
    current: Mapping[str, list[str]],
    names: Sequence[str] = tuple(PATH_KEYS),
) -> str:
    """
    Change the lists of an existing ``[paths]`` table in place, keeping every other line and comment verbatim.

    A key whose list did not change is left untouched. A changed key is rewritten as one line, or removed when its
    list is empty; comment lines that were inside its array are kept just above it. New keys are added after the
    last key of the table.

    :param text: the whole file
    :param header: the match of the ``[paths]`` header line
    :param keys: key -> the globs the table must contain
    :param current: key -> the globs the table contains now
    :param names: the keys of the table, in the order new ones are written; those of ``[paths]`` by default
    :return: the new text of the file
    :raises RulesError: if a key of the table cannot be delimited
    """
    # split the file into the part before the table body, the body lines and the part after the table
    body_start = header.end() + 1 if text[header.end() : header.end() + 1] == "\n" else header.end()
    following = re.search(r"^[ \t]*\[", text[body_start:], flags=re.MULTILINE)
    body_end = body_start + following.start() if following else len(text)
    before, after = text[:body_start], text[body_end:]
    if body_start == header.end() and not before.endswith("\n"):
        before += "\n"
    lines = text[body_start:body_end].splitlines(keepends=True)

    # find the lines of every key: a value may continue on the next lines until it is valid TOML
    spans: dict[str, tuple[int, int]] = {}
    for index, line in enumerate(lines):
        match = re.match(rf"[ \t]*({'|'.join(names)})[ \t]*=", line)
        if match is None or match.group(1) in spans:
            continue
        for stop in range(index + 1, len(lines) + 1):
            try:
                tomllib.loads("".join(lines[index:stop]))
            except tomllib.TOMLDecodeError:
                continue
            spans[match.group(1)] = (index, stop)
            break
        else:
            raise RulesError(f"{PROJECT_CONFIG_NAME}: cannot read {match.group(1)} in [paths]")

    # rebuild the body: keep unchanged keys and other lines, rewrite the changed keys
    def render(key: str) -> str:
        items = ", ".join(json.dumps(glob, ensure_ascii=False) for glob in keys[key])
        return f"{key} = [{items}]\n"

    starts = {span[0]: key for key, span in spans.items()}
    last_end = max((span[1] for span in spans.values()), default=0)
    added = [render(key) for key in names if key not in spans and keys[key]]
    output: list[str] = []
    index = 0
    while index <= len(lines):
        # new keys go right after the last existing key (or at the top of the table)
        if index == last_end:
            if output and not output[-1].endswith("\n"):
                output[-1] += "\n"
            output.extend(added)
        if index == len(lines):
            break
        if index in starts:
            key = starts[index]
            stop = spans[key][1]
            if keys[key] == current[key]:
                output.extend(lines[index:stop])
            else:
                output.extend(line for line in lines[index:stop] if line.lstrip().startswith("#"))
                output.extend([render(key)] if keys[key] else [])
            index = stop
        else:
            output.append(lines[index])
            index += 1

    # a body that was at the end of the file must still end with a newline before the next table
    if output and after and not output[-1].endswith("\n"):
        output[-1] += "\n"
    return before + "".join(output) + after


def set_path_level(workdir: Path, relative: Path | str | list[str], level: Level | int | str) -> str | list[str]:
    """
    Assign a level to files and folders in ``<workdir>/.ombria.toml``, or remove their manual assignment.

    Only the lists of ``[paths]`` that change are rewritten; comments, blank lines and the rest of the file are kept. A folder becomes ``folder/**``.
    The glob is anchored at the working folder: a file in the root affects only that file, not a file with the same
    name in a subfolder. Write ``**/name`` by hand to match at any depth.

    :param workdir: the working folder
    :param relative: the file or folder, or a list of them, relative to the working folder
    :param level: 1, 2, 3 or 4, or ``auto`` to remove the manual assignment
    :return: the glob written or removed, a list of them for a list of paths; nothing is written if one is refused
    :raises RulesError: if the path is outside the folder or missing, the level is not valid, the path is protected
        by default, or the file cannot be rewritten safely
    """
    # check the level and the path
    auto = str(level).lower() == "auto"
    if not auto and str(level) not in {str(int(item)) for item in Level}:
        raise RulesError("level must be 1, 2, 3, 4 or auto")
    # every path is checked before anything is written
    root = workdir.resolve()
    globs = []
    for item in relative if isinstance(relative, list) else [relative]:
        target = (root / item).resolve()
        if target == root or not target.is_relative_to(root) or not target.exists():
            raise RulesError(f"not inside the working folder: {item}")
        path = target.relative_to(root).as_posix()

        # the default secret paths cannot be moved to another level
        if not auto and Rules().classify_path(path).source == SOURCE_DEFAULT_GLOB:
            raise RulesError(f"{path} is hidden by default (level 1) and cannot change level")
        globs.append(glob_escape(path) + ("/**" if target.is_dir() else ""))

    # read the current lists, and drop every spelling of these paths from all of them
    config_path = root / PROJECT_CONFIG_NAME
    layer = _read_layer(config_path)
    dropped = {_normal_glob(glob) for glob in globs}
    keys = {
        key: [item for item in _string_list(layer, "paths", key) if _normal_glob(item) not in dropped]
        for key in PATH_KEYS
    }

    # add them to the chosen list, and write the lists back
    if not auto:
        keys[f"level{int(level)}"].extend(globs)
    _write_path_lists(config_path, layer, keys)
    return globs if isinstance(relative, list) else globs[0]


def rename_path_levels(workdir: Path, old: str, new: str) -> int:
    """
    Make the levels assigned to a file or folder follow it when it is renamed, with those of everything inside it.

    Without this, a folder hidden by hand would lose its level with its name, and its files would be shown to the
    model at the default level.

    :param workdir: the working folder
    :param old: the old path, relative to the working folder
    :param new: the new path, relative to the working folder
    :return: how many globs were changed
    :raises RulesError: if the project file cannot be rewritten safely
    """
    # the globs of the project file that name the old path or something inside it get the new path as prefix
    config_path = workdir.resolve() / PROJECT_CONFIG_NAME
    if not config_path.is_file():
        return 0
    layer = _read_layer(config_path)
    old_glob, new_glob = glob_escape(Path(old).as_posix()), glob_escape(Path(new).as_posix())
    changed = 0
    keys: dict[str, list[str]] = {}
    for key in PATH_KEYS:
        keys[key] = []
        for item in _string_list(layer, "paths", key):
            if item.lower() == old_glob.lower() or item.lower().startswith(old_glob.lower() + "/"):
                item = new_glob + item[len(old_glob) :]
                changed += 1
            keys[key].append(item)

    # write only when something moved
    if changed:
        _write_path_lists(config_path, layer, keys)
    return changed


def moved_rules(rules: Rules, old: str, new: str) -> Rules:
    """
    Return the rules as they would be after ``rename_path_levels``, without writing anything.

    :param rules: the resolved rules, as ``load_rules`` returns them
    :param old: the old path, relative to the working folder
    :param new: the new path, relative to the working folder
    :return: the rules with the levels of the project file following the path
    """
    # only the globs of the project file follow: the ones of the user file are not rewritten
    old_glob, new_glob = glob_escape(Path(old).as_posix()), glob_escape(Path(new).as_posix())
    moved = tuple(
        replace(rule, glob=new_glob + rule.glob[len(old_glob) :])
        if rule.layer == PROJECT_LAYER and f"{rule.glob.lower()}/".startswith(f"{old_glob.lower()}/")
        else rule
        for rule in rules.path_rules
    )
    return replace(rules, path_rules=moved)


def _write_path_lists(config_path: Path, layer: Mapping[str, Any], keys: dict[str, list[str]]) -> None:
    """
    Write the lists of the ``[paths]`` table of a project file, keeping the comments and the rest of the file.

    :param config_path: the project file, which may not exist yet
    :param layer: the file as read before the change
    :param keys: every list of ``PATH_KEYS``, as it must be written
    :return: nothing
    :raises RulesError: if the file cannot be rewritten safely
    """
    # edit the [paths] table in place, or append it when the file has none
    text = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    table = _render_paths_table(keys)
    header = re.search(r"^\[paths\][ \t]*(#.*)?$", text, flags=re.MULTILINE)
    if set(layer.get("paths", {})) - set(PATH_KEYS):
        raise RulesError(f"{PROJECT_CONFIG_NAME}: [paths] has keys other than {', '.join(PATH_KEYS)}")
    if header is None and "paths" in layer:
        raise RulesError(f"{PROJECT_CONFIG_NAME}: write [paths] as a table to change it from here")
    if header is None:
        separator = "" if not text else "\n" if text.endswith("\n") else "\n\n"
        new_text = text + separator + table
    else:
        current = {key: _string_list(layer, "paths", key) for key in PATH_KEYS}
        new_text = _edit_paths_section(text, header, keys, current)

    # never write a file that does not say what was asked
    try:
        written = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as error:
        raise RulesError(f"{PROJECT_CONFIG_NAME} cannot be rewritten safely") from error
    if any(_string_list(written, "paths", key) != keys[key] for key in PATH_KEYS):
        raise RulesError(f"{PROJECT_CONFIG_NAME} cannot be rewritten safely")
    config_path.write_text(new_text, encoding="utf-8")


def add_protected_path(workdir: Path, relative: Path | str) -> str | None:
    """
    Protect a file or folder in ``<workdir>/.ombria.toml``, so the model reads it but can never change it.

    Only the ``paths`` list of the ``[protected]`` table changes; comments and the rest of the file are kept.

    :param workdir: the working folder
    :param relative: the file or folder, relative to the working folder
    :return: the glob that was added, or None when the path was already protected
    :raises RulesError: if the path is outside the folder or missing, or the file cannot be rewritten safely
    """
    # the path must be inside the folder, and is written as an anchored glob, a folder with what is inside it
    root = workdir.resolve()
    target = (root / relative).resolve()
    if target == root or not target.is_relative_to(root) or not target.exists():
        raise RulesError(f"not inside the working folder: {relative}")
    path = target.relative_to(root).as_posix()
    glob = glob_escape(path) + ("/**" if target.is_dir() else "")

    # nothing to do when a rule of the project already covers it
    config_path = root / PROJECT_CONFIG_NAME
    layer = _read_layer(config_path)
    current = _string_list(layer, PROTECTED_TABLE, PROTECTED_KEY)
    if merge_layers([layer]).is_protected(path):
        return None

    # edit the table in place, or append it when the file has none
    text = config_path.read_text(encoding="utf-8") if config_path.is_file() else ""
    keys = {PROTECTED_KEY: [*current, glob]}
    header = re.search(rf"^\[{PROTECTED_TABLE}\][ \t]*(#.*)?$", text, flags=re.MULTILINE)
    if header is None and PROTECTED_TABLE in layer:
        raise RulesError(f"{PROJECT_CONFIG_NAME}: write [{PROTECTED_TABLE}] as a table to change it from here")
    if header is None:
        separator = "" if not text else "\n" if text.endswith("\n") else "\n\n"
        items = ", ".join(json.dumps(item, ensure_ascii=False) for item in keys[PROTECTED_KEY])
        new_text = f"{text}{separator}[{PROTECTED_TABLE}]\n{PROTECTED_KEY} = [{items}]\n"
    else:
        new_text = _edit_paths_section(text, header, keys, {PROTECTED_KEY: current}, names=(PROTECTED_KEY,))

    # never write a file that does not say what was asked
    try:
        written = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as error:
        raise RulesError(f"{PROJECT_CONFIG_NAME} cannot be rewritten safely") from error
    if _string_list(written, PROTECTED_TABLE, PROTECTED_KEY) != keys[PROTECTED_KEY]:
        raise RulesError(f"{PROJECT_CONFIG_NAME} cannot be rewritten safely")
    config_path.write_text(new_text, encoding="utf-8")
    return glob


def summarize_counts(counts: Mapping[str, int]) -> dict[Level, dict[str, int]]:
    """
    Group the counts of masked values by level.

    :param counts: dictionary from placeholder label to number of distinct values
    :return: dictionary from level to counts by label; unknown labels count as masked personal data
    """
    # put each label under its level
    summary: dict[Level, dict[str, int]] = {}
    for label, number in sorted(counts.items()):
        summary.setdefault(LABEL_LEVELS.get(label, Level.MASKED), {})[label] = number
    return summary
