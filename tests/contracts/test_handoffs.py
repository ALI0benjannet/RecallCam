"""Synthetic metadata handoffs only; no inference, durable storage or publication."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from recallcam_shared.contracts.captions import Caption, CaptionRequest
from recallcam_shared.contracts.embeddings import EmbeddingReference
from recallcam_shared.contracts.enums import EmbeddingType
from recallcam_shared.contracts.evidence import ClipReference
from recallcam_shared.contracts.indexing import IndexedChunk, IndexPayload, IndexValidationResult
from recallcam_shared.contracts.jobs import (
    Checkpoint,
    JobContext,
    ProcessingJob,
    QueueMessage,
    StageProgress,
)
from recallcam_shared.contracts.perception import CameraConfiguration, Event, Track
from recallcam_shared.contracts.preparation import Chunk, FrameReference, VideoSource
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.contracts.summaries import Summary, SummaryRequest

FIXTURES = Path(__file__).with_name("fixtures")
MODELS = {
    "source": VideoSource,
    "job": JobContext,
    "config": ProcessingConfig,
    "processing_job": ProcessingJob,
    "queue_message": QueueMessage,
    "checkpoint": Checkpoint,
    "progress": StageProgress,
    "chunks": Chunk,
    "frames": FrameReference,
    "camera_configuration": CameraConfiguration,
    "tracks": Track,
    "events": Event,
    "selections": FrameSelection,
    "caption_request": CaptionRequest,
    "captions": Caption,
    "summary_request": SummaryRequest,
    "summaries": Summary,
    "embeddings": EmbeddingReference,
    "index_payload": IndexPayload,
    "indexed_chunk": IndexedChunk,
    "static_indexed_chunk": IndexedChunk,
    "clip": ClipReference,
    "validation": IndexValidationResult,
}


def raw(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


def records(name):
    data = raw(name)
    return [
        MODELS[name].model_validate(item) for item in (data if isinstance(data, list) else [data])
    ]


@pytest.mark.parametrize("name", MODELS)
def test_synthetic_fixture_matches_contract_and_round_trips(name):
    for record in records(name):
        assert record.schema_version == "1.0"
        assert record.producer_version == "fixture/1.0"
        assert type(record).model_validate_json(record.model_dump_json()) == record


def test_all_video_outputs_keep_one_camera_and_revision():
    source = records("source")[0]
    names = (
        "chunks",
        "frames",
        "tracks",
        "events",
        "selections",
        "caption_request",
        "captions",
        "summary_request",
        "summaries",
        "embeddings",
        "index_payload",
        "indexed_chunk",
    )
    for name in names:
        for record in records(name):
            assert (record.video_id, record.camera_id, record.index_revision_id) == (
                source.video_id,
                source.camera_id,
                source.index_revision_id,
            )


def test_timestamps_preserve_original_camera_clock_and_coverage():
    source = records("source")[0]
    chunks = records("chunks")
    assert chunks[0].t_start == 0
    assert chunks[-1].t_end == source.duration_seconds
    assert chunks[0].t_end == chunks[1].t_start
    for name in ("chunks", "tracks", "captions", "summaries", "embeddings"):
        for record in records(name):
            assert 0 <= record.t_start < record.t_end <= source.duration_seconds
            assert record.t_start_abs == source.recording_start + timedelta(seconds=record.t_start)
            assert record.t_end_abs == source.recording_start + timedelta(seconds=record.t_end)
    for name in ("frames", "events"):
        for record in records(name):
            assert record.t_abs == source.recording_start + timedelta(seconds=record.t)


def test_chunk_selection_and_captions_resolve_original_frames():
    chunks = {chunk.chunk_id: chunk for chunk in records("chunks")}
    frames = {frame.frame_id: frame for frame in records("frames")}
    selections = {selection.chunk_id: selection for selection in records("selections")}
    for chunk in chunks.values():
        for frame_id in chunk.candidate_frame_ids:
            assert chunk.t_start <= frames[frame_id].t < chunk.t_end
    for selection in selections.values():
        chunk = chunks[selection.chunk_id]
        for frame_id in set(selection.visual_frame_ids + selection.vlm_frame_ids):
            assert chunk.t_start <= frames[frame_id].t < chunk.t_end
    request = records("caption_request")[0]
    caption = records("captions")[0]
    assert request.chunk_id == caption.chunk_id
    assert request.frame_ids == selections[request.chunk_id].vlm_frame_ids
    assert caption.source_frame_ids == request.frame_ids
    assert set(caption.supporting_event_ids) <= set(request.event_ids)


def test_event_is_linked_to_existing_track_and_camera_geometry():
    config = records("camera_configuration")[0]
    tracks = {track.track_id: track for track in records("tracks")}
    chunks = {chunk.chunk_id: chunk for chunk in records("chunks")}
    for event in records("events"):
        track = tracks[event.track_id]
        assert track.t_start <= event.t < track.t_end
        assert event.configuration_id == config.configuration_id
        assert event.line_id in {line.line_id for line in config.lines}
        assert event.zone_id in {zone.zone_id for zone in config.zones}
        assert any(chunks[c].t_start <= event.t < chunks[c].t_end for c in event.chunk_ids)
    assert config.reference_frame_id in {frame.frame_id for frame in records("frames")}


def test_summary_and_vectors_keep_evidence_and_encoder_provenance():
    summary = records("summaries")[0]
    chunks = {chunk.chunk_id for chunk in records("chunks")}
    assert set(summary.child_chunk_ids) <= chunks
    assert set(summary.caption_ids) <= {caption.caption_id for caption in records("captions")}
    assert set(summary.event_ids) <= {event.event_id for event in records("events")}
    for vector in records("embeddings"):
        assert vector.embedding_space.startswith("fixture-")
        assert vector.model.startswith("synthetic-")
        if vector.embedding_type == EmbeddingType.SUMMARY:
            assert vector.summary_id == summary.summary_id
            assert vector.child_chunk_ids == summary.child_chunk_ids
        else:
            assert vector.chunk_id in chunks
    indexed = records("indexed_chunk")[0]
    assert indexed.summary_ids == [summary.summary_id]
    assert indexed.vectors[EmbeddingType.CAPTION].caption_id == indexed.caption.caption_id


def test_clip_and_index_payload_reference_the_same_evidence():
    chunk = records("indexed_chunk")[0]
    clip = records("clip")[0]
    payload = records("index_payload")[0]
    assert clip.chunk_ids == [chunk.chunk_id]
    assert clip.camera_id == chunk.camera_id
    assert (clip.t_start_abs, clip.t_end_abs) == (chunk.t_start_abs, chunk.t_end_abs)
    assert payload.chunk_id == chunk.chunk_id
    assert payload.objects == chunk.objects
    assert payload.event_types == [event.event_type for event in chunk.events]


def test_static_selection_preserves_time_without_claiming_publication():
    selection = records("selections")[1]
    chunk = records("chunks")[1]
    assert selection.chunk_id == chunk.chunk_id
    assert selection.activity_status == "static"
    assert selection.visual_frame_ids
    assert not selection.vlm_frame_ids
    assert selection.caption_skip_reason == "unchanged_scene"
    assert chunk.t_end - chunk.t_start == 10
    indexed = records("static_indexed_chunk")[0]
    assert indexed.chunk_id == chunk.chunk_id
    assert indexed.caption is None
    assert indexed.vectors.keys() == {EmbeddingType.VISUAL}
    assert indexed.keyframes[0].frame_id == selection.visual_frame_ids[0]
    result = records("validation")[0]
    assert not result.valid
    assert result.checks.caption_coverage_complete
    assert not result.checks.lexical_index_complete
    assert result.errors


def test_job_queue_and_configuration_are_consistent():
    job = records("job")[0]
    source = records("source")[0]
    config = records("config")[0]
    camera = records("camera_configuration")[0]
    assert job.source == source.source
    assert job.config_revision == config.config_revision
    assert job.camera_config_revision == camera.configuration_id
    assert records("queue_message")[0].job_id == job.job_id
    assert records("processing_job")[0].settings == config
    checkpoint = records("checkpoint")[0]
    assert checkpoint.job_id == job.job_id
    assert checkpoint.index_revision_id == job.index_revision_id
    assert records("progress")[0].checkpoint == checkpoint
    chunks = records("chunks")
    assert config.chunk_overlap_seconds == chunks[0].t_end - chunks[1].t_start == 0
    for vector in records("embeddings"):
        model = (
            config.visual_embedding_model
            if vector.embedding_type == EmbeddingType.VISUAL
            else config.text_embedding_model
        )
        assert (vector.model, vector.embedding_space, vector.dimensions) == (
            model.model_id,
            model.embedding_space,
            model.dimensions,
        )


def test_one_event_can_reference_overlapping_chunks_without_new_identity():
    """An overlap creates another chunk association, never another event identity."""
    first = records("chunks")[0]
    second_data = raw("chunks")[1]
    second_data.update(
        t_start=2,
        t_end=12,
        t_start_abs="2026-12-17T10:00:02+01:00",
        t_end_abs="2026-12-17T10:00:12+01:00",
        candidate_frame_ids=raw("chunks")[0]["candidate_frame_ids"],
    )
    second = Chunk.model_validate(second_data)
    data = raw("events")[0]
    original_event_id = data["event_id"]
    data["chunk_ids"] = [first.chunk_id, second.chunk_id]
    event = Event.model_validate(data)
    assert str(event.event_id) == original_event_id
    for chunk in (first, second):
        assert chunk.t_start <= event.t < chunk.t_end
        assert chunk.chunk_id in event.chunk_ids
    assert event.track_id == records("tracks")[0].track_id


def test_incomplete_fixture_cannot_claim_successful_validation():
    data = raw("validation")
    data["valid"] = True
    with pytest.raises(ValidationError):
        IndexValidationResult.model_validate(data)


def test_assembled_chunk_rejects_a_frame_from_another_revision():
    data = raw("indexed_chunk")
    data["keyframes"][0]["index_revision_id"] = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    with pytest.raises(ValidationError):
        IndexedChunk.model_validate(data)


def test_assembled_chunk_rejects_a_shifted_frame_clock():
    data = raw("indexed_chunk")
    data["keyframes"][0]["t_abs"] = "2026-12-17T10:00:09+01:00"
    with pytest.raises(ValidationError):
        IndexedChunk.model_validate(data)
