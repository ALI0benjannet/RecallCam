# R03 hybrid retrieval (partial)

Owner: Boutheina (R03). Code: [`query/retrieval/`](../backend/src/recallcam_backend/query/retrieval/). Input: a [`QueryPlan`](Query_Contracts.md) from [R02](Query_Planning.md) and a `SearchScope`. Output: one ranked list per retriever. Fusion, expansion, reranking and routing belong to R05.

## Retrievers

| Retriever | Component | Needs (owner) |
| --- | --- | --- |
| `dense_visual` | `DenseRetriever` over the visual collection | Query text encoder and visual vectors, P10 (Gheith Mahmoud) |
| `dense_caption` | `DenseRetriever` over caption vectors | Text encoder and caption collection, P13 (Gheith Mahmoud) |
| `dense_summary` | `DenseRetriever(kind="summary")` | Summary collection, P12/P13 (Ons, Gheith Mahmoud) |
| `bm25` | `LexicalRetriever` | Lexical index, P13 (Gheith Mahmoud) |
| `sql_events` | `EventRetriever` (search + count) over [`PostgresEventStore`](../backend/src/recallcam_backend/query/retrieval/postgres.py) | P09 `events` and P08 `tracks` tables (Ali), **implemented** |

The adapters these components call are the protocols in [`ports.py`](../backend/src/recallcam_backend/query/retrieval/ports.py). Index payloads use the P01 [`IndexPayload`](../shared/src/recallcam_shared/contracts/indexing.py). Hits are `RetrievalHit` records: retriever, rank, score, video, camera, revision, chunks, summary and event IDs, recording and absolute times.

## Rules

- **Scope on every path.** `SearchScope` (camera set, published revisions, optional time window) is passed to each adapter as a hard filter and checked again on the returned hits. An empty camera or revision set searches nothing. R04 will build the scope from access rights; `SearchScope.for_plan` intersects the plan's cameras with the authorized cameras.
- **No silent gaps.** A retriever that is not configured, or has no text or event filter to use, is listed in `skipped` with the reason instead of returning an empty result.
- **Compatible embedding spaces.** A dense search refuses to run when the query encoder's `embedding_space` differs from the collection's.
- **Events.** Event types and subjects filter events by the event's own time. Each event is attached to the chunk that contains its timestamp. Counts use distinct event IDs, so events listed in overlapping chunks count once. Subject matching ([`matching.py`](../backend/src/recallcam_backend/query/retrieval/matching.py)) requires every requested colour and carried object; an unset (uncertain) colour never matches. The SQL adapter must reproduce these rules.
- **Search text.** The planner's `search_text`, otherwise a description composed from subjects and actions.

## PostgreSQL event store

[`PostgresEventStore`](../backend/src/recallcam_backend/query/retrieval/postgres.py) implements the event port over the P09 `events` table joined to P08 `tracks` on `(index_revision_id, video_id, track_id)`, as Ali's [handoff](Events.md#handoffs) describes. It applies the same rules as the fixture store:

- Scope filters on camera, published revision (R04) and the event's own time `t_abs`, end exclusive. An empty scope runs no query.
- SQL narrows subject filters on the indexed class and colour columns. The final check reuses `matching.subject_matches` on the stored P01 `Track`, so carried objects and the "unset colour never matches" rule are identical to the fixtures.
- Counts are distinct `event_id`s, so overlapping chunks count once. Without subject filters, the count is a single SQL `count(DISTINCT event_id)`.
- PostgreSQL has no chunk table yet: P06 keeps chunks in object-storage manifests, and Gheith Mahmoud has proposed `chunks` and `frames` tables. Without a `chunk_lookup`, a match shows the event's own span with a 5-second margin (clipped at the recording start) and cites every chunk of the event. Such windows fuse with each other in R05, but not with dense hits of the same chunk. With a lookup, events are grouped by the chunk containing their instant, exactly as the fixture store does.

