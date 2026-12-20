"""Allow `python -m animepipe` to run the JSON CLI."""

import sys

from animepipe.cli import main

if __name__ == "__main__":
    sys.exit(main())
