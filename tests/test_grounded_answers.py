"""R11 checks: citations, values, language, abstention, confidence and long periods.

Synthetic evidence and a scripted LLM. These tests measure the checker, not a model.
"""

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from chat_model import chat_model
from test_agent_tools import ScriptedLLM, Summaries, ranged, summary, toolkit
from test_answer_agent import FixtureSearch
from test_hybrid_retrieval import CAM, REV, T0, VIDEO
from test_indexing_outbox import make_job

from recallcam_backend.query.agent import MESSAGES, AgentLimits
from recallcam_backend.query.agent import AnswerAgent as SdkAnswerAgent
from recallcam_backend.query.calibration import (
    Calibration,
    LabelledAnswer,
    Signals,
    calibration_error,
    fit,
)
from recallcam_backend.query.faithfulness import CountFact, Facts, is_sensitive, review, tidy
from recallcam_backend.query.retrieval import SearchScope
from recallcam_backend.query.retrieval.ports import NamedArea
from recallcam_backend.query.tools import PostgresSummaries, Scene, ToolResult
from recallcam_shared.contracts.answer import (
    AnswerFailure,
    AnswerStatus,
    Citation,
    EvidenceItem,
)
from recallcam_shared.contracts.enums import SummaryLevel
from recallcam_shared.contracts.query import QueryPlan, RankedResults
from recallcam_shared.database.models import Video
from recallcam_shared.database.summaries import save_summary
from recallcam_shared.inference.llm import LLMError, LLMErrorCode

TUNIS = ZoneInfo("Africa/Tunis")
QUERY = UUID(int=7)
START = datetime(2026, 12, 17, 13, 23, 15, tzinfo=UTC)  # 14:23:15 in Tunis


def AnswerAgent(llm, **options):  # noqa: N802 - the SDK agent, driven by a scripted chat fake
    return SdkAnswerAgent(chat_model(llm), **options)


def clip(number=1, offset=0, caption="Two people talk near the desk.", **changes):
    start = START + timedelta(seconds=offset)
    end = start + timedelta(seconds=10)
    data = dict(
        id=f"c{number}",
        video_id=VIDEO,
        index_revision_id=REV,
        t_start=100 + offset,
        t_end=110 + offset,
        t_start_abs=start,
        t_end_abs=end,
        clip=dict(
            producer_version="test/1.0",
            camera_id=CAM,
            t_start_abs=start,
            t_end_abs=end,
            chunk_ids=[f"{VIDEO}-000001"],
        ),
        score=0.03,
        found_by=["bm25"],
        caption=caption,
    )
    return Citation.model_validate(data | changes)


def make_plan(language="en", kind="Q1", **changes):
    extra = {
        "Q2": dict(aggregation="count", event_types=["ENTRY"]),
        "Q3": dict(aggregation="summary"),
        "Q6": dict(aggregation="exists"),
    }.get(kind, {})
    data = dict(
        producer_version="test/0.1",
        question="q",
        language=language,
        question_type=kind,
        search_text="person",
        time_range=dict(
            t_start_abs="2026-12-17T14:00:00+01:00",
            t_end_abs="2026-12-17T16:00:00+01:00",
            timezone="Africa/Tunis",
        ),
    )
    return QueryPlan.model_validate(data | extra | changes)


def facts(plan=None, clips=None, **changes):
    clips = clips or [clip(), clip(2, 60, "A person leaves at the gate.")]
    data = dict(plan=plan or make_plan(), evidence={c.id: c for c in clips}, zone=TUNIS)
    return Facts(**(data | changes))


def problems(text, known=None):
    return review(tidy(text), known or facts()).problems


