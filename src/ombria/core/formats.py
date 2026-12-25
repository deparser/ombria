"""Public file-format API for the Ombria core library."""

from ombria.formats import load
from ombria.formats.edits import EDITABLE_WORKBOOK_SUFFIX, apply_edit, read_sheets, why_read_only, workbook_bytes
from ombria.formats.preview import PreviewError, preview_kind, render_preview
from ombria.formats.tables import TABLE_SUFFIXES, WORKBOOK_SUFFIXES, TableError

# the names this module re-exports: the public API of this part of the core library
__all__ = [
    "EDITABLE_WORKBOOK_SUFFIX",
    "TABLE_SUFFIXES",
    "WORKBOOK_SUFFIXES",
    "PreviewError",
    "TableError",
    "apply_edit",
    "load",
    "preview_kind",
    "read_sheets",
    "render_preview",
    "why_read_only",
    "workbook_bytes",
]
