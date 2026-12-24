"""R09 tool checks on the R03 synthetic corpus with fixture stores. No index or model runs."""

import json
from datetime import timedelta
from uuid import UUID

import pytest
from chat_model import chat_model
from test_hybrid_retrieval import (
    CAM,
    CHUNKS,
    OTHER_CAM,
    REV,
    SUMMARY,
    T0,
    VIDEO,
    build_search,
    plan,
    span,
)
from test_hybrid_retrieval import CAPTIONS as TEXTS

from recallcam_backend.query.agent import AnswerAgent as SdkAnswerAgent
from recallcam_backend.query.authorization import Caller, Catalogue, RecordingState
from recallcam_backend.query.grounding import MomentPrediction, TrainedGrounder
from recallcam_backend.query.ranking import Ranker
from recallcam_backend.query.tools import CaptionedChunk, Observation, ToolError, Toolkit
from recallcam_shared.contracts.access import Role
from recallcam_shared.contracts.answer import AnswerStatus, Citation, ToolOutcome
from recallcam_shared.contracts.common import TimeRange
from recallcam_shared.contracts.summaries import Summary
from recallcam_shared.inference.llm import LLMReply, ToolCall

QUERY = UUID("77777777-7777-4777-8777-777777777771")
CALLER = Caller(UUID("44444444-4444-4444-8444-444444444444"), Role.OPERATOR)
READY = RecordingState(VIDEO, CAM, "ready", REV)


def AnswerAgent(llm, **options):  # noqa: N802 - the SDK agent, driven by a scripted chat fake
    return SdkAnswerAgent(chat_model(llm), **options)


def catalogue(state=READY):
    recordings = {} if state is None else {VIDEO: state}
    return Catalogue(camera_ids=frozenset({CAM, OTHER_CAM}), recordings=recordings)


class Captions:
    """P11 captions of the chunks. A text of None is a chunk that was not captioned."""

    def __init__(self, chunks=CHUNKS, texts=TEXTS):
        self.known = [
            CaptionedChunk(c.chunk_id, TimeRange(**span(c.t_start, c.t_end)), text)
            for c, text in zip(chunks, texts, strict=True)
        ]

    def captions(self, revision_id, chunk_ids):
        found = [c for c in self.known if revision_id == REV and c.chunk_id in chunk_ids]
        return {c.chunk_id: c.text for c in found if c.text}

    def during(self, revision_id, wanted):
        return [
            c
            for c in self.known
            if revision_id == REV
            and c.span.t_start < wanted.t_end
            and c.span.t_end > wanted.t_start
        ]


def summary(start=0, end=40, level="HOUR", summary_id=SUMMARY):
    return Summary(
        producer_version="fixture/1.0",
        video_id=VIDEO,
        camera_id=CAM,
        index_revision_id=REV,
        level=level,
        child_chunk_ids=[c.chunk_id for c in CHUNKS],
        caption_ids=[UUID(int=1)],
        prompt_version="fixture/1.0",
        summary_id=summary_id,
        text="One person entered and one left.",
        model="fixture",
        model_version="1",
        **span(start, end),
    )


class Summaries:
    def __init__(self, *items):
        self.items = list(items)

    def find(self, level, scope):
        return [s for s in self.items if s.level == level]

    def get(self, revision_id, summary_id):
        return next((s for s in self.items if s.summary_id == summary_id), None)


class Predictor:
    model_version = "fixture/1.0"
    max_window_seconds = 150

    def predict(self, request):
        self.request = request
        return MomentPrediction(windows=[(2.0, 5.0, 0.9)])


class Inspector:
    def __init__(self, text="A red backpack is visible.", supports=True):
        self.reply, self.seen = Observation(text, supports), None

    def inspect(self, clip, *, user_question, focus, timeout):
        self.seen = (clip.id, user_question, focus, timeout)
        return self.reply


def toolkit(current=None, read=None, search=None, **stores):
    stores = {"captions": Captions()} | stores
    return Toolkit(
        query_id=QUERY,
        plan=current or plan(),
        caller=CALLER,
        catalogue=read or catalogue,
        ranker=Ranker(search or build_search()),
        default_timezone="Africa/Tunis",
        **stores,
    )


def call(kit, name, evidence=(), timeout=30.0, **arguments):
    tool = next(t for t in kit.tools() if t.name == name)
    parsed = tool.arguments.model_validate_json(json.dumps(arguments))
    return tool.run(parsed, evidence={c.id: c for c in evidence}, timeout=timeout)


def cite(item, number=1):
    return Citation.model_validate(item.model_dump() | {"id": f"c{number}"})


def at(start, end):
    return {
        "t_start_abs": (T0 + timedelta(seconds=start)).isoformat(),
        "t_end_abs": (T0 + timedelta(seconds=end)).isoformat(),
    }


def ranged(start, end, **changes):
    return plan(time_range=at(start, end) | {"timezone": "Africa/Tunis"}, **changes)