# --- accepted and rejected sentences ---------------------------------------


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("en", "Two people talk at 14:23:15 [c1]."),
        ("en", "Two people talk at 2:23 p.m. [c1]. One leaves at 14:24 [c2]."),
        ("en", "Two people talk. [c1] A person leaves. [c2]"),
        ("en", "Yes. A person is at the gate [c2]."),
        ("en", "- Two people talk [c1].\n- A person leaves [c2]."),
        ("en", "1. Two people talk [c1].\n2. A person leaves [c2]."),
        ("en", "Between 14:00 and 16:00, two people talk [c1, c2]."),
        ("en", "After 14:00, a person leaves the gate [c2]."),
        ("en", "On 17 December 2026 at 14:23, two people talk [c1]."),
        ("en", "On December 17, two people talk [c1]."),
        ("en", "Two people talk at 2026-12-17T14:23:15+01:00 [c1]."),
        ("fr", "Deux personnes discutent à 14h23 [c1]."),
        ("fr", "Oui. Le 17 décembre à 14 h 23, 2 personnes discutent [c1]."),
        ("fr", "Une personne sort à 14:24:15 [c2]."),
        ("fr", "Une personne sort à 2 h 24 de l'après-midi, en face de l'accueil [c2]."),
        ("ar", "شخص يغادر في الساعة 2:24 مساءً [c2]."),
        ("ar", "شخصان يتحدثان عند الساعة 14:23 [c1]."),
        ("ar", "نعم. شخص متوجه نحو البوابة عند الساعة ١٤:٢٤ [c2]."),
        ("ar", "شخص حامل حقيبة في 17 ديسمبر [c2]."),
    ],
)
def test_supported_sentences_pass(language, text):
    assert problems(text, facts(make_plan(language))) == []


@pytest.mark.parametrize(
    ("language", "text", "reason"),
    [
        ("en", "Two people talk [c1]. One of them looks angry.", "No citation"),
        ("en", "Two people talk [c9].", "Unknown evidence"),
        ("en", "Two people talk [c1].Then another enters.", "No citation"),
        ("en", "Two people talk yesterday [c1].", "yesterday"),
        ("en", "The face of a person is visible [c1].", "Protected"),
        ("fr", "Cinq personnes discutent à 14 h 23 de l'après-midi [c1].", "5"),
        ("en", "Two people talk at 14:40 [c1].", "14:40"),
        ("en", "Two people talk at 14:23:16 [c1].", "14:23:16"),
        ("en", "Two people talk at 13:23 [c1].", "13:23"),
        ("en", "Two people talk at 14:24 [c1].", "14:24"),  # true for c2, not for c1
        ("en", "A person leaves at 14:00 [c2].", "14:00"),  # the period is not an observation
        ("en", "A person leaves at 2 pm [c2].", "14:00"),
        ("en", "Five people talk [c1].", "5"),
        ("en", "Two people talk for 12 minutes [c1].", "12"),
        ("en", "On 18 December two people talk [c1].", "18 december"),
        ("en", "Nobody entered the room [c1].", "did not happen"),
        ("en", "An Asian man talks [c1].", "Protected"),
        ("en", f"Camera {CAM} shows two people [c1].", "identifiers"),
        ("en", "Deux personnes sont dans la salle et discutent [c1].", "language 'en'"),
        ("en", "شخصان يتحدثان [c1].", "language 'en'"),
        ("fr", "Two people are at the desk with a bag [c1].", "language 'fr'"),
        ("fr", "Trois personnes discutent [c1].", "3"),
        ("fr", "Personne n'est entré [c1].", "did not happen"),
        ("ar", "Two people talk [c1].", "language 'ar'"),
        ("ar", "ثلاثة أشخاص يتحدثون [c1].", "3"),
        ("ar", "لم يدخل أحد [c1].", "did not happen"),
        ("ar", "امرأة محجبة تتحدث [c1].", "Protected"),
    ],
)
def test_unsupported_sentences_are_reported(language, text, reason):
    assert reason in " ".join(problems(text, facts(make_plan(language))))


def test_inspection_result_can_support_or_contradict():
    known = facts(notes={"c2": ["The person carries 3 boxes."]})
    assert problems("A person leaves with 3 boxes [c2].", known) == []
    rejected = facts(clips=[clip(verified=False)])
    assert "Inspection" in problems("Two people talk [c1].", rejected)[0]


