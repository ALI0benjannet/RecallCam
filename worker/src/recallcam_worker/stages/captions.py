"""P11 sequential caption batches, registered by the production processing runtime."""

import hashlib
import json
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from recallcam_shared.caption_outputs import CaptionOutput
from recallcam_shared.contracts.common import StorageReference
from recallcam_shared.contracts.jobs import JobContext, StageName
from recallcam_shared.database.captions import load_caption_outputs, save_caption_output
from recallcam_shared.inference.vlm import HttpVLMClient, VLMImage
from recallcam_shared.processing_profiles import SCENE_PROMPTS
from recallcam_shared.settings import Settings
from recallcam_worker.caption_sources import (
    CaptionSources,
    CaptionStorage,
    ManifestCaptionSource,
    read_document,
)
from recallcam_worker.captioning import (
    Captioner,
    CaptionFrame,
    CaptionInputError,
    CaptionInputs,
    VisionClient,
    system_prompt,
    validate_text,
)
from recallcam_worker.fenced_index import FencedStorage
from recallcam_worker.pipeline import BatchWriter


def digest(document: dict) -> str:
    return hashlib.sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()


def configured_caption_stage(factory: sessionmaker, storage: CaptionStorage, settings: Settings):
    """Reuse one HTTP client for the video, closing it on every exit path."""

    def run(context: JobContext, writer: BatchWriter) -> None:
        effective = writer.execution_settings(settings)
        with HttpVLMClient(effective) as client:
            CaptionStage(
                ManifestCaptionSource(factory, storage),
                FencedStorage(storage, writer),
                factory,
                client,
                effective,
            )(context, writer)

    return run