The port's `EventMatch` now carries the cited chunks and a window instead of a chunk payload, so both stores fit it.

## Structured event queries (query_events v2, R03 layer)

Mohamed Elgheith's tools proposal (shared with the team on 23 December 2026) asks for exact queries over the P09 events, P08 tracks and P07 lines and zones we already store. This is the R03 part; exposing it to the agent is R09 (Ons, [Agent tools](Agent_Tools.md)).

`EventQuery` (all optional; empty means no filter):

| Field | Meaning |
| --- | --- |
| `event_types`, `subjects` | as before |
| `line_names`, `zone_names` | names given in the camera's P07 configuration, case-insensitive; any version of the camera's configuration (a renamed line keeps its ID); an unknown name matches nothing |
| `tracks` | `TrackRef(video_id, track_id)`: track numbers restart in every recording |
| `min_duration_seconds` | events with an end (STOP, DWELL, LOITERING) lasting at least that long |
| `min_confidence` | P09 event confidence |

`EventStore` methods, implemented by the PostgreSQL and fixture stores with the same rules (`matching.py`):

- `count`: distinct events, as before, now with the new filters;
- `count_tracks`: distinct P08 tracks with a matching event, "how many different people". The same person on two cameras, or re-tracked after an occlusion, counts more than once;
- `count_by(query, scope, by, timezone)`: distinct events per `camera`, `event_type` or local `hour`;
- `areas(scope)`: named lines and zones of each camera's latest configuration, for the agent to offer valid names.