def test_numbers_in_names_are_labels():
    known = facts(cameras={CAM: "Entrance 12"}, areas=["Door 5", "7"])
    assert problems("Two people talk on Entrance 12 near door 5 [c1].", known) == []
    assert "12" in " ".join(problems("Two people talk with 12 bags [c1].", known))
    # A longer number is not the name, and a bare number could be a count.
    assert "51" in " ".join(problems("Two people talk near door 51 [c1].", known))
    assert "7" in " ".join(problems("Two people talk with 7 bags [c1].", known))


def test_internal_names_are_not_for_the_user():
    known = counting()
    assert "sql_count" in " ".join(problems("The sql_count is 4 [c1].", known))
    assert "zone_enter" in " ".join(problems("4 ZONE_ENTER events [c1].", known))
    written = facts(clips=[clip(caption="A box marked keep_dry stands by the door.")])
    assert problems("A box is marked keep_dry [c1].", written) == []


@pytest.mark.parametrize(
    ("text", "sensitive"),
    [
        ("شخص متوجه إلى المدخل", False),
        ("أشخاص مرتدين معاطف سوداء", False),
        ("شخص يحمل حقيبة بيديه", False),
        ("وجه الشخص واضح", True),
        ("رجل مسلم", True),
        ("A man in a black coat", False),
        ("A black man", True),
        ("Une femme voilée", True),
    ],
)
def test_sensitive_filter_for_generated_text(text, sensitive):
    assert is_sensitive(text) == sensitive


# --- counts ----------------------------------------------------------------


def counting(language="en", value=4, **changes):
    counts = [CountFact(value, frozenset({"c1", "c2"}))]
    return facts(make_plan(language, "Q2"), counts=counts, plan_count=value, **changes)


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("en", "There were 4 entries [c1][c2]."),
        ("en", "Four entries were recorded [c1]."),
        ("fr", "Il y a eu quatre entrées [c1]."),
        ("ar", "تم تسجيل أربعة دخول [c1]."),
        ("ar", "تم تسجيل ٤ حالات دخول [c1]."),
    ],
)
def test_sql_count_is_accepted_in_three_languages(language, text):
    assert problems(text, counting(language)) == []


@pytest.mark.parametrize("text", ["There were 5 entries [c1].", "Two people entered [c1]."])
def test_count_must_be_the_sql_one(text):
    # "Two people" is in the caption of c1, but SQL counted four entries.
    assert "State the event count: 4." in problems(text, counting())


@pytest.mark.parametrize(
    ("language", "text"),
    [("en", "Someone left twice [c2]."), ("ar", "خرج شخص مرتين [c2].")],
)
def test_twice_is_a_number(language, text):
    assert problems(text, counting(language, 2)) == []
    assert "2" in " ".join(problems(text, counting(language, 1)))


def test_a_count_by_line_zone_or_track_can_replace_the_planned_one():
    exact = CountFact(2, frozenset({"c1"}), refined=True)
    plain = CountFact(3, frozenset({"c1"}))
    known = facts(make_plan(kind="Q2"), counts=[exact, plain], plan_count=4)
    assert problems("There were 2 entries [c1].", known) == []
    assert problems("There were 4 entries.", known) != []  # still needs a clip
    assert "State the event count: 2 or 4." in problems("There were 3 entries [c1].", known)


@pytest.mark.parametrize("language", ["en", "fr", "ar"])
def test_a_bare_count_is_an_answer_in_every_language(language):
    assert problems("4 [c1].", counting(language)) == []
    assert problems("[c1].", facts(make_plan(language)))  # a citation alone says nothing


ASKED = {
    "en": "Who walks past between 14:00 and 16:30?",
    "fr": "Qui passe entre 14h et 16h30 ?",
    "ar": "من يمر بين الساعة 14:00 والساعة 16:30؟",
}


