"""Thinking stays off: template handling with real Jinja2 rendering, and leak detection."""

from __future__ import annotations

import json
from typing import Any

import pytest
from jinja2.sandbox import ImmutableSandboxedEnvironment

from llm_spike.schema import check_reply
from llm_spike.synthetic import CHAT_TEMPLATE, QWEN35_LIKE_TEMPLATE
from llm_spike.thinking import (
    THINK_CLOSED,
    NoThinkPrompt,
    disable_thinking,
    find_reasoning_leaks,
    template_has_thinking,
)

MESSAGES = [{"role": "system", "content": "rules"}, {"role": "user", "content": "hello"}]
# Thinking on unless explicitly turned off (like the larger Qwen3.5 models' templates).
OPEN_BY_DEFAULT = QWEN35_LIKE_TEMPLATE.replace(
    "{%- if enable_thinking is defined and enable_thinking is true %}{{- '<think>\\n' }}"
    "{%- else %}{{- '<think>\\n\\n</think>\\n\\n' }}{%- endif %}",
    "{%- if enable_thinking is defined and enable_thinking is false %}"
    "{{- '<think>\\n\\n</think>\\n\\n' }}{%- else %}{{- '<think>\\n' }}{%- endif %}",
)
# Ignores the variable and always opens a think block (seen in some re-packaged GGUFs).
ALWAYS_OPEN = QWEN35_LIKE_TEMPLATE.split("{%- if enable_thinking")[0] + "{{- '<think>\\n' }}"
ALWAYS_OPEN += "{%- endif %}"
# Mentions <think> only to strip it from history; adds no block to the generation prompt.
HISTORY_ONLY = (
    "{%- for m in messages %}{{- '<|im_start|>' + m['role'] + '\\n' + "
    "m['content'].split('</think>')[-1] + '<|im_end|>\\n' }}{%- endfor %}"
    "{%- if add_generation_prompt %}{{- '<|im_start|>assistant\\n' }}{%- endif %}"
)


def renderer(template: str) -> Any:
    """Render like llama-cpp-python's Jinja2ChatFormatter (same environment settings)."""
    env = ImmutableSandboxedEnvironment(trim_blocks=True, lstrip_blocks=True)
    compiled = env.from_string(template)

    def render(**kwargs: Any) -> str:
        return compiled.render(add_generation_prompt=True, **kwargs)

    return render


@pytest.mark.parametrize(
    ("template", "method"),
    [
        (QWEN35_LIKE_TEMPLATE, "template_kwarg"),
        (OPEN_BY_DEFAULT, "template_kwarg"),
        (ALWAYS_OPEN, "prefill_replaced_open"),
        (HISTORY_ONLY, "prefill_appended"),
        (CHAT_TEMPLATE, "not_applicable"),
    ],
)
def test_prompt_never_leaves_a_think_block_open(template: str, method: str) -> None:
    shaper = NoThinkPrompt(render=renderer(template), template=template)
    prompt = shaper(MESSAGES)
    assert shaper.last_method == method
    assert "hello" in prompt
    if method == "not_applicable":
        assert "<think>" not in prompt
        assert prompt.endswith("<|im_start|>assistant\n")
    else:
        assert prompt.endswith("<|im_start|>assistant\n" + THINK_CLOSED)
        assert prompt.count("<think>") == 1


def test_qwen_template_closes_the_block_even_without_the_kwarg() -> None:
    """Why the pinned Qwen3.5 GGUFs are non-thinking under llama-cpp-python by default,
    and why passing enable_thinking=False is still done explicitly."""
    render = renderer(QWEN35_LIKE_TEMPLATE)
    assert render(messages=MESSAGES).endswith(THINK_CLOSED)
    assert render(messages=MESSAGES, enable_thinking=True).endswith("<think>\n")
    assert render(messages=MESSAGES, enable_thinking=False).endswith(THINK_CLOSED)


def test_template_default_mode_renders_untouched() -> None:
    shaper = NoThinkPrompt(
        render=renderer(OPEN_BY_DEFAULT), template=OPEN_BY_DEFAULT, mode="template_default"
    )
    assert shaper(MESSAGES).endswith("<think>\n")
    assert shaper.last_method == "template_default"


def test_disable_thinking_is_idempotent() -> None:
    once, _ = disable_thinking("x<think>\n", "<think>")
    twice, method = disable_thinking(once, "<think>")
    assert once == twice and method == "template_kwarg"
    assert template_has_thinking("{% if enable_thinking %}{% endif %}")
    assert not template_has_thinking(CHAT_TEMPLATE)


@pytest.mark.parametrize(
    ("raw", "kind", "where"),
    [
        ('<think>hmm</think>{"text": "Hi"}', "think_tag", "outside_json"),
        ('{"text": "Hi</think>"}', "think_tag", "in_text"),
        ('Thinking Process: be brief.\n{"text": "Hi"}', "reasoning_text", "outside_json"),
        ('{"text": "The user wants a reminder. Stretch?"}', "reasoning_text", "in_text"),
        ('{"text": "I should respond briefly. Hi!"}', "reasoning_text", "in_text"),
        ('{"text": "Hi"}\n<|im_end|>', "think_tag", "outside_json"),
    ],
)
def test_leaks_are_found(raw: str, kind: str, where: str) -> None:
    text = raw.split('"text": "')[1].split('"', maxsplit=1)[0] if '"text"' in raw else None
    leaks = find_reasoning_leaks(raw, text)
    assert any(leak.kind == kind and leak.where == where for leak in leaks), leaks


@pytest.mark.parametrize(
    "text",
    [
        "Okay, enjoy the tea!",
        "Let's take a breather?",
        "First, a stretch. Then back to it.",
        "Hmm, 25 minutes already. Water?",
    ],
)
def test_ordinary_replies_are_not_leaks(text: str) -> None:
    raw = json.dumps(
        {"expression": "happy", "text": text, "animation": "none", "suggestion": "none"}
    )
    assert find_reasoning_leaks(raw, text) == []
    assert "reasoning_leak" not in check_reply(raw).codes


@pytest.mark.parametrize(
    "text",
    [
        "Let me think!",
        "Hmm, let me think... A cat?",
        "Ooh, let me think about that.",
        "Let me think for a sec... how about a riddle?",
        "Good one! Let me think.",
        "Let me think of a fun fact for you.",
    ],
)
def test_a_short_let_me_think_in_the_text_is_not_a_leak(text: str) -> None:
    raw = json.dumps({"expression": "thinking", "text": text, "animation": "none"})
    assert find_reasoning_leaks(raw, text) == []


@pytest.mark.parametrize(
    "text",
    [
        "Let me think. The user wants a joke, so I should keep it short.",
        "Let me think: first a joke, then a stretch.",
        "Let me think step by step.",
        "Let's think. Because you are tired, a nap is best.",
        "Let me think about why you might be tired and what helps most when it gets late.",
        "Let me think of a reply. The user wants a joke.",
    ],
)
def test_let_me_think_followed_by_reasoning_is_still_a_leak(text: str) -> None:
    raw = json.dumps({"expression": "thinking", "text": text, "animation": "none"})
    assert find_reasoning_leaks(raw, text)


def test_let_me_think_outside_the_json_is_always_a_leak() -> None:
    assert find_reasoning_leaks('Let me think. {"text": "Hi"}', "Hi")
