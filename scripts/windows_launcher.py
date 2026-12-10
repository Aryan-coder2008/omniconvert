"""Entry point for the packaged Windows application."""

import sys

from omniconvert.cli import main


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["serve"]))