@pytest.mark.parametrize(
    ("language", "text"),
    [
        ("en", "Two people talk between 14:00 and 16:30 [c1]."),
        ("en", "Two people talk before 16:30 [c1]."),
        ("fr", "Deux personnes discutent entre 14:00 et 16:30 [c1]."),
        ("fr", "De 14 h à 16 h 30, deux personnes discutent [c1]."),
        ("ar", "شخصان يتحدثان بين الساعة 14:00 والساعة 16:30 [c1]."),
    ],
)
def test_the_asked_period_may_be_restated_when_the_recording_ends_earlier(language, text):
    known = facts(make_plan(language, question=ASKED[language]))  # planned until 16:00
    assert problems(text, known) == []


@pytest.mark.parametrize(
    "text",
    [
        "A person leaves at 16:30 [c2].",  # a time of the question is not an observation
        "Two people talk between 14:00 and 17:30 [c1].",
        "Two people talk at 14:00 and 16:30 [c1].",
    ],
)
def test_a_time_of_the_question_is_not_the_time_of_an_event(text):
    known = facts(make_plan(question=ASKED["en"]))
    assert "Not found in the cited clips" in " ".join(problems(text, known))


def test_a_clip_that_only_looks_similar_proves_nothing():
    # Found by image similarity alone: no caption, no event, no inspection.
    blank = clip(2, 60, None, found_by=["dense_visual"])
    known = facts(clips=[clip(), blank])
    assert "Nothing describes c2" in " ".join(problems("A person walks past [c2].", known))
    assert "Nothing describes c2" in " ".join(problems("Two people talk [c1][c2].", known))
    assert problems("Two people talk [c1].", known) == []


@pytest.mark.parametrize(
    ("changes", "notes"),
    [
        (dict(found_by=["dense_visual", "sql_events"]), {}),
        (dict(found_by=["dense_visual"], verified=True), {}),
        (dict(found_by=["dense_visual"]), {"c2": ["A person walks past the doors."]}),
    ],
)
def test_an_event_or_an_inspection_is_enough_without_a_caption(changes, notes):
    known = facts(clips=[clip(), clip(2, 60, None, **changes)], notes=notes)
    assert problems("A person walks past [c2].", known) == []


def test_a_count_the_model_chose_is_not_forced_on_the_question():
    # Two people wear a dark top: a count of dark tops is not the count of one of them.
    known = facts(make_plan(kind="Q2"), counts=[CountFact(6, frozenset({"c1"}))])
    reasons = " ".join(problems("Two people talk [c1].", known))
    assert "only if those events are exactly what is asked" in reasons
    assert "State the event count" not in reasons


def test_count_belongs_to_its_own_clips():
    known = facts(counts=[CountFact(7, frozenset({"c1"}))])
    assert problems("There were 7 entries [c1].", known) == []
    assert "7" in " ".join(problems("There were 7 entries [c2].", known))


# --- agent -----------------------------------------------------------------


def ranked(plan, count=None, score=0.03):
    candidate = dict(
        producer_version="test/0.1",
        candidate_id=uuid4(),
        rank=1,
        **clip(score=score).model_dump(exclude={"id", "found_by", "caption", "candidate_id"}),
        found_by=[dict(retriever="bm25", rank=1, score=1.0)],
    )
    return RankedResults.model_validate(
        dict(
            producer_version="test/0.1",
            query_id=QUERY,
            plan=plan,
            candidates=[candidate],
            count=count,
        )
    )


def ask(llm, plan=None, count=None, calibration=None, score=0.03, **options):
    plan = plan or make_plan()
    results = ranked(plan, count, score)
    captions = {results.candidates[0].candidate_id: "Two people talk."}
    agent = AnswerAgent(llm, calibration=calibration, limits=AgentLimits())
    return agent.answer(QUERY, plan, (), results, captions, **options)


