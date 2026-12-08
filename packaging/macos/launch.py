"""Entry point for the bundled macOS app (PyInstaller runs this file)."""

from __future__ import annotations

import sys

from moyena.__main__ import main

if __name__ == "__main__":
    # Older macOS versions pass a -psn_* process serial number to apps started
    # from Finder; it is not ours to parse.
    sys.exit(main([a for a in sys.argv[1:] if not a.startswith("-psn")]))
