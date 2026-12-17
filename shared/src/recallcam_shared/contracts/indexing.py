"""Joined chunk representation and validation handoff to atomic publication."""

from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from recallcam_shared.contracts.captions import Caption
from recallcam_shared.contracts.common import (
    BaseRecord,
    ChunkId,
    Contract,
    NonEmptyStr,
    TimeRange,
    VideoRecord,
    unique,
    validate_chunk_video,
)
from recallcam_shared.contracts.embeddings import EmbeddingReference
from recallcam_shared.contracts.enums import Colour, EmbeddingType, EventType, ObjectClass
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.preparation import Chunk, FrameReference


class IndexPayload(VideoRecord, TimeRange):
    chunk_id: ChunkId | None = None
    summary_id: UUID | None = None
    child_chunk_ids: list[ChunkId] = Field(default_factory=list)
    objects: list[ObjectClass] = Field(default_factory=list)
    event_types: list[EventType] = Field(default_factory=list)
    zone_ids: list[UUID] = Field(default_factory=list)
    colours: list[Colour] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_chunk_reference(self) -> Self:
        if self.summary_id is not None:
            if self.chunk_id is not None or not self.child_chunk_ids:
                raise ValueError("summary payload needs child chunks and no single chunk target")
            chunks = self.child_chunk_ids
        else:
            if self.chunk_id is None or self.child_chunk_ids:
                raise ValueError("chunk payload needs chunk_id and no summary children")
            chunks = [self.chunk_id]
        for chunk in chunks:
            validate_chunk_video(chunk, self.video_id)
        unique(chunks, "payload chunk references")
        return self


class IndexedChunk(Chunk):
    boundary_status: Literal["final"] = "final"
    keyframes: list[FrameReference] = Field(min_length=1)
    caption: Caption | None = None
    activity_status: Literal["active", "static", "uncertain"] = "active"
    caption_skip_reason: NonEmptyStr | None = None
    objects: list[ObjectClass] = Field(default_factory=list)
    tracks: list[Track] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    vectors: dict[EmbeddingType, EmbeddingReference]
    summary_ids: list[UUID] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent_representation(self) -> Self:
        children = [*self.keyframes, *self.tracks, *self.events, *self.vectors.values()]
        if self.caption is not None:
            children.append(self.caption)
        for child in children:
            if (child.video_id, child.camera_id, child.index_revision_id) != (
                self.video_id,
                self.camera_id,
                self.index_revision_id,
            ):
                raise ValueError("all chunk outputs must share video, camera and index revision")
        if self.caption is None:
            if self.activity_status != "static" or not self.caption_skip_reason:
                raise ValueError("only explicitly skipped static chunks can omit captions")
        else:
            if self.caption_skip_reason is not None:
                raise ValueError("caption cannot coexist with a skip reason")
            if self.caption.chunk_id != self.chunk_id:
                raise ValueError("caption must reference this chunk")
            if (
                self.caption.t_start,
                self.caption.t_end,
                self.caption.t_start_abs,
                self.caption.t_end_abs,
            ) != (self.t_start, self.t_end, self.t_start_abs, self.t_end_abs):
                raise ValueError("caption must describe the chunk time range")
        origin = self.t_start_abs.timestamp() - self.t_start
        for frame in self.keyframes:
            if not self.t_start <= frame.t < self.t_end:
                raise ValueError("keyframes must lie within the chunk")
            if abs(frame.t_abs.timestamp() - frame.t - origin) > 0.001:
                raise ValueError("keyframe must use the chunk timeline origin")
        unique([frame.frame_id for frame in self.keyframes], "keyframes")
        unique([track.track_id for track in self.tracks], "tracks")
        unique([event.event_id for event in self.events], "events")
        unique(self.summary_ids, "summary_ids")
        track_ids = {track.track_id for track in self.tracks}
        event_ids = {event.event_id for event in self.events}
        if self.caption and not set(self.caption.supporting_event_ids) <= event_ids:
            raise ValueError("caption supporting events must resolve in this chunk")
        for track in self.tracks:
            if track.t_end <= self.t_start or track.t_start >= self.t_end:
                raise ValueError("track must overlap the chunk")
            if abs(track.t_start_abs.timestamp() - track.t_start - origin) > 0.001:
                raise ValueError("track must use the chunk timeline origin")
            if not {obj.track_id for obj in track.attributes.carried} <= track_ids:
                raise ValueError("carried object tracks must resolve")
        track_by_id = {track.track_id: track for track in self.tracks}
        for event in self.events:
            if event.track_id not in track_ids or self.chunk_id not in event.chunk_ids:
                raise ValueError("event must reference a chunk track and this chunk")
            end = event.t_end if event.t_end is not None else event.t
            if event.t_end is None:
                overlaps_chunk = self.t_start <= event.t < self.t_end
            else:
                overlaps_chunk = event.t < self.t_end and end > self.t_start
            if not overlaps_chunk:
                raise ValueError("event must overlap the chunk")
            track = track_by_id[event.track_id]
            if event.t_end is None:
                overlaps_track = track.t_start <= event.t < track.t_end
            else:
                overlaps_track = event.t < track.t_end and end > track.t_start
            if not overlaps_track:
                raise ValueError("event must overlap its track")
            if abs(event.t_abs.timestamp() - event.t - origin) > 0.001:
                raise ValueError("event must use the chunk timeline origin")
        required = {EmbeddingType.VISUAL}
        if self.caption is not None:
            required.add(EmbeddingType.CAPTION)
        if not required <= self.vectors.keys():
            raise ValueError("required visual/caption vectors are missing")
        if self.caption is None and EmbeddingType.CAPTION in self.vectors:
            raise ValueError("caption vector requires a caption")
        if EmbeddingType.SUMMARY in self.vectors:
            raise ValueError("summary vectors belong to summary records")
        for kind, vector in self.vectors.items():
            if vector.embedding_type != kind or vector.chunk_id != self.chunk_id:
                raise ValueError("vector type and chunk must match its mapping entry")
            if (vector.t_start, vector.t_end, vector.t_start_abs, vector.t_end_abs) != (
                self.t_start,
                self.t_end,
                self.t_start_abs,
                self.t_end_abs,
            ):
                raise ValueError("vectors must preserve the chunk time range")
            if kind == EmbeddingType.CAPTION and vector.caption_id != self.caption.caption_id:
                raise ValueError("caption vector must reference this caption")
        return self


class IndexChecks(Contract):
    timeline_consistent: bool
    chunk_coverage_complete: bool
    tracks_and_events_valid: bool
    visual_embeddings_complete: bool
    caption_coverage_complete: bool
    text_embeddings_complete: bool
    lexical_index_complete: bool
    summaries_complete: bool
    evidence_references_valid: bool


class IndexValidationResult(BaseRecord):
    video_id: UUID
    index_revision_id: UUID
    valid: bool
    checks: IndexChecks
    errors: list[NonEmptyStr] = Field(default_factory=list)

    @model_validator(mode="after")
    def truthful_validation(self) -> Self:
        all_passed = all(self.checks.model_dump().values())
        if self.valid and (not all_passed or self.errors):
            raise ValueError("valid revision requires all checks passing and no errors")
        if not self.valid and not self.errors:
            raise ValueError("failed validation requires an explanation")
        return self
