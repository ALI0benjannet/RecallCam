"""Command line for R16 evaluations.

    python -m recallcam_backend.query.evaluation sensitive [--cases FILE]
    python -m recallcam_backend.query.evaluation planner [--cases FILE]
    python -m recallcam_backend.query.evaluation search "question" [...] [--email E] [--now T]
        [--sequence ENTRY,DWELL [--within SECONDS] [--any-track]]

`planner` calls the configured LLM (LLM_MODEL_ID, LLM_BASE_URL) through the R08
HTTP client. `search` shows what R02-R05 do with each question on the local
published index (see search_diagnostic.py). Recall@k needs R15 labels.
"""

import argparse
import json
import sys
from datetime import datetime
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
    "followups": CONFIG / "planner_followups.v0.1.jsonl",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m recallcam_backend.query.evaluation")
    parser.add_argument("kind", choices=sorted([*DEFAULTS, "search"]))
    parser.add_argument("questions", nargs="*", help="search: questions to diagnose")
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--email", help="search: account whose access is used (default: an admin)")
    parser.add_argument(
        "--now", type=datetime.fromisoformat, help="search: reference time, ISO with offset"
    )
    parser.add_argument(
        "--sequence", help="search: event types in order, e.g. ENTRY,DWELL (R03 find_sequence)"
    )
    parser.add_argument("--within", type=float, default=600.0, help="search: sequence window, s")
    parser.add_argument(
        "--any-track", action="store_true", help="search: sequence on one camera, any track"
    )
    args = parser.parse_args(argv)
    if args.kind == "search":
        if not args.questions:
            parser.error("search needs at least one question")
        sequence = None
        if args.sequence:
            from recallcam_backend.query.retrieval import EventQuery, SequenceQuery
            from recallcam_shared.contracts.enums import EventType

            try:
                steps = tuple(
                    EventQuery(event_types=(EventType(name.strip().upper()),))
                    for name in args.sequence.split(",")
                )
                sequence = SequenceQuery(steps, args.within, same_track=not args.any_track)
            except ValueError as error:
                parser.error(f"--sequence: {error}")
        reports = _search(args.questions, args.email, args.now, sequence)
        json.dump(reports, sys.stdout, indent=2, ensure_ascii=False)
        print()
        return 0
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


def _search(
    questions: list[str], email: str | None, now: datetime | None, sequence=None
) -> list[dict]:
    from contextlib import ExitStack

    from sqlalchemy import select

    from recallcam_backend.query.authorization import Caller
    from recallcam_backend.query.catalogue import PostgresCatalogue
    from recallcam_backend.query.evaluation.search_diagnostic import SearchDiagnostic
    from recallcam_backend.query.planner import CameraInfo, QueryPlanner
    from recallcam_backend.query.ranking import Ranker
    from recallcam_backend.query.runtime import configured_search
    from recallcam_shared.contracts.access import Role
    from recallcam_shared.database.connection import (
        create_database_engine,
        create_session_factory,
    )
    from recallcam_shared.database.models import Camera, User
    from recallcam_shared.inference.llm import HttpLLMClient
    from recallcam_shared.settings import Settings

    settings = Settings()
    factory = create_session_factory(create_database_engine(settings))
    with factory() as session:
        query = select(User).where(User.is_active)
        query = (
            query.where(User.email == email.lower())
            if email
            else query.where(User.role == Role.ADMINISTRATOR.value).order_by(User.created_at)
        )
        user = session.scalars(query).first()
        if user is None:
            raise SystemExit("No matching active account; pass --email.")
        caller = Caller(user.user_id, Role(user.role))

    def cameras():
        with factory() as session:
            return {
                c.camera_id: CameraInfo(c.name, c.timezone) for c in session.scalars(select(Camera))
            }

    with ExitStack() as resources:
        llm = resources.enter_context(HttpLLMClient(settings))
        search = configured_search(resources, factory, settings)
        diagnostic = SearchDiagnostic(
            planner=QueryPlanner(llm),
            search=search,
            ranker=Ranker(search),
            cameras=cameras,
            catalogue=PostgresCatalogue(factory),
            default_timezone=settings.query_timezone,
            sequence=sequence,
        )
        return [diagnostic.run(q, caller, now) for q in questions]


if __name__ == "__main__":
    raise SystemExit(main())
