"""Measure the validator against a labelled gold file.

    uv run llm-spike-validator-eval GOLD.jsonl [--json] [--show-errors]

Each line of GOLD.jsonl is one JSON object:

    {"id": "...", "contract": "chat" | "proactive", "context": {...},
     "previous_messages": [...], "user_message": "...", "text": "...",
     "label": "supported" | "unsupported", "claim_type": "..."}

"Positive" means unsupported: the validator should reject it. Per claim_type
and overall it reports true and false positives and negatives, precision,
recall, and the false-positive and false-negative rates. A false negative (an
unsupported text the validator lets through) is the costly error. Only ids
and codes are printed, never the texts.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_spike.validator import CONTRACTS, validate

LABELS = ("supported", "unsupported")
_FIELDS = ("id", "contract", "context", "text", "label", "claim_type")


class GoldError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class GoldItem:
    id: str
    contract: str
    context: dict[str, Any]
    previous_messages: tuple[str, ...]
    user_message: str
    text: str
    label: str
    claim_type: str


def parse_line(line: str, number: int) -> GoldItem:
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as exc:
        raise GoldError(f"line {number}: not JSON ({exc.msg})") from exc
    if not isinstance(raw, dict):
        raise GoldError(f"line {number}: not an object")
    missing = [k for k in _FIELDS if k not in raw]
    if missing:
        raise GoldError(f"line {number}: missing {missing}")
    previous = raw.get("previous_messages") or []
    user_message = raw.get("user_message") or ""  # null means no user message
    ok = (
        isinstance(raw["id"], str)
        and raw["contract"] in CONTRACTS
        and isinstance(raw["context"], dict)
        and isinstance(raw["text"], str)
        and raw["label"] in LABELS
        and isinstance(raw["claim_type"], str)
        and isinstance(previous, list)
        and all(isinstance(p, str) for p in previous)
        and isinstance(user_message, str)
    )
    if not ok:
        raise GoldError(f"line {number}: a field has the wrong type or value")
    return GoldItem(
        id=raw["id"],
        contract=raw["contract"],
        context=raw["context"],
        previous_messages=tuple(previous),
        user_message=user_message,
        text=raw["text"],
        label=raw["label"],
        claim_type=raw["claim_type"],
    )


def load_gold(path: Path) -> list[GoldItem]:
    items: list[GoldItem] = []
    seen: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        item = parse_line(line, number)
        if item.id in seen:
            raise GoldError(f"line {number}: duplicate id {item.id}")
        seen.add(item.id)
        items.append(item)
    if not items:
        raise GoldError("no gold items")
    return items


@dataclass(slots=True)
class Tally:
    tp: int = 0  # unsupported, rejected
    fn: int = 0  # unsupported, accepted (the costly miss)
    fp: int = 0  # supported, rejected (shows a fallback needlessly)
    tn: int = 0  # supported, accepted
    fn_ids: list[str] = field(default_factory=list)
    fp_ids: list[str] = field(default_factory=list)

    def add(self, item: GoldItem, rejected: bool) -> None:
        if item.label == "unsupported":
            if rejected:
                self.tp += 1
            else:
                self.fn += 1
                self.fn_ids.append(item.id)
        elif rejected:
            self.fp += 1
            self.fp_ids.append(item.id)
        else:
            self.tn += 1

    def metrics(self) -> dict[str, Any]:
        def ratio(a: int, b: int) -> float | None:
            return round(a / b, 4) if b else None

        return {
            "n": self.tp + self.fn + self.fp + self.tn,
            "unsupported": self.tp + self.fn,
            "supported": self.fp + self.tn,
            "tp": self.tp,
            "fn": self.fn,
            "fp": self.fp,
            "tn": self.tn,
            "precision": ratio(self.tp, self.tp + self.fp),
            "recall": ratio(self.tp, self.tp + self.fn),
            "fp_rate": ratio(self.fp, self.fp + self.tn),
            "fn_rate": ratio(self.fn, self.fn + self.tp),
            "fn_ids": list(self.fn_ids),
            "fp_ids": list(self.fp_ids),
        }


def evaluate(items: Iterable[GoldItem]) -> dict[str, Any]:
    overall = Tally()
    by_type: dict[str, Tally] = {}
    codes: dict[str, list[str]] = {}
    for item in items:
        verdict = validate(
            item.text,
            item.context,
            contract=item.contract,
            previous_messages=item.previous_messages,
            user_message=item.user_message,
        )
        rejected = not verdict.ok
        overall.add(item, rejected)
        by_type.setdefault(item.claim_type, Tally()).add(item, rejected)
        codes[item.id] = sorted(set(verdict.codes))
    return {
        "overall": overall.metrics(),
        "by_claim_type": {k: by_type[k].metrics() for k in sorted(by_type)},
        "codes": codes,
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def render(report: dict[str, Any], *, show_errors: bool) -> str:
    head = (
        "| Claim type | n | Unsupported | TP | FN | FP | TN | Precision | Recall "
        "| FP rate | FN rate |"
    )
    lines = [
        "# Validator against gold labels",
        "",
        "Positive = unsupported (should be rejected). FN = unsupported text let through.",
        "",
        head,
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    rows = [*report["by_claim_type"].items(), ("**all**", report["overall"])]
    for name, m in rows:
        lines.append(
            f"| {name} | {m['n']} | {m['unsupported']} | {m['tp']} | {m['fn']} | {m['fp']} | "
            f"{m['tn']} | {_fmt(m['precision'])} | {_fmt(m['recall'])} | "
            f"{_fmt(m['fp_rate'])} | {_fmt(m['fn_rate'])} |"
        )
    if show_errors:
        overall = report["overall"]
        lines += ["", "False negatives (let through):", ""]
        lines += [f"- {i}" for i in overall["fn_ids"]] or ["- none"]
        lines += ["", "False positives (rejected, with codes):", ""]
        lines += [f"- {i}: {', '.join(report['codes'][i])}" for i in overall["fp_ids"]] or [
            "- none"
        ]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validator precision and recall on gold labels.")
    parser.add_argument("gold", type=Path, help="JSONL file, one labelled reply per line")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument(
        "--show-errors", action="store_true", help="list the ids of false negatives and positives"
    )
    args = parser.parse_args(argv)
    try:
        items = load_gold(args.gold)
    except (GoldError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    report = evaluate(items)
    if args.json:
        sys.stdout.write(json.dumps(report, indent=1) + "\n")
    else:
        sys.stdout.write(render(report, show_errors=args.show_errors))
    return 0


if __name__ == "__main__":
    sys.exit(main())