@dataclass
class CaptionStage:
    sources: Callable[[JobContext], CaptionSources]
    storage: CaptionStorage
    factory: sessionmaker
    client: VisionClient
    settings: Settings

    def __call__(self, context: JobContext, writer: BatchWriter) -> None:
        config = writer.settings
        if config.config_revision != context.config_revision:
            raise CaptionInputError("Caption settings do not match the job revision.")
        sources = self.sources(context)
        if (
            sources.source.video_id,
            sources.source.camera_id,
            sources.source.index_revision_id,
        ) != (context.video_id, context.camera_id, context.index_revision_id):
            raise CaptionInputError("Caption sources belong to another recording or revision.")
        captioner = Captioner(self.client, config.vlm_model)
        plan_key = digest(
            {
                "context": context.model_dump(mode="json"),
                "config": config.model_dump(mode="json"),
                "prompt": system_prompt(config.vlm_model.prompt_version),
                "source": sources.source.model_dump(mode="json"),
                "chunks": [c.model_dump(mode="json") for c in sources.chunks],
                "selections": [s.model_dump(mode="json") for s in sources.selections],
                "frames": [f.model_dump(mode="json") for _, f in sorted(sources.frames.items())],
                "tracks": [t.model_dump(mode="json") for t in sources.tracks],
                "events": [e.model_dump(mode="json") for e in sources.events],
            }
        )
        count = len(sources.chunks)
        if not count or len(sources.selections) != count:
            raise CaptionInputError("Captioning requires complete chunk coverage.")
        done = writer.checkpoint.batch_index + 1 if writer.checkpoint else 0
        with self.factory() as session:
            outputs = load_caption_outputs(session, context.index_revision_id)
        if (
            done > count
            or len(outputs) != done
            or any(
                o.job_id != context.job_id
                or o.plan_key != plan_key
                or o.batch_index != index
                or o.chunk != sources.chunks[index]
                or o.selection != sources.selections[index]
                for index, o in enumerate(outputs)
            )
        ):
            raise CaptionInputError("Saved captions do not match the checkpoint or source plan.")
        prefix = f"videos/{context.video_id}/indexes/{context.index_revision_id}/captions/"
        if writer.checkpoint:
            cp = writer.checkpoint
            expected_key = (
                f"{prefix}batches/{done - 1:06d}-{digest(outputs[-1].model_dump(mode='json'))}.json"
            )
            if (
                (cp.job_id, cp.index_revision_id, cp.config_revision, cp.stage)
                != (
                    context.job_id,
                    context.index_revision_id,
                    context.config_revision,
                    StageName.CAPTIONS,
                )
                or cp.output_manifest.bucket != context.source.bucket
                or cp.output_manifest.key != expected_key
                or read_document(self.storage, cp.output_manifest)
                != outputs[-1].model_dump(mode="json")
            ):
                raise CaptionInputError("Caption checkpoint manifest is inconsistent.")
        for index in range(done, count):
            inputs = self._inputs(context, sources, index)
            if config.vlm_model.prompt_version in SCENE_PROMPTS:
                inputs = replace(inputs, scene_reference=writer.scene_reference)
            input_key = captioner.cache_key(inputs)
            cache_ref = StorageReference(
                bucket=context.source.bucket,
                key=f"{prefix}cache/{input_key}.json",
                content_type="application/json",
            )
            expected = dict(
                job_id=context.job_id,
                config_revision=context.config_revision,
                plan_key=plan_key,
                input_key=input_key,
                batch_index=index,
                batch_count=count,
                model=config.vlm_model,
                chunk=inputs.chunk,
                selection=inputs.selection,
            )
            if self.storage.exists(cache_ref.bucket, cache_ref.key):
                cached = CaptionOutput.model_validate(read_document(self.storage, cache_ref))
                if cached != CaptionOutput(**expected, caption=cached.caption):
                    raise CaptionInputError("Cached caption does not match the effective inputs.")
                output = cached
            else:
                output = CaptionOutput(**expected, caption=captioner.caption(inputs))
                self._write(cache_ref, output)
            if output.caption:
                validate_text(
                    output.caption.text,
                    {str(e) for e in output.caption.supporting_event_ids},
                    inputs.events,
                )
            reference = StorageReference(
                bucket=context.source.bucket,
                key=f"{prefix}batches/{index:06d}-{digest(output.model_dump(mode='json'))}.json",
                content_type="application/json",
            )
            self._write(reference, output)
            writer.save(
                index,
                reference,
                processed=index + 1,
                total=count,
                unit="chunks",
                persist=lambda session, item=output: save_caption_output(session, item),
            )

    def _inputs(self, context: JobContext, sources: CaptionSources, index: int) -> CaptionInputs:
        chunk, selection = sources.chunks[index], sources.selections[index]
        if not selection.vlm_frame_ids:
            return CaptionInputs(chunk, selection, [])
        if len(selection.vlm_frame_ids) > self.settings.vlm_max_frames:
            raise CaptionInputError("Selected VLM frames exceed the configured request limit.")
        frames = []
        with tempfile.TemporaryDirectory(prefix="caption-images-") as folder:
            for frame_id in selection.vlm_frame_ids:
                frame = sources.frames[frame_id]
                ref = frame.storage
                expected = (
                    f"videos/{context.video_id}/indexes/{context.index_revision_id}/"
                    f"frames/{frame_id}.jpg"
                )
                if (
                    ref is None
                    or ref.bucket != context.source.bucket
                    or ref.key != expected
                    or ref.content_type != "image/jpeg"
                ):
                    raise CaptionInputError(
                        "Selected frame is outside the private P06 frame prefix."
                    )
                path = Path(folder) / "frame.jpg"
                self.storage.download(ref.bucket, ref.key, path, self.settings.vlm_max_image_bytes)
                if path.stat().st_size > self.settings.vlm_max_image_bytes:
                    raise CaptionInputError("Selected caption frame exceeds the byte limit.")
                data = path.read_bytes()
                if not data.startswith(b"\xff\xd8\xff"):
                    raise CaptionInputError("Selected caption frame is not a JPEG.")
                frames.append(CaptionFrame(frame, VLMImage(data)))
        events = [e for e in sources.events if e.event_id in selection.event_ids]
        if any(e.configuration_id != context.camera_config_revision for e in events):
            raise CaptionInputError("Caption event uses another camera configuration.")
        tracks = [t for t in sources.tracks if t.t_start < chunk.t_end and t.t_end > chunk.t_start]
        return CaptionInputs(chunk, selection, frames, tracks, events)

    def _write(self, reference: StorageReference, output: CaptionOutput) -> None:
        with tempfile.TemporaryDirectory(prefix="caption-output-") as folder:
            path = Path(folder) / "output.json"
            path.write_text(
                json.dumps(output.model_dump(mode="json"), sort_keys=True), encoding="utf-8"
            )
            self.storage.upload(path, reference.bucket, reference.key, "application/json")
