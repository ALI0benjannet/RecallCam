"""Command line for the SurvQA benchmark (R15).

python -m recallcam_backend.query.evaluation.survqa check       problems in the files
python -m recallcam_backend.query.evaluation.survqa status      progress against the targets
python -m recallcam_backend.query.evaluation.survqa assign      fill the review files
python -m recallcam_backend.query.evaluation.survqa agreement   how often two people agree
python -m recallcam_backend.query.evaluation.survqa split       propose validation and test days
python -m recallcam_backend.query.evaluation.survqa freeze      fix the test split
python -m recallcam_backend.query.evaluation.survqa export --split validation --output FILE
"""

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from recallcam_backend.query.evaluation.survqa import benchmark
from recallcam_backend.query.evaluation.survqa.comparison import agreement
from recallcam_backend.query.evaluation.survqa.records import load

ROOT = Path(__file__).resolve().parents[6] / "configs" / "evaluation" / "survqa"
COMMANDS = ("check", "status", "assign", "agreement", "split", "freeze", "export")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m recallcam_backend.query.evaluation.survqa",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--split", choices=("validation", "test", "development"), default="validation"
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--unreviewed",
        action="store_true",
        help="development only: also export questions not reviewed yet (author's label)",
    )
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # Arabic on a Windows console
    try:
        data = load(args.root)
        return _run(args, data)
    except (benchmark.NotReady, ValidationError, OSError, json.JSONDecodeError) as error:
        print(error, file=sys.stderr)
        return 1


def _run(args: argparse.Namespace, data) -> int:
    if changed := benchmark.frozen_problem(data):
        data.problems.append(changed)
    if args.command == "check":
        for problem in data.problems:
            print(problem)
        print(f"{len(data.questions)} valid questions, {len(data.problems)} problems.")
        return 1 if data.problems else 0
    if data.problems:
        print(f"{len(data.problems)} problems: run `check`.", file=sys.stderr)
    if args.command == "export":
        return _export(args, data)
    report = {
        "status": benchmark.progress,
        "assign": benchmark.assign,
        "agreement": agreement,
        "split": benchmark.propose_split,
        "freeze": benchmark.freeze,
    }[args.command](data)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def _export(args: argparse.Namespace, data) -> int:
    if data.problems:
        raise benchmark.NotReady("Nothing was exported.")
    if args.split == "test" and not (data.root / benchmark.LOCK).exists():
        raise benchmark.NotReady("Freeze the test split before using it.")
    lines = [
        json.dumps(item, ensure_ascii=False)
        for item in benchmark.export_items(data, args.split, unreviewed=args.unreviewed)
    ]
    text = "".join(f"{line}\n" for line in lines)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"{len(lines)} {args.split} questions written to {args.output}")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
