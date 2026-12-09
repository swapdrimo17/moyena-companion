"""The character core stays light: no OpenSSL for a random seed.

``secrets`` imports ``hashlib`` and with it OpenSSL, which cost about 4 MB of
resident memory in the Phase 4 benchmark for one random number. The ambient
seed comes from ``os.urandom`` instead.
"""

from __future__ import annotations

import subprocess
import sys

from moyena.character.ambient import AmbientDirector

HEAVY = ("secrets", "hashlib", "_hashlib")


def test_character_core_does_not_load_openssl() -> None:
    code = (
        "import sys, moyena.character.state, moyena.character.state_reactions;"
        f"print(','.join(m for m in {HEAVY!r} if m in sys.modules))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    assert out.stdout.strip() == ""


def test_unseeded_directors_get_independent_32_bit_seeds() -> None:
    seeds = {AmbientDirector().seed for _ in range(8)}
    assert all(0 <= s < 2**32 for s in seeds)
    assert len(seeds) > 1
