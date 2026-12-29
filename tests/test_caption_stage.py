"""P11 stored P06/P09 handoff, mocked HTTP and fenced PostgreSQL checkpoints."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from botocore.exceptions import ClientError
from sqlalchemy import select
from test_indexing_worker import Queue, enqueue, expire

from recallcam_backend.query.tools.stores import PostgresCaptions
from recallcam_shared.contracts.common import StorageReference, TimeRange
from recallcam_shared.contracts.jobs import StageName
from recallcam_shared.contracts.perception import CameraConfiguration, Event, Track
from recallcam_shared.contracts.processing_config import ProcessingConfig
from recallcam_shared.database.captions import (
    load_caption_outputs,
    load_captions,
    save_caption_output,
)
from recallcam_shared.database.models import CaptionOutputRecord, IndexingJob, JobStage, Video
from recallcam_shared.database.perception import save_perception
from recallcam_shared.inference.vlm import HttpVLMClient, VLMError
from recallcam_shared.processing_profiles import SceneContext, capture_configuration
from recallcam_shared.recording_deletion import mark_for_deletion, purge_marked_recording
from recallcam_shared.settings import Settings
from recallcam_shared.storage.s3 import S3Storage, StorageUnavailable
from recallcam_worker.caption_sources import ManifestCaptionSource
from recallcam_worker.captioning import CaptionInputError, CaptionOutputError
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.claims import LostClaim, claim_next
from recallcam_worker.pipeline import STAGES
from recallcam_worker.stages.captions import CaptionStage

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"


class Objects:
    def __init__(self):
        self.data, self.reads = {}, []

    def upload(self, path, bucket, key, content_type):
        self.data[bucket, key] = Path(path).read_bytes()

    def download(self, bucket, key, path, max_bytes):
        self.reads.append(key)
        data = self.data[bucket, key]
        if len(data) > max_bytes:
            raise StorageUnavailable("Byte limit exceeded.")
        Path(path).write_bytes(data)

    def exists(self, bucket, key):
        return (bucket, key) in self.data

    def delete_prefix(self, bucket, prefix):
        self.data = {
            k: v for k, v in self.data.items() if k[0] != bucket or not k[1].startswith(prefix)
        }


def setup(database, scene=None):
    queue = Queue()
    job_id = enqueue(database, queue)
    config = json.loads((FIXTURES / "config.json").read_text())
    config["vlm_model"] = dict(
        model_id="gemini-3.5-flash-lite",
        model_version="test-artifact/1",
        prompt_version="caption.v3",
    )
    with database.begin() as session:
        # JSONB changes must be assigned to mark the snapshot dirty.
        row = session.get(IndexingJob, job_id)
        row.config_revision, row.config_snapshot = capture_configuration(
            Settings(
                _env_file=None,
                vlm_model_id=config["vlm_model"]["model_id"],
                llm_model_id=config["llm_model"]["model_id"],
            ),
            CameraConfiguration.model_validate(row.config_snapshot["camera_configuration"]),
            ProcessingConfig.model_validate(config),
            scene,
        )
    claim = claim_next(database, queue, "caption-test", enabled=True)
    ctx = claim.context
    store = DurableCheckpoints(database, claim, None)
    objects = Objects()
    prefix = f"videos/{ctx.video_id}/indexes/{ctx.index_revision_id}"

    def fixture(name):
        text = (FIXTURES / f"{name}.json").read_text()
        text = (
            text.replace("11111111-1111-4111-8111-111111111111", str(ctx.video_id))
            .replace("22222222-2222-4222-8222-222222222222", str(ctx.camera_id))
            .replace("33333333-3333-4333-8333-333333333333", str(ctx.index_revision_id))
        )
        return json.loads(text)

    source, chunks, frames = fixture("source"), fixture("chunks"), fixture("frames")
    source["source"] = ctx.source.model_dump(mode="json")
    with database.begin() as session:
        video = session.get(Video, ctx.video_id)
        video.recording_start = datetime.fromisoformat(source["recording_start"])
        video.recording_end = video.recording_start + timedelta(seconds=source["duration_seconds"])
        video.duration_seconds = source["duration_seconds"]
    for frame in frames:
        frame["storage"] = dict(
            bucket=ctx.source.bucket,
            key=f"{prefix}/frames/{frame['frame_id']}.jpg",
            content_type="image/jpeg",
        )
        objects.data[ctx.source.bucket, frame["storage"]["key"]] = b"\xff\xd8\xffsynthetic-jpeg"
    events = fixture("events")
    for event in events:
        event["configuration_id"] = str(ctx.camera_config_revision)
    tracks = fixture("tracks")
    for stage, body in (
        (
            StageName.PREPARE,
            dict(
                source=source,
                chunks=[dict(c, boundary_status="provisional") for c in chunks],
                frames=frames,
            ),
        ),
        (StageName.PERCEPTION, dict(chunks=chunks, selections=fixture("selections"))),
    ):
        doc = dict(producer_version="fixture/1", batch_index=0, batch_count=1, **body)
        ref = StorageReference(
            bucket=ctx.source.bucket,
            key=f"{prefix}/{stage.value}/000000.json",
            content_type="application/json",
        )
        objects.data[ref.bucket, ref.key] = json.dumps(doc).encode()
        writer = store.started(ctx, stage)
        writer.save(
            0,
            ref,
            processed=1,
            total=1,
            unit="records",
            persist=(
                (
                    lambda session: save_perception(
                        session,
                        [Track.model_validate(t) for t in tracks],
                        [Event.model_validate(e) for e in events],
                    )
                )
                if stage == StageName.PERCEPTION
                else None
            ),
        )
        store.completed(ctx, stage, None)
    return claim, store, objects, queue


def model(response=None):
    calls = []
    settings = Settings(
        _env_file=None,
        vlm_model_id="gemini-3.5-flash-lite",
        vlm_api_style="lmstudio-native",
        vlm_base_url="http://model.test:1234",
        vlm_max_retries=0,
    )

    def handle(request):
        calls.append(json.loads(request.content))
        if response:
            return response(request)
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "message",
                        "content": json.dumps(
                            dict(text="A person carries a red backpack.", supporting_event_ids=[])
                        ),
                    }
                ]
            },
        )

    return HttpVLMClient(settings, transport=httpx.MockTransport(handle)), settings, calls


def stage(database, objects, client, settings):
    return CaptionStage(
        ManifestCaptionSource(database, objects), objects, database, client, settings
    )


def test_a_moment_is_read_with_its_captions_and_its_static_chunks(database):
    claim, store, objects, _ = setup(database)
    client, settings, _ = model()
    with client:
        stage(database, objects, client, settings)(
            claim.context, store.started(claim.context, StageName.CAPTIONS)
        )
    revision = claim.context.index_revision_id
    with database() as session:
        active, static = (o.chunk for o in load_caption_outputs(session, revision))
    captions = PostgresCaptions(database)
    found = captions.during(
        revision,
        TimeRange(
            t_start=active.t_start,
            t_end=static.t_end,
            t_start_abs=active.t_start_abs,
            t_end_abs=static.t_end_abs,
        ),
    )
    assert [(c.chunk_id, c.text) for c in found] == [
        (active.chunk_id, "A person carries a red backpack."),
        (static.chunk_id, None),
    ]
    assert found[0].span.t_end_abs == active.t_end_abs
    assert captions.during(claim.context.video_id, found[0].span) == []  # another revision


def test_active_and_static_coverage_round_trip_and_deletion(database):
    claim, store, objects, _ = setup(database)
    client, settings, calls = model()
    with client:
        stage(database, objects, client, settings)(
            claim.context, store.started(claim.context, StageName.CAPTIONS)
        )
    store.completed(claim.context, StageName.CAPTIONS, None)
    with database() as session:
        outputs = load_caption_outputs(session, claim.context.index_revision_id)
        assert len(outputs) == 2 and outputs[0].caption and outputs[1].caption is None
        assert outputs[1].selection.caption_skip_reason
        assert len(load_captions(session, claim.context.index_revision_id)) == 1
        for item in outputs:
            save_caption_output(session, item)
        session.commit()
        assert len(session.scalars(select(CaptionOutputRecord)).all()) == 2
    assert len(calls) == 1 and len(calls[0]["input"]) == 3
    assert all(s.run is None for s in STAGES)
    with database.begin() as session:
        video = session.get(Video, claim.context.video_id)
        mark_for_deletion(session, video, actor_id=None)
    with database.begin() as session:
        assert purge_marked_recording(session, objects, claim.context.video_id, actor_id=None)
    with database() as session:
        assert load_caption_outputs(session, claim.context.index_revision_id) == []
    assert not objects.data


@pytest.mark.parametrize("scene", [None, SceneContext(version=7, description="Left doorway")])
def test_interruption_after_http_before_checkpoint_reuses_durable_cache(database, scene):
    claim, store, objects, _ = setup(database, scene)
    assert claim.scene_reference == scene
    client, settings, calls = model()
    writer = store.started(claim.context, StageName.CAPTIONS)
    original_save = writer.save
    writer.save = Mock(side_effect=RuntimeError("interrupted before commit"))
    with client, pytest.raises(RuntimeError):
        stage(database, objects, client, settings)(claim.context, writer)
    with database() as session:
        assert load_caption_outputs(session, claim.context.index_revision_id) == []
    writer.save = original_save
    client, settings, retried = model()
    with client:
        stage(database, objects, client, settings)(claim.context, writer)
    assert len(calls) == 1 and retried == []
    if scene:
        assert claim.settings.vlm_model.prompt_version == "caption.v4"
        assert scene.description in json.dumps(calls[0]["input"])


def test_resume_skips_committed_chunks_and_checks_plan(database):
    claim, store, objects, _ = setup(database)
    client, settings, calls = model()
    writer = store.started(claim.context, StageName.CAPTIONS)
    original_save = writer.save

    def interrupted(*a, **kw):
        original_save(*a, **kw)
        raise RuntimeError("committed first chunk")

    writer.save = interrupted
    with client, pytest.raises(RuntimeError):
        stage(database, objects, client, settings)(claim.context, writer)
    writer.save = original_save
    client, settings, retried = model()
    with client:
        stage(database, objects, client, settings)(claim.context, writer)
    assert len(calls) == 1 and not retried
    assert writer.checkpoint.batch_index == 1


@pytest.mark.parametrize(
    "change",
    [
        "pending",
        "wrong_revision",
        "missing_frame",
        "provisional",
        "missing_selection",
        "private_prefix",
        "timeline",
        "source_clock",
        "unsupported_reply",
        "unavailable",
    ],
)
def test_invalid_handoff_or_provider_never_commits(database, change):
    claim, store, objects, _ = setup(database)
    ctx = claim.context
    if change == "pending":
        with database.begin() as session:
            session.get(JobStage, (ctx.job_id, StageName.PERCEPTION)).status = "pending"
    for key, value in list(objects.data.items()):
        if not key[1].endswith(".json"):
            continue
        body = json.loads(value)
        if "/perception/" in key[1]:
            if change == "wrong_revision":
                body["chunks"][0]["index_revision_id"] = str(uuid4())
            if change == "provisional":
                body["chunks"][0]["boundary_status"] = "provisional"
            if change == "missing_selection":
                body["selections"].pop()
        if "/prepare/" in key[1]:
            if change == "missing_frame":
                body["frames"].pop(0)
            if change == "private_prefix":
                body["frames"][0]["storage"]["key"] = "other/recording.jpg"
            if change == "timeline":
                body["frames"][0]["t_abs"] = "2020-01-01T00:00:00Z"
            if change == "source_clock":
                body["source"]["recording_start"] = "2020-01-01T00:00:00Z"
        objects.data[key] = json.dumps(body).encode()
    response = None
    if change == "unsupported_reply":

        def response(_):
            return httpx.Response(
                200,
                json={
                    "output": [
                        {
                            "type": "message",
                            "content": '{"text":"A person entered.","supporting_event_ids":[]}',
                        }
                    ]
                },
            )

    if change == "unavailable":

        def response(_):
            return httpx.Response(503)

    client, settings, calls = model(response)
    with client, pytest.raises((CaptionInputError, CaptionOutputError, VLMError)):
        stage(database, objects, client, settings)(ctx, store.started(ctx, StageName.CAPTIONS))
    if change not in ("unavailable", "unsupported_reply"):
        assert not calls
    with database() as session:
        assert load_caption_outputs(session, ctx.index_revision_id) == []
        assert session.get(JobStage, (ctx.job_id, "captions")).checkpoint is None


def test_expired_attempt_cannot_commit_cached_output(database):
    claim, store, objects, _ = setup(database)
    writer = store.started(claim.context, StageName.CAPTIONS)
    client, settings, calls = model(
        lambda _: (
            expire(database)
            or httpx.Response(
                200,
                json={
                    "output": [
                        {
                            "type": "message",
                            "content": '{"text":"A person stands.","supporting_event_ids":[]}',
                        }
                    ]
                },
            )
        )
    )
    with client, pytest.raises(LostClaim):
        stage(database, objects, client, settings)(claim.context, writer)
    assert len(calls) == 1
    with database() as session:
        assert load_caption_outputs(session, claim.context.index_revision_id) == []


@pytest.mark.parametrize(
    "code,missing", [("404", True), ("NoSuchKey", True), ("AccessDenied", False), ("500", False)]
)
def test_storage_cache_miss_is_not_an_outage(code, missing):
    storage = object.__new__(S3Storage)
    storage.client = Mock()
    storage.client.head_object.side_effect = ClientError({"Error": {"Code": code}}, "HeadObject")
    if missing:
        assert not storage.exists("bucket", "key")
    else:
        with pytest.raises(StorageUnavailable):
            storage.exists("bucket", "key")


def test_changed_plan_after_checkpoint_is_rejected(database):
    claim, store, objects, _ = setup(database)
    writer = store.started(claim.context, StageName.CAPTIONS)
    client, settings, _ = model()
    with client:
        stage(database, objects, client, settings)(claim.context, writer)
    for key, value in list(objects.data.items()):
        if "/prepare/" in key[1] and key[1].endswith(".json"):
            document = json.loads(value)
            document["frames"][0]["width"] += 1
            objects.data[key] = json.dumps(document).encode()
    client, settings, calls = model()
    with client, pytest.raises(CaptionInputError, match="source plan"):
        stage(database, objects, client, settings)(claim.context, writer)
    assert not calls


def test_conflicting_database_replay_does_not_replace_caption(database):
    claim, store, objects, _ = setup(database)
    client, settings, _ = model()
    with client:
        stage(database, objects, client, settings)(
            claim.context, store.started(claim.context, StageName.CAPTIONS)
        )
    with database.begin() as session:
        output = load_caption_outputs(session, claim.context.index_revision_id)[0]
        changed = output.model_copy(
            update={"caption": output.caption.model_copy(update={"text": "A different statement."})}
        )
        with pytest.raises(ValueError, match="Conflicting"):
            save_caption_output(session, changed)
        assert load_caption_outputs(session, claim.context.index_revision_id)[0] == output


def test_corrupt_cached_result_never_triggers_a_second_http_call(database):
    claim, store, objects, _ = setup(database)
    writer = store.started(claim.context, StageName.CAPTIONS)
    writer.save = Mock(side_effect=RuntimeError("interrupted"))
    client, settings, _ = model()
    with client, pytest.raises(RuntimeError):
        stage(database, objects, client, settings)(claim.context, writer)
    for key in objects.data:
        if "/captions/cache/" in key[1]:
            objects.data[key] = b'{"broken":true}'
    client, settings, calls = model()
    with client, pytest.raises(ValueError):
        stage(database, objects, client, settings)(claim.context, writer)
    assert not calls


def test_real_prepare_and_perception_manifests_feed_http_captioning(database, tmp_path):
    from sqlalchemy import delete
    from test_perception_stage import START, RedFigureDetector, make_clip, needs_ffmpeg

    from recallcam_shared.database.models import EventRecord, TrackRecord
    from recallcam_worker.stages.perception import PerceptionStage
    from recallcam_worker.stages.prepare import PrepareStage, StoredRecording

    if needs_ffmpeg.args[0]:
        pytest.skip("FFmpeg/FFprobe not installed")
    claim, store, objects, _ = setup(database)
    clip = make_clip(tmp_path / "test.mp4")
    ctx = claim.context
    objects.data[ctx.source.bucket, ctx.source.key] = clip.read_bytes()
    with database.begin() as session:
        video = session.get(Video, ctx.video_id)
        video.recording_start, video.recording_end = START, START + timedelta(seconds=8)
        for table in (EventRecord, TrackRecord):
            session.execute(delete(table).where(table.index_revision_id == ctx.index_revision_id))
        for name in (StageName.PREPARE, StageName.PERCEPTION):
            row = session.get(JobStage, (ctx.job_id, name))
            row.status, row.checkpoint = "pending", None
            row.processed_units, row.total_units = 0, None
    settings = Settings(_env_file=None, data_dir=tmp_path / "scratch")

    def recording(_):
        return StoredRecording(START, clip.stat().st_size)

    for name, producer in (
        (StageName.PREPARE, PrepareStage(objects, recording, settings)),
        (StageName.PERCEPTION, PerceptionStage(objects, recording, settings, RedFigureDetector())),
    ):
        producer(ctx, store.started(ctx, name))
        store.completed(ctx, name, None)
    client, settings, calls = model()
    with client:
        stage(database, objects, client, settings)(ctx, store.started(ctx, StageName.CAPTIONS))
    with database() as session:
        outputs = load_caption_outputs(session, ctx.index_revision_id)
    assert len(outputs) == 1 and outputs[0].caption
    assert outputs[0].chunk.t_end == 8
    assert len(calls) == 1