def test_model_sees_the_camera_clock_and_name():
    llm = ScriptedLLM("Two people talk at 14:23:15 [c1].")
    assert ask(llm, cameras={CAM: "Entrance"}).status == AnswerStatus.ANSWERED
    shown = json.loads(llm.seen[0][1].content)["evidence"][0]
    assert shown["t_start_abs"] == "2026-12-17T14:23:15+01:00" and shown["camera"] == "Entrance"

    llm = ScriptedLLM("Two people talk at 14:23 [c1].")
    answer = ask(llm, make_plan(time_range=None), timezone="Africa/Tunis")
    assert answer.status == AnswerStatus.ANSWERED


def test_correction_lists_the_problems_and_is_used():
    llm = ScriptedLLM("Two people talk at 15:59 [c1].", "Two people talk at 14:23 [c1].")
    assert ask(llm).text == "Two people talk at 14:23 [c1]."
    assert "15:59" in llm.seen[1][-1].content


def test_uncited_sentence_is_removed_after_the_correction():
    text = "Two people talk [c1]. They seem to be friends."
    answer = ask(ScriptedLLM(text, text))
    assert answer.status == AnswerStatus.ANSWERED and answer.text == "Two people talk [c1]."


def test_false_value_is_never_published():
    answer = ask(ScriptedLLM("They talk at 15:59 [c1].", "They talk at 15:58 [c1]."))
    assert answer.status == AnswerStatus.EVIDENCE_ONLY
    assert answer.failure == AnswerFailure.INVALID_ANSWER and len(answer.other_evidence) == 1


def test_supported_part_survives_a_failed_correction():
    class Failing(ScriptedLLM):
        def chat(self, messages, **options):
            if self.seen:
                raise LLMError(LLMErrorCode.UNAVAILABLE, "down")
            return super().chat(messages, **options)

    answer = ask(Failing("Two people talk [c1]. They are friends."))
    assert answer.status == AnswerStatus.ANSWERED and answer.text == "Two people talk [c1]."


def test_zero_count_abstains_without_a_model_call():
    llm = ScriptedLLM()
    answer = ask(llm, make_plan("fr", "Q2"), count=0)
    assert answer.status == AnswerStatus.NOT_FOUND and llm.seen == []
    assert answer.text == MESSAGES[AnswerStatus.NOT_FOUND]["fr"]
    assert answer.count == 0


def test_known_count_cannot_be_answered_not_found():
    llm = ScriptedLLM("NOT_FOUND", "There were 4 entries [c1].")
    answer = ask(llm, make_plan(kind="Q2"), count=4)
    assert (answer.status, answer.count) == (AnswerStatus.ANSWERED, 4)
    assert "count is 4" in llm.seen[1][-1].content
    assert answer.citations[0].candidate_id is not None  # linked to its R05 result


ANY_PERSON = dict(event_types=[], subjects=[{"class": "person"}])


@pytest.mark.parametrize("vague", [ANY_PERSON, dict(actions=["walks towards the camera"])])
def test_a_total_of_other_events_is_never_the_answer(vague):
    """Measured on HallSeg (23 Dec 2026): 19 events of four types for 6 passages."""
    llm = ScriptedLLM("There were 19 entries [c1].", "NOT_FOUND")
    answer = ask(llm, make_plan(kind="Q2", **vague), count=19)
    assert (answer.status, answer.count) == (AnswerStatus.NOT_FOUND, None)
    assert "sql_count" not in json.loads(llm.seen[0][1].content)
    assert "Call query_events first" in llm.seen[1][-1].content


def test_no_event_at_all_is_still_a_zero_count():
    llm = ScriptedLLM()
    answer = ask(llm, make_plan(kind="Q2", **ANY_PERSON), count=0)
    assert (answer.status, answer.count, llm.seen) == (AnswerStatus.NOT_FOUND, 0, [])


# --- lines, zones and tracks given with the question -----------------------

DOOR = NamedArea(CAM, "line", UUID(int=20), "Door 5")


def scene(*clips, records=()):
    items = tuple(EvidenceItem.model_validate(c.model_dump(exclude={"id"})) for c in clips)
    return Scene((DOOR,), ToolResult(evidence=items, records=tuple(records)))


