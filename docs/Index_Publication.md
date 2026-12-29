# P15 publication foundation and catalogue

## Scope and live boundary

This delivers staged revision metadata, a transactional publisher and a PostgreSQL implementation of R04's existing `Catalogue` interface. It uses the unchanged P01 `IndexValidationResult` and P03 publication callback. It introduces no public publish endpoint, provider requests, model inference, scheduler or environment flag for bypassing validation.

**One [real recording](Team_Testing.md#successful-real-recording) reached publication.** Gheith Mahmoud’s [P14 validator](Index_Validation.md) checks stored P13 entries, source records, summaries and evidence. The [full runtime](Full_Processing_Pipeline.md) registers its finalize factory and all preceding stages, and the consumer binds `ValidatedRevisionPublisher` to each admitted claim. All configured uploads are fenced. A configuration-ready, explicitly queued recording can now execute this path; the [replacement tests](Full_Processing_Pipeline.md#disposable-lifecycle-checks) use synthetic stage results.

The publisher checks validation, identities, source snapshot, claim and stage state inside the completion transaction; it does not itself inspect Qdrant/BM25. Standalone runner defaults remain inert. The [normal investigator](Investigation_Runtime.md) is already wired and can report unavailable data before publication; real archive evidence requires a successfully published revision. Synthetic test receipts are never installed as application indexes.

## Durable metadata

[Migration 0008](../migrations/versions/0008_publication_catalogue.py) adds two application tables without changing the frozen processing schema.

| Record | Purpose |
| --- | --- |
| `index_revisions` | One revision per job, a recording/camera/source/configuration/timeline snapshot, lifecycle state, validation result and publication history timestamps. |
| `published_indexes` | One current revision pointer per recording, with a composite foreign key enforcing revision ownership. |

A revision is `staged` until publication. Staged describes visibility, independent of whether its job is waiting, running or failed. Successful publication changes it to `published`. Replacing it changes the old revision to `superseded`. Deletion changes the active revision to `revoked` and removes the pointer before object deletion starts.

The database enforces one published revision per recording, consistent recording/revision ownership, and a positive matching validation record before a published or superseded state. Application publication also revalidates all P01 checks. Source hash, bucket/key, camera, timeline and configuration revision are captured without credentials. The existing job retains the effective configuration snapshot.

[Explicit Process registration](../backend/src/recallcam_backend/services/indexing_jobs.py) stages the revision in the same transaction as the job, stages, outbox and audit. Duplicate Process requests keep their existing behavior. Existing jobs are backfilled as staged metadata only. A legacy `succeeded` job does not automatically acquire a published pointer. Retry retains the same revision, and a new reprocess creates a separate job/revision. Historical rows remain until recording deletion; [worker cleanup](Index_Cleanup.md) removes inventoried superseded artifacts.

Apply the migration through the normal Compose migration service before running the new application code. It is additive and does not publish or re-index existing recordings. Downgrading drops the new catalogue metadata and pointers while retaining the existing jobs and recordings. Treat a downgrade as loss of publication history, requiring deliberate migration handling once real publication is enabled.

## Transactional publication

[ValidatedRevisionPublisher](../worker/src/recallcam_worker/publication.py) is an internal callable bound to the same `Claim` as `DurableCheckpoints`. Its intended invocation is the P03 finalization callback inside the checkpoint transaction. Do not call it and commit independently. It returns `True` only after preparing the pointer switch and audit event in that transaction.

1. Recheck the active, unexpired claim under the recording/job locks and require the exact `JobContext`.
2. Revalidate the P01 result, requiring all checks passed for this video and revision.
3. Require every preceding stage succeeded and the final stage running. P03 additionally requires the final durable batch checkpoint and complete progress.
4. Require the staged source/configuration/timeline still match the ready recording, with no newer revision request.
5. Mark the old revision superseded, publish the replacement and change the pointer. The partial unique index and recording lock serialize replacements.
6. Record `video.index_published` against the video so the administrative audit uses its existing readable recording name.
7. Let P03 complete the stage, job and attempt in the same PostgreSQL transaction.

Any exception rolls back the pointer, lifecycle changes, validation and audit. Readers keep seeing the previous committed revision until the replacement and job success commit together. A failed or interrupted replacement does not hide an earlier valid revision. A lost claim, changed source, invalid receipt or incomplete stage cannot switch the pointer.

## Catalogue handoff to Boutheina and Ons

[PostgresCatalogue](../backend/src/recallcam_backend/query/catalogue.py) implements the callable already consumed by R04/R09. Each call opens a fresh read transaction. `load_catalogue(session)` is also available for explicitly managed read sessions and selects scalar values to avoid returning stale ORM identity-map attributes.

```python
from recallcam_backend.query.catalogue import PostgresCatalogue

catalogue = PostgresCatalogue(session_factory)
snapshot = catalogue()  # existing R04 Catalogue and RecordingState dataclasses
```

The FastAPI lifespan provides the callable as `app.state.catalogue`. Consumers can inject it into their existing `catalogue` dependency when their real search adapters are ready. It is a repository adapter, not a new API route or authorization grant. R04 still checks the caller's current permissions, camera scope and every returned hit.

A recording is searchable only when it is ready and has a published revision whose job succeeded and whose source/configuration/camera/timeline snapshot still matches. A newer waiting, running or failed job leaves that old published revision available. Archived cameras remain in the catalogue under the existing access policy. Unpublished recordings have a `None` pointer. R04 consequently returns `INDEX_UNAVAILABLE` when no published revision covers the query, and drops stale evidence after replacement or deletion.

## Deletion and remaining cleanup

The [shared deletion path](../shared/src/recallcam_shared/recording_deletion.py) revokes publication while holding the recording lock, in the same transaction as deletion intent. This applies to manual deletion and worker retention. Storage failure cannot make the recording searchable again after that intent commits. Removing the recording cascades through jobs, revision metadata and publication pointers.

The [P15 cleanup extension](Index_Cleanup.md) inventories P13 destinations before writes, fences configured producers and removes registered vectors/BM25 entries, revision objects and derived rows in the worker. Manual/retention deletion waits for outstanding index cleanup; the publisher schedules retired revisions. [Production registration](Full_Processing_Pipeline.md) is now implemented, with manual acceptance pending; a revoked pointer alone never counts as physical cleanup.

## Verification

[Publication tests](../tests/test_publication.py) use a disposable migrated PostgreSQL database with synthetic validation receipts and stage manifests. They cover staging, legacy-job backfill, migration downgrade/upgrade, invalid validation, source/timeline/config mismatches, stale claims, incomplete stages, atomic rollback, replacement visibility across separate connections, deletion, failed purge, database ownership constraints, archived cameras, fresh reads and R04 scope/result filtering.

The [queue HTTP tests](../tests/test_indexing_api.py) also check that Process stages publication metadata. No model or real index is used. Run `python scripts/check.py` for the full required local pipeline. Results are recorded in [Feature status](Feature_Status.md). Real P14 validation, live publication, physical vector/lexical cleanup and real archive search remain unverified and disabled.

18 December 2026: the full local pipeline passed on macOS ARM64 with 635 tests, including 19 publication cases. Ruff, Black, all 37 frozen contracts, migrations through 0008, schema drift, frontend production compilation, service checks and disposable cleanup passed. The publication tests additionally exercised migration downgrade/upgrade and backfill, real concurrent readers on separate PostgreSQL connections, forged validation rejection and R04 filtering against the database catalogue. No live model, actual vector/lexical index or application publication was exercised. Windows execution remains unverified for this foundation.

Development rollout on 18 December 2026: migration 0008 was applied to the already running local Compose database. Its existing job received one staged revision record. The database and catalogue check returned zero publication pointers and zero searchable recordings. No processing job or live publication was started.
