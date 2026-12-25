"""P14: check one index revision end to end before P15 may publish it.

The validator reads what was actually stored (P06/P09 handoff, P10 and P13 manifests,
P11 caption outputs, P12 summaries) and what Qdrant actually holds for the revision.
It never trusts a producer's own claim of completeness. It returns the P01
`IndexValidationResult`; any failed check makes the revision invalid with reasons.
"""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from pydantic import ValidationError

from recallcam_shared.caption_outputs import CaptionOutput
from recallcam_shared.contracts.embeddings import EmbeddingReference
from recallcam_shared.contracts.enums import EmbeddingType
from recallcam_shared.contracts.indexing import IndexChecks, IndexedChunk, IndexValidationResult
from recallcam_shared.contracts.perception import Event, Track
from recallcam_shared.contracts.preparation import Chunk, FrameReference, VideoSource
from recallcam_shared.contracts.processing_config import ModelSettings, ProcessingConfig
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.embeddings.vectors import collection_name
from recallcam_shared.indexes.lexical import document_vector
from recallcam_shared.indexes.qdrant import DENSE, LEXICAL_COLLECTION, SPARSE, payload_from
from recallcam_worker.summarization import SummaryInputs, plan_windows
from recallcam_worker.text_indexing import (
    ChunkSources,
    chunk_payload,
    lexical_point_id,
    summary_payload,
    text_collections,
    text_embedding_id,
)
from recallcam_worker.visual_embedding import ChunkVisualEmbedding

PRODUCER = "p14-validate/0.1"
MAX_ERRORS = 50
TIME_TOLERANCE = 0.001
VECTOR_TOLERANCE = 1e-4
CHECKS = tuple(IndexChecks.model_fields)


class IndexReader(Protocol):
    def retrieve(self, collection: str, point_ids: Sequence[UUID]) -> dict[UUID, dict]: ...

    def count(self, collection: str, revision_id: UUID) -> int: ...


@dataclass(frozen=True)
class RevisionRecords:
    """Everything stored for one revision, as loaded from committed stages."""

    source: VideoSource
    timezone: str
    chunks: Sequence[Chunk]
    selections: Sequence[FrameSelection]
    frames: Mapping[UUID, FrameReference]
    tracks: Sequence[Track]
    events: Sequence[Event]
    visual: Sequence[ChunkVisualEmbedding]
    caption_outputs: Sequence[CaptionOutput]
    summaries: Sequence[Summary]
    index_manifests: Sequence[dict]


@dataclass
class Report:
    passed: dict[str, bool] = field(default_factory=lambda: dict.fromkeys(CHECKS, True))
    errors: list[str] = field(default_factory=list)

    def fail(self, check: str, message: str) -> None:
        self.passed[check] = False
        if len(self.errors) < MAX_ERRORS:
            self.errors.append(f"{check}: {message}")

    def result(self, video_id: UUID, revision_id: UUID) -> IndexValidationResult:
        valid = all(self.passed.values()) and not self.errors
        return IndexValidationResult(
            producer_version=PRODUCER,
            video_id=video_id,
            index_revision_id=revision_id,
            valid=valid,
            checks=IndexChecks(**self.passed),
            errors=self.errors,
        )


def _scope(record) -> tuple:
    return record.video_id, record.camera_id, record.index_revision_id


def _time(record) -> tuple:
    return record.t_start, record.t_end, record.t_start_abs, record.t_end_abs


def _close(a: Iterable[float], b: Iterable[float]) -> bool:
    a, b = list(a), list(b)
    return len(a) == len(b) and all(
        math.isclose(x, y, abs_tol=VECTOR_TOLERANCE) for x, y in zip(a, b, strict=True)
    )


def _same_model(reference: EmbeddingReference, model: ModelSettings) -> bool:
    return (
        reference.model,
        reference.model_version,
        reference.embedding_space,
        reference.dimensions,
    ) == (model.model_id, model.model_version, model.embedding_space, model.dimensions)