LEAVING = scene(
    clip(2, 60, "Two people are at the gate."),
    records=[("person, upper black", "14:24:20 EXIT Door 5")],
)


def test_the_model_sees_the_tracks_apart_and_may_quote_their_times():
    llm = ScriptedLLM("Someone in black leaves by door 5 at 14:24:20 [c2].")
    answer = ask(llm, scene=LEAVING, cameras={CAM: "Entrance"})
    assert (answer.status, answer.citations[0].id) == (AnswerStatus.ANSWERED, "c2")
    shown = json.loads(llm.seen[0][1].content)
    assert shown["areas"] == [{"camera": "Entrance", "line": "Door 5"}]
    assert [c["id"] for c in shown["evidence"]] == ["c1"]
    assert [c["id"] for c in shown["tracks"]] == ["c2"]
    assert shown["tracks"][0]["tracking"] == "person, upper black; 14:24:20 EXIT Door 5"


def test_a_time_that_tracking_did_not_measure_is_still_refused():
    llm = ScriptedLLM("Someone leaves at 14:26 [c2].", "Someone leaves at 14:24 [c2].")
    assert ask(llm, scene=LEAVING).text == "Someone leaves at 14:24 [c2]."


def test_a_track_that_no_search_found_is_not_shown_as_a_result():
    for text in ("Two people talk [c1].", "NOT_FOUND"):
        answer = ask(ScriptedLLM(text, text), scene=LEAVING)
        assert "c2" not in {c.id for c in answer.other_evidence}
    # A search result that is also a listed track stays one.
    answer = ask(ScriptedLLM("NOT_FOUND", "NOT_FOUND"), scene=scene(clip()))
    assert [c.id for c in answer.other_evidence] == ["c1"]


def test_the_planned_count_ignores_a_line_named_in_the_question():
    def shown(question):
        llm = ScriptedLLM("There were 4 entries [c1].", "There were 4 entries [c1].")
        ask(llm, make_plan(kind="Q2", question=question), count=4, scene=LEAVING)
        return json.loads(llm.seen[0][1].content)

    assert shown("How many people came in?")["sql_count"] == 4
    assert "sql_count" not in shown("How many people came in by DOOR 5?")


@pytest.mark.parametrize(
    ("question", "given"),
    [
        ("How many people came in or left after 3 pm?", True),
        ("Combien de personnes sont entrées et sorties ?", True),
        ("How many people came in and then left?", False),
        ("Combien de personnes sont sorties après être entrées ?", False),
        ("Après 15h, combien de personnes sont entrées puis sorties ?", False),
        ("كم شخصا دخل ثم خرج؟", False),
    ],
)
def test_a_sum_of_events_is_not_the_count_of_a_sequence(question, given):
    when = make_plan().time_range.model_dump() | {
        "expression": next((w for w in ("after 3 pm", "Après 15h") if w in question), None)
    }
    llm = ScriptedLLM("There were 4 [c1].", "There were 4 [c1].")
    types = dict(event_types=["ENTRY", "EXIT"], time_range=when)
    ask(llm, make_plan(kind="Q2", question=question, **types), count=4)
    assert ("sql_count" in json.loads(llm.seen[0][1].content)) == given


def test_a_colour_that_tracking_could_not_read_does_not_make_a_zero():
    black = dict(subjects=[{"class": "person", "upper_colour": "black"}])
    llm = ScriptedLLM("NOT_FOUND", "NOT_FOUND")
    answer = ask(llm, make_plan(kind="Q2", **black), count=0, scene=LEAVING)
    assert llm.seen and answer.count is None
    # Nobody was followed in this period, or no colour is asked: a real zero.
    for plan, given in (
        (make_plan(kind="Q2", **black), scene()),
        (make_plan(kind="Q2"), LEAVING),
    ):
        llm = ScriptedLLM()
        assert ask(llm, plan, count=0, scene=given).count == 0 and llm.seen == []


