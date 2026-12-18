# RecallCam feature status

Initial source review on 17 December 2026 at `613089b`. Later row notes supersede this baseline. No runtime checks were performed for this review. See [earlier verification results](Development.md#verification) for their limited scope.

Find a member or task ID below. **State** describes the code in this checkout. **Can start** identifies independent work. **Live integration needs** lists the inputs to check before connecting real data. Look up each upstream ID in the same tables for its owner. The [team work split](Team_Work_Split.md) defines responsibilities and full acceptance scope.

- **Planned** means no functional implementation recorded. A placeholder can exist.
- **Partial** means some code exists. The row identifies its limits.
- **Deferred last** means planned work explicitly scheduled after that member's other selected implementation features.
- **Implemented** means the listed scope exists in source. Runtime behavior remains unverified unless a result is recorded.
- **Verified** requires a dated result and evidence for the stated scope. Identify fixture-only checks separately.

The [P01 synthetic recording](../tests/contracts/fixtures/) is available for isolated processing and retrieval development. It contains linked metadata, no footage or working index. Other sample inputs are suggestions. A missing deliverable in this checkout says nothing about work on another branch.

## Application foundations

| Feature | State | Scope and evidence |
| --- | --- | --- |
| Accounts and roles | Implemented | [JWT login](../backend/src/recallcam_backend/routes/auth.py), [permissions](../backend/src/recallcam_backend/middleware.py), [user administration](../front/src/app/admin/users/page.tsx) and [account settings](../front/src/app/account/page.tsx). |
| Cameras and audit | Implemented | [Camera metadata](../backend/src/recallcam_backend/routes/cameras.py) and [administrative audit](../front/src/app/audit/page.tsx). Lines and zones are P07 (`camera.configuration_created`); query evidence audit is R13. |
| Recording library | Implemented | [Upload, metadata, thumbnail and private playback](Recording_Library.md). Upload alone creates no processing job. |
| Playback preparation | Implemented | [Explicit conversion](Playback_Preparation.md) and [media worker](../worker/src/recallcam_worker/playback.py). Successful conversion of a given file remains unverified. |
| Deletion and retention | Implemented | [Policy and preview](Recording_Retention.md), [worker sweep](../worker/src/recallcam_worker/retention.py) and [shared deletion](../shared/src/recallcam_shared/recording_deletion.py). Automatic retention defaults off. P15 covers future index cleanup. |
| Service indicators | Implemented | [API and worker presence](../backend/src/recallcam_backend/routes/services.py). A media heartbeat cannot establish indexing readiness. |

## Processing

The [database models](../shared/src/recallcam_shared/database/models.py) and [migrations](../migrations/versions/) include [indexing jobs and the dispatch outbox](Indexing_Queue.md) through migration 0005. Migration 0007 adds [summaries](Summaries.md). Five of the [seven stage handlers](../worker/src/recallcam_worker/stages/) raise `NotImplementedError`; the preparation and summary stages exist but are not registered. P03 leaves jobs queued until the real stages, effective settings and publisher are available. Follow the [worker order](Team_Work_Split.md#worker-sequence-and-ownership) even where two stages consume different inputs.

| ID | Owner | Feature and state | Can start | Live integration needs |
| --- | --- | --- | --- | --- |
| P01 | Mohamed Elgheith | **Verified** · [v1.0 contracts, schema and fixtures](Processing_Contracts.md) | Use the [handoffs](Processing_Contracts.md#stage-handoffs) across modules | [17 Dec 2026 · synthetic checks passed](Processing_Contracts.md#verification). Live producers and consumers remain with each stage owner |
| P02 | Mohamed Elgheith | **Implemented** · [explicit Process, durable jobs, Redis dispatch and queue UI](Indexing_Queue.md) | Use the [queue API](Indexing_Queue.md#api) and P01 messages in P03 | [17 Dec 2026 · PostgreSQL, Redis and fixture UI checks passed](Indexing_Queue.md#verification). P03 consumes the queue. P06 preparation is still pending |
| P03 | Mohamed Elgheith | **Implemented** · [single active job, checkpoint recovery and consumer presence](Worker_Orchestration.md) | [17 Dec 2026 · browser and database checks passed](Worker_Orchestration.md#verification) with synthetic recordings and test stages | P06 preparation, P07 camera revision, effective settings, real P08–P14 outputs and P15 publication before live execution |
| P04 | Mohamed Elgheith | **Implemented** · [local validation runner and agent instructions](CI_and_Deployment.md), Compose and portable settings | [17 Dec 2026 · integrated local pipeline passed 516 tests, builds, service checks and cleanup](CI_and_Deployment.md#verification-record). Hosted Actions deferred by team decision | Native inference endpoints and Windows deployment unverified. P03 reports indexing presence independently |
| P05 | Gheith Mahmoud | **Planned** · shared footage and camera-days | Document CITIC sources, licences and time mappings | Licensed source material and re-timed annotations for UCA/UCF-Crime. [MEVA sample](fixtures/meva-school-g420-v1.csv) covers a different dataset |
| P06 | Gheith Mahmoud | **Partial** · [probe, timeline, provisional chunks, candidate frames in checkpointed batches and a CV frame stream](Video_Preparation.md) | Perception can read [batch manifests](Video_Preparation.md#what-it-produces) of P01 `Chunk` and `FrameReference` records and the [5 FPS CV stream](Video_Preparation.md#cv-frame-stream-for-perception-p08) | Stage registration with the full pipeline and P15 (Mohamed Elgheith), [proposed chunk/frame tables](Video_Preparation.md#pending-and-proposals), P09 selection for final boundaries (Ali). [18 Dec 2026 · 31 tests with FFmpeg on generated clips; full local pipeline passed, 590 total](Video_Preparation.md#status) |
| P07 | Ali | **Verified** · [versioned lines and zones](Camera_Lines_and_Zones.md): editor, API, history and P02 snapshot capture | [17 Dec 2026 · unit, PostgreSQL integration and browser checks passed](Camera_Lines_and_Zones.md#verification) with a synthetic recording | P06 frame records to replace the thumbnail reference frame. P09 consumes the captured geometry |
| P08 | Ali | **Planned** · [perception](../worker/src/recallcam_worker/stages/perception.py) | Develop tracking and attributes against the P01 track shape on a known clip | P06 timestamped frames: the [5 FPS CV stream](Video_Preparation.md#cv-frame-stream-for-perception-p08) is available as a component; P06 stage registration is pending |
| P09 | Ali | **Planned** · events and frame selection | Draft activity, redundancy and detector-miss cases | P06 provisional frames, P07 geometry for zone events and P08 tracks |
| P10 | Gheith Mahmoud | **Planned** · [visual embeddings](../worker/src/recallcam_worker/stages/visual_embeddings.py) | Compare encoders and pool sample frames | P06/P09 finalized chunks and selected frames |
| P11 | Mohamed Elgheith | **Partial** · [HTTP VLM adapter and standalone captioning](VLM_Captions.md) for `qwen/qwen3-vl-4b` | [17 Dec 2026 · 43 focused tests and the full local pipeline passed, 559 total](VLM_Captions.md#verification) with mocked inference | Live stage registration and persistence pending P06 final frames/timestamps (Gheith Mahmoud), P08/P09 selected frames/context (Ali), effective model settings and a reachable VLM |
| P12 | Ons | **Partial** · [ten-minute, hour and day summaries, stored and checkpointed](Summaries.md) | Try the prompt on a served model | P06 final chunks (Gheith Mahmoud), P08/P09 tracks and events (Ali), P11 captions (Mohamed Elgheith), configured `LLM_MODEL_ID`. [17 Dec 2026 · synthetic and PostgreSQL tests passed](Summaries.md#status) |
| P13 | Gheith Mahmoud | **Planned** · [text embeddings](../worker/src/recallcam_worker/stages/text_embeddings.py) and indexes | Design vector and BM25 payloads | P10 vectors, P11 captions and P12 summaries with P01 references |
| P14 | Gheith Mahmoud | **Planned** · revision validation | Draft checks for missing or mismatched outputs | P13 index entries and matching source records, summaries and evidence |
| P15 | Mohamed Elgheith | **Planned** · [publication](../worker/src/recallcam_worker/stages/finalize.py) and reprocessing | Design atomic revision switch and cleanup | P14 successful validation for the exact revision, P02/P03 job state |
| P16 | Mohamed Elgheith | **Deferred last** · Stage 2 RTSP | Start after Mohamed Elgheith's other selected features; see [priority](Team_Work_Split.md#mohamed-elgheith-implementation-priority) | P02/P03 scheduling and recovery, P06 timeline continuity |
| P17 | Mohamed Elgheith | **Planned** · processing evaluation | Define measurements and failure scenarios | P05 representative footage and actual stage results with hardware and settings |

## Retrieval

The [query route](../backend/src/recallcam_backend/routes/queries.py) and its [workflow](Investigation_Chat.md) exist, but return HTTP 501 until a published index and an LLM are connected. The [agent tools](Agent_Tools.md) run on fixtures only. The [index adapters](../shared/src/recallcam_shared/indexes/) are placeholders. Live archive searches require P15 publication and R04 access checks.

| ID | Owner | Feature and state | Can start | Live integration needs |
| --- | --- | --- | --- | --- |
| R01 | Boutheina | **Partial** · [draft 0.1 query, ranking and moment contracts](Query_Contracts.md) | Use the [query fixtures](../tests/contracts/fixtures/query_plan.json) for R02–R05 and R06 | Agree the [answer format drafted by Ons](Answer_Agent.md#to-agree-with-boutheina-r01), then freeze. [17 Dec 2026 · synthetic contract tests passed](Query_Contracts.md#fixtures-and-verification) |
| R02 | Boutheina | **Partial** · [planner with time resolution and sensitive filter](Query_Planning.md) | Extend time expressions and the adversarial set; measure field accuracy | The [R08 LLM client](Answer_Agent.md#llm-client) implements the planner's port; `LLM_MODEL_ID` must be configured for live planning. [17 Dec 2026 · fake-LLM tests passed](Query_Planning.md#status-and-limits) |
| R03 | Boutheina | **Partial** · [retriever interfaces, scope filters and fixture indexes](Hybrid_Retrieval.md) | Fusion in R05 against the [in-memory retrievers](../backend/src/recallcam_backend/query/retrieval/memory.py) | P09 events and P08 tracks (Ali), P10/P13 encoders, Qdrant and lexical indexes (Gheith Mahmoud) for real adapters. [17 Dec 2026 · synthetic tests passed](Hybrid_Retrieval.md#status) |
| R04 | Boutheina | **Partial** · [scope builder and result re-check](Retrieval_Authorization.md) | Use `build_scope` and `filter_visible` in R05/R09 with catalogue fixtures | P15 published-revision records (Mohamed Elgheith) to load the catalogue from PostgreSQL. [17 Dec 2026 · synthetic tests passed](Retrieval_Authorization.md#status) |
| R05 | Boutheina | **Partial** · [routing, expansion, RRF, rerank hook and R01 output](Fusion_Ranking.md) | Tune weights in R16 ablations; plug a reranker | Real R03 retrievers (P09/P10/P13). Cross-camera extension needs P08 tracks (Ali). [17 Dec 2026 · synthetic tests passed](Fusion_Ranking.md#status) |
| R06 | Gheith Mahmoud | **Planned** · baseline grounding | Smooth sample similarity scores | R01 moments, P06 timestamps, P10 embeddings and candidate windows from R05 |
| R07 | Boutheina | **Partial** · [QD-DETR: QVHighlights val R1@0.5 61.68 %, Charades-STA test 57.39 %](Trained_Grounding.md#results) · metrics and adapter | Extra seeds, then UCA with the [protocol](Trained_Grounding.md#protocol) | UCA data, R06 baseline on the same windows (Gheith Mahmoud), P06 chunk lookup, hosting decision (Mohamed Elgheith). [17 Dec 2026 · official evaluator, one seed each](Trained_Grounding.md#results) |
| R08 | Ons | **Partial** · [LLM HTTP client, bounded tool loop and draft answer contract](Answer_Agent.md) | Try a served model | Agree the [answer contract](Answer_Agent.md#to-agree-with-boutheina-r01) with Boutheina (R01), configured `LLM_MODEL_ID` and live data behind the [R09 tools](Agent_Tools.md). [17 Dec 2026 · mocked HTTP and fake-LLM tests passed](Answer_Agent.md#status) |
| R09 | Ons | **Partial** · [five typed tools bound to the question and R04 access](Agent_Tools.md) | PostgreSQL caption store | Live R03–R05 search (P09/P10/P13), R06 or R07 moments, P11 captions, P12 summaries, R10 inspection and the P15 catalogue. [17 Dec 2026 · synthetic tests passed](Agent_Tools.md#status) |
| R10 | Mohamed Elgheith | **Planned** · clip verification | Use the [P11 HTTP client](VLM_Captions.md) for structured observation development | R03–R05 authorized candidate evidence; real VLM serving unverified |
| R11 | Ons | **Partial** · [checked citations, counts, abstention and long periods](Grounded_Answers.md) | Try the prompt on a served model; fit the confidence | Configured `LLM_MODEL_ID`, R15 validation labels, live evidence behind the [R09 tools](Agent_Tools.md). [17 Dec 2026 · synthetic and PostgreSQL tests passed](Grounded_Answers.md#status) |
| R12 | Ons | **Partial** · [chat page, progress stream, player jumps, evidence cards and timeline](Investigation_Chat.md); questions unavailable without an index, labelled sample | Review the page with the team | The P15 catalogue, R03–R05 search on real indexes (P08–P10, P13) and `LLM_MODEL_ID`; R01 agreement on the answer contract. [17 Dec 2026 · synthetic tests and browser check passed](Investigation_Chat.md#status) |
| R13 | Ons | **Planned** · history, feedback, export and audit | Design records and permissions | R01 identifiers, R08/R09 calls and returned clips, R11 answer records |
| R14 | Mohamed Elgheith | **Planned** · standing queries | Draft rules, status and alert policy | P15 new revisions, authorized R02–R05 search and worker scheduling |
| R15 | Ons | **Planned** · SurvQA | Draft labels, review process and split | P05 mapped footage and verified questions from all five members |
| R16 | Boutheina | **Partial** · [planner, sensitive-filter and retrieval evaluation with seed cases](Retrieval_Evaluation.md) | Run the planner evaluation once an LLM is served; add questions from other members | Served LLM (`LLM_MODEL_ID`), SurvQA labels (R15, Ons), real indexes (P09/P10/P13). [17 Dec 2026 · seed findings and fixes](Retrieval_Evaluation.md#findings-and-fixes-17-december-2026) |
| R17 | Ons | **Planned** · answer evaluation | Draft scoring and safety cases | R11 answers, R15 verified evidence and measured query runs |
| R18 | Mohamed Elgheith | **Planned** · integration and release | Define demo, deletion, recovery and scaling scenarios | P15 published archive, working query and evidence flow, P17/R16/R17 measurements |

## Keeping the tracker current

1. Update only affected rows in the same change as the work. Keep task IDs stable. Update downstream rows when an input becomes available or breaks.
2. Link the implementation or handoff, record its contract version if applicable, and say what remains. For checks, include the date, scope, result and evidence link or state what was skipped. Put longer results in the module guide.
3. For planning, use these rows first. Before integration, check the linked producer and its contract locally. If evidence conflicts, report the discrepancy and correct the row. Treat uncertain availability as unverified.
4. A fixture, successful queue delivery or working UI alone cannot verify a live handoff. When blocked, follow the [named dependency instructions](../AGENTS.md#team-identity-and-task-readiness).
