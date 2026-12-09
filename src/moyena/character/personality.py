"""The character's own temperament. No Qt.

Four numbers in [0, 1] that change how often and how the character moves. They
describe the character, never the user, and nothing about the user feeds back
into them. The defaults make a calm work companion: low energy, moderately
curious, a little sleepy and highly restrained.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields

TRAITS = ("energy", "curiosity", "sleepiness", "restraint")


@dataclass(frozen=True, slots=True)
class Personality:
    energy: float = 0.3  # shorter gaps, more fidgeting and stretching
    curiosity: float = 0.5  # more looking around
    sleepiness: float = 0.3  # more dozing
    restraint: float = 0.8  # longer gaps between flourishes

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError(f"{f.name} must be a number, not {value!r}")
            if not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise ValueError(f"{f.name} must be in [0, 1], not {value!r}")

    def affinity(self, trait: str | None) -> float:
        """Weight multiplier for a behaviour tied to ``trait``: 0.25 at 0,
        1.0 at 0.5 and 1.75 at 1. No trait means neutral."""
        if trait is None:
            return 1.0
        if trait not in TRAITS:
            raise ValueError(f"unknown trait {trait!r}")
        return 0.25 + 1.5 * float(getattr(self, trait))

    def gap_scale(self) -> float:
        """Multiplier for the pause between flourishes. Exactly 1 at the
        defaults, from about 0.45 (eager) to about 1.24 (reserved)."""
        return (0.7 + 0.375 * self.restraint) * (1.15 - 0.5 * self.energy)
