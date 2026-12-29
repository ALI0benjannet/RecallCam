"""R16 retrieval on SurvQA questions: Recall@1/5/10 and MRR of the R05 ranking (R02-R05).

Runs inside the backend container, on the application's index and database:

    docker compose exec backend python -m recallcam_backend.query.evaluation.survqa_retrieval \\
        --user you@example.com --camera citic-pc=citic-pc --only boutheina-

Each question is planned like in the chat: on the cameras of its camera-days, over the
camera-day period, with its `asked_at` as the clock. The ranked candidates are then
compared with the question's evidence intervals: a candidate is relevant when it is on
the labelled camera and overlaps a labelled interval. Q3 summaries are left out: the chat
answers them from the stored summaries of the period (`Toolkit.overview`), not from the
ranking, which has no search text to rank with. Only the planner calls the LLM;
no answer is generated. Without `--items` it exports the development split itself,
unreviewed questions included: pilot questions on development footage, never reported
as validation or test results. The report goes to configs/evaluation/local (git-ignored).

Ablations (R05 weights) reuse the plans of an earlier run, so only the ranking changes and
no LLM is called:

    ... survqa_retrieval --user ... --camera ... --save-plans configs/evaluation/local/plans.json
    ... survqa_retrieval --user ... --camera ... --plans configs/evaluation/local/plans.json \\
        --ablate
"""

import argparse
import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from time import sleep
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from recallcam_backend.query.evaluation.retrieval_eval import (
    CaseOutcome,
    RetrievalCase,
    case_id_uuid,
    is_relevant,
    summarize,
)
from recallcam_shared.contracts.query import (
    QueryPlan,
    QueryRejection,
    QueryTimeRange,
    Retriever,
)

TOP = 20  # candidates kept per question in the report, to read the misses offline


@dataclass
class ItemResult:
    case_id: str
    outcome: CaseOutcome
    plan_error: str | None = None
    top: list[dict] = field(default_factory=list)


def case_for(item: dict, camera_ids: Mapping[str, UUID], plan: QueryPlan | None) -> RetrievalCase:
    """The R16 case of one exported SurvQA item: its evidence intervals on their cameras."""
    windows = ()
    if item["answerable"]:
        windows = tuple(
            (
                camera_ids[span["camera"]],
                datetime.fromisoformat(span["start"]),
                datetime.fromisoformat(span["end"]),
            )
            for span in item["evidence"]
        )
    return RetrievalCase(item["id"], plan, camera_windows=windows)


def retrieval_items(items: list[dict], cameras: set[str]) -> tuple[list[dict], dict[str, str]]:
    """The items the ranking answers, and why the others are left out."""
    kept, skipped = [], {}
    for item in items:
        if not set(item["cameras"]) <= cameras:
            skipped[item["id"]] = "camera not in the app"
        elif item["type"] == "Q3":
            skipped[item["id"]] = "Q3 summary: answered from stored summaries, not the ranking"
        else:
            kept.append(item)
    return kept, skipped


def plan_item(
    planner: Any,
    item: dict,
    camera_ids: Mapping[str, UUID],
    cameras: Mapping[UUID, Any],
    default_timezone: str,
) -> QueryPlan | str:
    """The plan the chat would search with, or why there is none.

    Same rules as the investigation: the planner sees only the question's cameras and
    period, a plan naming no camera gets them, and its time is limited to the period.
    """
    from recallcam_backend.query.planner import PlanningContext

    chosen = {camera_ids[c]: cameras[camera_ids[c]] for c in dict.fromkeys(item["cameras"])}
    zones = {info.timezone for info in chosen.values()}
    name = zones.pop() if len(zones) == 1 else default_timezone
    zone = ZoneInfo(name)
    period = QueryTimeRange(
        t_start_abs=datetime.fromisoformat(item["period"]["start"]).astimezone(zone),
        # Times are written to the second: include the recording's last fraction.
        t_end_abs=(datetime.fromisoformat(item["period"]["end"]) + timedelta(seconds=1)).astimezone(
            zone
        ),
        timezone=name,
    )
    now = min(
        datetime.fromisoformat(item["asked_at"]), period.t_end_abs - timedelta(microseconds=1)
    )
    plan = planner.plan(
        item["question"],
        PlanningContext(now=now, default_timezone=default_timezone, cameras=chosen, period=period),
    )
    if isinstance(plan, QueryRejection):
        return plan.code.value
    if not plan.camera_ids:
        plan = plan.model_copy(update={"camera_ids": list(chosen)})
    asked = plan.time_range
    if asked is None:
        return plan.model_copy(update={"time_range": period})
    start = max(asked.t_start_abs, period.t_start_abs)
    end = min(asked.t_end_abs, period.t_end_abs)
    if end <= start:
        return "UNRESOLVED_TIME (outside the camera-day)"
    return plan.model_copy(
        update={"time_range": asked.model_copy(update={"t_start_abs": start, "t_end_abs": end})}
    )


