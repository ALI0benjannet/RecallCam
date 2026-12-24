"""R08 tool-loop checks with a scripted fake LLM and fixture tools.

Synthetic data only: these tests establish limits and failure handling, not answer quality.
"""

import json
from pathlib import Path

import pytest
from chat_model import chat_model
from pydantic import BaseModel, ConfigDict, ValidationError

from recallcam_backend.query.agent import (
    MAX_TOOL_RESULT_CHARS,
    MESSAGES,
    AgentLimits,
)
from recallcam_backend.query.agent import AnswerAgent as SdkAnswerAgent
from recallcam_backend.query.tools import ToolError, ToolResult, evidence_from_ranked
from recallcam_shared.contracts.answer import Answer, AnswerFailure, AnswerStatus, ToolOutcome
from recallcam_shared.contracts.query import QueryPlan, RankedResults
from recallcam_shared.inference.llm import LLMError, LLMErrorCode, LLMReply, ToolCall
from recallcam_shared.settings import Settings

FIXTURE = Path(__file__).parent / "contracts" / "fixtures" / "ranked_results.json"
RANKED = RankedResults.model_validate_json(FIXTURE.read_text(encoding="utf-8"))
PLAN, QUERY_ID = RANKED.plan, RANKED.query_id
CLIP = evidence_from_ranked(RANKED)[0]


def AnswerAgent(llm, **options):  # noqa: N802 - the SDK agent, driven by a scripted chat fake
    return SdkAnswerAgent(chat_model(llm), **options)


class SearchArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


