#!/usr/bin/env python3
"""Restore a backup into a throwaway container and prove it is usable."""
import os
import sys

if sys.version_info < (3, 9):
    sys.exit("will-it-restore needs Python 3.9 or newer")

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from wir.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
