"""R03 `find_sequence`: ordered events on one track or camera within a time window.

The PostgreSQL store must agree with the fixture store. The database tests use the
`query_events` v2 corpus and run on the migrated test database (RECALLCAM_TEST_DATABASE_URL).
"""

from uuid import UUID

import pytest
from test_event_query_v2 import MEMORY
from test_event_query_v2 import store as v2_store  # noqa: F401  (pytest fixture)
from test_hybrid_retrieval import SCOPE

from recallcam_backend.query.retrieval import EventQuery, SequenceQuery
from recallcam_shared.contracts.enums import EventType


def kind(*types: str, **filters) -> EventQuery:
    return EventQuery(event_types=tuple(EventType(t) for t in types), **filters)


def number(event_id: UUID) -> int:  # fixture events end with their number
    return int(str(event_id)[-1])


# Corpus (t in seconds): 1 ENTRY track 57 (3), 2 ENTRY 58 (12), 3 EXIT 59 (34),
# 4 DWELL 57 in the waiting area (5-50), 5 LOITERING 59 (32-38), 6 ENTRY 57 (36).
SEQUENCES = {
    "entry then dwell, 10 min": (
        SequenceQuery((kind("ENTRY"), kind("DWELL")), 600),
        [[1, 4]],
    ),
    "entry then dwell, 1 s": (SequenceQuery((kind("ENTRY"), kind("DWELL")), 1), []),
    "same track enters twice": (
        SequenceQuery((kind("ENTRY"), kind("ENTRY")), 60),
        [[1, 6]],
    ),
    "loitering then exit": (
        SequenceQuery((kind("LOITERING"), kind("EXIT")), 10),
        [[5, 3]],
    ),
    "entry then exit, same track": (SequenceQuery((kind("ENTRY"), kind("EXIT")), 60), []),
    "entry then exit, same camera": (
        SequenceQuery((kind("ENTRY"), kind("EXIT")), 60, same_track=False),
        [[1, 3], [2, 3]],
    ),
    "three steps": (
        SequenceQuery((kind("ENTRY"), kind("DWELL"), kind("ENTRY")), 60),
        [[1, 4, 6]],
    ),
    "named zone then named line": (
        SequenceQuery(
            (
                kind("DWELL", zone_names=("waiting area",)),
                kind("ENTRY", line_names=("Entrée portes vitrées",)),
            ),
            60,
        ),
        [[4, 6]],
    ),
    "confident loitering only": (
        SequenceQuery((kind("LOITERING", min_confidence=0.5), kind("EXIT")), 10),
        [],
    ),
}


def numbers(matches) -> list[list[int]]:
    return [[number(e.event_id) for e in m.events] for m in matches]


@pytest.mark.parametrize("name", list(SEQUENCES))
def test_fixture_store_sequences(name):
    query, expected = SEQUENCES[name]
    assert numbers(MEMORY.sequences(query, SCOPE, 20)) == expected


def test_limit_and_bounds():
    query, _ = SEQUENCES["entry then exit, same camera"]
    assert numbers(MEMORY.sequences(query, SCOPE, 1)) == [[1, 3]]
    assert MEMORY.sequences(query, SCOPE, 0) == []
    with pytest.raises(ValueError, match="2 to 4 steps"):
        SequenceQuery((kind("ENTRY"),), 60)
    with pytest.raises(ValueError, match="within_seconds"):
        SequenceQuery((kind("ENTRY"), kind("EXIT")), 0)


@pytest.mark.parametrize("name", list(SEQUENCES))
def test_postgres_matches_fixture_store(v2_store, name):  # noqa: F811  (pytest fixture)
    query, expected = SEQUENCES[name]
    live = v2_store.sequences(query, SCOPE, 20)
    assert live == MEMORY.sequences(query, SCOPE, 20)
    assert numbers(live) == expected