def evaluate_items(
    items: list[dict],
    *,
    plan_for: Callable[[dict], QueryPlan | str],
    rank: Callable[[RetrievalCase], Any],
    camera_ids: Mapping[str, UUID],
    camera_name: Callable[[UUID], str],
    pause: Callable[[], None] = lambda: None,
) -> tuple[dict[str, float], list[ItemResult]]:
    """Plan, rank and score every item. A question the planner refuses counts as a miss."""
    cases, results = [], []
    for number, item in enumerate(items):
        if number:
            pause()
        plan = plan_for(item)
        if isinstance(plan, str):
            # Keep the labels: a refused question counts against Recall, as in the chat.
            outcome = CaseOutcome(item["id"], None, 0, True)
            cases.append(case_for(item, camera_ids, None))
            results.append(ItemResult(item["id"], outcome, plan_error=plan))
            continue
        case = case_for(item, camera_ids, plan)
        ranked = rank(case)
        zone = datetime.fromisoformat(item["period"]["start"]).tzinfo  # the camera-day clock
        first = next((c.rank for c in ranked.candidates if is_relevant(c, case)), None)
        outcome = CaseOutcome(item["id"], first, len(ranked.candidates), ranked.low_confidence)
        cases.append(case)
        results.append(
            ItemResult(
                item["id"],
                outcome,
                top=[
                    {
                        "rank": c.rank,
                        "score": round(c.score, 5),
                        "camera": camera_name(c.clip.camera_id),
                        "start": c.t_start_abs.astimezone(zone).isoformat(timespec="seconds"),
                        "end": c.t_end_abs.astimezone(zone).isoformat(timespec="seconds"),
                        "relevant": is_relevant(c, case),
                    }
                    for c in ranked.candidates[:TOP]
                ],
            )
        )
    return summarize(cases, [r.outcome for r in results]), results


