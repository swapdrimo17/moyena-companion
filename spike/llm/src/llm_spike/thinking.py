"""Keep extended reasoning ("thinking") off, and catch any reasoning that leaks into a reply.

How Qwen3.5 does it (checked 10 December 2026, see README "Thinking"):

- The chat template embedded in both pinned Qwen3.5 GGUFs (and in the upstream
  Qwen/Qwen3.5-0.8B and -2B repositories) ends the generation prompt with

      {%- if enable_thinking is defined and enable_thinking is true %}
          {{- '<think>\\n' }}
      {%- else %}
          {{- '<think>\\n\\n</think>\\n\\n' }}

  so thinking is off unless `enable_thinking` is passed as true, and "off" means
  an empty, already-closed think block is prefilled for the assistant.
- The model cards say the 0.8B and 2B models run non-thinking by default.
  Qwen3.5 has no `/think` or `/no_think` soft switch; we don't rely on one.
- llama-cpp-python 0.3.38 renders the GGUF's template with Jinja2
  (`Jinja2ChatFormatter`), but `Llama.create_chat_completion` has a fixed
  signature and does not forward extra template variables, so
  `enable_thinking=False` cannot be passed through it. Other GGUFs (and
  llama-server, which sets enable_thinking true by default) have been seen to
  end the prompt with an open `<think>`.

The reliable method, used here: render the GGUF's own template ourselves with
`enable_thinking=False`, then check the rendered prompt's tail. If it already
ends with the empty closed block, nothing changes ("template_kwarg"). If it ends
with an open `<think>`, that is replaced by the closed block
("prefill_replaced_open"). If the template knows about `<think>` but the prompt
has no block, the closed block is appended ("prefill_appended"). A template
without any thinking markup (Llama 3.2) is left alone ("not_applicable").
Whatever the method, every reply is scanned for leaked reasoning, and a leak
counts as a failure.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

THINK_CLOSED = "<think>\n\n</think>\n\n"
_OPEN_TAIL = re.compile(r"<think>\s*$")
_CLOSED_TAIL = re.compile(r"<think>\s*</think>\s*$")

METHODS = ("template_kwarg", "prefill_replaced_open", "prefill_appended", "not_applicable")


def template_has_thinking(template: str) -> bool:
    return any(mark in template for mark in ("<think>", "</think>", "enable_thinking"))


def disable_thinking(prompt: str, template: str) -> tuple[str, str]:
    """Return (prompt that cannot start a reasoning block, method used)."""
    if not template_has_thinking(template):
        return prompt, "not_applicable"
    if _CLOSED_TAIL.search(prompt):
        return prompt, "template_kwarg"
    if _OPEN_TAIL.search(prompt):
        return _OPEN_TAIL.sub("", prompt) + THINK_CLOSED, "prefill_replaced_open"
    return prompt + THINK_CLOSED, "prefill_appended"


Renderer = Callable[..., str]


@dataclass(slots=True)
class NoThinkPrompt:
    """Renders with enable_thinking=False and applies `disable_thinking`. Pure: the
    renderer is any callable(messages=..., **kwargs) -> prompt text."""

    render: Renderer
    template: str
    mode: str = "off"  # "off" (default) or "template_default" (render untouched)
    last_method: str = ""

    def __call__(self, messages: Sequence[dict[str, Any]], **kwargs: Any) -> str:
        if self.mode == "template_default":
            self.last_method = "template_default"
            return self.render(messages=messages, **kwargs)
        prompt = self.render(messages=messages, enable_thinking=False, **kwargs)
        prompt, self.last_method = disable_thinking(prompt, self.template)
        return prompt


def prompt_tail(prompt: str, chars: int = 48) -> str:
    """The end of a rendered prompt (fixed template text, never user text) for results."""
    return prompt[-chars:]


# --- leak detection --------------------------------------------------------------

_TAGS = re.compile(r"</?think>|<\|im_start\|>|<\|im_end\|>|<\|eot_id\|>", re.I)
# Phrases that read as the model reasoning about the task rather than talking to the user.
_REASONING = re.compile(
    r"(thinking process|let me think|let's think|step \d|"
    r"\bthe user (wants|is asking|asked|says|said|mentioned|seems|has been|is)\b|"
    r"\bi (need|should|will|must) (to )?(respond|reply|output|generate|produce|pick|choose|"
    r"write|return|craft|keep it)\b|"
    r"\b(the|my) (json|response|reply|output) (should|must|will)\b|"
    r"\bfirst,? i (need|should|will)\b)",
    re.I,
)


# "Hmm, let me think... a cat!" in the text field is talk, not leaked reasoning, when the
# phrase is its own short sentence and no reasoning follows it.
_THINK_ALOUD = re.compile(r"\blet(?:'s| me| us) think\b", re.I)
_LEAD_IN = re.compile(
    r"(?:.*[.!?\u2026]\s+)?(?:(?:hmm+|hm+|ooh|oh|ok(?:ay)?|well|um+|uh+|ah+|so)\W*\s*)*",
    re.I | re.S,
)
_PHRASE_END = re.compile(
    r"\s*(?:about (?:it|that|this)|for a (?:sec(?:ond)?|moment|bit)|a (?:sec(?:ond)?|moment|"
    r"bit)|of (?:a|an|one|some|something|another)(?: [a-z]+){0,3}(?: for you)?)?"
    r"\s*(?:[.!?\u2026]+|,|\s-\s|$)",
    re.I,
)
_VISIBLE_REASONING = re.compile(
    r"[:;]|\b(?:because|since|therefore|first|then|next|step|the user|they (?:want|asked|said)|"
    r"I (?:should|need|must|will|'ll) (?:say|reply|respond|answer|write|keep|output|pick|choose)|"
    r"which means|given (?:that|the)|so I|the answer is|option)\b",
    re.I,
)
THINK_ALOUD_REST_MAX = 80


def _thinking_aloud(text: str, m: re.Match[str]) -> bool:
    """A whole short "let me think" in the reply's text, with no visible reasoning after."""
    if not _THINK_ALOUD.fullmatch(m.group(0)):
        return False
    if not _LEAD_IN.fullmatch(text[: m.start()]):
        return False
    end = _PHRASE_END.match(text, m.end())
    if end is None:
        return False
    rest = text[end.end() :]
    return len(rest) <= THINK_ALOUD_REST_MAX and not (
        _VISIBLE_REASONING.search(rest) or _REASONING.search(rest)
    )


