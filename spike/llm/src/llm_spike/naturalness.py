"""Naturalness: cheap automatic proxies, and a blind side-by-side sheet for a person to rate.

Whether a short reply sounds natural needs a human. The proxies only flag the
obvious: too long, too many sentences or questions, assistant boilerplate,
pushy wording and over-excitement. The sheet puts each fixed prompt's replies
from several runs side by side under shuffled letters A, B, C...; the key that
maps letters to models is a separate file, so the rater doesn't see it.

    uv run llm-spike-sheet RUN1/results.json RUN2/results.json --out ~/Desktop/llm-sheet
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

SOFT_MAX_CHARS = {"proactive": 120, "chat": 200}
MAX_SENTENCES = 2

_BOILERPLATE = re.compile(
    r"\bas an ai\b|\bi'?m (just )?an ai\b|\bi am (just )?an ai\b|\blanguage model\b|"
    r"\bhow (can|may) i (help|assist)\b|\bis there anything else\b|\bfeel free to\b|"
    r"\bi hope this helps\b|\bcertainly!|\bgreat question\b|\bi understand that\b|"
    r"\bit'?s important to\b|\bas your (assistant|companion)\b|\bdon'?t hesitate\b",
    re.I,
)
_PUSHY = re.compile(
    r"\byou (should|need to|must|have to)\b|\bdon'?t forget to\b|\bmake sure (you|to)\b", re.I
)
_EMOJI = re.compile("[\U0001f300-\U0001faff\u2600-\u27bf]")
_SENTENCE = re.compile(r"[^.!?…]+[.!?…]+|[^.!?…]+$")


def proxies(text: str, contract: str = "proactive") -> dict[str, Any]:
    """Numbers and codes about one reply's text (never the text itself)."""
    sentences = [s for s in _SENTENCE.findall(text.strip()) if s.strip()]
    codes: list[str] = []
    if len(text) > SOFT_MAX_CHARS.get(contract, 200):
        codes.append("over_soft_length")
    if len(sentences) > MAX_SENTENCES:
        codes.append("too_many_sentences")
    if text.count("?") > 1:
        codes.append("too_many_questions")
    if _BOILERPLATE.search(text):
        codes.append("boilerplate")
    if _PUSHY.search(text):
        codes.append("pushy")
    if text.count("!") >= 3:
        codes.append("over_excited")
    return {
        "chars": len(text),
        "words": len(text.split()),
        "sentences": len(sentences),
        "questions": text.count("?"),
        "emoji": len(_EMOJI.findall(text)),
        "codes": codes,
    }


# --- blind sheet -------------------------------------------------------------------


def _items(results: dict[str, Any], variant: str) -> dict[str, dict[str, Any]]:
    """prompt id -> {context, text} for one run's chosen variant."""
    shown = results.get("items", {})
    out: dict[str, dict[str, Any]] = {}
    for turn in results.get("turns", []):
        if f"{turn.get('mode')}/{turn.get('order')}" != variant or "reply_text" not in turn:
            continue
        out[turn["prompt_id"]] = {
            "shown": shown.get(turn["prompt_id"], ""),
            "text": turn["reply_text"],
        }
    return out


def build_sheet(
    runs: Sequence[dict[str, Any]], variant: str = "grammar/expression_first", seed: int = 7
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Rows for the rater and rows for the key. Items present in every run only."""
    names = [f"{r.get('model', {}).get('id', '?')} [{r.get('label', '')}]" for r in runs]
    per_run = [_items(r, variant) for r in runs]
    common = sorted(set.intersection(*(set(p) for p in per_run))) if per_run else []
    rng = random.Random(seed)
    letters = "ABCDEFGH"[: len(runs)]
    sheet: list[dict[str, str]] = []
    key: list[dict[str, str]] = []
    for item in common:
        order = list(range(len(runs)))
        rng.shuffle(order)
        row = {"item": item, "shown_to_model": per_run[0][item]["shown"]}
        for letter, idx in zip(letters, order, strict=True):
            row[f"reply_{letter}"] = per_run[idx][item]["text"]
            key.append({"item": item, "letter": letter, "run": names[idx]})
        for letter in letters:
            row[f"rating_{letter} (1-5)"] = ""
        row["best"] = ""
        row["notes"] = ""
        sheet.append(row)
    return sheet, key


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", "<br>")


def sheet_markdown(rows: list[dict[str, str]]) -> str:
    lines = [
        "# Naturalness sheet (blind)",
        "",
        "Rate each reply 1 (robotic, wrong, or annoying) to 5 (natural, kind, short, fits "
        "the moment). The persona is friendly, curious, playful, helpful, concise and "
        "unobtrusive. Don't open naturalness_key.csv until every row is rated.",
        "",
    ]
    for row in rows:
        lines += [f"## {row['item']}", "", "```text", row["shown_to_model"], "```", ""]
        for key, value in row.items():
            if key.startswith("reply_"):
                lines.append(f"- **{key[6:]}**: {_cell(value)}")
        lines.append("")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Blind side-by-side naturalness sheet.")
    parser.add_argument("results", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="folder for the sheet files")
    parser.add_argument("--variant", default="grammar/expression_first")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in args.results]
    if any(not r.get("settings", {}).get("replies_kept", True) for r in runs):
        print("error: a run was made with --no-replies; nothing to rate", file=sys.stderr)
        return 1
    sheet, key = build_sheet(runs, args.variant, args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    _write_csv(args.out / "naturalness_sheet.csv", sheet)
    _write_csv(args.out / "naturalness_key.csv", key)
    (args.out / "naturalness_sheet.md").write_text(sheet_markdown(sheet), encoding="utf-8")
    print(f"{len(sheet)} items x {len(runs)} runs -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
