"""R09 track tools: search_tracks, count_chosen_tracks, find_sequence, get_track and the
given scene.

One synthetic minute. Someone with a green print and blue trousers comes in at 5 s, alone,
and at 25 s next to someone in black. Someone in red comes in at 45 s. No index or model runs.
"""

from datetime import timedelta
from uuid import UUID

import pytest
from pydantic import ValidationError
from test_agent_tools import (
    QUERY,
    AnswerAgent,
    Captions,
    ScriptedLLM,
    at,
    call,
    catalogue,
    cite,
    ranged,
    toolkit,
)
from test_event_query_v2 import CONFIGURATIONS, ZONE
from test_event_query_v2 import MEMORY as NAMED_EVENTS
from test_hybrid_retrieval import (
    BASE,
    CAM,
    CONFIG,
    LINE,
    REV,
    T0,
    VIDEO,
    chunk_id,
    payload,
    plan,
    span,
)

from recallcam_backend.query.authorization import RecordingState
from recallcam_backend.query.retrieval import EventRetriever, HybridSearch
from recallcam_backend.query.retrieval.memory import InMemoryEventStore, InMemoryTrackStore
from recallcam_backend.query.tools import ToolError
from recallcam_backend.query.tools import toolkit as toolkit_module
from recallcam_backend.query.tools.tracks import Followed, as_one_person
from recallcam_shared.contracts.answer import AnswerStatus
from recallcam_shared.contracts.perception import Event, Track

CHUNKS = [payload(i) for i in range(6)]
CAPTIONS = [
    "A person in a dark T-shirt with a green print and blue trousers walks in.",
    None,
    "A person with a green print and blue trousers walks in. Another one stands by the door.",
    "Nobody is walking; a person in black waits.",
    "A person in a red jacket walks in.",
    "A white car stops.",
]
BLACK = [{"class": "person", "upper_colour": "black"}]


def followed(number, start, end, cls="person", **colours) -> Track:
    colours |= {f"{name}_confidence": 0.9 for name in list(colours)}
    ids = dict(video_id=VIDEO, camera_id=CAM, index_revision_id=REV, track_id=number)
    return Track.model_validate(
        BASE | ids | {"class": cls, "confidence": 0.9, "attributes": colours} | span(start, end)
    )


