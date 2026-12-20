"""Command line for R16 evaluations.

    python -m recallcam_backend.query.evaluation sensitive [--cases FILE]
    python -m recallcam_backend.query.evaluation planner [--cases FILE]

`planner` calls the configured LLM (LLM_MODEL_ID, LLM_BASE_URL) through the R08
HTTP client. Retrieval evaluation needs real indexes and is run from code.
"""

import argparse
import json
import sys
from pathlib import Path

from recallcam_backend.query.evaluation.planner_eval import evaluate_planner, load_cases
from recallcam_backend.query.evaluation.sensitive_eval import (
    evaluate_sensitive,
    load_sensitive_cases,
)

CONFIG = Path(__file__).resolve().parents[5] / "configs" / "evaluation"
DEFAULTS = {
    "sensitive": CONFIG / "sensitive_queries.v0.1.jsonl",
    "planner": CONFIG / "planner_cases.v0.1.jsonl",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m recallcam_backend.query.evaluation")
    parser.add_argument("kind", choices=sorted(DEFAULTS))
    parser.add_argument("--cases", type=Path)
    args = parser.parse_args(argv)
    path = args.cases or DEFAULTS[args.kind]

    if args.kind == "sensitive":
        report = evaluate_sensitive(load_sensitive_cases(path))
    else:
        from recallcam_backend.query.planner import QueryPlanner
        from recallcam_shared.inference.llm import HttpLLMClient
        from recallcam_shared.settings import Settings

        setup, cases = load_cases(path)
        with HttpLLMClient(Settings()) as client:
            summary, results = evaluate_planner(QueryPlanner(client), cases, setup)
        report = {
            "summary": summary,
            "failures": [
                {
                    "id": r.case_id,
                    "wrong": [k for k, ok in r.fields.items() if not ok],
                    "error": r.error,
                    "actual": r.actual,
                }
                for r in results
                if not r.exact
            ],
        }
    json.dump({"cases_file": str(path), **report}, sys.stdout, indent=2, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
