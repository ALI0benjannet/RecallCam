"""R04 retrieval authorization: who may search what, and re-checks before results leave.

`build_scope` turns the caller's account, the plan and a catalogue snapshot into
the `SearchScope` every R03 retriever enforces. `filter_visible` re-checks hits
just before they are returned, so recordings deleted or re-indexed during a query
never leak as evidence.

Decisions recorded for review:
- Roles grant footage access to every camera; there is no per-camera assignment yet.
- Archived (inactive) cameras stay searchable: archiving blocks new uploads, and
  the library still shows archived footage. Revisit if the team decides otherwise.
- Only recordings in the `ready` upload state with a published index revision (P15)
  are searchable. Everything else is invisible, never partially visible.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from recallcam_backend.query.retrieval.models import RetrievalHit, SearchScope
from recallcam_shared.contracts.access import ROLE_PERMISSIONS, Permission, Role
from recallcam_shared.contracts.query import QueryErrorCode, QueryPlan

REQUIRED_PERMISSIONS = (Permission.QUERIES_CREATE, Permission.EVIDENCE_READ)


@dataclass(frozen=True)
class Caller:
    user_id: UUID
    role: Role
    is_active: bool = True


@dataclass(frozen=True)
class RecordingState:
    video_id: UUID
    camera_id: UUID
    upload_state: str
    published_revision_id: UUID | None = None  # P15; None until a revision is published


@dataclass(frozen=True)
class Catalogue:
    """Snapshot of cameras and recordings, read once per query from PostgreSQL."""

    camera_ids: frozenset[UUID]
    recordings: Mapping[UUID, RecordingState] = field(default_factory=dict)

    def searchable(self) -> list[RecordingState]:
        return [
            r
            for r in self.recordings.values()
            if r.upload_state == "ready"
            and r.published_revision_id is not None
            and r.camera_id in self.camera_ids
        ]


class AccessDenied(Exception):
    def __init__(self, code: QueryErrorCode, detail: str) -> None:
        super().__init__(detail)
        self.code = code


class DropReason(StrEnum):
    OUT_OF_SCOPE = "out_of_scope"
    RECORDING_UNAVAILABLE = "recording_unavailable"
    STALE_REVISION = "stale_revision"


def check_caller(caller: Caller) -> None:
    if not caller.is_active:
        raise AccessDenied(QueryErrorCode.NO_AUTHORIZED_SCOPE, "Account is inactive.")
    missing = [p for p in REQUIRED_PERMISSIONS if p not in ROLE_PERMISSIONS[caller.role]]
    if missing:
        raise AccessDenied(
            QueryErrorCode.NO_AUTHORIZED_SCOPE,
            f"Missing permissions: {', '.join(p.value for p in missing)}.",
        )


def authorized_cameras(caller: Caller, catalogue: Catalogue) -> frozenset[UUID]:
    check_caller(caller)
    return catalogue.camera_ids


def build_scope(caller: Caller, plan: QueryPlan, catalogue: Catalogue) -> SearchScope:
    cameras = authorized_cameras(caller, catalogue)
    unknown = set(plan.camera_ids) - cameras
    if unknown:
        raise AccessDenied(QueryErrorCode.UNKNOWN_CAMERA, "Planned camera is not accessible.")
    wanted = set(plan.camera_ids) or set(cameras)
    revisions = {r.published_revision_id for r in catalogue.searchable() if r.camera_id in wanted}
    if not revisions:
        raise AccessDenied(
            QueryErrorCode.INDEX_UNAVAILABLE,
            "No published index covers the requested cameras.",
        )
    window = plan.time_range
    return SearchScope(
        camera_ids=frozenset(wanted),
        revision_ids=frozenset(revisions),
        t_start_abs=window.t_start_abs if window else None,
        t_end_abs=window.t_end_abs if window else None,
    )


@dataclass
class VisibilityResult:
    kept: list[RetrievalHit] = field(default_factory=list)
    dropped: list[tuple[RetrievalHit, DropReason]] = field(default_factory=list)


def filter_visible(
    hits: Iterable[RetrievalHit], scope: SearchScope, catalogue: Catalogue
) -> VisibilityResult:
    """Re-check hits against a fresh catalogue snapshot just before returning them."""
    result = VisibilityResult()
    for hit in hits:
        recording = catalogue.recordings.get(hit.video_id)
        if (
            hit.camera_id not in scope.camera_ids
            or hit.index_revision_id not in scope.revision_ids
            or (scope.t_start_abs and hit.t_end_abs <= scope.t_start_abs)
            or (scope.t_end_abs and hit.t_start_abs >= scope.t_end_abs)
        ):
            result.dropped.append((hit, DropReason.OUT_OF_SCOPE))
        elif (
            recording is None
            or recording.upload_state != "ready"
            or recording.camera_id != hit.camera_id
            or recording.camera_id not in catalogue.camera_ids
        ):
            result.dropped.append((hit, DropReason.RECORDING_UNAVAILABLE))
        elif recording.published_revision_id != hit.index_revision_id:
            result.dropped.append((hit, DropReason.STALE_REVISION))
        else:
            result.kept.append(hit)
    return result
