"""Ask SurvQA questions to the running system and save one run per question (R17).

Runs inside the backend container, where the database, the indexes and the model
settings are those of the application:

    docker compose exec backend python -m recallcam_backend.query.evaluation.collect \\
        --user you@example.com --camera citic-hallseg="HallSeg" --only ons-

Without `--items`, it exports the development split itself, unreviewed questions
included: the pilot questions on development footage, never reported as results.
Each question is asked like in the chat: on the cameras of its camera-days, over the
camera-day period, so relative times resolve on the recording's date. It first waits
until the query encoders answer: while they load their models, the search silently
skips its dense retrievers and the runs would measure the wrong system. Score the runs
on any machine with `python -m recallcam_backend.query.evaluation.answer_eval`.
"""

import argparse
import json
import sys
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from typing import Any

from sqlalchemy import select

from recallcam_backend.query.evaluation import answer_eval
from recallcam_backend.query.evaluation.survqa.__main__ import ROOT

LOCAL = ROOT.parent / "local"  # configs/evaluation/local: git-ignored, seen by the host


class Setup(ValueError):
    """The application is not ready for this evaluation."""


def parse_cameras(pairs: list[str]) -> dict[str, str]:
    """`survqa-camera=app camera name` pairs."""
    cameras = {}
    for pair in pairs:
        survqa, sep, name = pair.partition("=")
        if not sep or not survqa.strip() or not name.strip():
            raise Setup(f"--camera needs SURVQA_CAMERA=APP_CAMERA_NAME, not '{pair}'.")
        cameras[survqa.strip()] = name.strip()
    return cameras


def request_for(item: dict, camera_ids: dict[str, Any], purpose: str):
    """The chat request for one question: its cameras and its camera-day period."""
    from recallcam_backend.query.investigation import InvestigationRequest

    missing = sorted(set(item["cameras"]) - camera_ids.keys())
    if missing:
        raise Setup(f"{item['id']}: no app camera given for {', '.join(missing)} (--camera).")
    return InvestigationRequest(
        question=item["question"],
        purpose=purpose,
        camera_ids=list(dict.fromkeys(camera_ids[c] for c in item["cameras"])),
        t_start_abs=datetime.fromisoformat(item["period"]["start"]),
        # The manifest writes times to the second: include the recording's last fraction,
        # or a summary ending in it would fall outside the period.
        t_end_abs=datetime.fromisoformat(item["period"]["end"]) + timedelta(seconds=1),
    )


def answered_runs(path: Path) -> list[answer_eval.Run]:
    """Runs saved by an interrupted collection. A question that failed is asked again."""
    if not path.exists():
        return []
    runs = answer_eval.load_runs(path).values()
    return [run for run in runs if run.outcome.get("type") != "error"]


def describe(run: answer_eval.Run) -> str:
    """One progress line: the status, why an answer failed, and the time."""
    answer = run.outcome.get("answer") or {}
    status = answer.get("status", run.outcome.get("type"))
    reason = answer.get("failure") or run.outcome.get("message")
    return f"{status}{f' ({reason})' if reason else ''} in {run.latency_s or 0:.1f} s"


def warm_up(
    search: Any,
    wait: float,
    *,
    clock: Callable[[], float] = monotonic,
    pause: Callable[[float], None] = sleep,
) -> None:
    """Wait until every dense retriever encodes a query; refuse to measure without one."""
    from recallcam_backend.query.tools.base import ToolError

    dense = {name: getattr(search, name) for name in ("visual", "caption", "summary")}
    if missing := [name for name, retriever in dense.items() if retriever is None]:
        raise Setup(f"Dense search not configured: {', '.join(missing)} (QUERY_* settings).")
    deadline = clock() + wait
    for name, retriever in dense.items():
        while True:
            try:
                retriever.encoder.encode(["a person walks"])
                break
            except ToolError as error:
                if clock() >= deadline:
                    raise Setup(f"The {name} query encoder is not ready: {error}") from None
                pause(5)


def _resolve(session, email: str, names: dict[str, str]):
    from recallcam_backend.query.authorization import Caller
    from recallcam_shared.contracts.access import Role
    from recallcam_shared.database.models import Camera, User

    user = session.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None or not user.is_active:
        raise Setup(f"No active user {email}.")
    by_name: dict[str, list] = {}
    for camera in session.scalars(select(Camera)):
        by_name.setdefault(camera.name, []).append(camera.camera_id)
    camera_ids = {}
    for survqa, name in names.items():
        found = by_name.get(name, [])
        if len(found) != 1:
            raise Setup(f"Expected one app camera named '{name}', found {len(found)}.")
        camera_ids[survqa] = found[0]
    return Caller(user.user_id, Role(user.role)), camera_ids