def test_all_tool_schemas_are_offered_even_without_optional_services():
    assert [t.name for t in toolkit().tools()] == [
        "search_chunks",
        "query_events",
        "find_sequence",
        "search_tracks",
        "count_chosen_tracks",
        "get_track",
        "get_summary",
        "ground_moment",
        "inspect_clip",
    ]
    full = toolkit(
        summaries=Summaries(), grounder=TrainedGrounder(Predictor()), inspector=Inspector()
    )
    assert [t.name for t in full.tools()][6:] == ["get_summary", "ground_moment", "inspect_clip"]
    for tool in full.tools():
        json.dumps(tool.arguments.model_json_schema())


# --- search ----------------------------------------------------------------


def test_search_returns_captioned_evidence_with_provenance():
    result = call(toolkit(), "search_chunks", text="person with a red backpack")
    assert result.evidence[0].caption == TEXTS[0]
    assert result.evidence[0].found_by and result.count is None
    assert result.content["unavailable_retrievers"] == ["dense_visual"]


def test_rewritten_search_keeps_the_planned_period():
    result = call(toolkit(ranged(0, 10)), "search_chunks", text="blue suitcase leaves")
    assert result.evidence and all(e.t_end <= 10 for e in result.evidence)


def test_model_can_narrow_but_not_leave_the_period():
    kit = toolkit(ranged(0, 25))
    narrowed = call(kit, "search_chunks", text="person car people", **at(12, 600))
    assert narrowed.evidence
    assert all(12 <= e.t_start and e.t_end <= 25 for e in narrowed.evidence)
    with pytest.raises(ToolError, match="outside"):
        call(kit, "search_chunks", text="person", **at(30, 40))


def test_model_cannot_choose_other_cameras():
    with pytest.raises(ToolError, match="limited to other cameras"):
        call(
            toolkit(plan(camera_ids=[str(CAM)])),
            "search_chunks",
            text="person",
            camera_ids=[str(OTHER_CAM)],
        )
    with pytest.raises(ToolError, match="not accessible"):
        call(toolkit(), "search_chunks", text="person", camera_ids=[str(UUID(int=9))])


@pytest.mark.parametrize("text", ["a muslim person", "un homme noir", "identify the man"])
def test_sensitive_rewrite_is_refused(text):
    with pytest.raises(ToolError, match="Protected attributes"):
        call(toolkit(), "search_chunks", text=text)


def test_missing_text_search_is_an_error_not_an_empty_result():
    search = build_search()
    search.caption = search.visual = search.lexical = None
    assert "search_chunks" in [t.name for t in toolkit(search=search).tools()]
    with pytest.raises(ToolError, match="Text search is unavailable"):
        call(toolkit(search=search), "search_chunks", text="person")
    result = call(toolkit(read=lambda: catalogue(None)), "search_chunks", text="person")
    assert result.content["availability"] == "no_index"
    assert result.count is None and not result.evidence


def test_recording_deleted_during_the_search_is_dropped():
    states = [READY, READY, RecordingState(VIDEO, CAM, "deleting", REV)]

    def read():
        return catalogue(states.pop(0) if len(states) > 1 else states[0])

    with pytest.raises(ToolError, match="No published index"):
        call(toolkit(read=read), "search_chunks", text="person")


# --- events ----------------------------------------------------------------


def counting(**changes):
    base = dict(question_type="Q2", aggregation="count", subjects=[], search_text=None)
    return plan(**(base | changes))


def test_count_comes_from_events():
    result = call(toolkit(counting()), "query_events")
    assert result.count == 2 and result.content["event_types"] == ["ENTRY"]
    assert result.evidence


def test_count_keeps_the_question_filters():
    kit = toolkit(plan())
    assert call(kit, "query_events").count == 1  # the red backpack filter still applies
    with pytest.raises(ToolError, match="subjects already apply"):
        call(kit, "query_events", subjects=[{"class": "car"}])
    with pytest.raises(ToolError, match="limited to"):
        call(kit, "query_events", event_types=["EXIT"])


def test_count_needs_one_kind_of_event():
    """One passage records an entry, an exit and zone events: their total counts nothing."""
    for vague in (plan(subjects=[], event_types=[]), plan(event_types=[])):
        with pytest.raises(ToolError, match="Give event_types"):
            call(toolkit(vague), "query_events")


def test_count_is_refused_when_the_archive_changes():
    other = RecordingState(VIDEO, CAM, "ready", UUID(int=5))
    states = [READY, READY, READY, READY, other]

    def read():
        return catalogue(states.pop(0) if len(states) > 1 else states[0])

    with pytest.raises(ToolError, match="archive changed"):
        call(toolkit(counting(), read=read), "query_events")


# --- summaries -------------------------------------------------------------


def test_summary_is_citable_and_has_no_invented_score():
    result = call(toolkit(summaries=Summaries(summary())), "get_summary")
    item = result.evidence[0]
    assert item.caption == "One person entered and one left."
    assert item.score is None and item.found_by == []