class FixtureSearch:
    name = "search_chunks"
    description = "Fixture search"
    arguments = SearchArguments

    def __init__(self, result=None, on_run=None):
        self.result = ToolResult(evidence=(CLIP,)) if result is None else result
        self.on_run = on_run
        self.calls = []

    def run(self, arguments, *, evidence, timeout):
        self.calls.append((arguments.text, timeout))
        if self.on_run:
            self.on_run()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeLLM:
    """Replies in order and records what it was sent. The last reply repeats."""

    def __init__(self, *replies):
        self.replies = replies
        self.seen = []

    def chat(self, messages, *, tools=None, timeout=None):
        self.seen.append((list(messages), tools, timeout))
        reply = self.replies[min(len(self.seen), len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, str):
            return LLMReply(reply, "fake-model")
        return LLMReply("", "fake-model", tuple(reply))


def search(text="red backpack", name="search_chunks", arguments=None):
    return ToolCall("call", name, arguments or json.dumps({"text": text}))


def ask(llm, tools=(), ranked=None, clock=lambda: 0.0, **limits):
    agent = AnswerAgent(llm, limits=AgentLimits(**limits), clock=clock)
    answer = agent.answer(QUERY_ID, PLAN, tools, ranked)
    assert Answer.model_validate_json(answer.model_dump_json()) == answer
    return answer


def test_baseline_answers_from_ranked_results_without_tools():
    llm = FakeLLM("Une personne est entrée à 10:00:00 [c1].")
    answer = ask(llm, ranked=RANKED)
    assert answer.status == AnswerStatus.ANSWERED and answer.model == "fake-model"
    assert answer.citations[0].clip == RANKED.candidates[0].clip
    assert answer.confidence is None and answer.failure is None
    messages, tools, _ = llm.seen[0]
    assert tools is None
    assert json.loads(messages[1].content)["evidence"][0]["id"] == "c1"


def test_tool_evidence_is_numbered_and_citable():
    tool = FixtureSearch(ToolResult(evidence=(CLIP,), count=3))
    llm = FakeLLM([search()], "Entrée [c1].")
    answer = ask(llm, [tool])
    assert answer.status == AnswerStatus.ANSWERED
    assert [c.id for c in answer.citations] == ["c1"]
    assert answer.tool_calls[0].evidence_ids == ["c1"] and answer.tool_calls[0].count == 3
    result = llm.seen[1][0][-1]
    assert result.role == "tool" and result.tool_call_id.startswith("call")
    assert json.loads(result.content)["count"] == 3


def test_counting_answer_keeps_the_count_it_states():
    plan = QueryPlan.model_validate(
        PLAN.model_dump(mode="json") | dict(question_type="Q2", aggregation="count")
    )
    first = FixtureSearch(ToolResult(evidence=(CLIP,), count=3))
    second = FixtureSearch(ToolResult(evidence=(CLIP,), count=2))
    second.name = "query_events"
    llm = FakeLLM([search()], [search(name="query_events")], "3 entrées [c1].")
    agent = AnswerAgent(llm, limits=AgentLimits(), clock=lambda: 0.0)
    answer = agent.answer(QUERY_ID, plan, [first, second], None)
    assert (answer.status, answer.count) == (AnswerStatus.ANSWERED, 3)
    assert [t.count for t in answer.tool_calls] == [3, 2]  # not simply the last one


def test_a_count_of_one_event_type_replaces_a_mixed_total():
    plan = QueryPlan.model_validate(
        PLAN.model_dump(mode="json")
        | dict(question_type="Q2", aggregation="count", event_types=[], actions=["walks past"])
    )
    ranked = RankedResults.model_validate(
        RANKED.model_dump(mode="json") | dict(plan=plan.model_dump(mode="json"), count=19)
    )
    entries = FixtureSearch(ToolResult(evidence=(CLIP,), count=6))
    entries.name = "query_events"
    llm = FakeLLM([search(name="query_events")], "6 passages [c1].")
    agent = AnswerAgent(llm, limits=AgentLimits(), clock=lambda: 0.0)
    answer = agent.answer(QUERY_ID, plan, [entries], ranked)
    assert (answer.status, answer.count) == (AnswerStatus.ANSWERED, 6)


def test_same_clip_keeps_its_id_and_gains_verification():
    tool = FixtureSearch(ToolResult(evidence=(CLIP.model_copy(update={"verified": True}),)))
    answer = ask(FakeLLM([search()], "Entrée [c1]."), [tool], RANKED)
    assert len(answer.citations) == 1 and answer.other_evidence == []
    assert answer.citations[0].verified is True


def test_tool_budget_is_enforced_then_tools_are_withdrawn():
    tool = FixtureSearch()
    llm = FakeLLM([search("a"), search("b"), search("c")], "Entrée [c1].")
    answer = ask(llm, [tool], max_tool_calls=2)
    assert [c[0] for c in tool.calls] == ["a", "b"]
    assert [t.outcome for t in answer.tool_calls] == [
        ToolOutcome.OK,
        ToolOutcome.OK,
        ToolOutcome.BUDGET_EXHAUSTED,
    ]
    assert llm.seen[1][1] is None and answer.status == AnswerStatus.ANSWERED


def test_model_that_only_calls_tools_terminates():
    tool = FixtureSearch()
    llm = FakeLLM([search()])
    answer = ask(llm, [tool], max_tool_calls=3)
    assert len(tool.calls) == 3 and len(llm.seen) == 5
    assert answer.status == AnswerStatus.EVIDENCE_ONLY
    assert answer.failure == AnswerFailure.INVALID_ANSWER


@pytest.mark.parametrize(
    ("call", "outcome"),
    [
        (search(name="delete_video"), ToolOutcome.UNKNOWN_TOOL),
        (search(arguments="{not json"), ToolOutcome.INVALID_ARGUMENTS),
        (search(arguments='{"text": "a", "camera_ids": ["all"]}'), ToolOutcome.INVALID_ARGUMENTS),
    ],
)
def test_bad_call_never_runs_and_is_reported_to_the_model(call, outcome):
    tool = FixtureSearch()
    llm = FakeLLM([call], [search()], "Entrée [c1].")
    answer = ask(llm, [tool])
    assert [t.outcome for t in answer.tool_calls] == [outcome, ToolOutcome.OK]
    content = llm.seen[1][0][-1].content
    # The SDK itself answers a call to an unknown tool, in plain text.
    if content.startswith("{"):
        assert "error" in json.loads(content)
    else:
        assert "not found" in content
    assert len(tool.calls) == 1 and answer.status == AnswerStatus.ANSWERED


@pytest.mark.parametrize("error", [ToolError("Index unavailable"), RuntimeError("secret detail")])
def test_failed_search_never_becomes_not_found(error):
    llm = FakeLLM([search()], "NOT_FOUND")
    answer = ask(llm, [FixtureSearch(error)])
    assert answer.tool_calls[0].outcome == ToolOutcome.FAILED
    assert answer.status == AnswerStatus.FAILED
    assert answer.failure == AnswerFailure.INVALID_ANSWER
    assert "secret detail" not in llm.seen[1][0][-1].content


@pytest.mark.parametrize("language", ["en", "fr", "ar"])
def test_abstains_in_the_question_language(language):
    plan = PLAN.model_copy(update={"language": language})
    agent = AnswerAgent(FakeLLM([search()], "NOT_FOUND."), clock=lambda: 0.0)
    answer = agent.answer(QUERY_ID, plan, [FixtureSearch()])
    assert answer.status == AnswerStatus.NOT_FOUND
    assert answer.text == MESSAGES[AnswerStatus.NOT_FOUND][language]
    assert answer.citations == [] and len(answer.other_evidence) == 1


@pytest.mark.parametrize("bad", ["Une personne est entrée.", "Entrée [c9].", "Entrée [c1, c9]."])
def test_invalid_citation_gets_one_correction(bad):
    llm = FakeLLM(bad, "Entrée [c1].")
    assert ask(llm, ranked=RANKED).status == AnswerStatus.ANSWERED

    answer = ask(FakeLLM(bad), ranked=RANKED)
    assert answer.status == AnswerStatus.EVIDENCE_ONLY
    assert answer.failure == AnswerFailure.INVALID_ANSWER
    assert answer.text != bad and len(answer.other_evidence) == 1


@pytest.mark.parametrize(
    ("code", "failure"),
    [
        (LLMErrorCode.UNAVAILABLE, AnswerFailure.LLM_UNAVAILABLE),
        (LLMErrorCode.TIMEOUT, AnswerFailure.LLM_UNAVAILABLE),
        (LLMErrorCode.AUTHENTICATION, AnswerFailure.LLM_ERROR),
    ],
)
def test_llm_failure_degrades_to_evidence_or_explicit_failure(code, failure):
    with_evidence = ask(FakeLLM(LLMError(code, "down")), ranked=RANKED)
    assert (with_evidence.status, with_evidence.failure) == (AnswerStatus.EVIDENCE_ONLY, failure)
    without = ask(FakeLLM(LLMError(code, "down")), [FixtureSearch()])
    assert (without.status, without.failure) == (AnswerStatus.FAILED, failure)


def test_deadline_stops_the_loop_and_keeps_evidence():
    now = [0.0]

    def slow():
        now[0] += 11

    tool = FixtureSearch(on_run=slow)
    llm = FakeLLM([search()], "Entrée [c1].")
    answer = ask(llm, [tool], clock=lambda: now[0], deadline_seconds=10)
    assert tool.calls[0][1] == 7.5 and len(llm.seen) == 1  # the last quarter is for the answer
    assert answer.status == AnswerStatus.EVIDENCE_ONLY
    assert answer.failure == AnswerFailure.DEADLINE_EXCEEDED and answer.latency_ms == 11000


def test_a_slow_tool_leaves_time_to_answer_from_the_evidence():
    """Measured on HallSeg (23 Dec 2026): an inspection used all the time left, so the
    question ended without an answer although the search had found the right clip."""
    now = [0.0]

    class SlowInspection(FixtureSearch):
        def run(self, arguments, *, evidence, timeout):
            self.calls.append((arguments.text, timeout))
            now[0] += timeout
            raise ToolError("The clip inspection time budget expired.")

    tool = SlowInspection()
    llm = FakeLLM([search()], "Entrée [c1].")
    answer = ask(llm, [tool], RANKED, clock=lambda: now[0], deadline_seconds=60)
    assert tool.calls[0][1] == 45 and now[0] == 45
    assert answer.status == AnswerStatus.ANSWERED and answer.failure is None
    assert llm.seen[1][1] is None  # no tool is offered any more


def test_no_tool_starts_in_the_time_kept_for_the_answer():
    now = [0.0]

    class ThinkingLLM(FakeLLM):
        def chat(self, messages, *, tools=None, timeout=None):
            now[0] += 46 if not self.seen else 0  # the first turn was slow
            return super().chat(messages, tools=tools, timeout=timeout)

    tool = FixtureSearch()
    answer = ask(
        ThinkingLLM([search()], "Entrée [c1]."),
        [tool],
        RANKED,
        clock=lambda: now[0],
        deadline_seconds=60,
    )
    assert tool.calls == [] and answer.status == AnswerStatus.ANSWERED
    assert [t.outcome for t in answer.tool_calls] == [ToolOutcome.BUDGET_EXHAUSTED]


def test_large_tool_result_is_bounded_valid_json():
    result = ToolResult(content={"rows": "x" * 2 * MAX_TOOL_RESULT_CHARS}, evidence=(CLIP,))
    llm = FakeLLM([search()], "Entrée [c1].")
    assert ask(llm, [FixtureSearch(result)]).status == AnswerStatus.ANSWERED
    content = llm.seen[1][0][-1].content
    assert len(content) <= MAX_TOOL_RESULT_CHARS
    assert "note" in json.loads(content) and json.loads(content)["evidence"][0]["id"] == "c1"


def test_rejects_ranked_results_of_another_query():
    other = PLAN.model_copy(update={"question": "Autre question ?"})
    with pytest.raises(ValueError, match="belong to this query"):
        AnswerAgent(FakeLLM("x")).answer(QUERY_ID, other, ranked=RANKED)


def test_limits_come_from_settings():
    settings = Settings(_env_file=None, query_max_tool_calls=4, query_deadline_seconds=9)
    assert AgentLimits.from_settings(settings) == AgentLimits(4, 9)


@pytest.mark.parametrize(
    "change",
    [
        dict(text="Entrée."),
        dict(text="Entrée [c1][c2]."),
        dict(status="NOT_FOUND"),
        dict(failure="LLM_ERROR"),
        dict(status="EVIDENCE_ONLY", failure="LLM_ERROR", text="Extraits", citations=[]),
    ],
)
def test_contract_rejects_inconsistent_answers(change):
    valid = ask(FakeLLM("Entrée [c1]."), ranked=RANKED).model_dump(mode="json")
    with pytest.raises(ValidationError):
        Answer.model_validate(valid | change)


DESCRIBED = CLIP.model_copy(update={"caption": "A person with a red backpack walks in."})


def test_abstaining_after_a_described_clip_is_asked_to_reread_it_once():
    # The question lists c1 without a caption; the tool returns it with one (Gemini case).
    llm = FakeLLM([search()], "NOT_FOUND", "Une personne avec un sac à dos rouge est entrée [c1].")
    answer = ask(llm, [FixtureSearch(ToolResult(evidence=(DESCRIBED,)))], ranked=RANKED)
    assert answer.status == AnswerStatus.ANSWERED
    reminder = llm.seen[2][0][-1].content
    assert "c1" in reminder and "NOT_FOUND" in reminder


def test_abstaining_again_after_the_reminder_is_accepted():
    llm = FakeLLM([search()], "NOT_FOUND")
    answer = ask(llm, [FixtureSearch(ToolResult(evidence=(DESCRIBED,)))], ranked=RANKED)
    assert answer.status == AnswerStatus.NOT_FOUND and answer.failure is None
    assert len(llm.seen) == 3  # one reminder only


@pytest.mark.parametrize(
    "clip", [CLIP, DESCRIBED.model_copy(update={"verified": False})], ids=["no caption", "refuted"]
)
def test_no_reminder_without_a_usable_description(clip):
    llm = FakeLLM([search()], "NOT_FOUND")
    answer = ask(llm, [FixtureSearch(ToolResult(evidence=(clip,)))])
    assert answer.status == AnswerStatus.NOT_FOUND
    assert len(llm.seen) == 2  # abstained at once


def test_the_reminder_keeps_the_correction_for_the_answer():
    llm = FakeLLM(
        [search()], "NOT_FOUND", "Une personne est entrée.", "Une personne est entrée [c1]."
    )
    answer = ask(llm, [FixtureSearch(ToolResult(evidence=(DESCRIBED,)))])
    assert answer.status == AnswerStatus.ANSWERED  # the missing citation was still corrected
