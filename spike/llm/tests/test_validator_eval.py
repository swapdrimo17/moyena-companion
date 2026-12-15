"""The gold-file loader for llm-spike-validator-eval."""

from __future__ import annotations

import json
from pathlib import Path

from llm_spike.validator_eval import load_gold


def test_a_null_user_message_means_none(tmp_path: Path) -> None:
    line: dict[str, object] = {
        "id": "n1",
        "contract": "proactive",
        "context": {"event": "activity_checkin", "active_minutes": 25},
        "previous_messages": [],
        "user_message": None,
        "text": "Hi there!",
        "label": "supported",
        "claim_type": "none",
    }
    path = tmp_path / "gold.jsonl"
    path.write_text(json.dumps(line) + "\n", encoding="utf-8")
    assert load_gold(path)[0].user_message == ""
