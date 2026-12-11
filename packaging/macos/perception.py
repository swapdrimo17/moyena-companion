"""Entry point of the isolated helper (PyInstaller runs this file)."""

from __future__ import annotations

import os

from moyena.perception.isolation.worker import main

if __name__ == "__main__":
    os._exit(main())  # skip teardown: MediaPipe would try to flush its metrics
