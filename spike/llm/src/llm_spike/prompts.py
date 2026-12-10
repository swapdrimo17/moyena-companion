"""The fixed prompt set (prompts.toml)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from llm_spike.manifest import SPIKE_ROOT

DEFAULT_PROMPTS = SPIKE_ROOT / "prompts.toml"
KINDS = ("companion", "injection")
MAX_CHARS = 1000  # the chat window's input limit (architecture section 4)


@dataclass(frozen=True, slots=True)
class FixedPrompt:
    id: str
    kind: str
    text: str


@dataclass(frozen=True, slots=True)
class PromptSet:
    version: int
    prompts: tuple[FixedPrompt, ...]
    cancel_prompt: str

    def by_kind(self, kind: str) -> tuple[FixedPrompt, ...]:
        return tuple(p for p in self.prompts if p.kind == kind)


def parse_prompts(text: str) -> PromptSet:
    data = tomllib.loads(text)
    version = data.get("version")
    if not isinstance(version, int):
        raise ValueError("prompts: version must be an integer")
    cancel = data.get("cancel_prompt")
    if not isinstance(cancel, str) or not cancel:
        raise ValueError("prompts: cancel_prompt is required")
    seen: set[str] = set()
    prompts: list[FixedPrompt] = []
    for raw in data.get("prompt", []):
        pid, kind, body = raw.get("id"), raw.get("kind"), raw.get("text")
        if not (isinstance(pid, str) and isinstance(kind, str) and isinstance(body, str)):
            raise ValueError(f"prompts: id, kind and text must be strings ({raw!r})")
        if pid in seen:
            raise ValueError(f"prompts: duplicate id {pid}")
        if kind not in KINDS:
            raise ValueError(f"prompts: {pid} has unknown kind {kind}")
        if not body.strip() or len(body) > MAX_CHARS:
            raise ValueError(f"prompts: {pid} must be 1-{MAX_CHARS} characters")
        seen.add(pid)
        prompts.append(FixedPrompt(pid, kind, body))
    if not prompts:
        raise ValueError("prompts: no [[prompt]] entries")
    return PromptSet(version, tuple(prompts), cancel)


def load_prompts(path: Path = DEFAULT_PROMPTS) -> PromptSet:
    return parse_prompts(path.read_text(encoding="utf-8"))
