"""Command line: python3 -m btrc, the same as python3 -m btrc.cli."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