def save_plans(path: Path, plans: Mapping[str, QueryPlan | str]) -> None:
    """Each question's plan, or why it has none, to rank again without the planner."""
    body = {
        case_id: plan if isinstance(plan, str) else plan.model_dump(mode="json")
        for case_id, plan in plans.items()
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")


def load_plans(path: Path) -> dict[str, QueryPlan | str]:
    body = json.loads(path.read_text(encoding="utf-8"))
    return {
        case_id: plan if isinstance(plan, str) else QueryPlan.model_validate(plan)
        for case_id, plan in body.items()
    }


def parse_weights(values: list[str]) -> dict[Retriever, float]:
    """`bm25=0.5`, `dense_visual=0` (0 leaves the retriever out)."""
    weights = {}
    for value in values:
        name, _, weight = value.partition("=")
        try:
            weights[Retriever(name.strip())] = float(weight)
        except ValueError as error:
            known = ", ".join(r.value for r in Retriever)
            raise ValueError(f"--weight {value!r}: use RETRIEVER=WEIGHT with {known}.") from error
    return weights


# Each retriever left out in turn, after the run with every routed weight.
ABLATIONS: dict[str, dict[Retriever, float]] = {
    "all": {},
    **{f"without {r.value}": {r: 0.0} for r in Retriever},
}


def report(metrics: dict[str, float], results: list[ItemResult], items: list[dict]) -> dict:
    by_id = {item["id"]: item for item in items}
    return {
        "metrics": {k: round(v, 1) for k, v in metrics.items()},
        "cases": [
            {
                "id": r.case_id,
                "type": by_id[r.case_id]["type"],
                "language": by_id[r.case_id]["language"],
                "answerable": by_id[r.case_id]["answerable"],
                "reviewed": by_id[r.case_id].get("reviewed"),
                "first_relevant_rank": r.outcome.first_relevant_rank,
                "candidates": r.outcome.candidates,
                "low_confidence": r.outcome.low_confidence,
                **({"plan_error": r.plan_error} if r.plan_error else {}),
                **({"top": r.top} if r.top else {}),
            }
            for r in results
        ],
    }


def main(argv: list[str] | None = None) -> int:
    from recallcam_backend.query.evaluation.collect import LOCAL, Setup

    parser = argparse.ArgumentParser(
        prog="python -m recallcam_backend.query.evaluation.survqa_retrieval",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--user", required=True, help="email of the app user who asks")
    parser.add_argument(
        "--camera",
        action="append",
        default=[],
        metavar="SURVQA=APP",
        help="SurvQA camera and the app camera name, for example citic-pc=citic-pc",
    )
    parser.add_argument("--items", type=Path, help="survqa export output (default: development)")
    parser.add_argument("--only", default="", help="only the ids starting with this")
    parser.add_argument("--output", type=Path, default=LOCAL / "retrieval.json")
    parser.add_argument(
        "--warm-up", type=float, default=300, help="seconds to wait for the query encoders"
    )
    parser.add_argument("--pause", type=float, default=0, help="seconds between questions")
    parser.add_argument("--save-plans", type=Path, help="write each question's plan here")
    parser.add_argument(
        "--plans", type=Path, help="rank these saved plans instead of calling the planner"
    )
    parser.add_argument(
        "--weight",
        action="append",
        default=[],
        metavar="RETRIEVER=W",
        help="replace a routed weight, 0 leaves it out (evaluation only), e.g. bm25=0.5",
    )
    parser.add_argument(
        "--ablate",
        action="store_true",
        help="with --plans: rank with every retriever, then without each one",
    )
    args = parser.parse_args(argv)
    if args.ablate and not args.plans:
        parser.error("--ablate needs --plans: the same plans for every ranking.")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        return _run(args)
    except (Setup, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


def _run(args: argparse.Namespace) -> int:
    from contextlib import ExitStack

    from sqlalchemy import select

    from recallcam_backend.query.authorization import build_scope
    from recallcam_backend.query.catalogue import PostgresCatalogue
    from recallcam_backend.query.evaluation import answer_eval
    from recallcam_backend.query.evaluation.collect import (
        Setup,
        _resolve,
        parse_cameras,
        warm_up,
    )
    from recallcam_backend.query.evaluation.survqa import benchmark
    from recallcam_backend.query.evaluation.survqa.__main__ import ROOT
    from recallcam_backend.query.evaluation.survqa.records import load
    from recallcam_backend.query.planner import CameraInfo, QueryPlanner
    from recallcam_backend.query.ranking import Ranker
    from recallcam_backend.query.runtime import configured_search
    from recallcam_shared.database.connection import (
        create_database_engine,
        create_session_factory,
    )
    from recallcam_shared.database.models import Camera
    from recallcam_shared.inference.llm import HttpLLMClient
    from recallcam_shared.settings import Settings

    names = parse_cameras(args.camera)
    if args.items:
        items = answer_eval.load_items(args.items)
    else:
        data = load(ROOT)
        if data.problems:
            raise Setup("SurvQA has problems: run `survqa check` first.")
        items = benchmark.export_items(data, "development", unreviewed=True)
    items = [i for i in items if i["id"].startswith(args.only)]
    items, skipped = retrieval_items(items, set(names))
    for reason in sorted(set(skipped.values())):
        count = sum(r == reason for r in skipped.values())
        print(f"{count} questions skipped: {reason}.", file=sys.stderr)
    if not items:
        raise Setup("No question to evaluate: give --camera for their cameras.")

    settings = Settings()
    factory = create_session_factory(create_database_engine(settings))
    with factory() as session:
        caller, camera_ids = _resolve(session, args.user, names)
        cameras = {
            c.camera_id: CameraInfo(c.name, c.timezone) for c in session.scalars(select(Camera))
        }
    catalogue = PostgresCatalogue(factory)

    saved = load_plans(args.plans) if args.plans else None
    if saved is not None:
        missing = [i["id"] for i in items if i["id"] not in saved]
        if missing:
            raise Setup(f"No saved plan for {', '.join(missing)}: plan them again.")
    runs = ABLATIONS if args.ablate else {"weights": parse_weights(args.weight)}
    planned: dict[str, QueryPlan | str] = {}

    with ExitStack() as resources:
        warm = settings.model_copy(update={"query_encoder_warmup_timeout_seconds": 0})
        warm_up(configured_search(resources, factory, warm), args.warm_up)
        search = configured_search(resources, factory, settings)
        planner = None
        if saved is None:
            planner = QueryPlanner(resources.enter_context(HttpLLMClient(settings)))

        def plan_for(item: dict) -> QueryPlan | str:
            print(f"{item['id']}", file=sys.stderr, flush=True)
            if saved is not None:
                return saved[item["id"]]
            planned[item["id"]] = plan_item(
                planner, item, camera_ids, cameras, settings.query_timezone
            )
            return planned[item["id"]]

        outcomes = {}
        for name, overrides in runs.items():
            ranker = Ranker(search, weight_overrides=overrides)

            def rank(case: RetrievalCase, ranker=ranker):
                current = catalogue()
                scope = build_scope(caller, case.plan, current)
                return ranker.rank(case_id_uuid(case.case_id), case.plan, scope, current).results

            outcomes[name] = evaluate_items(
                items,
                plan_for=plan_for,
                rank=rank,
                camera_ids=camera_ids,
                camera_name=lambda cid: cameras[cid].name if cid in cameras else str(cid),
                pause=lambda: sleep(args.pause if saved is None else 0),
            )

    if args.save_plans and planned:
        save_plans(args.save_plans, planned)
    metrics, results = next(iter(outcomes.values()))
    body = report(metrics, results, items)
    if args.weight and not args.ablate:
        body["weights"] = {r.value: w for r, w in parse_weights(args.weight).items()}
    if args.ablate:
        body["ablation"] = {
            name: {k: round(v, 1) for k, v in m.items()} for name, (m, _) in outcomes.items()
        }
    body["skipped"] = skipped
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(body.get("ablation", body["metrics"]), indent=2))
    print(f"Per-question details: {args.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
