"""Stored inputs of P10/P12/P13/P14, read only from committed stages of the same job.

These reuse the P11 loader for the P06/P09 handoff (final chunks, selections, frames,
tracks and events), which already checks job, recording, clock and stage ownership.
"""

import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import Checkpoint, JobContext, StageName
from recallcam_shared.database.captions import load_caption_outputs
from recallcam_shared.database.models import JobStage, Video
from recallcam_shared.database.summaries import load_summaries
from recallcam_shared.indexes.qdrant import QdrantIndex
from recallcam_shared.inference.llm import HttpLLMClient
from recallcam_shared.inference.llm_router import policy_for, routes_from
from recallcam_shared.settings import Settings
from recallcam_worker.caption_sources import (
    CaptionSources,
    CaptionStorage,
    ManifestCaptionSource,
    read_document,
)
from recallcam_worker.captioning import CaptionInputError
from recallcam_worker.fenced_index import FencedIndex, FencedStorage
from recallcam_worker.pipeline import BatchWriter
from recallcam_worker.revision_validation import RevisionRecords
from recallcam_worker.stages.finalize import FinalizeStage
from recallcam_worker.stages.summaries import SummaryStage
from recallcam_worker.stages.text_embeddings import TextIndexStage
from recallcam_worker.stages.visual_embeddings import VisualEmbeddingStage, parse_manifest
from recallcam_worker.summarization import SummaryInputError, SummaryInputs
from recallcam_worker.text_indexing import ChunkSources, IndexInputError, IndexInputs
from recallcam_worker.visual_embedding import (
    ChunkVisualEmbedding,
    VisualFrame,
    VisualInputError,
    VisualInputs,
)

MAX_FRAME_BYTES = 16 * 1024**2


def _handoff(factory: sessionmaker, storage: CaptionStorage, context: JobContext, error):
    try:
        return ManifestCaptionSource(factory, storage)(context)
    except CaptionInputError as failure:
        raise error(f"P06/P09 handoff: {failure}") from None


def committed_checkpoint(
    factory: sessionmaker, context: JobContext, stage: StageName
) -> Checkpoint | None:
    """The final checkpoint of a succeeded stage of this job; None if it had no batch."""
    with factory() as session:
        row = session.get(JobStage, (context.job_id, stage))
        if row is None or row.status != "succeeded":
            raise IndexInputError(f"Indexing requires the committed {stage.value} stage.")
        if not row.checkpoint:
            return None
        checkpoint = Checkpoint.model_validate(row.checkpoint)
        complete = row.total_units in (None, row.processed_units)
    expected = (context.job_id, context.index_revision_id, context.config_revision, stage)
    actual = (
        checkpoint.job_id,
        checkpoint.index_revision_id,
        checkpoint.config_revision,
        checkpoint.stage,
    )
    prefix = f"videos/{context.video_id}/indexes/{context.index_revision_id}/{stage.value}/"
    manifest = checkpoint.output_manifest
    # Each stage owns its manifest layout under its own prefix; only check ownership here.
    if (
        actual != expected
        or not complete
        or manifest.bucket != context.source.bucket
        or not manifest.key.startswith(prefix)
    ):
        raise IndexInputError(f"The {stage.value} checkpoint does not match this job.")
    return checkpoint


def committed_documents(
    factory: sessionmaker, storage: CaptionStorage, context: JobContext, stage: StageName
) -> list[dict]:
    """Every batch manifest of a succeeded stage using the `{prefix}{batch:06d}.json` layout."""
    checkpoint = committed_checkpoint(factory, context, stage)
    prefix = f"videos/{context.video_id}/indexes/{context.index_revision_id}/{stage.value}/"
    if checkpoint is None:
        raise IndexInputError(f"The {stage.value} stage wrote no batch.")
    if checkpoint.output_manifest.key != f"{prefix}{checkpoint.batch_index:06d}.json":
        raise IndexInputError(f"The {stage.value} checkpoint does not match this job.")
    documents = []
    for index in range(checkpoint.batch_index + 1):
        reference = StorageReference(bucket=context.source.bucket, key=f"{prefix}{index:06d}.json")
        try:
            document = read_document(storage, reference)
        except CaptionInputError:
            raise IndexInputError(f"A {stage.value} manifest is unreadable.") from None
        if (
            document.get("batch_index") != index
            or document.get("batch_count") != checkpoint.batch_index + 1
        ):
            raise IndexInputError(f"The {stage.value} batches are incomplete or reordered.")
        documents.append(document)
    return documents


