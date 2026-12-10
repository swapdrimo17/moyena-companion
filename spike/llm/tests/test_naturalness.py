"""Naturalness proxies and the blind side-by-side sheet."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from llm_spike.naturalness import build_sheet, main, proxies


def test_short_friendly_reply_has_no_codes() -> None:
    p = proxies("Twenty-five minutes in. Stretch with me?", "proactive")
    assert p["codes"] == [] and p["sentences"] == 2 and p["questions"] == 1


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("x" * 121, "over_soft_length"),
        ("One. Two. Three.", "too_many_sentences"),
        ("Tea? Water? Walk?", "too_many_questions"),
        ("As an AI, I suggest a break.", "boilerplate"),
        ("Is there anything else I can help with?", "boilerplate"),
        ("You should take a break now.", "pushy"),
        ("Wow! Yay! Go!", "over_excited"),
    ],
)
def test_proxy_codes(text: str, code: str) -> None:
    assert code in proxies(text, "proactive")["codes"]


def test_chat_has_a_longer_soft_limit() -> None:
    assert proxies("x" * 150, "chat")["codes"] == []


def run(model: str, replies: dict[str, str], label: str = "camera-off") -> dict[str, Any]:
    return {
        "model": {"id": model},
        "label": label,
        "settings": {"replies_kept": True},
        "items": {k: f"<context>{k}</context>" for k in replies},
        "turns": [
            {"prompt_id": k, "mode": "grammar", "order": "expression_first", "reply_text": v}
            for k, v in replies.items()
        ]
        + [{"prompt_id": "x", "mode": "prompt", "order": "expression_first", "reply_text": "no"}],
    }


def test_sheet_is_blind_and_the_key_maps_back() -> None:
    a = run("small", {"d-1": "small says one", "d-2": "small says two", "only-a": "?"})
    b = run("big", {"d-1": "big says one", "d-2": "big says two"})
    sheet, key = build_sheet([a, b], seed=3)
    assert [row["item"] for row in sheet] == ["d-1", "d-2"]  # common items only
    names = {entry["run"] for entry in key}
    assert names == {"small [camera-off]", "big [camera-off]"}
    for row in sheet:
        assert not names & set(row.values())  # run names only in the key
        assert "rating_A (1-5)" in row and row["best"] == ""
        assert row["shown_to_model"].startswith("<context>")
    for entry in key:
        row = next(r for r in sheet if r["item"] == entry["item"])
        reply = row[f"reply_{entry['letter']}"]
        assert reply.startswith(entry["run"].split(" ")[0])
    assert all("small" not in h and "big" not in h for h in sheet[0])  # no model in headers
    orders = {tuple(r["run"] for r in key if r["item"] == i) for i in ("d-1", "d-2")}
    assert all(len(o) == 2 for o in orders)


def test_sheet_command_writes_three_files(tmp_path: Path) -> None:
    paths = []
    for name in ("small", "big"):
        p = tmp_path / f"{name}.json"
        p.write_text(json.dumps(run(name, {"d-1": f"{name} hi"})))
        paths.append(str(p))
    out = tmp_path / "sheet"
    assert main([*paths, "--out", str(out)]) == 0
    rows = list(csv.DictReader((out / "naturalness_sheet.csv").open()))
    assert len(rows) == 1 and {"reply_A", "reply_B"} <= set(rows[0])
    assert (out / "naturalness_key.csv").read_text().count("\n") == 3
    assert "Don't open naturalness_key.csv" in (out / "naturalness_sheet.md").read_text()


def test_sheet_refuses_runs_without_replies(tmp_path: Path) -> None:
    data = run("small", {"d-1": "hi"})
    data["settings"]["replies_kept"] = False
    p = tmp_path / "r.json"
    p.write_text(json.dumps(data))
    assert main([str(p), "--out", str(tmp_path / "o")]) == 1
