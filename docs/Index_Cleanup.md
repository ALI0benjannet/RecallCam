# P15 index retirement and recording deletion

This extends [publication](Index_Publication.md), [P13](Text_Indexes.md) and the
shared deletion path for the specification's P6 requirement. The [full runtime](Full_Processing_Pipeline.md)
now connects P14 and claim-bound publication. P12 and P14 share the saved recording
timezone. The [team receipt](Team_Testing.md#successful-real-recording) covers one real publication.

## Inventory and producer fencing

Migration `0014_index_cleanup` adds `index_collections` (revision/collection pairs)
and `index_cleanup_tasks` (one lifecycle/retry record per registered revision).
P13's existing naming helpers provide visual, caption, summary and BM25 targets;
cleanup never guesses names from today's configuration or drops shared collections.
No endpoint/credential is stored. The configured Qdrant endpoint must keep identifying
the same logical store; moving stores requires an explicit data migration.

The configured P13 factory calls `writer.register_index_targets()` before external
writes and uses `FencedIndex`. Each adapter operation holds P03's recording lock and
checks the live claim, active stage and registered destination. The claim is checked
again afterward. Model inference stays outside the transaction. Deletion waits for
an in-flight upsert; late producers cannot recreate points after it commits.
Malformed existence responses or unconfirmed deletion completion fail closed.

`FencedStorage` protects uploads through `writer.artifact_write()`. The configured
P06/P08/P10/P11/P12/P13/P14 factories all use it in the production runtime.
Direct unfenced component calls are test/development boundaries. Production stage
and claim-bound publisher registration is implemented; full acceptance remains
pending. P01 contracts are unchanged.

P13 was not globally enabled before this migration; no existing managed points are
assumed/backfilled. Earlier experimental/manual collections must be inventoried
explicitly before adoption. Arbitrary external data is not automatically discovered.

## Deletion and replacement

1. FastAPI commits the existing deletion intent: revoke publication, invalidate
   processing claims and remove historical answer content. Retention uses the same
   path. Results stay unavailable even if physical cleanup encounters an outage.
2. Pending index cleanup prevents the shared purge from removing recording metadata.
   `DELETE /api/videos/{id}` returns **202** with `{"status":"pending"}`. The UI
   reports a request and shows the existing deleting state, not successful physical
   completion. FastAPI performs no Qdrant request. Unindexed recordings retain their
   existing synchronous prefix purge and **204** completion response.
3. The media worker removes points using both video and revision filters, the private
   `videos/{id}/indexes/{revision}/` object prefix, and that revision's PostgreSQL
   tracks/events/captions/summaries. It then records completion. Failed/staged
   revisions are eligible only when their recording is being deleted.
4. After all registered revisions are cleaned, the shared purge removes the complete
   recording prefix and metadata. Cascades remove jobs, measurements, destinations
   and tasks. Failures preserve the durable tombstone/task for retry.

The transactional publisher schedules a previous revision when replacing its pointer;
cleanup becomes visible only after that transaction commits. A current pointer blocks
cleanup even if lifecycle metadata is inconsistent. Superseded cleanup preserves the
original video, current revision, catalogue/validation history and publication audit.
It deletes only retired vectors, objects and derived rows.

Previously issued private links retain their existing TTL limitations. Intent is
not an object-store capability revocation. Automatic recording retention stays
opt-in; already committed deletion intent continues if the policy is turned off.

## Recovery and worker lifecycle

The worker scans up to 20 due records per pass at `INDEX_CLEANUP_INTERVAL_SECONDS=10`
(1–300). Registered active revisions are not eligible just because their task exists.
This PostgreSQL maintenance scan follows the retention pattern; no new indexing queue
is introduced. FastAPI and standby start no cleanup thread.

Recording locks serialize producers, publication and cleanup across worker processes.
Idempotent external operations can repeat after partial success or database rollback.
Failures store a safe error, attempt count and exponential delay capped at 300 seconds.
Raw provider errors, response bodies and credentials are not logged/stored. Completion
audits `video.index_revision_cleaned` and the existing recording deletion event.
Interrupted shutdown leaves durable work to retry.

## Verification

[Disposable lifecycle checks](Full_Processing_Pipeline.md#disposable-lifecycle-checks) exercise replacement, manual deletion and actual retention sweeps with isolated PostgreSQL, Redis, object storage and Qdrant. The earlier component results below retain their original scope.

[Focused checks](../tests/test_index_cleanup.py) cover inventory, producer fences,
current pointer protection, scoped cleanup, retention/manual deletion, outages,
backoff, multiple revisions, API 202 responses, cascades and separate PostgreSQL
connections racing an upsert with deletion. Throwaway Qdrant collections verify
that other recordings/revisions survive. Claims and publication receipts are
synthetic. On 20 December 2026 the full local gate passed on macOS ARM64/Linux
containers: **1,143 passed, two skipped**, Ruff/Black, 37 unchanged processing
contracts, migration 0014 upgrade/schema drift and dependency-ordered downgrade
round trip, offline worker runtime, service/storage checks, frontend typecheck and
production build, and disposable cleanup. Real Qdrant deletion was exercised with
throwaway points; PostgreSQL lock contention used a disposable isolated schema.
Environment key parity and changed documentation links passed. The small frontend
response/copy change was typechecked/built; no authenticated deletion browser
walkthrough, real footage indexing, native model inference or live publication was run.

After integrating P14 main `67d0c3d`, the complete gate passed again: **1,152 passed, two skipped**, including the P14 validation/publication regressions, all 37 contracts, migration/schema checks, frontend typecheck/build and disposable cleanup. Configured finalization uses the upload fence and closes its Qdrant client. These are component/synthetic publication checks, not activation of the application pipeline.
