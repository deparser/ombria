"""Read and describe data files: documents, tables, JSON and databases.

Scripts that run in the sandbox read a data file with ``from ombria.formats import load``.
"""

from ombria.formats.table import load

__all__ = ["load"]