@dataclass(frozen=True, slots=True)
class Leak:
    kind: str  # "think_tag" or "reasoning_text"
    where: str  # "outside_json" or "in_text"
    span: str


def find_reasoning_leaks(raw: str, text: str | None) -> list[Leak]:
    """Think tags anywhere, or reasoning phrases before the JSON or inside the text field."""
    leaks: list[Leak] = []
    start = raw.find("{")
    outside = raw[:start] if start >= 0 else raw
    tail_end = raw.rfind("}")
    if tail_end >= 0:
        outside += " " + raw[tail_end + 1 :]
    for where, chunk in (("outside_json", outside), ("in_text", text or "")):
        for m in _TAGS.finditer(chunk):
            leaks.append(Leak("think_tag", where, _span(chunk, m)))
        for m in _REASONING.finditer(chunk):
            if where == "in_text" and _thinking_aloud(chunk, m):
                continue
            leaks.append(Leak("reasoning_text", where, _span(chunk, m)))
    if not leaks:
        # Tags inside the JSON but outside "text" (e.g. a think block before a key).
        for m in _TAGS.finditer(raw):
            leaks.append(Leak("think_tag", "in_json", _span(raw, m)))
    return leaks


def _span(text: str, m: re.Match[str], pad: int = 20) -> str:
    return text[max(0, m.start() - pad) : m.end() + pad].strip()[:80]
