"""P12 stage: one checkpointed batch per summary, through the HTTP LLM service.

Production registration and stored inputs live in `processing_runtime` / `index_sources`.
"""

import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.enums import SummaryLevel
from recallcam_shared.contracts.jobs import JobContext, StageName
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.database.summaries import load_summaries, save_summary
from recallcam_shared.storage.s3 import S3Storage
from recallcam_worker.caption_sources import read_document
from recallcam_worker.pipeline import BatchWriter
from recallcam_worker.summarization import (
    LEVELS,
    Summarizer,
    SummaryInputError,
    SummaryInputs,
    TextLLM,
    plan_windows,
)


@dataclass
class SummaryStage:
    sources: Callable[[JobContext], SummaryInputs]
    llm: TextLLM
    storage: S3Storage
    factory: sessionmaker
    levels: Sequence[SummaryLevel] = LEVELS

    def __call__(self, context: JobContext, writer: BatchWriter) -> None:
        inputs = self.sources(context)
        windows = plan_windows(inputs, self.levels)
        chunk = inputs.chunks[0]
        if (chunk.video_id, chunk.camera_id, chunk.index_revision_id) != (
            context.video_id,
            context.camera_id,
            context.index_revision_id,
        ):
            raise SummaryInputError("Sources belong to another recording or revision.")
        summarizer = Summarizer(self.llm, writer.settings.llm_model, inputs.tracks)

        done = writer.checkpoint.batch_index + 1 if writer.checkpoint else 0
        with self.factory() as session:
            written = {s.summary_id: s for s in load_summaries(session, context.index_revision_id)}
        if done > len(windows) or {w.summary_id for w in windows[:done]} != written.keys():
            raise SummaryInputError("Saved summaries do not match the checkpoint.")
        if writer.checkpoint:
            cp = writer.checkpoint
            expected = self._reference(context, done - 1)
            if (
                (cp.job_id, cp.index_revision_id, cp.config_revision, cp.stage)
                != (
                    context.job_id,
                    context.index_revision_id,
                    context.config_revision,
                    StageName.SUMMARIES,
                )
                or cp.output_manifest != expected
                or read_document(self.storage, expected)
                != written[windows[done - 1].summary_id].model_dump(mode="json")
            ):
                raise SummaryInputError("Saved summary manifest differs from the checkpoint.")

        for index in range(done, len(windows)):
            summary = summarizer.summarize(windows[index], written)
            writer.save(
                index,
                self._manifest(context, index, summary),
                processed=index + 1,
                total=len(windows),
                unit="summaries",
                persist=lambda session, item=summary: save_summary(session, item),
            )
            written[summary.summary_id] = summary

    def _reference(self, context: JobContext, index: int) -> StorageReference:
        return StorageReference(
            bucket=context.source.bucket,
            key=(
                f"videos/{context.video_id}/indexes/{context.index_revision_id}"
                f"/summaries/{index:06d}.json"
            ),
            content_type="application/json",
        )

    def _manifest(self, context: JobContext, index: int, summary: Summary) -> StorageReference:
        reference = self._reference(context, index)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "summary.json"
            path.write_text(summary.model_dump_json(), encoding="utf-8")
            self.storage.upload(path, reference.bucket, reference.key, reference.content_type)
        return reference