Tests: `tests/test_event_query_v2.py` (11 queries on the fixture store, the same on PostgreSQL, distinct tracks, groups and areas). The [search diagnostic](Retrieval_Evaluation.md#search-diagnostic-r02r05-on-the-local-index) now shows the scope's areas and the structured counts of the plan's event filters.

Exposed to the agent since 24 December 2026 (R09, Ons: [tracks, lines and zones](Agent_Tools.md#tracks-lines-and-zones)): `query_events` takes `line`, `zone`, `min_duration_seconds` and `count: "events" | "tracks"`; `count_chosen_tracks` uses the `tracks` filter; the areas are given with the question. `min_confidence` and `group_by` are not offered to the model.

## Track search (search_tracks and get_track, R03 layer)

Priority 1 and 2 of the same proposal, over the P08 `tracks` table: find people or vehicles by visible appearance with exact filters, then follow one of them. No new model; no identification (principle P1: appearance only).

`TrackQuery` (all optional): `subjects` (same `SubjectFilter` and rules as events: every requested colour and carried object; an unset colour never matches), `min_duration_seconds` (the track's own span), `min_confidence`.

`TrackStore` methods, implemented by `PostgresTrackStore` and `InMemoryTrackStore` with the shared rules in `matching.py`:

- `search(query, scope, limit)`: tracks of authorized cameras and published revisions whose span overlaps the scope window, earliest first. Each `TrackMatch` carries the track (class, span, attributes) and, as evidence, the IDs of its events and their chunks;
- `count(query, scope)`: matching tracks (one person seen on two cameras, or re-tracked, counts more than once);
- `get(TrackRef, scope)`: one track and its events in scope, earliest first (`TrackTimeline`), or None outside the caller's scope.

Limits: P08 tracks cite no chunks, so a track with no event has its span but no cited chunk in this layer. R09 finds the chunks of a span in the P11 caption rows, one per final chunk (`CaptionStore.during`). `PostgresTrackStore.search` reads every track of the period before it applies the filters and the limit, so R09 bounds the period. Trajectory boxes (`TrackObservation`) stay in object-storage manifests and are not read.

Tests: `tests/test_track_search.py` (10 queries on the fixture store, the same on PostgreSQL; scope window, limit, unauthorized scope, timelines). The search diagnostic shows `structured.tracks` (count and first tracks) when the plan has subjects. Exposed to the agent as `search_tracks` and `get_track` since 24 December 2026 ([R09](Agent_Tools.md#tracks-lines-and-zones)); there, a colour that P08 left unset is possible instead of never matching.

## Event sequences (find_sequence, R03 layer)

Priority 3 of the same proposal: deterministic ordered event search, such as "ENTRY then DWELL within 10 minutes", with no video scan and no model.

`SequenceQuery(steps, within_seconds, same_track=True)`: 2 to 4 steps, each an `EventQuery` (types, subjects, named lines and zones, tracks, duration, confidence), and a window of at most 24 hours. `EventStore.sequences(query, scope, limit)` returns `SequenceMatch`es (one event per step, in step order), earliest first. Rules, shared in `matching.find_sequences` so both stores agree:

- each event is at or after the previous one, and no event is used twice in one occurrence;
- the last event is at most `within_seconds` after the first;
- `same_track`: every event on the same P08 track (same recording); otherwise the same camera, any track. Following a person across cameras is Q5 (`follow_person`), not this;
- each event of the first step starts at most one occurrence, completed with the earliest event of each next step. This is a bounded predicate list, not arbitrary SQL: each step is one filtered event query.

Tests: `tests/test_find_sequence.py` (9 sequences on the `query_events` v2 corpus, the same on PostgreSQL; limit and bounds). The search diagnostic takes `--sequence ENTRY,DWELL [--within 600] [--any-track]` and shows `structured.sequence` within the question's scope. Exposed to the agent since 24 December 2026 (R09, Ons: [event sequences](Agent_Tools.md#event-sequences)) as `find_sequence(steps: [{event_type, line, zone, subjects, min_duration_seconds}], within_seconds, same_track)`. R09 chooses the tracks of each step before the search, and on one track counts only occurrences that do not overlap.

## Fixture implementations

[`memory.py`](../backend/src/recallcam_backend/query/retrieval/memory.py) provides a hashing encoder, an in-memory vector index, BM25 and an event store over P01 records. They exist for integration and tests only. The hashing encoder shares words, not meaning: no retrieval quality can be measured with it.

## Status

- 22 December 2026 · Since 21 December the R12 runtime (Mohamed Elgheith, `query/runtime.py` `configured_search`) builds this search on Gheith Mahmoud's Qdrant dense and lexical indexes and the PostgreSQL event store, so the chat uses the real R03 path. To see what each retriever returns on a local published recording, use the [search diagnostic](Retrieval_Evaluation.md#search-diagnostic-r02r05-on-the-local-index). It was checked on a migrated PostgreSQL database without an index (scope `INDEX_UNAVAILABLE`) and with the synthetic corpus (`tests/test_search_diagnostic.py`).
- 22 December 2026 · **First run on a real published recording** (Boutheina, local stack): CITIC-MTMC `capture3/HallWide.mp4` (163.776 s, SHA-256 matching the team manifest), the same footage as the [team receipt](Team_Testing.md), processed with `recallcam-baseline/3`, one entrance line across the bottom of the view (IN towards the hall), `gemini-3.5-flash-lite`. Questions: "When did a person enter the hall?", "Combien de personnes sont entrées aujourd'hui ?", "Find moments where someone sits on the sofa".
  - All five retrievers returned hits once the query encoders were warm: dense visual 21, dense caption 8, dense summary 3, BM25 7–8, events 2–4. The best candidate (10:00:08–10:00:18 local) was found by all four routed retrievers for the sofa question and by BM25 plus events for the entry question. Counting returned 2 entries (10:00:07 and 10:00:10), consistent with the two people in the capture; not checked frame by frame.
  - **Cold start.** On the first questions after the stack started, dense caption, summary and visual were all skipped ("retriever unavailable or incompatible") while the healthy encoder services were still loading their models (`QUERY_SERVICE_TIMEOUT_SECONDS=15`): the chat would silently answer from BM25 and events only. A warm-up or a longer first timeout is a deployment decision (Mohamed Elgheith). The diagnostic now prints the underlying error of a skipped retriever.
  - Observations for later tuning, not fixed here: the three summaries of this short recording cover the same window and score the same, so dense summary returns three identical candidates; event hits are ordered by time, so in RRF the earliest event outranks a more confident later one; with only a generic `person` subject and no event type, every person event joins the fusion and lifts windows that have nothing to do with the question (sofa question). Caption scores are close together (0.78–0.81), so E5 separates these chunks weakly.
  - Not a retrieval-quality figure: no labels yet. Recall@5 needs the R15 questions.
- 23 December 2026 · **Chunk lookup wired.** `configured_search` (`query/runtime.py`) now gives `PostgresEventStore` Gheith Mahmoud's `qdrant_chunk_lookup` over the query visual collection (every final chunk), then the caption collection. An event match is the published chunk that holds the event's instant, cited by that chunk only, instead of the event's own span ± 5 s citing every chunk of the event; events of one chunk become one candidate. Payloads of a published revision are cached in the process. Without `QUERY_VISUAL_COLLECTION` and `QUERY_CAPTION_COLLECTION` the store keeps the event span. Tested with a fake index (`tests/test_runtime_chunk_lookup.py`) and the existing PostgreSQL event-store tests. Rechecked on the CITIC capture3 HallWide recording with the search diagnostic ("When did a person enter the hall?"): the two ENTRY events, before two hits on their own spans (10:00:07–10:00:17 and 10:00:10–10:00:20 local), are now one hit on chunk `…-000001` (10:00:08–10:00:18) citing both events, the same window as dense visual, dense caption and BM25, and the top fused candidate is found by all four routed retrievers.
- 25 December 2026 · **Cold-start wait.** `HttpQueryEncoder` (`query/http_adapters.py`) now waits within `QUERY_ENCODER_WARMUP_TIMEOUT_SECONDS` (default 120 s) for a lazily loading encoder instead of skipping dense retrievers on the first question: it retries HTTP 429 (`Retry-After`) and client read timeouts, fails immediately on connection, 503, credential or identity errors, and does not repeat an exhausted wait across caption/summary (shared text encoder) or query rewrites. The wait is triggered by the actual dense retrieval, not a timer, startup probe or page load. `configured_search` (`query/runtime.py`) applies the setting and shares one text encoder for caption and summary. Tests cover busy/read-timeout retries, bounded waits, immediate failures and runtime composition; see [query embedding services](Query_Embedding_Services.md#startup-and-caches).
- 25 December 2026 · **Cold-start recheck on real cached encoders (Boutheina).** On Windows, after `docker compose down` and `up -d --build` (encoder services restarted, weights already cached), the very first question, through the search diagnostic ("Montre-moi les personnes avec un haut noir", capture3 HallWide), returned hits from all five retrievers: dense visual 21, dense caption 8, dense summary 3, BM25 8, SQL events 2. Before the wait (22-23 December), the first question skipped the three dense retrievers with "retriever unavailable or incompatible".

- 17 December 2026 · `tests/test_hybrid_retrieval.py` passed (17 tests) on a synthetic corpus, outside Docker. Ruff and Black passed.
- 19 December 2026 · `tests/test_event_store_database.py` passed (13 tests) on a migrated PostgreSQL 16 database (migrations up to `0011`), outside Docker: identical counts and event IDs to the fixture store for eight queries (all events, entries, exits, carried red backpack, black top entering, white car, an unknown trouser colour, car or suitcase), identical windows with a chunk lookup, overlapping chunks counted once, other revision, camera and time window excluded, and a Q2 count of 2 through R05 ranking. Full suite: 937 passed, 3 skipped; the one failure needs S3 object storage and fails without this change too.
- Not yet implemented: Qdrant and lexical adapters (waiting for P13), the chunk lookup (waiting for a chunk table or manifest reader from P06), wiring the PostgreSQL store into the R12 investigation, visual-retrieval tests on real vectors. Recall@5 is not measured, and event accuracy on real footage belongs to P09.
