"""Allow ``python -m ombria``."""

import sys

from ombria.frontends.cli import main

sys.exit(main())