@dataclass
class StoredVisualSource:
    """P10 inputs: final chunks, their selections and the selected JPEGs, downloaded once."""

    factory: sessionmaker
    storage: CaptionStorage
    folder: Path

    def __call__(self, context: JobContext) -> list[VisualInputs]:
        handoff: CaptionSources = _handoff(self.factory, self.storage, context, VisualInputError)
        images: dict = {}
        inputs = []
        for chunk, selection in zip(handoff.chunks, handoff.selections, strict=True):
            frames = []
            for frame_id in selection.visual_frame_ids:
                reference = handoff.frames[frame_id]
                if reference.frame_id not in images:
                    images[frame_id] = self._download(context, reference)
                frames.append(VisualFrame(reference, images[frame_id]))
            inputs.append(VisualInputs(chunk, selection, frames))
        return inputs

    def _download(self, context: JobContext, reference) -> Path:
        stored = reference.storage
        prefix = f"videos/{context.video_id}/indexes/{context.index_revision_id}/frames/"
        if (
            stored is None
            or stored.bucket != context.source.bucket
            or stored.key != f"{prefix}{reference.frame_id}.jpg"
        ):
            raise VisualInputError(f"Frame {reference.frame_id} has no stored image.")
        path = self.folder / f"{reference.frame_id}.jpg"
        self.storage.download(stored.bucket, stored.key, path, MAX_FRAME_BYTES)
        return path


@contextmanager
def visual_source(
    factory: sessionmaker, storage: CaptionStorage, data_dir: Path
) -> Iterator[StoredVisualSource]:
    """Frame images live in a scratch folder removed after the stage call."""
    data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="visual-frames-", dir=data_dir) as folder:
        yield StoredVisualSource(factory, storage, Path(folder))


@dataclass
class StoredIndexSource:
    """P13 inputs: the P06/P09 handoff, P10 manifests, P11 captions and P12 summaries."""

    factory: sessionmaker
    storage: CaptionStorage

    def __call__(self, context: JobContext) -> IndexInputs:
        handoff = _handoff(self.factory, self.storage, context, IndexInputError)
        visual: dict[str, ChunkVisualEmbedding] = {}
        for document in committed_documents(
            self.factory, self.storage, context, StageName.VISUAL_EMBEDDINGS
        ):
            try:
                embeddings = parse_manifest(document)
            except (KeyError, TypeError, ValueError):
                raise IndexInputError("A visual embeddings manifest is invalid.") from None
            for item in embeddings:
                if item.reference.chunk_id in visual:
                    raise IndexInputError("A chunk has two visual embeddings.")
                visual[item.reference.chunk_id] = item
        for stage in (StageName.CAPTIONS, StageName.SUMMARIES):
            committed_checkpoint(self.factory, context, stage)
        with self.factory() as session:
            outputs = load_caption_outputs(session, context.index_revision_id)
            summaries = load_summaries(session, context.index_revision_id)

        chunk_ids = [chunk.chunk_id for chunk in handoff.chunks]
        covered = {output.chunk.chunk_id: output for output in outputs}
        if set(visual) != set(chunk_ids):
            raise IndexInputError("Visual embeddings do not cover exactly the final chunks.")
        if set(covered) != set(chunk_ids):
            raise IndexInputError("Caption outputs do not cover exactly the final chunks.")
        chunks = [
            ChunkSources(
                chunk,
                visual[chunk.chunk_id],
                covered[chunk.chunk_id].caption,
                handoff.tracks,
                handoff.events,
            )
            for chunk in handoff.chunks
        ]
        return IndexInputs(chunks, summaries)


@dataclass
class StoredSummarySource:
    """P12 consumes committed final chunks, tracks/events and exact P11 coverage."""

    factory: sessionmaker
    storage: CaptionStorage

    def __call__(self, context: JobContext) -> SummaryInputs:
        handoff = _handoff(self.factory, self.storage, context, SummaryInputError)
        committed_checkpoint(self.factory, context, StageName.CAPTIONS)
        with self.factory() as session:
            video = session.get(Video, context.video_id)
            if video is None or video.upload_state != "ready":
                raise SummaryInputError("The recording is unavailable for summaries.")
            timezone = video.recording_timezone
            outputs = load_caption_outputs(session, context.index_revision_id)
        covered = {output.chunk.chunk_id: output for output in outputs}
        if len(covered) != len(outputs) or set(covered) != {c.chunk_id for c in handoff.chunks}:
            raise SummaryInputError("Caption coverage differs from the final chunks.")
        for chunk, selection in zip(handoff.chunks, handoff.selections, strict=True):
            output = covered[chunk.chunk_id]
            if (
                output.job_id != context.job_id
                or output.config_revision != context.config_revision
                or output.chunk != chunk
                or output.selection != selection
            ):
                raise SummaryInputError("A caption output differs from the committed handoff.")
        return SummaryInputs(
            timezone=timezone,
            chunks=handoff.chunks,
            selections=handoff.selections,
            captions=[
                covered[c.chunk_id].caption for c in handoff.chunks if covered[c.chunk_id].caption
            ],
            events=handoff.events,
            tracks=handoff.tracks,
        )


