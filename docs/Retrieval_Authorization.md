# R04 retrieval authorization (partial)

Owner: Boutheina (R04). Code: [`query/authorization.py`](../backend/src/recallcam_backend/query/authorization.py). Consumers: [R03 retrievers](Hybrid_Retrieval.md) receive the scope; R05/R09 re-check hits before returning evidence.

## Two checks

1. **Before searching: `build_scope(caller, plan, catalogue)`.** The caller must be active and hold `queries:create` and `evidence:read`. Planned cameras must be accessible (`UNKNOWN_CAMERA`). The scope contains the planned or all accessible cameras, the published revision of every `ready` recording on those cameras, and the plan's time window. No published revision gives `INDEX_UNAVAILABLE`, never an empty answer that looks like "nothing happened".
2. **Before returning: `filter_visible(hits, scope, catalogue)`** with a fresh catalogue snapshot. Hits are dropped, with a reason, when they fall outside the scope (`out_of_scope`), their recording is no longer `ready` or changed camera (`recording_unavailable`), or their revision is no longer the published one (`stale_revision`). This covers deletion, retention and reprocessing that happen during a query.

## Decisions to confirm with the team

- Every role with `footage:read` sees every camera. There is no per-camera assignment in the current schema; add it in `authorized_cameras` if the team introduces one.
- Archived (inactive) cameras stay searchable, because archiving only blocks new uploads and the library still shows archived footage.
- Only `ready` recordings with a published revision are searchable. `RecordingState.published_revision_id` stays `None` until P15 (Mohamed Elgheith) records published revisions.

## Status

- 17 December 2026 · `tests/test_retrieval_authorization.py` passed (19 tests) on synthetic catalogue snapshots, outside Docker. Ruff and Black passed.
- Not yet implemented: loading the catalogue from PostgreSQL (needs the P15 revision table), query audit records (R13, Ons), and the FastAPI route (R08/R12).
