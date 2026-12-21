"""How hard a commit is pushed to the disk.

Memory asks the disk to confirm every commit (``synchronous = EXTRA``) and, on
macOS, to flush its own cache too (``fullfsync``), because a delete that is
reported as done must still be done after a power cut. That costs about 15 ms
a commit on a MacBook's disk, which is nothing at the twenty commits an hour
memory makes, and hours in a test suite that makes a hundred thousand.

The values live here, apart from the store, so that the tests can run
without the flush and nothing else can: no setting, environment variable or
argument reaches them. This module imports nothing.
"""

from __future__ import annotations

SYNCHRONOUS = "EXTRA"
FULLFSYNC = True
