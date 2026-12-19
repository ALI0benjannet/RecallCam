"""P09 activity and redundancy selection on rendered scenes (Sequential pipeline §3.2 table).

Frames are rendered at 5 FPS (160×90) with coloured rectangles for objects. Observations
are supplied directly (as P08 would), so each scenario controls exactly what is tracked.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from recallcam_shared.contracts.enums import EventType
from recallcam_shared.contracts.perception import BoundingBox, Event
from recallcam_shared.contracts.preparation import Chunk, FrameReference
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.contracts.track_observations import TrackObservation
from recallcam_shared.inference.vlm import VLMImage
from recallcam_worker.captioning import CaptionFrame, CaptionInputs, prepare
from recallcam_worker.preparation import CVFrame
from recallcam_worker.selection import SelectionBuilder, SelectionSettings, difference, signature
from recallcam_worker.visual_embedding import VisualFrame, VisualInputs, ordered_frames

VIDEO = UUID("11111111-1111-4111-8111-111111111111")
CAMERA = UUID("22222222-2222-4222-8222-222222222222")
REVISION = UUID("33333333-3333-4333-8333-333333333333")
START = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
FPS, WIDTH, HEIGHT = 5, 160, 90
SCOPE = {"video_id": VIDEO, "camera_id": CAMERA, "index_revision_id": REVISION}
GREY, DARK = (90, 90, 90), (25, 25, 25)


def frame_id(k):
    return UUID(int=k + 1)  # CV slot k; candidate keyframes are the slots on the 2 s grid


def chunks(seconds):
    """P06 baseline: 10 s chunks every 8 s, a candidate keyframe every 2 s."""
    result, index = [], 0
    while index * 8 < seconds:
        start, end = index * 8, min(index * 8 + 10, seconds)
        result.append(
            Chunk(
                producer_version="p06-test",
                **SCOPE,
                chunk_id=f"{VIDEO}-{index:06d}",
                chunk_index=index,
                boundary_status="provisional",
                t_start=start,
                t_end=end,
                t_start_abs=START + timedelta(seconds=start),
                t_end_abs=START + timedelta(seconds=end),
                candidate_frame_ids=[frame_id(t * FPS) for t in range(start, end, 2)],
            )
        )
        index += 1
    return result


def render(objects, background=GREY):
    pixels = [list(background) * WIDTH for _ in range(HEIGHT)]
    for _, _, (x, y, w, h), colour in objects:
        for row in range(int(y * HEIGHT), int((y + h) * HEIGHT)):
            for col in range(int(x * WIDTH), int((x + w) * WIDTH)):
                pixels[row][3 * col : 3 * col + 3] = colour
    return b"".join(bytes(r) for r in pixels)


def reference(k):
    return FrameReference(
        producer_version="p06-test",
        **SCOPE,
        frame_id=frame_id(k),
        t=k / FPS,
        t_abs=START + timedelta(seconds=k / FPS),
        width=1280,
        height=720,
    )


def observation(k, track, box):
    x, y, w, h = box
    return TrackObservation(
        producer_version="p08-test",
        **SCOPE,
        frame_id=frame_id(k),
        detection_id=uuid4(),
        track_id=track,
        t=k / FPS,
        t_abs=START + timedelta(seconds=k / FPS),
        bbox=BoundingBox(x=x, y=y, width=w, height=h),
    )


def event(kind, track, t, t_end=None):
    return Event(
        producer_version="p09-test",
        **SCOPE,
        event_id=uuid4(),
        event_type=kind,
        track_id=track,
        t=t,
        t_abs=START + timedelta(seconds=t),
        t_end=t_end,
        t_end_abs=START + timedelta(seconds=t_end) if t_end else None,
        confidence=0.9,
        chunk_ids=[c.chunk_id for c in chunks(600) if c.t_start <= t < c.t_end],
        configuration_id=uuid4(),
        line_id=uuid4() if kind in (EventType.ENTRY, EventType.EXIT) else None,
        zone_id=(
            uuid4()
            if kind in (EventType.ZONE_ENTER, EventType.ZONE_EXIT, EventType.DWELL)
            else None
        ),
    )


def simulate(
    seconds,
    scene,
    *,
    events=(),
    ends=(),
    stays=(),
    background=lambda k: GREY,
    settings=None,
    batch=25,
    checkpoint_every=None,
):
    """Drive the builder as the stage does: frames, then observations/events, then advance.

    scene(k) → [(track, class, box, colour)]; ends: [(track, last_t)]; stays: [(start, end)].
    """
    plan = chunks(seconds)
    builder = SelectionBuilder(chunks=plan, settings=settings)
    results, total = [], seconds * FPS
    for start in range(0, total, batch):
        stop = min(total, start + batch)
        observations = []
        for k in range(start, stop):
            objects = scene(k)
            builder.frame(
                CVFrame(reference(k), render(objects, background(k)), WIDTH, HEIGHT, "rgb24")
            )
            observations += [observation(k, track, box) for track, _, box, _ in objects]
        t_last = (stop - 1) / FPS
        for item in observations:
            builder.observation(item)
        for track, last in ends:
            if start / FPS <= last <= t_last:
                builder.track_ended(track, last)
        builder.events([e for e in events if start / FPS <= (e.t_end or e.t) <= t_last])
        builder.ongoing_stays([(s, t_last) for s, e in stays if s <= t_last < e])
        results += builder.finish() if stop == total else builder.advance(t_last)
        if checkpoint_every and (start // batch) % checkpoint_every == 0:
            builder = SelectionBuilder(
                chunks=plan, settings=settings, state=json.loads(json.dumps(builder.to_state()))
            )
    return results


def by_chunk(results):
    return {chunk.chunk_index: (chunk, selection) for chunk, selection in results}


def test_every_chunk_is_finalized_once_in_order_with_its_boundaries():
    results = simulate(40, lambda k: [])
    plan = chunks(40)
    assert [c.chunk_id for c, _ in results] == [c.chunk_id for c in plan]
    for (chunk, selection), provisional in zip(results, plan, strict=True):
        assert chunk.boundary_status == "final"
        assert (chunk.t_start, chunk.t_end, chunk.candidate_frame_ids) == (
            provisional.t_start,
            provisional.t_end,
            provisional.candidate_frame_ids,
        )
        FrameSelection.model_validate(selection.model_dump())
        assert set(selection.visual_frame_ids) <= set(chunk.candidate_frame_ids)
        assert set(selection.vlm_frame_ids) <= set(chunk.candidate_frame_ids)


def test_empty_corridor_is_compressed():
    for chunk, selection in simulate(40, lambda k: []):
        assert selection.activity_status == "static" and selection.activity_reasons == []
        assert len(selection.visual_frame_ids) == 1 and selection.vlm_frame_ids == []
        assert selection.caption_skip_reason == "unchanged_scene"
        # One representative per chunk; the truncated last chunk has fewer keyframes.
        assert selection.redundant_frames_removed == len(chunk.candidate_frame_ids) - 1


def test_parked_car_keeps_presence_without_repeated_captions():
    car = [(0, "car", (0.6, 0.5, 0.3, 0.4), (230, 230, 230))]
    results = by_chunk(simulate(40, lambda k: car))
    assert (
        results[0][1].activity_status == "active" and "new_track" in results[0][1].activity_reasons
    )
    for index in range(1, len(results)):
        selection = results[index][1]
        assert selection.activity_status == "static"
        assert selection.caption_skip_reason == "equivalent_view"
        assert len(selection.visual_frame_ids) == 1


def walker(k, track=0, start=60, speed=0.012):
    if k < start:
        return []
    return [
        (track, "person", (min(0.85, 0.05 + speed * (k - start)), 0.2, 0.08, 0.5), (200, 20, 25))
    ]


def test_person_crossing_a_line_selects_frames_before_and_after_the_crossing():
    crossing = event(EventType.ENTRY, 0, 13.0)
    results = by_chunk(simulate(30, walker, events=[crossing]))
    chunk, selection = results[1]  # [8, 18) holds the crossing at 13 s
    assert selection.activity_status == "active"
    assert {"line_crossing", "motion"} <= set(selection.activity_reasons)
    assert crossing.event_id in selection.event_ids
    assert (
        frame_id(12 * FPS) in selection.vlm_frame_ids
        and frame_id(14 * FPS) in selection.vlm_frame_ids
    )
    assert len(selection.vlm_frame_ids) <= 4
    assert "new_track" in selection.activity_reasons  # appears at 12 s
    assert results[0][1].activity_status == "static"  # [0, 10) is still empty


def test_person_standing_still_keeps_dwell_facts_without_new_captions():
    still = [(0, "person", (0.4, 0.2, 0.08, 0.5), (30, 160, 50))]
    results = by_chunk(simulate(64, lambda k: still, stays=[(0.0, 64.0)]))
    assert results[0][1].activity_status == "active"  # the person appears
    later = [results[i][1] for i in range(1, len(results))]
    assert all(s.activity_status == "static" for s in later)
    assert all("dwell" in s.activity_reasons for s in later)
    assert all(s.caption_skip_reason == "equivalent_view" for s in later)


def test_object_left_behind_keeps_the_change_and_the_remaining_bag():
    def scene(k):
        bag = [(1, "backpack", (0.45, 0.55, 0.06, 0.15), (30, 160, 50))]
        person = [(0, "person", (0.4, 0.2, 0.08, 0.5), (200, 20, 25))] if k < 100 else []
        return bag + person  # the person leaves at 20 s

    results = by_chunk(simulate(48, scene, ends=[(0, 19.8)]))
    _, selection = results[2]  # [16, 26) holds the person's last sighting
    assert selection.activity_status == "active" and "object_change" in selection.activity_reasons
    assert frame_id(20 * FPS) in selection.vlm_frame_ids  # the bag alone, after the person left
    assert results[4][1].activity_status == "static"  # [32, 42): only the bag remains


def test_scene_change_without_detections_is_checked_by_the_vlm():
    results = by_chunk(simulate(40, lambda k: [], background=lambda k: GREY if k < 150 else DARK))
    _, selection = results[3]  # [24, 34) holds the change at 30 s
    assert selection.activity_status == "uncertain" and selection.activity_reasons == [
        "scene_change"
    ]
    assert frame_id(30 * FPS) in selection.vlm_frame_ids
    assert results[4][1].activity_status == "static"  # the new dark view is stable


def test_fallback_check_after_a_long_static_period():
    settings = SelectionSettings(fallback_interval_seconds=60)
    results = simulate(200, lambda k: [], settings=settings)
    checks = [c.t_start for c, s in results if "fallback_check" in s.activity_reasons]
    # Each check starts at least 60 s after the end of the previously checked chunk.
    assert checks == [64, 136]
    for _, selection in results:
        if "fallback_check" in selection.activity_reasons:
            assert selection.activity_status == "uncertain" and len(selection.vlm_frame_ids) == 1


def test_redundant_views_are_removed_and_vlm_frames_are_capped():
    slow = lambda k: walker(k, start=0, speed=0.0015)  # noqa: E731 - barely moves
    results = simulate(20, slow)
    first = results[0][1]
    assert first.activity_status == "active"
    assert first.redundant_frames_removed >= 2 and len(first.vlm_frame_ids) <= 4
    fast = simulate(20, lambda k: walker(k, start=0, speed=0.008))
    assert fast[0][1].redundant_frames_removed == 0  # every keyframe shows a new position


def test_resume_from_json_state_matches_an_uninterrupted_run():
    def scene(k):
        return walker(k, start=20) + walker(k, track=1, start=200, speed=0.006)

    events = [event(EventType.ENTRY, 0, 9.0), event(EventType.ZONE_ENTER, 1, 47.0)]
    expected = simulate(64, scene, events=events, ends=[(0, 21.0)])
    resumed = simulate(64, scene, events=events, ends=[(0, 21.0)], batch=13, checkpoint_every=1)
    assert [(c.model_dump(mode="json"), s.model_dump(mode="json")) for c, s in resumed] == [
        (c.model_dump(mode="json"), s.model_dump(mode="json")) for c, s in expected
    ]


def test_restore_rejects_other_settings_or_plan():
    state = SelectionBuilder(chunks=chunks(40)).to_state()
    with pytest.raises(ValueError):
        SelectionBuilder(
            chunks=chunks(40), settings=SelectionSettings(max_vlm_frames=2), state=state
        )
    with pytest.raises(ValueError):
        SelectionBuilder(chunks=chunks(80), state=state)


def test_signatures_detect_scene_changes():
    grey = CVFrame(reference(0), render([], GREY), WIDTH, HEIGHT, "rgb24")
    dark = CVFrame(reference(1), render([], DARK), WIDTH, HEIGHT, "rgb24")
    assert difference(signature(grey), signature(grey)) == 0
    assert difference(signature(grey), signature(dark)) == pytest.approx(65, abs=1)
    assert difference(None, signature(dark)) is None


def test_outputs_are_accepted_by_p10_and_p11(tmp_path: Path):
    crossing = event(EventType.ENTRY, 0, 13.0)
    chunk, selection = by_chunk(simulate(30, walker, events=[crossing]))[1]
    visual = [
        VisualFrame(reference(int(round(f.int - 1))), tmp_path / f"{f}.jpg")
        for f in selection.visual_frame_ids
    ]
    assert [
        f.reference.frame_id for f in ordered_frames(VisualInputs(chunk, selection, visual))
    ] == sorted(selection.visual_frame_ids, key=lambda f: f.int)
    frames = [
        CaptionFrame(reference(int(f.int - 1)), VLMImage(b"\xff\xd8 test"))
        for f in selection.vlm_frame_ids
    ]
    request, prepared, _ = prepare(CaptionInputs(chunk, selection, frames, events=[crossing]))
    assert request is not None and len(prepared) == len(selection.vlm_frame_ids)
