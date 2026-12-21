"""P12 checks with synthetic records and a scripted LLM. No model writes these summaries."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from test_indexing_worker import Queue, enqueue

from recallcam_shared.contracts.captions import Caption
from recallcam_shared.contracts.enums import SummaryLevel
from recallcam_shared.contracts.jobs import JobContext, StageName
from recallcam_shared.contracts.perception import CameraConfiguration, Event, Track
from recallcam_shared.contracts.preparation import Chunk
from recallcam_shared.contracts.processing_config import ModelSettings, ProcessingConfig
from recallcam_shared.contracts.selection import FrameSelection
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.database.models import IndexingJob, JobStage, SummaryRecord, Video
from recallcam_shared.database.summaries import load_summaries
from recallcam_shared.inference.llm import LLMError, LLMErrorCode, LLMReply
from recallcam_shared.processing_profiles import capture_configuration
from recallcam_shared.settings import Settings
from recallcam_worker.checkpoints import DurableCheckpoints
from recallcam_worker.claims import claim_next
from recallcam_worker.indexing_outbox import reconcile_indexing
from recallcam_worker.stages.summaries import SummaryStage
from recallcam_worker.summarization import (
    LIST_MODEL,
    MAX_SUMMARY_CHARS,
    PROMPT_VERSION,
    STATIC_MODEL,
    Summarizer,
    SummaryInputError,
    SummaryInputs,
    clock_windows,
    plan_windows,
    unsupported,
)

FIXTURES = Path(__file__).parent / "contracts" / "fixtures"
TUNIS = ZoneInfo("Africa/Tunis")
SETTINGS = ModelSettings(model_id="fake-llm", model_version="1", prompt_version=PROMPT_VERSION)
TEN, HOUR, DAY = SummaryLevel.TEN_MINUTES, SummaryLevel.HOUR, SummaryLevel.DAY


class Recording:
    """Builds consistent synthetic records: 10 s chunks every `step` seconds."""

    def __init__(self, start, seconds, step=10, static=(), video=None, camera=None, revision=None):
        self.start, self.step = start, step
        self.ids = dict(
            producer_version="test/1.0",
            video_id=video or uuid4(),
            camera_id=camera or uuid4(),
            index_revision_id=revision or uuid4(),
        )
        self.chunks, self.selections, self.captions = [], [], []
        for index in range(seconds // step):
            at = index * step
            chunk = f"{self.ids['video_id']}-{index:06d}"
            span = self.span(at, at + 10)
            self.chunks.append(
                Chunk(
                    **self.ids, **span, chunk_id=chunk, chunk_index=index, boundary_status="final"
                )
            )
            quiet = static == "all" or index in static
            self.selections.append(
                FrameSelection(
                    **self.ids,
                    chunk_id=chunk,
                    activity_status="static" if quiet else "active",
                    visual_frame_ids=[uuid4()],
                    vlm_frame_ids=[] if quiet else [uuid4()],
                    caption_skip_reason="unchanged_scene" if quiet else None,
                )
            )
            if not quiet:
                self.captions.append(
                    Caption(
                        **self.ids,
                        **span,
                        caption_id=uuid4(),
                        chunk_id=chunk,
                        text=f"Scene {index}.",
                        source_frame_ids=[uuid4()],
                        model="fixture",
                        model_version="1",
                        prompt_version="1",
                    )
                )

    def span(self, start, end):
        return dict(
            t_start=start,
            t_end=end,
            t_start_abs=self.start + timedelta(seconds=start),
            t_end_abs=self.start + timedelta(seconds=end),
        )

    def event(self, t, kind="ENTRY", chunks=None):
        chunks = chunks or [int(t // self.step)]
        return Event(
            **self.ids,
            event_id=uuid4(),
            event_type=kind,
            track_id=1,
            t=t,
            t_abs=self.start + timedelta(seconds=t),
            confidence=0.9,
            chunk_ids=[self.chunks[c].chunk_id for c in chunks],
            configuration_id=uuid4(),
            line_id=uuid4(),
        )

    def inputs(self, **changes):
        data = dict(
            timezone="Africa/Tunis",
            chunks=self.chunks,
            selections=self.selections,
            captions=self.captions,
        )
        return SummaryInputs(**(data | changes))


class FakeLLM:
    model = "fake-llm"

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def chat(self, messages):
        self.seen.append(list(messages))
        reply = self.replies.pop(0) if self.replies else "Activity was recorded."
        if isinstance(reply, Exception):
            raise reply
        return LLMReply(reply, "fake-llm")


def local(hour, minute=0, second=0, day=17):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=TUNIS)


def write(windows, llm, **options):
    summarizer = Summarizer(llm, SETTINGS, **options)
    written = {}
    for window in windows:
        summary = summarizer.summarize(window, written)
        assert Summary.model_validate_json(summary.model_dump_json()) == summary
        written[summary.summary_id] = summary
    return list(written.values())


def sent(llm, index=0):
    return json.loads(llm.seen[index][1].content)


# --- periods ---------------------------------------------------------------


def test_periods_follow_the_camera_clock():
    windows = plan_windows(Recording(local(13, 55), 4200).inputs())
    ten = [w for w in windows if w.level == TEN]
    assert [w.span.t_start_abs.strftime("%H:%M") for w in ten] == [
        "13:55",
        *[f"14:{m}0" for m in range(6)],
        "15:00",
    ]
    assert ten[0].span.t_start == 0 and ten[1].span.t_start == 300
    hours = [w for w in windows if w.level == HOUR]
    assert [(w.span.t_start_abs.hour, len(w.children)) for w in hours] == [
        (13, 1),
        (14, 6),
        (15, 1),
    ]
    assert [w.level for w in windows][-1] == DAY and len(windows[-1].children) == 3


def test_midnight_splits_days_and_half_hour_zones_align():
    windows = plan_windows(Recording(local(23, 50), 1200).inputs())
    assert [w.span.t_start_abs.day for w in windows if w.level == DAY] == [17, 18]
    kolkata = ZoneInfo("Asia/Kolkata")
    start = datetime(2026, 12, 17, 9, 45, tzinfo=kolkata)
    low, high = next(clock_windows(start, start + timedelta(minutes=5), HOUR, kolkata))
    assert (low.astimezone(kolkata).hour, low.astimezone(kolkata).minute) == (9, 0)
    assert high - low == timedelta(hours=1)


def test_dst_day_has_its_real_length():
    paris = ZoneInfo("Europe/Paris")
    start = datetime(2026, 10, 25, 1, tzinfo=paris)
    windows = list(clock_windows(start, start.replace(hour=23), DAY, paris))
    assert len(windows) == 1
    low, high = windows[0]
    assert high.timestamp() - low.timestamp() == 25 * 3600


def test_overlapping_chunks_and_events_are_told_once():
    recording = Recording(local(14, 5), 600, step=8)
    event = recording.event(299, chunks=[36, 37])  # 14:09:59, in two overlapping chunks
    windows = [w for w in plan_windows(recording.inputs(events=[event])) if w.level == TEN]
    captions = [c.caption_id for w in windows for c in w.captions]
    assert len(captions) == len(set(captions)) == len(recording.captions)
    assert [len(w.events) for w in windows] == [1, 0]
    hour = plan_windows(recording.inputs(events=[event]))[2]
    assert hour.level == HOUR and [e.event_id for e in hour.events] == [event.event_id]


def test_plan_is_stable():
    recording = Recording(local(14), 1300)
    first = [w.summary_id for w in plan_windows(recording.inputs())]
    assert first == [w.summary_id for w in plan_windows(recording.inputs())]
    assert len(set(first)) == len(first)


def test_missing_caption_is_an_error():
    recording = Recording(local(14), 60)
    with pytest.raises(SummaryInputError, match="neither a caption"):
        plan_windows(recording.inputs(captions=recording.captions[1:]))
    with pytest.raises(SummaryInputError, match="one recording"):
        plan_windows(recording.inputs(captions=Recording(local(14), 60).captions))
    with pytest.raises(SummaryInputError, match="final chunks"):
        plan_windows(recording.inputs(chunks=[]))


# --- text ------------------------------------------------------------------


def test_static_period_uses_no_model_and_claims_no_absence():
    llm = FakeLLM()
    summaries = write(plan_windows(Recording(local(14), 1200, static="all").inputs()), llm)
    assert llm.seen == [] and {s.model for s in summaries} == {STATIC_MODEL}
    assert len(summaries[0].static_selections) == 60
    assert "not proof that nothing happened" in summaries[0].text
    assert [s.level for s in summaries] == [TEN, TEN, HOUR, DAY]


def test_prompt_carries_counts_subjects_and_unchanged_segments():
    recording = Recording(local(14), 60, static=(4, 5))
    track = Track.model_validate(
        recording.ids
        | recording.span(0, 20)
        | {
            "track_id": 1,
            "class": "person",
            "confidence": 0.9,
            "attributes": {
                "upper_colour": "black",
                "upper_colour_confidence": 0.9,
                "carried": [
                    {"track_id": 2, "class": "backpack", "colour": "red", "confidence": 0.8}
                ],
            },
        }
    )
    llm = FakeLLM("One entry at 14:00:03.")
    events = [recording.event(3)]
    ten, hour, day = write(plan_windows(recording.inputs(events=events)), llm, tracks=[track])
    facts = sent(llm)
    assert facts["event_counts"] == {"ENTRY": 1} and facts["segments_unchanged"] == 2
    entry = next(e for e in facts["timeline"] if "event" in e)
    assert entry == {
        "time": "14:00:03",
        "event": "ENTRY",
        "subject": "person, black top, carrying a red backpack",
    }
    assert ten.model == "fake-llm" and ten.prompt_version == PROMPT_VERSION
    assert ten.event_ids == [events[0].event_id] and len(ten.child_chunk_ids) == 6
    # A single-part hour or day repeats its part without another model call.
    assert len(llm.seen) == 1 and hour.text == day.text == ten.text
    assert hour.child_summary_ids == [ten.summary_id]


def test_parent_is_written_from_its_children():
    llm = FakeLLM("First at 14:00:00.", "Then at 14:10:00.", "From 14:00:00 to 14:10:00.")
    summaries = write(plan_windows(Recording(local(14), 1200).inputs(), (TEN, HOUR)), llm)
    assert [e["summary"] for e in sent(llm, 2)["timeline"]] == [s.text for s in summaries[:2]]
    assert summaries[2].child_summary_ids == [s.summary_id for s in summaries[:2]]
    assert len(summaries[2].child_chunk_ids) == 120


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("A person entered at 14:03:10.", True),
        ("Activity began around 14:03.", True),
        ("There were 2 entries.", True),
        ("A person entered at 14:03:11.", False),
        ("A person entered at 15:03.", False),
        ("There were 7 entries.", False),
        ("", False),
        ("x" * (MAX_SUMMARY_CHARS + 1), False),
    ],
)
def test_unsupported_values_are_detected(text, ok):
    source = '{"event_counts": {"ENTRY": 2}, "timeline": [{"time": "14:03:10"}]}'
    assert (unsupported(text, source) is None) == ok


def test_invented_time_gets_one_correction_then_a_plain_list():
    windows = plan_windows(Recording(local(14), 30).inputs(), (TEN,))
    llm = FakeLLM("Seen at 18:00.", "Seen at 14:00:10.")
    assert write(windows, llm)[0].text == "Seen at 14:00:10."
    assert "18:00" in llm.seen[1][-1].content

    summary = write(windows, FakeLLM("Seen at 18:00.", "Seen at 19:00."))[0]
    assert summary.model == LIST_MODEL and "14:00:10: Scene 1." in summary.text
    assert "18:00" not in summary.text


def test_long_fallback_says_what_is_missing():
    windows = plan_windows(Recording(local(14), 600, step=5).inputs(), (TEN,))
    text = write(windows, FakeLLM("At 18:00.", "At 18:00."))[0].text
    assert len(text) <= MAX_SUMMARY_CHARS and "more entries not listed" in text


def test_long_timeline_is_split_without_losing_entries():
    recording = Recording(local(14), 600)
    llm = FakeLLM()
    write(plan_windows(recording.inputs(), (TEN,)), llm, max_input_chars=1000)
    requests = [sent(llm, i) for i in range(len(llm.seen))]
    parts, final = requests[:-1], requests[-1]
    assert len(parts) > 1 and all(p["level"] == "PART" for p in parts)
    assert sum(len(p["timeline"]) for p in parts) == len(recording.captions)
    assert final["level"] == "TEN_MINUTES" and len(final["timeline"]) == len(parts)


def test_unavailable_llm_stops_instead_of_degrading():
    windows = plan_windows(Recording(local(14), 30).inputs())
    with pytest.raises(LLMError):
        write(windows, FakeLLM(LLMError(LLMErrorCode.UNAVAILABLE, "down")))


@pytest.mark.parametrize("change", [{"prompt_version": "other"}, {"model_id": "other"}])
def test_job_settings_must_match(change):
    with pytest.raises(ValueError):
        Summarizer(FakeLLM(), SETTINGS.model_copy(update=change))


def test_shared_fixture_recording():
    def load(model, name):
        data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
        return [model.model_validate(item) for item in data]

    inputs = SummaryInputs(
        timezone="Africa/Tunis",
        chunks=load(Chunk, "chunks"),
        selections=load(FrameSelection, "selections"),
        captions=load(Caption, "captions"),
        events=load(Event, "events"),
        tracks=load(Track, "tracks"),
    )
    summary = write(plan_windows(inputs), FakeLLM("One entry at 10:00:03."))[0]
    expected = load(Summary, "summaries")[0]
    for name in ("level", "child_chunk_ids", "caption_ids", "event_ids", "t_start", "t_end"):
        assert getattr(summary, name) == getattr(expected, name)


# --- stage and PostgreSQL --------------------------------------------------


class Storage:
    def __init__(self):
        self.objects = {}

    def upload(self, path, bucket, key, content_type):
        self.objects[(bucket, key)] = path.read_text(encoding="utf-8")

    def download(self, bucket, key, destination, max_bytes):
        data = self.objects[(bucket, key)].encode("utf-8")
        assert len(data) <= max_bytes
        destination.write_bytes(data)


def test_stage_resumes_after_a_failure_and_deletion_removes_summaries(database):
    job_id = enqueue(database, Queue())
    with database.begin() as session:
        job = session.get(IndexingJob, job_id)
        snapshot = json.loads(json.dumps(job.config_snapshot))
        snapshot["processing_config"]["llm_model"] = SETTINGS.model_dump(exclude_none=True)
        job.config_revision, job.config_snapshot = capture_configuration(
            Settings(
                _env_file=None,
                vlm_model_id=snapshot["processing_config"]["vlm_model"]["model_id"],
                llm_model_id=SETTINGS.model_id,
            ),
            CameraConfiguration.model_validate(snapshot["camera_configuration"]),
            ProcessingConfig.model_validate(snapshot["processing_config"]),
        )
    client = Queue()
    reconcile_indexing(database, client)
    claim = claim_next(database, client, "one", enabled=True)
    context: JobContext = claim.context
    recording = Recording(
        local(14),
        1200,
        video=context.video_id,
        camera=context.camera_id,
        revision=context.index_revision_id,
    )
    storage = Storage()
    llm = FakeLLM("First part.", LLMError(LLMErrorCode.UNAVAILABLE, "down"))
    stage = SummaryStage(lambda _: recording.inputs(), llm, storage, database)
    store = DurableCheckpoints(database, claim, None)
    writer = store.started(context, StageName.SUMMARIES)
    with pytest.raises(LLMError):
        stage(context, writer)
    with database() as session:
        assert [s.text for s in load_summaries(session, context.index_revision_id)] == [
            "First part."
        ]

    stage.llm = retry = FakeLLM("Second part.", "Both parts.")
    stage(context, writer)
    store.completed(context, StageName.SUMMARIES, None)
    assert len(retry.seen) == 2  # the first summary is not written again
    with database() as session:
        saved = load_summaries(session, context.index_revision_id)
        assert {s.level: s.text for s in saved} == {
            TEN: "Second part.",
            HOUR: "Both parts.",
            DAY: "Both parts.",
        }
        row = session.get(JobStage, (job_id, "summaries"))
        assert (row.processed_units, row.total_units, row.unit) == (4, 4, "summaries")
    prefix = f"videos/{context.video_id}/"
    assert len(storage.objects) == 4
    assert all(key.startswith(prefix) for _, key in storage.objects)

    with database.begin() as session:
        session.delete(session.get(Video, context.video_id))
    with database() as session:
        assert session.scalar(select(SummaryRecord)) is None


def test_stage_refuses_sources_of_another_recording():
    ids = {name: UUID(int=n) for n, name in enumerate(("video_id", "camera_id"), start=1)}
    context = JobContext(
        producer_version="test/1.0",
        job_id=uuid4(),
        **ids,
        index_revision_id=uuid4(),
        source={"bucket": "b", "key": "k"},
        config_revision="v1",
        camera_config_revision=uuid4(),
    )
    stage = SummaryStage(lambda _: Recording(local(14), 30).inputs(), FakeLLM(), Storage(), None)
    with pytest.raises(SummaryInputError, match="another recording"):
        stage(context, None)
