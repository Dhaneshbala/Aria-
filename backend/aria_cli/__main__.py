"""Allow ``python -m aria_cli`` to behave like the ``aria`` executable."""

from __future__ import annotations

import sys

from aria_cli.app import main

if __name__ == "__main__":
    sys.exit(main())
