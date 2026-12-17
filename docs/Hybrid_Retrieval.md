# R03 hybrid retrieval (partial)

Owner: Boutheina (R03). Code: [`query/retrieval/`](../backend/src/recallcam_backend/query/retrieval/). Input: a [`QueryPlan`](Query_Contracts.md) from [R02](Query_Planning.md) and a `SearchScope`. Output: one ranked list per retriever. Fusion, expansion, reranking and routing belong to R05.

## Retrievers

| Retriever | Component | Needs (owner) |
| --- | --- | --- |
| `dense_visual` | `DenseRetriever` over the visual collection | Query text encoder and visual vectors, P10 (Gheith Mahmoud) |
| `dense_caption` | `DenseRetriever` over caption vectors | Text encoder and caption collection, P13 (Gheith Mahmoud) |
| `dense_summary` | `DenseRetriever(kind="summary")` | Summary collection, P12/P13 (Ons, Gheith Mahmoud) |
| `bm25` | `LexicalRetriever` | Lexical index, P13 (Gheith Mahmoud) |
| `sql_events` | `EventRetriever` (search + count) | Event and track tables, P08/P09 (Ali) |

The adapters these components call are the protocols in [`ports.py`](../backend/src/recallcam_backend/query/retrieval/ports.py). Index payloads use the P01 [`IndexPayload`](../shared/src/recallcam_shared/contracts/indexing.py). Hits are `RetrievalHit` records: retriever, rank, score, video, camera, revision, chunks, summary and event IDs, recording and absolute times.

## Rules

- **Scope on every path.** `SearchScope` (camera set, published revisions, optional time window) is passed to each adapter as a hard filter and checked again on the returned hits. An empty camera or revision set searches nothing. R04 will build the scope from access rights; `SearchScope.for_plan` intersects the plan's cameras with the authorized cameras.
- **No silent gaps.** A retriever that is not configured, or has no text or event filter to use, is listed in `skipped` with the reason instead of returning an empty result.
- **Compatible embedding spaces.** A dense search refuses to run when the query encoder's `embedding_space` differs from the collection's.
- **Events.** Event types and subjects filter events by the event's own time. Each event is attached to the chunk that contains its timestamp. Counts use distinct event IDs, so events listed in overlapping chunks count once. Subject matching ([`matching.py`](../backend/src/recallcam_backend/query/retrieval/matching.py)) requires every requested colour and carried object; an unset (uncertain) colour never matches. The SQL adapter must reproduce these rules.
- **Search text.** The planner's `search_text`, otherwise a description composed from subjects and actions.

## Fixture implementations

[`memory.py`](../backend/src/recallcam_backend/query/retrieval/memory.py) provides a hashing encoder, an in-memory vector index, BM25 and an event store over P01 records. They exist for integration and tests only. The hashing encoder shares words, not meaning: no retrieval quality can be measured with it.

## Status

- 17 December 2026 · `tests/test_hybrid_retrieval.py` passed (17 tests) on a synthetic corpus, outside Docker. Ruff and Black passed.
- Not yet implemented: Qdrant, lexical and PostgreSQL adapters (waiting for P09/P10/P13 outputs), visual-retrieval tests, R04 authorization rules, R05 fusion. Recall@5 is not measured.
