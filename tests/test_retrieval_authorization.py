"""R04 authorization checks: roles, camera scope, published revisions, deletion and staleness."""

from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from recallcam_backend.query.authorization import (
    AccessDenied,
    Caller,
    Catalogue,
    DropReason,
    RecordingState,
    build_scope,
    filter_visible,
)
from recallcam_backend.query.retrieval import RetrievalHit, SearchScope
from recallcam_shared.contracts.access import Role
from recallcam_shared.contracts.query import QueryErrorCode, QueryPlan, Retriever

TZ = ZoneInfo("Africa/Tunis")
T0 = datetime(2026, 12, 17, 10, tzinfo=TZ)
USER = UUID("10101010-1010-4010-8010-101010101010")
CAM = UUID("22222222-2222-4222-8222-222222222222")
CAM2 = UUID("23232323-2323-4232-8232-232323232323")
UNKNOWN_CAM = UUID("66666666-6666-4666-8666-666666666666")
VIDEO = UUID("11111111-1111-4111-8111-111111111111")
VIDEO2 = UUID("12121212-1212-4121-8121-121212121212")
VIDEO3 = UUID("13131313-1313-4131-8131-131313131313")
REV = UUID("33333333-3333-4333-8333-333333333333")
REV2 = UUID("34343434-3434-4343-8343-343434343434")
OLD_REV = UUID("35353535-3535-4353-8353-353535353535")
REV3 = UUID("36363636-3636-4363-8363-363636363636")

CATALOGUE = Catalogue(
    camera_ids=frozenset({CAM, CAM2}),
    recordings={
        VIDEO: RecordingState(VIDEO, CAM, "ready", REV),
        VIDEO2: RecordingState(VIDEO2, CAM2, "ready", REV2),
        VIDEO3: RecordingState(VIDEO3, CAM2, "ready", None),  # not indexed yet
    },
)
OPERATOR = Caller(USER, Role.OPERATOR)


def plan(**changes) -> QueryPlan:
    data = dict(
        producer_version="test/0.1",
        question="When did someone enter?",
        language="en",
        question_type="Q1",
        event_types=["ENTRY"],
    )
    return QueryPlan.model_validate(data | changes)


def hit(video=VIDEO, camera=CAM, revision=REV, start=0) -> RetrievalHit:
    return RetrievalHit(
        retriever=Retriever.BM25,
        rank=1,
        score=1.0,
        video_id=video,
        camera_id=camera,
        index_revision_id=revision,
        chunk_ids=[f"{video}-000000"],
        t_start=start,
        t_end=start + 10,
        t_start_abs=T0 + timedelta(seconds=start),
        t_end_abs=T0 + timedelta(seconds=start + 10),
    )


@pytest.mark.parametrize("role", list(Role))
def test_every_role_can_search_published_footage(role):
    scope = build_scope(Caller(USER, role), plan(), CATALOGUE)
    assert scope.camera_ids == {CAM, CAM2}
    assert scope.revision_ids == {REV, REV2}  # VIDEO3 has no published revision


def test_inactive_account_denied():
    with pytest.raises(AccessDenied) as error:
        build_scope(Caller(USER, Role.ADMINISTRATOR, is_active=False), plan(), CATALOGUE)
    assert error.value.code == QueryErrorCode.NO_AUTHORIZED_SCOPE


def test_planned_camera_narrows_scope():
    scope = build_scope(OPERATOR, plan(camera_ids=[str(CAM)]), CATALOGUE)
    assert scope.camera_ids == {CAM} and scope.revision_ids == {REV}


def test_unknown_planned_camera_denied():
    with pytest.raises(AccessDenied) as error:
        build_scope(OPERATOR, plan(camera_ids=[str(UNKNOWN_CAM)]), CATALOGUE)
    assert error.value.code == QueryErrorCode.UNKNOWN_CAMERA


def test_no_published_index_is_explicit():
    catalogue = Catalogue(
        camera_ids=frozenset({CAM2}),
        recordings={VIDEO3: RecordingState(VIDEO3, CAM2, "ready", None)},
    )
    with pytest.raises(AccessDenied) as error:
        build_scope(OPERATOR, plan(), catalogue)
    assert error.value.code == QueryErrorCode.INDEX_UNAVAILABLE


@pytest.mark.parametrize("state", ["deleting", "failed", "pending", "uploading"])
def test_recordings_not_ready_are_unsearchable(state):
    catalogue = Catalogue(
        camera_ids=frozenset({CAM}),
        recordings={VIDEO: RecordingState(VIDEO, CAM, state, REV)},
    )
    with pytest.raises(AccessDenied):
        build_scope(OPERATOR, plan(), catalogue)


def test_time_range_carried_into_scope():
    ranged = plan(
        time_range={
            "t_start_abs": "2026-12-17T06:00:00+01:00",
            "t_end_abs": "2026-12-17T12:00:00+01:00",
            "timezone": "Africa/Tunis",
        }
    )
    scope = build_scope(OPERATOR, ranged, CATALOGUE)
    assert scope.t_start_abs.hour == 6 and scope.t_end_abs.hour == 12


SCOPE = SearchScope(camera_ids=frozenset({CAM, CAM2}), revision_ids=frozenset({REV, REV2}))


def test_visible_hits_kept():
    result = filter_visible([hit(), hit(VIDEO2, CAM2, REV2)], SCOPE, CATALOGUE)
    assert len(result.kept) == 2 and result.dropped == []


def test_deleted_during_query_is_dropped():
    deleted = Catalogue(
        camera_ids=CATALOGUE.camera_ids,
        recordings={VIDEO: RecordingState(VIDEO, CAM, "deleting", REV)},
    )
    result = filter_visible([hit(), hit(VIDEO2, CAM2, REV2)], SCOPE, deleted)
    assert result.kept == []
    assert {reason for _, reason in result.dropped} == {DropReason.RECORDING_UNAVAILABLE}


def test_reindexed_during_query_is_stale():
    reindexed = Catalogue(
        camera_ids=CATALOGUE.camera_ids,
        recordings={VIDEO: RecordingState(VIDEO, CAM, "ready", OLD_REV)},
    )
    scope = SearchScope(camera_ids=frozenset({CAM}), revision_ids=frozenset({REV}))
    result = filter_visible([hit()], scope, reindexed)
    assert result.dropped[0][1] == DropReason.STALE_REVISION


@pytest.mark.parametrize(
    "candidate",
    [
        hit(camera=UNKNOWN_CAM),
        hit(revision=REV3),
    ],
)
def test_out_of_scope_hits_dropped(candidate):
    result = filter_visible([candidate], SCOPE, CATALOGUE)
    assert result.dropped[0][1] == DropReason.OUT_OF_SCOPE


def test_hits_outside_time_window_dropped():
    windowed = SearchScope(
        camera_ids=SCOPE.camera_ids,
        revision_ids=SCOPE.revision_ids,
        t_start_abs=T0 + timedelta(seconds=20),
        t_end_abs=T0 + timedelta(seconds=40),
    )
    result = filter_visible([hit(start=0), hit(start=25)], windowed, CATALOGUE)
    assert [h.t_start for h in result.kept] == [25]
    assert result.dropped[0][1] == DropReason.OUT_OF_SCOPE


def test_hit_whose_recording_moved_camera_is_unavailable():
    moved = Catalogue(
        camera_ids=CATALOGUE.camera_ids,
        recordings={VIDEO: RecordingState(VIDEO, CAM2, "ready", REV)},
    )
    result = filter_visible([hit()], SCOPE, moved)
    assert result.dropped[0][1] == DropReason.RECORDING_UNAVAILABLE