class RevisionValidator:
    def __init__(self, records: RevisionRecords, config: ProcessingConfig, index: IndexReader):
        self.records, self.config, self.index = records, config, index
        self.report = Report()
        source = records.source
        self.scope = _scope(source)
        self.origin = source.recording_start.timestamp()
        self.chunks = sorted(records.chunks, key=lambda c: c.chunk_index)
        self.chunk_ids = [c.chunk_id for c in self.chunks]
        self.selections = {s.chunk_id: s for s in records.selections}
        self.outputs = {o.chunk.chunk_id: o for o in records.caption_outputs}
        self.captions = {
            o.caption.caption_id: o.caption for o in records.caption_outputs if o.caption
        }
        self.visual = {v.reference.chunk_id: v for v in records.visual}
        self.summaries = {s.summary_id: s for s in records.summaries}

    def run(self) -> IndexValidationResult:
        steps: list[tuple[str, Callable[[], None]]] = [
            ("timeline_consistent", self.timeline),
            ("chunk_coverage_complete", self.coverage),
            ("tracks_and_events_valid", self.tracks_and_events),
            ("visual_embeddings_complete", self.visual_embeddings),
            ("caption_coverage_complete", self.caption_coverage),
            ("text_embeddings_complete", self.text_embeddings),
            ("lexical_index_complete", self.lexical_index),
            ("summaries_complete", self.summaries_complete),
            ("evidence_references_valid", self.evidence),
        ]
        for check, step in steps:
            try:
                step()
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                # A malformed stored record fails its check; details stay out of the result.
                self.report.fail(check, f"stored records are malformed ({type(error).__name__}).")
        return self.report.result(
            self.records.source.video_id, self.records.source.index_revision_id
        )

    # --- timeline and coverage -------------------------------------------------------

    def _on_timeline(self, t: float, t_abs) -> bool:
        return abs(t_abs.timestamp() - self.origin - t) <= TIME_TOLERANCE

    def timeline(self) -> None:
        check, records = "timeline_consistent", self.records
        duration = records.source.duration_seconds
        everything = [
            *self.chunks,
            *records.selections,
            *records.frames.values(),
            *records.tracks,
            *records.events,
            *self.captions.values(),
            *records.summaries,
            *(v.reference for v in records.visual),
        ]
        if any(_scope(item) != self.scope for item in everything):
            self.report.fail(check, "records mix recordings, cameras or revisions.")
        if self.chunk_ids != [
            f"{records.source.video_id}-{i:06d}" for i in range(len(self.chunks))
        ]:
            self.report.fail(check, "chunk indices are not contiguous from 0.")
        timed = [*self.chunks, *self.captions.values(), *records.summaries, *records.tracks]
        timed += [v.reference for v in records.visual]
        for item in timed:
            if not (
                self._on_timeline(item.t_start, item.t_start_abs)
                and self._on_timeline(item.t_end, item.t_end_abs)
                and item.t_end <= duration + TIME_TOLERANCE
            ):
                self.report.fail(check, f"{type(item).__name__} lies off the recording timeline.")
        for item in [*records.frames.values(), *records.events]:
            if not self._on_timeline(item.t, item.t_abs) or item.t > duration + TIME_TOLERANCE:
                self.report.fail(check, f"{type(item).__name__} lies off the recording timeline.")

    def coverage(self) -> None:
        check = "chunk_coverage_complete"
        if not self.chunks:
            self.report.fail(check, "the revision has no final chunk.")
            return
        tolerance = self.config.candidate_keyframe_interval_seconds
        if any(c.boundary_status != "final" for c in self.chunks):
            self.report.fail(check, "some chunk boundaries are still provisional.")
        if self.chunks[0].t_start > tolerance:
            self.report.fail(check, "the first chunk starts late.")
        for previous, current in zip(self.chunks, self.chunks[1:], strict=False):
            if current.t_start > previous.t_end + TIME_TOLERANCE:
                self.report.fail(check, f"gap before {current.chunk_id}.")
        if max(c.t_end for c in self.chunks) < self.records.source.duration_seconds - tolerance:
            self.report.fail(check, "the last chunk ends before the recording.")
        if set(self.selections) != set(self.chunk_ids) or len(self.records.selections) != len(
            self.chunks
        ):
            self.report.fail(check, "selections do not cover exactly the final chunks.")

    # --- perception -----------------------------------------------------------------

    def tracks_and_events(self) -> None:
        check = "tracks_and_events_valid"
        tracks = {t.track_id: t for t in self.records.tracks}
        if len(tracks) != len(self.records.tracks):
            self.report.fail(check, "track IDs repeat.")
        chunks = {c.chunk_id: c for c in self.chunks}
        events = [e.event_id for e in self.records.events]
        if len(set(events)) != len(events):
            self.report.fail(check, "event IDs repeat.")
        for event in self.records.events:
            if not set(event.chunk_ids) <= chunks.keys():
                self.report.fail(check, f"event {event.event_id} cites an unknown chunk.")
                continue
            track = tracks.get(event.track_id)
            if track is None:
                self.report.fail(check, f"event {event.event_id} cites an unknown track.")
                continue
            end = event.t_end if event.t_end is not None else event.t
            if not any(
                chunks[c].t_start <= end and event.t <= chunks[c].t_end for c in event.chunk_ids
            ):
                self.report.fail(check, f"event {event.event_id} lies outside its chunks.")
            if not track.t_start <= event.t <= track.t_end:
                self.report.fail(check, f"event {event.event_id} lies outside its track.")
        for selection in self.records.selections:
            if not set(selection.event_ids) <= set(events):
                self.report.fail(check, f"selection of {selection.chunk_id} cites unknown events.")

    # --- P10 ------------------------------------------------------------------------

    def visual_embeddings(self) -> None:
        check, model = "visual_embeddings_complete", self.config.visual_embedding_model
        collection = collection_name(EmbeddingType.VISUAL, model.embedding_space)
        if len(self.visual) != len(self.records.visual) or set(self.visual) != set(self.chunk_ids):
            self.report.fail(check, "visual embeddings do not cover exactly the final chunks.")
        chunks = {c.chunk_id: c for c in self.chunks}
        for chunk_id, item in self.visual.items():
            reference, chunk = item.reference, chunks.get(chunk_id)
            if chunk is None:
                continue
            selection = self.selections.get(chunk_id)
            if (
                not _same_model(reference, model)
                or reference.collection != collection
                or _time(reference) != _time(chunk)
                or len(item.vector) != model.dimensions
            ):
                self.report.fail(check, f"{chunk_id}: visual reference does not match.")
            if selection and {f.frame_id for f in item.frames} != set(selection.visual_frame_ids):
                self.report.fail(check, f"{chunk_id}: visual frames differ from the selection.")
        expected = {v.reference.point_id: v for v in self.visual.values()}
        stored = self.index.retrieve(collection, list(expected))
        for point_id, item in expected.items():
            point = stored.get(point_id)
            if point is None:
                self.report.fail(check, f"{item.reference.chunk_id}: visual point is missing.")
            elif not _close(point.get("vector", {}).get(DENSE, []), item.vector):
                self.report.fail(check, f"{item.reference.chunk_id}: visual vector differs.")
        count = self.index.count(collection, self.records.source.index_revision_id)
        if count != len(expected):
            self.report.fail(
                check, f"{collection} holds {count} points for {len(expected)} chunks."
            )

    # --- P11 ------------------------------------------------------------------------

    def caption_coverage(self) -> None:
        check = "caption_coverage_complete"
        if len(self.outputs) != len(self.records.caption_outputs) or set(self.outputs) != set(
            self.chunk_ids
        ):
            self.report.fail(check, "caption outputs do not cover exactly the final chunks.")
        chunks = {c.chunk_id: c for c in self.chunks}
        for chunk_id, output in self.outputs.items():
            selection = self.selections.get(chunk_id)
            if chunks.get(chunk_id) != output.chunk or selection != output.selection:
                self.report.fail(check, f"{chunk_id}: caption output uses other chunk inputs.")
                continue
            needs_caption = bool(selection.vlm_frame_ids or selection.reused_caption_id)
            if needs_caption != (output.caption is not None):
                self.report.fail(check, f"{chunk_id}: caption presence contradicts the selection.")
            if output.caption is None and (
                selection.activity_status != "static" or not selection.caption_skip_reason
            ):
                self.report.fail(check, f"{chunk_id}: only static chunks may skip captions.")

    # --- P13 ------------------------------------------------------------------------

    def _manifest_references(self) -> dict[UUID, EmbeddingReference]:
        references = {}
        for manifest in self.records.index_manifests:
            for item in manifest["references"]:
                reference = EmbeddingReference.model_validate(item)
                references[reference.embedding_id] = reference
        return references

    def _manifest_points(self) -> dict[str, set[UUID]]:
        points: dict[str, set[UUID]] = {}
        for manifest in self.records.index_manifests:
            for collection, ids in manifest["points"].items():
                points.setdefault(collection, set()).update(UUID(i) for i in ids)
        return points

    def text_embeddings(self) -> None:
        check, model = "text_embeddings_complete", self.config.text_embedding_model
        caption_collection, summary_collection = text_collections(model)
        references = self._manifest_references()
        expected = {
            caption_collection: {
                text_embedding_id(c.caption_id, model): c for c in self.captions.values()
            },
            summary_collection: {
                text_embedding_id(s.summary_id, model): s for s in self.records.summaries
            },
        }
        recorded = self._manifest_points()
        for collection, records in expected.items():
            if recorded.get(collection, set()) != set(records):
                self.report.fail(check, f"{collection} manifest entries differ from the sources.")
            stored = self.index.retrieve(collection, list(records))
            for point_id, record in records.items():
                reference = references.get(point_id)
                if (
                    reference is None
                    or not _same_model(reference, model)
                    or _time(reference) != _time(record)
                ):
                    self.report.fail(check, f"{point_id}: text embedding reference is wrong.")
                point = stored.get(point_id)
                if point is None:
                    self.report.fail(check, f"{point_id}: text point is missing from {collection}.")
                elif len(point.get("vector", {}).get(DENSE, [])) != model.dimensions:
                    self.report.fail(check, f"{point_id}: text vector has the wrong size.")
            count = self.index.count(collection, self.records.source.index_revision_id)
            if count != len(records):
                self.report.fail(check, f"{collection} holds {count} points for {len(records)}.")

    def lexical_index(self) -> None:
        check = "lexical_index_complete"
        texts = {lexical_point_id(c.caption_id): c.text for c in self.captions.values()}
        texts |= {lexical_point_id(s.summary_id): s.text for s in self.records.summaries}
        if self._manifest_points().get(LEXICAL_COLLECTION, set()) != set(texts):
            self.report.fail(check, "lexical manifest entries differ from the sources.")
        stored = self.index.retrieve(LEXICAL_COLLECTION, list(texts))
        for point_id, text in texts.items():
            point = stored.get(point_id)
            sparse = (point or {}).get("vector", {}).get(SPARSE)
            expected = document_vector(text)
            if point is None or sparse is None:
                self.report.fail(check, f"{point_id}: lexical entry is missing.")
            elif sorted(sparse["indices"]) != expected.indices or not _close(
                [v for _, v in sorted(zip(sparse["indices"], sparse["values"], strict=True))],
                expected.values,
            ):
                self.report.fail(check, f"{point_id}: lexical weights differ from its text.")
        count = self.index.count(LEXICAL_COLLECTION, self.records.source.index_revision_id)
        if count != len(texts):
            self.report.fail(check, f"{LEXICAL_COLLECTION} holds {count} entries for {len(texts)}.")

    # --- P12 ------------------------------------------------------------------------

    def summaries_complete(self) -> None:
        check, records = "summaries_complete", self.records
        if len(self.summaries) != len(records.summaries):
            self.report.fail(check, "summary IDs repeat.")
        try:
            planned = plan_windows(
                SummaryInputs(
                    records.timezone,
                    self.chunks,
                    list(records.selections),
                    list(self.captions.values()),
                    list(records.events),
                    list(records.tracks),
                )
            )
        except ValueError as error:
            self.report.fail(check, f"summary windows cannot be planned ({type(error).__name__}).")
            return
        windows = {w.summary_id: w for w in planned}
        if set(windows) != set(self.summaries):
            missing, extra = len(set(windows) - set(self.summaries)), len(
                set(self.summaries) - set(windows)
            )
            self.report.fail(check, f"{missing} planned summaries missing, {extra} unexpected.")
        for summary_id, window in windows.items():
            summary = self.summaries.get(summary_id)
            if summary and (
                summary.level != window.level
                or set(summary.child_chunk_ids) != set(window.chunk_ids)
                or (summary.t_start_abs, summary.t_end_abs)
                != (window.span.t_start_abs, window.span.t_end_abs)
            ):
                self.report.fail(check, f"summary {summary_id} differs from its window.")

    # --- evidence ---------------------------------------------------------------------

    def evidence(self) -> None:
        check, records = "evidence_references_valid", self.records
        model = self.config
        caption_collection, summary_collection = text_collections(model.text_embedding_model)
        references = self._manifest_references()
        payloads = {}
        summaries_of: dict[str, list[UUID]] = {}
        for summary in records.summaries:
            for chunk_id in summary.child_chunk_ids:
                summaries_of.setdefault(chunk_id, []).append(summary.summary_id)
        for chunk in self.chunks:
            selection = self.selections.get(chunk.chunk_id)
            output = self.outputs.get(chunk.chunk_id)
            visual = self.visual.get(chunk.chunk_id)
            if selection is None or output is None or visual is None:
                continue  # reported by the coverage checks
            caption = output.caption
            keyframes = [
                records.frames[f] for f in selection.visual_frame_ids if f in records.frames
            ]
            if len(keyframes) != len(selection.visual_frame_ids):
                self.report.fail(check, f"{chunk.chunk_id}: selected frames are missing.")
                continue
            if caption and not set(caption.source_frame_ids) <= set(records.frames):
                self.report.fail(check, f"{chunk.chunk_id}: caption cites unknown frames.")
            vectors = {EmbeddingType.VISUAL: visual.reference}
            if caption:
                text_id = text_embedding_id(caption.caption_id, model.text_embedding_model)
                if text_id in references:
                    vectors[EmbeddingType.CAPTION] = references[text_id]
            tracks = [
                t for t in records.tracks if t.t_start < chunk.t_end and t.t_end > chunk.t_start
            ]
            events = [e for e in records.events if chunk.chunk_id in e.chunk_ids]
            try:
                IndexedChunk(
                    **chunk.model_dump(exclude={"boundary_status", "producer_version"}),
                    producer_version=PRODUCER,
                    keyframes=keyframes,
                    caption=caption,
                    activity_status=selection.activity_status,
                    caption_skip_reason=None if caption else selection.caption_skip_reason,
                    objects=sorted({t.object_class for t in tracks}),
                    tracks=tracks,
                    events=events,
                    vectors=vectors,
                    summary_ids=summaries_of.get(chunk.chunk_id, []),
                )
            except ValidationError as error:
                reason = error.errors()[0].get("msg", "invalid")
                self.report.fail(check, f"{chunk.chunk_id}: {reason}")
            payloads[chunk.chunk_id] = chunk_payload(
                ChunkSources(chunk, visual, caption, records.tracks, records.events)
            )
        for summary in records.summaries:
            if not set(summary.caption_ids) <= set(self.captions):
                self.report.fail(check, f"summary {summary.summary_id} cites unknown captions.")
            if not set(summary.event_ids) <= {e.event_id for e in records.events}:
                self.report.fail(check, f"summary {summary.summary_id} cites unknown events.")
            if not set(summary.child_summary_ids) <= set(self.summaries):
                self.report.fail(check, f"summary {summary.summary_id} cites unknown summaries.")
        self._payloads(payloads, caption_collection, summary_collection)

    def _payloads(self, payloads: dict, caption_collection: str, summary_collection: str) -> None:
        """Stored filter payloads must equal the ones recomputed from the sources."""
        check, text = "evidence_references_valid", self.config.text_embedding_model
        visual = collection_name(
            EmbeddingType.VISUAL, self.config.visual_embedding_model.embedding_space
        )
        expected: dict[str, dict[UUID, Any]] = {
            visual: {},
            caption_collection: {},
            LEXICAL_COLLECTION: {},
        }
        expected[summary_collection] = {}
        for chunk_id, payload in payloads.items():
            expected[visual][self.visual[chunk_id].reference.point_id] = payload
            caption = self.outputs[chunk_id].caption
            if caption:
                expected[caption_collection][text_embedding_id(caption.caption_id, text)] = payload
                expected[LEXICAL_COLLECTION][lexical_point_id(caption.caption_id)] = payload
        if len(payloads) == len(self.chunks):
            for summary in self.records.summaries:
                try:
                    payload = summary_payload(summary, payloads)
                except ValueError:
                    self.report.fail(check, f"summary {summary.summary_id} cites unknown chunks.")
                    continue
                expected[summary_collection][text_embedding_id(summary.summary_id, text)] = payload
                expected[LEXICAL_COLLECTION][lexical_point_id(summary.summary_id)] = payload
        for collection, points in expected.items():
            stored = self.index.retrieve(collection, list(points))
            for point_id, payload in points.items():
                point = stored.get(point_id)
                if point is not None and payload_from(point["payload"]) != payload:
                    self.report.fail(check, f"{point_id}: stored filters differ in {collection}.")


def validate_revision(
    records: RevisionRecords, config: ProcessingConfig, index: IndexReader
) -> IndexValidationResult:
    return RevisionValidator(records, config, index).run()
