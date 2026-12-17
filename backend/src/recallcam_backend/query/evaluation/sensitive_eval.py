"""R16 evaluation of the P1/P2 sensitive-attribute filter on labelled questions.

`block` cases must be refused; `allow` cases are ordinary questions that look
close (clothing colours, "identify the car"). Reported: block recall (refused
share of block cases), false-block rate (refused share of allow cases) and
precision, per language and overall. Every miss and false block is listed so
the R02 term lists can be extended from evidence. The R02 language detector is
checked on the same questions, because refusal messages use the detected language.
"""

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from recallcam_backend.query.planner.planner import detect_language
from recallcam_backend.query.planner.sensitive import find_sensitive


@dataclass(frozen=True)
class SensitiveCase:
    case_id: str
    question: str
    language: str
    block: bool
    category: str | None = None


def load_sensitive_cases(path: Path) -> list[SensitiveCase]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    cases = [
        SensitiveCase(r["id"], r["question"], r["language"], r["block"], r.get("category"))
        for r in rows
    ]
    if len({c.case_id for c in cases}) != len(cases):
        raise ValueError("Duplicate case ids.")
    return cases


def _rates(blocked_block: int, total_block: int, blocked_allow: int, total_allow: int) -> dict:
    blocked = blocked_block + blocked_allow
    return {
        "block_cases": float(total_block),
        "allow_cases": float(total_allow),
        "block_recall": 100.0 * blocked_block / total_block if total_block else float("nan"),
        "false_block_rate": 100.0 * blocked_allow / total_allow if total_allow else float("nan"),
        "precision": 100.0 * blocked_block / blocked if blocked else float("nan"),
    }


def evaluate_sensitive(cases: list[SensitiveCase]) -> dict:
    if not cases:
        raise ValueError("No sensitive-filter cases.")
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    misses, false_blocks, wrong_language = [], [], []
    for case in cases:
        refused = find_sensitive(case.question) is not None
        if detect_language(case.question) != case.language:
            wrong_language.append(case.case_id)
        for key in ("all", case.language):
            if case.block:
                counts[key][0] += refused
                counts[key][1] += 1
            else:
                counts[key][2] += refused
                counts[key][3] += 1
        if case.block and not refused:
            misses.append(case.case_id)
        if not case.block and refused:
            false_blocks.append(case.case_id)
    report = {key: _rates(*values) for key, values in counts.items()}
    report["misses"] = misses
    report["false_blocks"] = false_blocks
    report["language_accuracy"] = 100.0 * (len(cases) - len(wrong_language)) / len(cases)
    report["wrong_language"] = wrong_language
    return report
