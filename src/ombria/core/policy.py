"""Public path-policy API for the Ombria core library."""

from ombria.policy.rules import (
    LABEL_LEVELS,
    LEVEL_MEANINGS,
    LEVEL_NAMES,
    NOISY_NAMES,
    PROJECT_CONFIG_NAME,
    SOURCE_DEFAULT_GLOB,
    Level,
    Rules,
    RulesError,
    add_protected_path,
    classify_tree,
    folder_rule_level,
    load_rules,
    moved_rules,
    rename_path_levels,
    resolve_in_root,
    set_path_level,
    summarize_counts,
)

# the names this module re-exports: the public API of this part of the core library
__all__ = [
    "LABEL_LEVELS",
    "LEVEL_MEANINGS",
    "LEVEL_NAMES",
    "NOISY_NAMES",
    "PROJECT_CONFIG_NAME",
    "SOURCE_DEFAULT_GLOB",
    "Level",
    "Rules",
    "RulesError",
    "add_protected_path",
    "classify_tree",
    "folder_rule_level",
    "load_rules",
    "moved_rules",
    "rename_path_levels",
    "resolve_in_root",
    "set_path_level",
    "summarize_counts",
]
