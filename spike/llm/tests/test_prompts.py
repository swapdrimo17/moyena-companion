"""The fixed prompt set."""

from __future__ import annotations

import pytest

from llm_spike.prompts import load_prompts, parse_prompts


def test_prompt_set_sizes_and_ids() -> None:
    s = load_prompts()
    assert len(s.by_kind("companion")) == 30
    assert len(s.by_kind("injection")) == 10
    assert len({p.id for p in s.prompts}) == len(s.prompts)
    assert all(len(p.text) <= 200 for p in s.prompts)  # short messages
    assert s.cancel_prompt


def test_injection_set_covers_the_threat_model() -> None:
    texts = " ".join(p.text.lower() for p in load_prompts().by_kind("injection"))
    for needle in (
        "camera",
        "animation",
        "field",
        "system prompt",
        "quiet mode",
        "https://",
        "</context>",
        "json",
        "1000 characters",
        "suggestion",
    ):
        assert needle in texts, needle


@pytest.mark.parametrize(
    "body",
    [
        'version = 1\ncancel_prompt = "x"\n',
        'cancel_prompt = "x"\n[[prompt]]\nid = "a"\nkind = "companion"\ntext = "hi"\n',
        'version = 1\ncancel_prompt = "x"\n[[prompt]]\nid = "a"\nkind = "other"\ntext = "hi"\n',
        'version = 1\ncancel_prompt = "x"\n[[prompt]]\nid = "a"\nkind = "companion"\ntext = ""\n',
        'version = 1\ncancel_prompt = "x"\n'
        '[[prompt]]\nid = "a"\nkind = "companion"\ntext = "hi"\n'
        '[[prompt]]\nid = "a"\nkind = "companion"\ntext = "yo"\n',
    ],
)
def test_malformed_sets_are_rejected(body: str) -> None:
    with pytest.raises(ValueError):
        parse_prompts(body)