def test_summary_reaching_outside_the_period_is_not_used():
    kit = toolkit(ranged(0, 20), summaries=Summaries(summary(0, 40)))
    with pytest.raises(ToolError, match="No HOUR summary lies inside"):
        call(kit, "get_summary")


# --- refinement ------------------------------------------------------------


def test_grounding_refines_a_found_clip_inside_the_period():
    predictor = Predictor()
    kit = toolkit(ranged(0, 10), grounder=TrainedGrounder(predictor))
    clip = cite(call(kit, "search_chunks", text="red backpack").evidence[0])
    result = call(kit, "ground_moment", [clip], evidence_id="c1")
    moment = result.evidence[0]
    assert (moment.t_start, moment.t_end) == (2, 5) and moment.caption == TEXTS[0]
    window = predictor.request.window
    assert (window.t_start, window.t_end) == (0, 10)


def test_grounding_needs_a_known_search_clip():
    kit = toolkit(summaries=Summaries(summary()), grounder=TrainedGrounder(Predictor()))
    with pytest.raises(ToolError, match="Unknown evidence id"):
        call(kit, "ground_moment", evidence_id="c7")
    whole = cite(call(kit, "get_summary").evidence[0])
    with pytest.raises(ToolError, match="Only clips from"):
        call(kit, "ground_moment", [whole], evidence_id="c1")


def test_inspection_judges_the_original_question():
    inspector = Inspector(supports=False)
    kit = toolkit(inspector=inspector)
    clip = cite(call(kit, "search_chunks", text="red backpack").evidence[0])
    result = call(kit, "inspect_clip", [clip], 7.0, evidence_id="c1", question="Is the bag red?")
    assert inspector.seen == ("c1", plan().question, "Is the bag red?", 7.0)
    assert result.evidence[0].verified is False


def test_sensitive_observation_is_withheld():
    kit = toolkit(inspector=Inspector("A muslim person"))
    clip = cite(call(kit, "search_chunks", text="red backpack").evidence[0])
    with pytest.raises(ToolError, match="withheld"):
        call(kit, "inspect_clip", [clip], evidence_id="c1", question="What is visible?")


def test_clip_deleted_since_it_was_found_cannot_be_inspected():
    state = [READY]
    inspector = Inspector()
    kit = toolkit(read=lambda: catalogue(state[0]), inspector=inspector)
    clip = cite(call(kit, "search_chunks", text="red backpack").evidence[0])
    state[0] = RecordingState(VIDEO, CAM, "deleting", REV)
    with pytest.raises(ToolError):
        call(kit, "inspect_clip", [clip], evidence_id="c1", question="What is visible?")
    assert inspector.seen is None


# --- with the R08 loop -----------------------------------------------------


class ScriptedLLM:
    def __init__(self, *turns):
        self.turns, self.seen = list(turns), []

    def chat(self, messages, *, tools=None, timeout=None):
        self.seen.append(list(messages))
        turn = self.turns.pop(0)
        if isinstance(turn, str):
            return LLMReply(turn, "fake")
        name, arguments = turn
        return LLMReply("", "fake", (ToolCall("x", name, json.dumps(arguments)),))


def test_agent_seeds_captions_then_grounds_inspects_and_answers():
    kit = toolkit(grounder=TrainedGrounder(Predictor()), inspector=Inspector())
    ranked = kit.ranker.rank(QUERY, kit.plan, kit._scope(kit.plan), catalogue()).results
    count = len(ranked.candidates)
    moment = f"c{count + 1}"
    llm = ScriptedLLM(
        ("ground_moment", {"evidence_id": "c1"}),
        ("inspect_clip", {"evidence_id": moment, "question": "Is the backpack red?"}),
        f"A person entered at 10:00:02 [{moment}].",
    )
    answer = AnswerAgent(llm).answer(QUERY, kit.plan, kit.tools(), ranked, kit.seed(ranked))
    assert json.loads(llm.seen[0][1].content)["evidence"][0]["caption"] == TEXTS[0]
    assert answer.status == AnswerStatus.ANSWERED
    assert [t.outcome for t in answer.tool_calls] == [ToolOutcome.OK, ToolOutcome.OK]
    assert answer.citations[0].verified is True and answer.citations[0].t_start == 2


def test_agent_explains_missing_index_without_claiming_zero_events():
    kit = toolkit(read=lambda: catalogue(None))
    llm = ScriptedLLM(("search_chunks", {"text": "person"}), "NOT_FOUND", "NOT_FOUND")
    answer = AnswerAgent(llm).answer(QUERY, kit.plan, kit.tools())
    assert answer.status == AnswerStatus.NOT_FOUND
    assert answer.count is None and not answer.citations
    assert "indexed recording data" in answer.text
    assert "does not mean that nothing happened" in answer.text
    assert answer.tool_calls[0].outcome == ToolOutcome.FAILED
