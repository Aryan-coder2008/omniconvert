"""Module entry point for `python -m omniconvert`."""

from __future__ import annotations

import sys

from omniconvert.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