def _names(factory, camera_ids: dict[str, Any]):
    """Video id -> SurvQA camera, as the chat's `recordings` field names a clip's camera."""
    from recallcam_shared.database.models import Video

    survqa_of = {app: survqa for survqa, app in camera_ids.items()}

    def names(video_ids: set[str]) -> dict[str, str]:
        with factory() as session:
            videos = session.scalars(select(Video).where(Video.video_id.in_(video_ids)))
            return {
                str(v.video_id): survqa_of[v.camera_id] for v in videos if v.camera_id in survqa_of
            }

    return names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m recallcam_backend.query.evaluation.collect",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--user", required=True, help="email of the app user who asks")
    parser.add_argument(
        "--camera",
        action="append",
        default=[],
        metavar="SURVQA=APP",
        help="SurvQA camera and the app camera name, for example citic-hallseg=HallSeg",
    )
    parser.add_argument("--items", type=Path, help="survqa export output (default: development)")
    parser.add_argument("--only", default="", help="ask only the ids starting with this")
    parser.add_argument("--output", type=Path, default=LOCAL, help="folder for items and runs")
    parser.add_argument("--purpose", default="SurvQA evaluation (R17)")
    parser.add_argument(
        "--warm-up", type=float, default=300, help="seconds to wait for the query encoders"
    )
    parser.add_argument(
        "--pause",
        type=float,
        default=0,
        help="seconds between questions, for a provider limited per minute",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="keep the runs already saved in the output folder and ask only the others; "
        "use it with the same code and settings",
    )
    parser.add_argument(
        "--allow-partial-search",
        action="store_true",
        help="ask even without the dense retrievers; say so next to the results",
    )
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        return _collect(args)
    except (Setup, OSError, json.JSONDecodeError) as error:
        print(error, file=sys.stderr)
        return 1


def _collect(args: argparse.Namespace) -> int:
    from contextlib import ExitStack

    from recallcam_backend.query.evaluation.survqa import benchmark
    from recallcam_backend.query.evaluation.survqa.records import load
    from recallcam_backend.query.runtime import InvestigationRuntime, configured_search
    from recallcam_shared.database.connection import (
        create_database_engine,
        create_session_factory,
    )
    from recallcam_shared.settings import Settings

    names = parse_cameras(args.camera)
    args.output.mkdir(parents=True, exist_ok=True)
    if args.items:
        items = answer_eval.load_items(args.items)
    else:
        data = load(ROOT)
        if data.problems:
            raise Setup("SurvQA has problems: run `survqa check` first.")
        items = benchmark.export_items(data, "development", unreviewed=True)
    items = [item for item in items if item["id"].startswith(args.only)]
    if not items:
        raise Setup("No question to ask.")
    items_path = args.output / "items.jsonl"
    items_path.write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items), encoding="utf-8"
    )

    settings = Settings()
    factory = create_session_factory(create_database_engine(settings))
    with factory() as session:
        caller, camera_ids = _resolve(session, args.user, names)
    for item in items:  # refuse a missing camera before asking anything
        request_for(item, camera_ids, args.purpose)

    runs_path = args.output / "runs.jsonl"
    runs = answered_runs(runs_path) if args.resume else []
    done = {run.id for run in runs}
    waiting = [item for item in items if item["id"] not in done]
    if done:
        print(f"{len(items) - len(waiting)} questions already answered.", file=sys.stderr)

    if waiting and not args.allow_partial_search:
        with ExitStack() as resources:
            # warm_up owns the retry loop; do not also hold each attempt for the
            # first-query warm-up budget or freeze a failed encoder between attempts.
            warm = settings.model_copy(update={"query_encoder_warmup_timeout_seconds": 0})
            warm_up(configured_search(resources, factory, warm), args.warm_up)

    runtime = InvestigationRuntime(factory, settings)
    try:
        for number, item in enumerate(waiting, 1):
            if number > 1 and args.pause:
                sleep(args.pause)
            print(f"[{number}/{len(waiting)}] {item['id']}", file=sys.stderr, flush=True)
            runs += answer_eval.collect(
                runtime,
                [item],
                caller,
                request_for=lambda i: request_for(i, camera_ids, args.purpose),
                camera_names=_names(factory, camera_ids),
            )
            answer_eval.write_runs(runs_path, runs)  # an interruption keeps what was asked
            print(f"    {describe(runs[-1])}", file=sys.stderr, flush=True)
    except OSError as error:
        raise Setup(f"{error}. Continue with --resume.") from error
    finally:
        runtime.close()
    print(f"{len(runs)} runs written to {runs_path} (items: {items_path})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