@pytest.mark.parametrize(
    ("result", "replies", "expected"),
    [
        (dict(count=2, refined=True), ["2 entries [c1]."], (AnswerStatus.ANSWERED, 2)),
        (dict(count=2, refined=True), ["NOT_FOUND", "NOT_FOUND"], (AnswerStatus.NOT_FOUND, None)),
        (dict(count=2), ["2 entries [c1].", "4 entries [c1]."], (AnswerStatus.ANSWERED, 4)),
    ],
)
def test_a_refined_count_may_correct_the_planned_one(result, replies, expected):
    item = EvidenceItem.model_validate(clip().model_dump(exclude={"id"}))
    tool = FixtureSearch(ToolResult(evidence=(item,), **result))
    plan = make_plan(kind="Q2")
    llm = ScriptedLLM(("search_chunks", {"text": "entries"}), *replies)
    agent = AnswerAgent(llm, limits=AgentLimits())
    answer = agent.answer(QUERY, plan, [tool], ranked(plan, 4), None)
    assert (answer.status, answer.count) == expected


def test_only_counting_answers_carry_a_count():
    assert ask(ScriptedLLM("Two people talk [c1].")).count is None


def test_empty_reply_is_not_an_answer():
    assert ask(ScriptedLLM("", " ")).status == AnswerStatus.EVIDENCE_ONLY


# --- confidence ------------------------------------------------------------