def event(number, kind, track_id, t, **area) -> Event:
    return Event(
        **BASE,
        video_id=VIDEO,
        camera_id=CAM,
        index_revision_id=REV,
        event_id=UUID(int=number),
        event_type=kind,
        track_id=track_id,
        t=t,
        t_abs=T0 + timedelta(seconds=t),
        confidence=0.9,
        chunk_ids=[chunk_id(VIDEO, int(t // 10))],
        configuration_id=CONFIG,
        **(area or {"line_id": LINE}),
    )


ALONE = followed(1, 0, 10, lower_colour="blue")  # P08 could not read the T-shirt
BESIDE = followed(2, 20, 30, upper_colour="black", lower_colour="blue")
IN_BLACK = followed(3, 22, 34, upper_colour="black", lower_colour="black")
FRAGMENT = followed(4, 23, 25)
IN_RED = followed(5, 40, 50, upper_colour="red", lower_colour="black")
CAR = followed(6, 50, 60, "car", colour="white")
TRACKS = [ALONE, BESIDE, IN_BLACK, FRAGMENT, IN_RED, CAR]
EVENTS = [
    event(1, "ENTRY", 1, 5),
    event(2, "ENTRY", 2, 25),
    event(3, "ENTRY", 3, 27),
    event(4, "ZONE_ENTER", 3, 32, zone_id=ZONE),
    event(5, "ENTRY", 5, 45),
]


def asked_for(start, end, **changes):
    """A period without the subject and the event type of the shared test plan."""
    return ranged(start, end, **(dict(subjects=[], event_types=[]) | changes))


def kit(current=None, read=None, tracks=TRACKS, events=EVENTS, captions=CAPTIONS):
    store = InMemoryEventStore(CHUNKS, events, tracks, CONFIGURATIONS)
    return toolkit(
        current or asked_for(0, 60),
        read,
        HybridSearch(events=EventRetriever(store)),
        tracks=InMemoryTrackStore(tracks, events),
        captions=captions and Captions(CHUNKS, captions),
    )


def listed(tools, **arguments):
    """Clips of `search_tracks`, numbered as the agent does."""
    result = call(tools, "search_tracks", **arguments)
    return [cite(item, n) for n, item in enumerate(result.evidence, start=1)]


def starts(result) -> list[float]:
    return [item.t_start for item in result.evidence]


# --- query_events: lines, zones, durations, distinct tracks ------------------


def named(**arguments):
    tools = toolkit(asked_for(0, 60), search=HybridSearch(events=EventRetriever(NAMED_EVENTS)))
    return call(tools, "query_events", **arguments)


@pytest.mark.parametrize(
    ("arguments", "count"),
    [
        ({"event_types": ["ENTRY"], "line": "front door"}, 3),
        ({"event_types": ["DWELL"], "zone": "Waiting area"}, 1),
        ({"event_types": ["DWELL", "LOITERING"], "min_duration_seconds": 30}, 1),
        ({"event_types": ["ENTRY"], "count": "tracks"}, 2),  # track 57 enters twice
    ],
)
def test_events_are_counted_by_line_zone_duration_and_track(arguments, count):
    result = named(**arguments)
    assert result.count == count and result.refined and result.evidence


def test_empty_filters_are_not_filters():
    result = named(event_types=["ENTRY"], line=" ", zone="", min_duration_seconds=0)
    assert result.count == 3 and not result.refined
    assert "line" not in result.content and "zone" not in result.content


@pytest.mark.parametrize(
    ("arguments", "why"),
    [
        ({"event_types": ["ZONE_ENTER"], "line": "Front door"}, "Only ENTRY, EXIT are recorded"),
        ({"event_types": ["ENTRY"], "zone": "Waiting area"}, "are recorded with a zone"),
        ({"event_types": ["ENTRY"], "min_duration_seconds": 5}, "recorded with a duration"),
        ({"event_types": ["ENTRY"], "line": "Back door"}, "Known: Front door"),
    ],
)
def test_a_filter_that_matches_nothing_is_an_error_not_a_zero(arguments, why):
    with pytest.raises(ToolError, match=why):
        named(**arguments)


# --- search_tracks -----------------------------------------------------------


def test_tracks_come_with_exact_times_facts_and_captions():
    result = call(kit(), "search_tracks")
    assert starts(result) == [0, 20, 22, 40, 50] and result.count is None
    assert result.records[0] == ("person, upper unknown, lower blue", "10:00:05 ENTRY Front door")
    assert result.records[1][-1] == "also in view: person, upper black, lower black"
    assert "10:00:32 ZONE_ENTER Waiting area" in result.records[2]
    first = result.evidence[0]
    assert first.caption == CAPTIONS[0] and first.clip.chunk_ids == [CHUNKS[0].chunk_id]
    assert (first.t_start, first.t_end, first.score) == (0, 10, None)


def test_an_unknown_colour_is_possible_and_another_colour_is_not():
    assert starts(call(kit(), "search_tracks", subjects=BLACK)) == [0, 20, 22]
    # The question's own subjects always apply. The model can only add to them.
    asked = asked_for(0, 60, subjects=BLACK)
    assert starts(call(kit(asked), "search_tracks")) == [0, 20, 22]
    blue = [{"class": "person", "lower_colour": "blue"}]
    assert starts(call(kit(asked), "search_tracks", subjects=blue)) == [0, 20]
    red = [{"class": "person", "upper_colour": "red"}]
    assert starts(call(kit(asked), "search_tracks", subjects=red)) == [0]


def test_tracks_are_cut_to_the_asked_period():
    result = call(kit(asked_for(25, 45)), "search_tracks")
    assert [(e.t_start, e.t_end) for e in result.evidence] == [(25, 30), (25, 34), (40, 45)]
    assert result.records[0][1] == "10:00:25 ENTRY Front door"
    assert starts(call(kit(), "search_tracks", min_duration_seconds=11)) == [22]


def test_a_long_list_says_where_it_continues():
    many = [followed(n, n, n + 6, upper_colour="black") for n in range(20)]
    result = call(kit(tracks=many, events=[]), "search_tracks")
    assert len(result.evidence) == 16 and result.content["more_from"].startswith("2026-12-17T10:00")
    # With too many people, those who certainly match come first.
    unread = [followed(n + 50, n, n + 6) for n in range(20)]
    some = call(kit(tracks=[*many[:3], *unread], events=[]), "search_tracks", subjects=BLACK)
    assert len(some.evidence) == 3 and "unknown colour" in some.content["not_listed"]


def test_a_period_is_needed_to_read_tracks():
    for current in (plan(subjects=[]), asked_for(0, 90_000)):
        tools = toolkit(current, tracks=InMemoryTrackStore(TRACKS, EVENTS))
        with pytest.raises(ToolError, match="shorter period"):
            call(tools, "search_tracks")
    with pytest.raises(ToolError, match="not configured"):
        call(toolkit(asked_for(0, 60)), "search_tracks")


def test_without_captions_only_tracks_with_events_can_be_cited():
    result = call(kit(captions=None), "search_tracks")
    assert starts(result) == [0, 20, 22, 40]  # the car has no event, so no known chunk
    assert all(e.caption is None and e.clip.chunk_ids for e in result.evidence)


# --- count_chosen_tracks -----------------------------------------------------


def choose(tools, clips, tracks, others=(), kind="ENTRY", **more):
    arguments = {"event_type": kind, "tracks": tracks, "other_tracks": list(others)}
    return call(tools, "count_chosen_tracks", clips, **arguments, **more)


def test_the_count_of_chosen_tracks_comes_from_sql():
    tools = kit()
    clips = listed(tools)
    result = choose(tools, clips, ["c1", "c2"], ["c3", "c4"], line="Front door")
    assert result.count == 2 and result.refined and starts(result) == [0, 20]
    assert result.content["tracks"] == ["c1", "c2"] and result.content["line"] == "Front door"
    # No chosen track has this event: a real zero, once everyone who has it was judged.
    assert choose(tools, clips, ["c1"], ["c3"], "ZONE_ENTER").count == 0


def test_no_count_until_every_track_with_the_event_is_judged():
    tools = kit()
    clips = listed(tools)
    with pytest.raises(ToolError, match=r"other_tracks: c3, c4\..*c4 \(person, upper red"):
        choose(tools, clips, ["c1", "c2"])
    # Tracks which were never listed cannot be judged.
    tools = kit()
    clips = listed(tools, **at(0, 15))
    with pytest.raises(ToolError, match="3 tracks with ENTRY are not listed yet.*10:00:20"):
        choose(tools, clips, ["c1"])
    # Someone in another colour than the asked one needs no judgement.
    tools = kit(asked_for(0, 60, subjects=BLACK))
    assert choose(tools, listed(tools), ["c1", "c2"], ["c3"]).count == 2


@pytest.mark.parametrize("wrong", [["c1", "c3"], ["c1", "c2", "c3"]])
def test_someone_filmed_next_to_the_person_is_not_counted_with_them(wrong):
    """The caption of c3 also mentions the green print, worn by c2."""
    tools = kit()
    clips = listed(tools)
    others = [i for i in ("c2", "c3", "c4") if i not in wrong]
    with pytest.raises(ToolError, match=r'different people: .*with tracks \["c1", "c2"\]'):
        choose(tools, clips, wrong, others)
    assert choose(tools, clips, wrong, others, several_people=True).count == len(wrong)


@pytest.mark.parametrize(
    ("tracks", "others", "why"),
    [
        (["c9"], [], "c9 is not a track"),
        (["c1", "c2"], ["c2", "c3", "c4"], "c2: in tracks or in other_tracks, not in both"),
    ],
)
def test_wrong_ids_are_explained(tracks, others, why):
    tools = kit()
    with pytest.raises(ToolError, match=why):
        choose(tools, listed(tools), tracks, others)


def test_the_planned_event_type_still_applies():
    tools = kit(asked_for(0, 60, event_types=["EXIT"]))
    with pytest.raises(ToolError, match="limited to"):
        choose(tools, listed(tools), ["c1"])


def test_two_tracks_in_one_clip_cannot_be_told_apart():
    twins = [followed(n, 0, 10, upper_colour="black") for n in (1, 2)]
    tools = kit(tracks=twins, events=[event(1, "ENTRY", 1, 5)])
    with pytest.raises(ToolError, match="Several tracks share c1"):
        choose(tools, listed(tools)[:1], ["c1"])


def test_captions_of_people_filmed_alone_decide_who_is_the_person():
    alone, beside, black = Followed(ALONE), Followed(BESIDE, (IN_BLACK,)), Followed(IN_BLACK)
    crowd = {"a": alone, "b": beside, "c": Followed(IN_BLACK, (BESIDE,))}
    assert as_one_person(["a", "b"], crowd) == ["a", "b"]
    assert as_one_person(["a", "c"], crowd) == ["a", "b"]
    # The detail is certain on two people dressed differently: the question is about both.
    both = {"a": alone, "b": beside, "c": black}
    assert as_one_person(["a", "b", "c"], both) == ["a", "b", "c"]
    # No certain caption: tracks in view at once are still two people.
    assert len(as_one_person(["b", "c"], crowd)) == 1


# --- find_sequence ------------------------------------------------------------


CAME_IN = {"event_type": "ENTRY", "line": "front door"}
WENT_OUT = {"event_type": "EXIT"}
IN_ZONE = {"event_type": "ZONE_ENTER", "zone": "Waiting area"}


def follow(tools, *steps, **more):
    return call(tools, "find_sequence", steps=list(steps), **more)


def test_events_in_order_are_found_on_one_track_and_counted():
    result = follow(kit(), CAME_IN, IN_ZONE)
    assert (result.count, result.refined, starts(result)) == (1, True, [22])
    assert result.content["found"] == [
        "10:00:27 ENTRY Front door, then 10:00:32 ZONE_ENTER Waiting area"
    ]
    assert result.records[0] == (
        "person, upper black, lower black",
        "10:00:27 ENTRY Front door",
        "10:00:32 ZONE_ENTER Waiting area",
        "also in view: person, upper black, lower blue",
    )
    assert "note" not in result.content


def test_the_order_and_the_time_limit_matter():
    turned = follow(kit(), IN_ZONE, CAME_IN)
    assert turned.count == 0 and not turned.evidence and "new track" in turned.content["note"]
    assert follow(kit(), CAME_IN, IN_ZONE, within_seconds=4).count == 0
    assert follow(kit(), CAME_IN, IN_ZONE, within_seconds=5).count == 1


def test_every_pair_is_given_for_different_people():
    events = [*EVENTS, event(6, "EXIT", 3, 33), event(7, "EXIT", 1, 7)]
    result = follow(kit(events=events), CAME_IN, WENT_OUT, same_track=False)
    assert result.count == 3 and result.content["found"][1:] == [
        "10:00:25 ENTRY Front door, then 10:00:33 EXIT Front door",
        "10:00:27 ENTRY Front door, then 10:00:33 EXIT Front door",
    ]


def test_different_people_need_a_time_limit(monkeypatch):
    result = follow(kit(), IN_ZONE, CAME_IN, same_track=False)
    assert (result.count, starts(result)) == (1, [22, 40])
    assert "never say it is the same person" in result.content["note"]
    monkeypatch.setattr(toolkit_module, "SEQUENCE_SECONDS", 10)
    assert follow(kit(), IN_ZONE, CAME_IN, same_track=False).count == 0
    assert follow(kit(), IN_ZONE, CAME_IN, same_track=False, within_seconds=20).count == 1


def test_hesitating_at_the_edge_of_a_zone_is_one_visit():
    area = {"zone_id": ZONE}
    hesitates = [
        event(1, "ZONE_ENTER", 3, 30, **area),
        event(2, "ZONE_EXIT", 3, 31, **area),
        event(3, "ZONE_ENTER", 3, 32, **area),
        event(4, "EXIT", 3, 33),
    ]
    assert follow(kit(events=hesitates), IN_ZONE, WENT_OUT).count == 1
    # Going out and coming back twice is twice, in the one clip of that track.
    paces = [event(n, "EXIT" if n % 2 else "ENTRY", 3, 22 + 2 * n) for n in range(1, 5)]
    twice = follow(kit(events=paces), WENT_OUT, CAME_IN)
    assert twice.count == 2 and starts(twice) == [22] and len(twice.content["found"]) == 2


def test_a_step_filters_who_does_it_before_events_are_paired():
    red = {"subjects": [{"class": "person", "upper_colour": "red"}]}
    events = [*EVENTS, event(6, "EXIT", 3, 33), event(7, "EXIT", 5, 46)]
    pairs = follow(kit(events=events), IN_ZONE, WENT_OUT | red, same_track=False)
    assert pairs.content["found"][0].endswith("then 10:00:46 EXIT Front door")
    # The question's own subjects apply to every step.
    asked = asked_for(0, 60, subjects=red["subjects"])
    assert follow(kit(asked, events=events), CAME_IN, WENT_OUT).content["found"] == [
        "10:00:45 ENTRY Front door, then 10:00:46 EXIT Front door"
    ]


def test_an_unknown_colour_is_shown_but_not_counted():
    events = [*EVENTS, event(6, "ZONE_ENTER", 1, 8, zone_id=ZONE)]
    black = follow(kit(asked_for(0, 60, subjects=BLACK), events=events), CAME_IN, IN_ZONE)
    assert black.count == 1 and starts(black) == [0, 22]
    assert "1 of them may be someone else" in black.content["note"]
    only = follow(kit(asked_for(0, 20, subjects=BLACK), events=events), CAME_IN, IN_ZONE)
    assert only.count is None and starts(only) == [0]  # possible, so not a zero


def test_a_sequence_must_hold_a_planned_event_type():
    assert follow(kit(asked_for(0, 60, event_types=["ENTRY"])), CAME_IN, IN_ZONE).count == 1
    with pytest.raises(ToolError, match="limited to"):
        follow(kit(asked_for(0, 60, event_types=["STOP"])), CAME_IN, IN_ZONE)


def test_a_step_cannot_be_about_something_the_question_excludes():
    people, car = kit(asked_for(0, 60, subjects=BLACK)), {"subjects": [{"class": "car"}]}
    with pytest.raises(ToolError, match="subjects already apply"):
        follow(people, CAME_IN, IN_ZONE | car)
    assert follow(people, CAME_IN, IN_ZONE | {"subjects": BLACK}).count == 1
    assert follow(kit(), CAME_IN, IN_ZONE | car).count == 0  # nothing excluded: a real zero


@pytest.mark.parametrize(
    ("step", "why"),
    [
        ({"event_type": "ZONE_ENTER", "zone": "Sofa"}, "Known: Waiting area"),
        ({"event_type": "ENTRY", "zone": "Waiting area"}, "are recorded with a zone"),
        ({"event_type": "ENTRY", "min_duration_seconds": 5}, "recorded with a duration"),
    ],
)
def test_a_wrong_step_is_an_error_not_a_zero(step, why):
    with pytest.raises(ToolError, match=why):
        follow(kit(), CAME_IN, step)


def test_the_agent_answers_with_the_count_and_the_times_of_a_sequence():
    counting = dict(question_type="Q2", aggregation="count", event_types=["ENTRY", "ZONE_ENTER"])
    question = "How many people came in, then went to the waiting area?"
    tools = kit(asked_for(0, 60, question=question, language="en", search_text=None, **counting))
    text = "One person came in at 10:00:27 and reached the area at 10:00:32 [c3]."
    llm = ScriptedLLM(("find_sequence", {"steps": [CAME_IN, IN_ZONE]}), text)
    answer = AnswerAgent(llm).answer(QUERY, tools.plan, tools.tools(), scene=tools.scene())
    assert (answer.status, answer.count, answer.text) == (AnswerStatus.ANSWERED, 1, text)
    assert [c.t_start for c in answer.citations] == [22]


def test_a_sequence_needs_a_period_and_two_to_four_steps():
    with pytest.raises(ToolError, match="shorter period"):
        follow(
            toolkit(plan(subjects=[]), tracks=InMemoryTrackStore(TRACKS, EVENTS)), CAME_IN, IN_ZONE
        )
    for steps in ([CAME_IN], [CAME_IN] * 5):
        with pytest.raises(ValidationError):
            follow(kit(), *steps)


# --- get_track ---------------------------------------------------------------


def test_one_track_can_be_followed_clip_by_clip():
    tools = kit()
    clips = listed(tools)
    result = call(tools, "get_track", clips, evidence_id="c3")
    assert [(e.t_start, e.caption) for e in result.evidence[1:]] == [
        (20, CAPTIONS[2]),
        (30, CAPTIONS[3]),
    ]
    assert result.records[1:] == (
        ("10:00:27 ENTRY Front door",),
        ("10:00:32 ZONE_ENTER Waiting area",),
    )
    assert result.evidence[0].clip == clips[2].clip and len(result.records[0]) == 4
    with pytest.raises(ToolError, match="not a track"):
        call(tools, "get_track", clips, evidence_id="c8")


def test_a_deleted_recording_is_not_followed():
    state = [RecordingState(VIDEO, CAM, "ready", REV)]
    tools = kit(read=lambda: catalogue(state[0]))
    clips = listed(tools)
    state[0] = RecordingState(VIDEO, CAM, "deleting", REV)
    with pytest.raises(ToolError):
        call(tools, "get_track", clips, evidence_id="c1")
    with pytest.raises(ToolError):
        choose(tools, clips, ["c1", "c2"], ["c3", "c4"])
    with pytest.raises(ToolError):
        follow(tools, CAME_IN, IN_ZONE)


# --- the scene given with the question ---------------------------------------


def test_a_short_period_comes_with_its_areas_and_tracks():
    scene = kit().scene()
    assert [(a.kind, a.name) for a in scene.areas] == [
        ("line", "Front door"),
        ("zone", "Waiting area"),
    ]
    assert starts(scene.tracks) == [0, 20, 22, 40, 50]
    assert starts(kit(asked_for(12, 18)).scene().tracks) == []  # read, and nobody was followed


def test_a_long_period_or_a_crowd_comes_without_tracks():
    assert kit(asked_for(0, 10_000)).scene().tracks is None
    crowd = [followed(n, n, n + 6, upper_colour="black") for n in range(20)]
    assert kit(tracks=crowd, events=[]).scene().tracks is None
    assert toolkit(asked_for(0, 60)).scene().tracks is None  # no track store