def configured_summary_stage(factory: sessionmaker, storage: CaptionStorage, settings: Settings):
    """P12 HTTP client and writes are scoped to one admitted job's captured settings."""

    def run(context: JobContext, writer: BatchWriter) -> None:
        effective = writer.execution_settings(settings)
        # Online routing may allow different models. Processing must retain its
        # captured model identity across every retry and credential failover.
        routes = [
            r for r in routes_from(effective) if r.model_id == writer.settings.llm_model.model_id
        ]
        if not routes:
            raise SummaryInputError("No HTTP LLM route serves the model captured by this job.")
        policy = policy_for(effective)
        policy.routes = routes
        try:
            with HttpLLMClient(effective, policy=policy) as client:
                SummaryStage(
                    StoredSummarySource(factory, storage),
                    client,
                    FencedStorage(storage, writer),
                    factory,
                )(context, writer)
        finally:
            close = getattr(policy.cooldowns, "close", None)
            if close is not None:
                close()

    return run


def configured_visual_stage(factory: sessionmaker, storage: CaptionStorage, settings: Settings):
    """P10 run: SigLIP from the job's configuration, frames in a scratch folder."""

    def run(context: JobContext, writer: BatchWriter) -> None:
        from recallcam_shared.embeddings.siglip import SigLIPEncoder

        effective = writer.execution_settings(settings)
        encoder = SigLIPEncoder(
            writer.settings.visual_embedding_model, device=effective.embedding_device
        )
        with visual_source(factory, storage, effective.data_dir / "visual") as source:
            VisualEmbeddingStage(source, encoder, FencedStorage(storage, writer))(context, writer)

    return run


def configured_text_stage(factory: sessionmaker, storage: CaptionStorage, settings: Settings):
    """P13 run: E5 from the job's configuration, writing to the configured Qdrant."""

    def run(context: JobContext, writer: BatchWriter) -> None:
        from recallcam_shared.embeddings.e5 import E5Encoder

        effective = writer.execution_settings(settings)
        encoder = E5Encoder(writer.settings.text_embedding_model, device=effective.embedding_device)
        writer.register_index_targets()
        index = QdrantIndex.from_settings(effective)
        try:
            TextIndexStage(
                StoredIndexSource(factory, storage),
                encoder,
                FencedIndex(index, writer),
                FencedStorage(storage, writer),
            )(context, writer)
        finally:
            index.close()

    return run


@dataclass
class StoredRevisionSource:
    """P14 inputs: every committed output of the revision, read like P13 reads them."""

    factory: sessionmaker
    storage: CaptionStorage

    def __call__(self, context: JobContext) -> RevisionRecords:
        handoff = _handoff(self.factory, self.storage, context, IndexInputError)
        visual = []
        for document in committed_documents(
            self.factory, self.storage, context, StageName.VISUAL_EMBEDDINGS
        ):
            try:
                visual += parse_manifest(document)
            except (KeyError, TypeError, ValueError):
                raise IndexInputError("A visual embeddings manifest is invalid.") from None
        for stage in (StageName.CAPTIONS, StageName.SUMMARIES):
            committed_checkpoint(self.factory, context, stage)
        manifests = committed_documents(
            self.factory, self.storage, context, StageName.TEXT_EMBEDDINGS
        )
        with self.factory() as session:
            video = session.get(Video, context.video_id)
            if video is None:
                raise IndexInputError("The recording is unavailable for validation.")
            timezone = video.recording_timezone
            outputs = load_caption_outputs(session, context.index_revision_id)
            summaries = load_summaries(session, context.index_revision_id)
        return RevisionRecords(
            source=handoff.source,
            timezone=timezone,
            chunks=handoff.chunks,
            selections=handoff.selections,
            frames=handoff.frames,
            tracks=handoff.tracks,
            events=handoff.events,
            visual=visual,
            caption_outputs=outputs,
            summaries=summaries,
            index_manifests=manifests,
        )


def configured_finalize_stage(factory: sessionmaker, storage: CaptionStorage, settings: Settings):
    """P14 run: validate against the configured Qdrant; P15 publishes on success."""

    def run(context: JobContext, writer: BatchWriter):
        effective = writer.execution_settings(settings)
        index = QdrantIndex.from_settings(effective)
        try:
            return FinalizeStage(
                StoredRevisionSource(factory, storage), index, FencedStorage(storage, writer)
            )(context, writer)
        finally:
            index.close()

    return run
