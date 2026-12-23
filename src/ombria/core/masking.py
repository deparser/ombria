"""Public masking API for the Ombria core library."""

from ombria.masking.analysis import (
    PRIORITY_CHANGED,
    PRIORITY_VISIBLE,
    AnalysisWorker,
    FindingsCache,
    FindingsStore,
    split_paragraphs,
)
from ombria.masking.masker import ENTITY_LABELS, Masker, analysis_version, build_analyzer, missing_detectors_message
from ombria.masking.session import DEFAULT_BASE_DIR, SessionStore, purge_stale

# the names this module re-exports: the public API of this part of the core library
__all__ = [
    "DEFAULT_BASE_DIR",
    "ENTITY_LABELS",
    "PRIORITY_CHANGED",
    "PRIORITY_VISIBLE",
    "AnalysisWorker",
    "FindingsCache",
    "FindingsStore",
    "Masker",
    "SessionStore",
    "analysis_version",
    "build_analyzer",
    "missing_detectors_message",
    "purge_stale",
    "split_paragraphs",
]