def labelled(n=60):
    """Right answers come with higher scores; a few are deliberately mislabelled."""
    return [
        LabelledAnswer(
            Signals(0.01 + 0.0005 * i, 1 + i % 3, i % 5 == 0), (i >= n // 2) ^ (i % 13 == 0)
        )
        for i in range(n)
    ]


def test_calibration_orders_answers_and_abstains_below_the_threshold(tmp_path):
    samples = labelled()
    model = fit(samples, version="t1", dataset="synthetic", ranker="rrf")
    scores = [model.confidence(s.signals) for s in samples]
    labels = [s.correct for s in samples]
    assert scores[-1] > 0.6 > 0.4 > scores[0]
    assert calibration_error(scores, labels) < 0.15
    path = tmp_path / "calibration.json"
    path.write_text(model.model_dump_json(), encoding="utf-8")
    assert Calibration.load(path) == model

    text = "Two people talk [c1]."
    sure = ask(ScriptedLLM(text), calibration=model, score=0.04)
    assert sure.status == AnswerStatus.ANSWERED and sure.confidence > model.abstain_below
    unsure = ask(ScriptedLLM(text), calibration=model, score=0.005)
    assert unsure.status == AnswerStatus.NOT_FOUND and unsure.confidence is None
    assert len(unsure.other_evidence) == 1


def test_confidence_stays_empty_without_calibration_or_for_counts():
    assert ask(ScriptedLLM("Two people talk [c1].")).confidence is None
    model = fit(labelled(), version="t1", dataset="synthetic", ranker="rrf")
    answer = ask(
        ScriptedLLM("There were 4 entries [c1]."),
        make_plan(kind="Q2"),
        count=4,
        calibration=model,
        score=0.001,
    )
    assert answer.status == AnswerStatus.ANSWERED and answer.confidence is None


@pytest.mark.parametrize("samples", [labelled(10), [s for s in labelled(200) if s.correct]])
def test_calibration_refuses_insufficient_data(samples):
    with pytest.raises(ValueError, match="Calibration needs"):
        fit(samples, version="t1", dataset="synthetic", ranker="rrf")


# --- long periods ----------------------------------------------------------


def hours(*starts, level="HOUR", length=3600):
    return [summary(s, s + length, level, summary_id=UUID(int=1000 + s + length)) for s in starts]


def long_plan(end, language="en"):
    return ranged(0, end, question_type="Q3", aggregation="summary", language=language)


def test_overview_starts_coarse_fills_finer_and_reports_gaps():
    tens = hours(0, 3600, 7200, 7800, level="TEN_MINUTES", length=600)
    kit = toolkit(long_plan(5 * 3600), summaries=Summaries(*hours(0, 3600), *tens))
    overview = kit.overview()
    assert [i.t_start for i in overview.items] == [0, 3600, 7200, 7800]
    assert overview.gaps == ((T0 + timedelta(seconds=8400), T0 + timedelta(hours=5)),)


def test_overview_goes_coarser_when_there_are_too_many_summaries():
    tens = hours(*range(0, 7200, 240), level="TEN_MINUTES", length=240)
    kit = toolkit(long_plan(7200), summaries=Summaries(*tens, *hours(0, 3600)))
    assert [i.t_end - i.t_start for i in kit.overview().items] == [3600, 3600]


def test_overview_is_only_for_period_summaries():
    assert toolkit(summaries=Summaries(*hours(0))).overview() is None
    assert toolkit(long_plan(7200)).overview() is None


def test_agent_reads_the_overview_then_looks_closer():
    tens = hours(3600, level="TEN_MINUTES", length=600)
    kit = toolkit(long_plan(4 * 3600, "fr"), summaries=Summaries(*hours(0, 3600), *tens))
    closer = {
        "level": "TEN_MINUTES",
        "t_start_abs": (T0 + timedelta(hours=1)).isoformat(),
        "t_end_abs": (T0 + timedelta(hours=2)).isoformat(),
    }
    llm = ScriptedLLM(
        ("get_summary", closer),
        "Une personne est entrée vers 10:00 [c1].\nUne autre est sortie entre 11:00 et 11:10 [c3].",
    )
    answer = AnswerAgent(llm).answer(QUERY, kit.plan, kit.tools(), overview=kit.overview())
    assert answer.status == AnswerStatus.ANSWERED
    assert [c.id for c in answer.citations] == ["c1", "c3"]
    assert answer.text.endswith("Aucun résumé n'est disponible pour : 12:00 – 14:00.")


def test_without_any_summary_nothing_is_concluded():
    kit = toolkit(long_plan(7200), summaries=Summaries())
    llm = ScriptedLLM("NOT_FOUND", "NOT_FOUND")
    answer = AnswerAgent(llm).answer(QUERY, kit.plan, (), overview=kit.overview())
    assert answer.status == AnswerStatus.FAILED


def test_observation_from_a_tool_supports_the_text():
    tool = FixtureSearch(ToolResult({"observation": "3 boxes are visible."}, (clip(),)))
    llm = ScriptedLLM(("search_chunks", {"text": "boxes"}), "Two people carry 3 boxes [c1].")
    answer = AnswerAgent(llm).answer(QUERY, make_plan(), [tool])
    assert answer.status == AnswerStatus.ANSWERED


# --- PostgreSQL ------------------------------------------------------------


def test_postgres_summaries_respect_the_scope(database):
    _, video_id = make_job(database)
    with database.begin() as session:
        camera_id = session.get(Video, video_id).camera_id
        stored = [
            summary(start, start + 3600, level, summary_id=uuid4()).model_copy(
                update=dict(
                    video_id=video_id,
                    camera_id=camera_id,
                    child_chunk_ids=[f"{video_id}-000001"],
                )
            )
            for start, level in ((3600, "HOUR"), (0, "HOUR"), (0, "DAY"))
        ]
        for item in stored:
            save_summary(session, item)
    store = PostgresSummaries(database)
    scope = SearchScope(frozenset({camera_id}), frozenset({REV}))
    assert [s.t_start for s in store.find(SummaryLevel.HOUR, scope)] == [0, 3600]
    late = SearchScope(scope.camera_ids, scope.revision_ids, T0 + timedelta(hours=1), None)
    assert [s.t_start for s in store.find(SummaryLevel.HOUR, late)] == [3600]
    assert store.find(SummaryLevel.HOUR, SearchScope(frozenset(), scope.revision_ids)) == []
    assert store.find(SummaryLevel.HOUR, SearchScope(scope.camera_ids, frozenset())) == []
    assert store.get(REV, stored[0].summary_id) == stored[0]
    assert store.get(uuid4(), stored[0].summary_id) is None
