"""P14 finalize stage: validate the revision and hand the result to P15 publication.

`DurableCheckpoints.completed` publishes only a valid result for this video and revision,
after every other stage succeeded. An invalid result therefore fails the stage; its
reasons stay in the stored validation manifest, never in the job's public error.
Registered by the production runtime with the P15 publisher bound to the active claim.
"""

import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.indexing import IndexValidationResult
from recallcam_shared.contracts.jobs import JobContext
from recallcam_worker.pipeline import BatchWriter
from recallcam_worker.revision_validation import IndexReader, RevisionRecords, validate_revision


class ObjectStorage(Protocol):
    def upload(self, path: Path, bucket: str, key: str, content_type: str) -> None: ...


@dataclass
class FinalizeStage:
    records: Callable[[JobContext], RevisionRecords]
    index: IndexReader
    storage: ObjectStorage

    def __call__(self, context: JobContext, writer: BatchWriter) -> IndexValidationResult:
        records = self.records(context)
        if (records.source.video_id, records.source.index_revision_id) != (
            context.video_id,
            context.index_revision_id,
        ):
            raise ValueError("Validation records belong to another recording or revision.")
        # Always re-check live state: a resumed job must not publish an earlier verdict.
        result = validate_revision(records, writer.settings, self.index)
        manifest = self._manifest(context, result)
        if writer.checkpoint is None:
            writer.save(0, manifest, processed=1, total=1, unit="records")
        return result

    def _manifest(self, context: JobContext, result: IndexValidationResult) -> StorageReference:
        # Under videos/{id}/, so recording deletion already removes it.
        reference = StorageReference(
            bucket=context.source.bucket,
            key=f"videos/{context.video_id}/indexes/{context.index_revision_id}/finalize/000000.json",
            content_type="application/json",
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "validation.json"
            path.write_text(result.model_dump_json(), encoding="utf-8")
            self.storage.upload(path, reference.bucket, reference.key, reference.content_type)
        return reference
