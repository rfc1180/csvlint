"""Entry point for `python -m csvlint`."""

import sys

from csvlint.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
