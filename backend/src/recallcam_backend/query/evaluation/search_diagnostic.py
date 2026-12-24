"""R16 search diagnostic: what R02-R05 do with one question on the local index.

    python -m recallcam_backend.query.evaluation search "When did someone enter?"

For each question it reports the plan (R02), the authorized scope (R04), what every
retriever returned on its own (R03) and the fused ranking (R05). Nothing is written,
no answer is generated and no frame is sent to a model; only the planner calls the
LLM, and the query encoders encode the search text. It reads the same index as the chat.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from recallcam_backend.query.authorization import (
    AccessDenied,
    Caller,
    Catalogue,
    build_scope,
    check_caller,
)
from recallcam_backend.query.planner import CameraInfo, PlanningContext, QueryPlanner
from recallcam_backend.query.ranking import Ranker, RankingUnavailable, route
from recallcam_backend.query.retrieval import EventQuery, SequenceQuery, TrackQuery
from recallcam_backend.query.retrieval.hybrid import HybridSearch, query_text
from recallcam_backend.query.retrieval.postgres import PostgresTrackStore
from recallcam_shared.contracts.query import QueryRejection, Retriever

TOP_HITS = 5  # per retriever: enough to see what it found, short enough to read


@dataclass
class SearchDiagnostic:
    planner: QueryPlanner
    search: HybridSearch
    ranker: Ranker
    cameras: Callable[[], Mapping[UUID, CameraInfo]]
    catalogue: Callable[[], Catalogue]
    default_timezone: str
    top_ranked: int = 10
    sequence: SequenceQuery | None = None  # R03 find_sequence, from --sequence

    def run(self, question: str, caller: Caller, now: datetime | None = None) -> dict:
        check_caller(caller)
        known = self.cameras()
        names = {cid: info.name for cid, info in known.items()}
        zone = ZoneInfo(self.default_timezone)

        def local(moment: datetime) -> str:
            return moment.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S")

        def camera(cid: UUID) -> str:
            return names.get(cid, str(cid))

        now = now or datetime.now(UTC)
        plan = self.planner.plan(
            question,
            PlanningContext(now=now, default_timezone=self.default_timezone, cameras=dict(known)),
        )
        report: dict = {"question": question, "now": local(now), "timezone": self.default_timezone}
        if isinstance(plan, QueryRejection):
            report["rejection"] = {"code": plan.code.value, "message": plan.message}
            return report

        window = plan.time_range
        report["plan"] = {
            "language": plan.language,
            "question_type": plan.question_type.value,
            "aggregation": plan.aggregation.value,
            "cameras": [camera(c) for c in plan.camera_ids] or "all authorized",
            "time": (
                {"start": local(window.t_start_abs), "end": local(window.t_end_abs)}
                if window
                else None
            ),
            "subjects": [s.model_dump(by_alias=True, exclude_none=True) for s in plan.subjects],
            "event_types": [e.value for e in plan.event_types],
            "search_text": plan.search_text,
            "routed_to": sorted(r.value for r in route(plan)),
        }

        catalogue = self.catalogue()
        try:
            scope = build_scope(caller, plan, catalogue)
        except AccessDenied as error:
            report["scope"] = {"error": error.code.value, "message": str(error)}
            return report
        report["scope"] = {
            "cameras": sorted(camera(c) for c in scope.camera_ids),
            "published_revisions": len(scope.revision_ids),
            "time": (
                {"start": local(scope.t_start_abs), "end": local(scope.t_end_abs)}
                if scope.t_start_abs and scope.t_end_abs
                else None
            ),
        }

        store = self.search.events.store if self.search.events else None
        if store is not None and hasattr(store, "areas"):
            report["scope"]["areas"] = [
                {"camera": camera(a.camera_id), "kind": a.kind, "name": a.name}
                for a in store.areas(scope)
            ]
            # Structured counts (query_events v2) for the plan's own event filters.
            events = EventQuery(tuple(plan.event_types), tuple(plan.subjects))
            report["structured"] = {
                "events": store.count(events, scope),
                "distinct_tracks": store.count_tracks(events, scope),
                "by_event_type": store.count_by(events, scope, "event_type", self.default_timezone),
            }
            sessions = getattr(store, "sessions", None)
            if sessions is not None and plan.subjects:
                # R03 search_tracks: P08 tracks matching the plan's subjects, events or not.
                tracks = PostgresTrackStore(sessions)
                found = TrackQuery(subjects=tuple(plan.subjects))
                report["structured"]["tracks"] = {
                    "count": tracks.count(found, scope),
                    "top": [
                        {
                            "track_id": m.track.track_id,
                            "camera": camera(m.track.camera_id),
                            "class": m.track.object_class.value,
                            "start": local(m.track.t_start_abs),
                            "end": local(m.track.t_end_abs),
                            "events": len(m.event_ids),
                            "chunks": list(m.chunk_ids[:3]),
                        }
                        for m in tracks.search(found, scope, TOP_HITS)
                    ],
                }
            if self.sequence is not None and hasattr(store, "sequences"):
                report["structured"]["sequence"] = {
                    "steps": [[t.value for t in step.event_types] for step in self.sequence.steps],
                    "within_seconds": self.sequence.within_seconds,
                    "same_track": self.sequence.same_track,
                    "top": [
                        {
                            "camera": camera(m.camera_id),
                            "track_id": m.events[0].track_id if self.sequence.same_track else None,
                            "events": [
                                {
                                    "type": e.event_type.value,
                                    "track_id": e.track_id,
                                    "time": local(e.t_abs),
                                }
                                for e in m.events
                            ],
                        }
                        for m in store.sequences(self.sequence, scope, TOP_HITS)
                    ],
                }

        # R03 alone: each retriever's own list for the first search text, before fusion.
        run = self.search.run(plan, scope)
        retrievers: dict[str, dict] = {}
        for retriever, hits in run.hits.items():
            retrievers[retriever.value] = {
                "hits": len(hits),
                "top": [
                    {
                        "rank": hit.rank,
                        "score": round(hit.score, 4),
                        "camera": camera(hit.camera_id),
                        "start": local(hit.t_start_abs),
                        "end": local(hit.t_end_abs),
                        "chunks": hit.chunk_ids[:2],
                        "events": len(hit.event_ids),
                    }
                    for hit in hits[:TOP_HITS]
                ],
            }
        components = {
            Retriever.DENSE_VISUAL: self.search.visual,
            Retriever.DENSE_CAPTION: self.search.caption,
            Retriever.DENSE_SUMMARY: self.search.summary,
            Retriever.BM25: self.search.lexical,
        }
        text = query_text(plan)
        for retriever, reason in run.skipped.items():
            entry = retrievers.setdefault(retriever.value, {})
            entry["skipped"] = reason
            component = components.get(retriever)
            if component is not None and text is not None and retriever not in run.hits:
                # The search hides the cause on purpose; the diagnostic shows it.
                try:
                    component.search(text, scope, 1)
                except Exception as error:  # noqa: BLE001 - reported, not handled
                    entry["error"] = f"{type(error).__name__}: {error}"[:300]
        report["retrievers"] = retrievers
        if run.count is not None:
            report["count"] = run.count

        # R05: fusion over query variants, visibility filter, period overlap.
        try:
            ranked = self.ranker.rank(uuid4(), plan, scope, catalogue)
        except RankingUnavailable as error:
            report["ranking"] = {"unavailable": str(error)}
            return report
        results = ranked.results
        report["ranking"] = {
            "candidates": len(results.candidates),
            "low_confidence": results.low_confidence,
            "count": results.count,
            "dropped_by_visibility": len(ranked.dropped),
            "top": [
                {
                    "rank": c.rank,
                    "score": round(c.score, 4),
                    "camera": camera(c.clip.camera_id),
                    "start": local(c.t_start_abs),
                    "end": local(c.t_end_abs),
                    "found_by": sorted(hit.retriever.value for hit in c.found_by),
                    "events": len(c.event_ids),
                }
                for c in results.candidates[: self.top_ranked]
            ],
        }
        return report
