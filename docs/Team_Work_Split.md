# RecallCam team work split

Version 1.4 | 21 December 2026 | Team coordination

This is the team's working allocation of the remaining processing and retrieval work. It supplements the cahier des charges. Owners carry their features from contracts and persistence through integration, user interface where applicable, evaluation and documentation. Mohamed Elgheith coordinates architecture and integration.

## Team and starting point

| Team member | Primary ownership |
| --- | --- |
| Mohamed Elgheith | Architecture, processing jobs, worker orchestration, VLM integration, deployment and final integration. |
| Ali | Camera lines/zones, detection, tracking, attributes, events and activity selection. |
| Gheith Mahmoud | Video preparation, camera-days, embeddings, indexes and baseline temporal grounding. |
| Boutheina | Query planning, hybrid retrieval, ranking, trained temporal grounding and retrieval evaluation. |
| Ons | Summaries, answering agent, evidence experience, query application features and SurvQA coordination. |

Initial allocation snapshot from 15 December 2026: the repository contained authentication, roles, administration, camera metadata, uploads/library/playback, explicit playback preparation and opt-in retention. At that initial snapshot, AI stages, production indexing-job orchestration and online retrieval were unimplemented. Later implementations are recorded in [Feature status](Feature_Status.md); use that tracker and the current checkout for readiness.

Use the same CITIC-MTMC release for shared development. Each fixed viewpoint has one camera record, reused across recording sessions. CITIC supports initial development and demos. The specified UCA/UCF-Crime camera-days, QVHighlights/Charades-STA evaluation and SurvQA requirements still apply.

## How agents select work

At the start of a new chat, ask which team member is working if their identity is unknown. Use the canonical names above. An answer such as "Gheith" needs clarification between Mohamed Elgheith and Gheith Mahmoud. Use an identity already explicitly established in the current chat without asking again.

Check every feature request, including a new task in the same chat. Match it to a task ID and verify required inputs against the current code, contracts, migrations and verification notes. Assess each requested step separately.

- **Start now** when the required inputs are available for the requested work.
- **Start with fixtures** when an agreed interface and labelled sample data support isolated work. Explain what still blocks live integration.
- **Waiting for dependency** means the requested step cannot proceed. Keep it pending and recheck the handoff before resuming.

**Before coding, lead with any blocked step.** For each missing input, name the assigned teammate and upstream task ID, explain why the input is needed, cite the evidence and say what will unblock the step. If availability is uncertain, say what remains unverified. Then identify any independent work that can start.

**Illustrative example, not current status.** If live summaries (P12) are blocked, explain that they need timestamped captions from Mohamed Elgheith (P11) and events from Ali (P09) to link each summary to its source chunks. Check the current tracker and committed stage outputs before claiming a handoff is missing. Integration can resume when both stages produce records for the same recording. Ons can draft the summary prompt now.

<!-- pdf-page-break -->

## 1. Processing

Processing covers an explicit Process request through publication of a searchable index. An upload first remains in the recording library. PostgreSQL owns durable job/progress/output records; Redis carries small job references. All background and periodic work belongs to the worker.

### Foundations and perception

| ID | Owner | Work and handoff |
| --- | --- | --- |
| P01 | Mohamed Elgheith | Define versioned processing contracts, IDs, absolute/relative timestamps, storage references and stage handoffs. Coordinate schema changes with each producer and consumer. Deliver fixtures and validated schemas. |
| P02 | Mohamed Elgheith | Implement explicit Process, job/stage/attempt persistence, durable outbox, Redis dispatch, queue/status APIs and UI. Prevent duplicate active jobs for a video. |
| P03 | Mohamed Elgheith | Implement sequential orchestration, a shared claim allowing one active indexing job, checkpoints, retries, recovery and truthful stage progress. Preserve idempotency across interruptions. |
| P04 | Mohamed Elgheith | Maintain Docker, portable environment settings, inference endpoints, storage integration, processing-service health and CI configuration. Integrate dependencies without machine-specific application branches. |
| P05 | Gheith Mahmoud | Maintain shared footage manifests, licences and source-to-timeline mappings. Build reproducible UCA/UCF-Crime camera-days with re-timed annotations; preserve camera/viewpoint identity and documented simulated timelines. |
| P06 | Gheith Mahmoud | Decode and validate originals with FFmpeg/FFprobe. Produce provisional chunks, frame references and consistent timestamps in bounded batches. Finalize chunk boundaries with P09 before dependent indexing. |
| P07 | Ali | Implement the camera line/zone editor, API and versioned configuration storage. Use normalized coordinates, direction-aware entry lines and a reference frame. Jobs retain the effective camera configuration version. |
| P08 | Ali | Detect and track people, vehicles and carried objects; extract colours and associations. Preserve track continuity across batches and avoid duplicate observations from chunk overlaps. |
| P09 | Ali | Persist entry/exit, zone, stop and dwell events. Select VLM inputs from activity/change, then remove redundant views. Preserve static coverage, meaningful changes and detector-miss fallback checks. Hand off final chunk/frame selection with P06. |

The processing models run one stage at a time across the current video. CV starts at 5 FPS. Sampling, resolution and bounded batch size remain configurable. A candidate keyframe rate does not determine the VLM request rate.

<!-- pdf-page-break -->

### Embeddings, captions and publication

| ID | Owner | Work and handoff |
| --- | --- | --- |
| P10 | Gheith Mahmoud | Generate visual embeddings of retained keyframes and pool by chunk. Version models/settings and maintain a compatible text-query encoder. Own the specified embedding comparison/adaptation work. |
| P11 | Mohamed Elgheith | Integrate a configured vision-capable OpenAI-compatible service through a normalized HTTP adapter; endpoint, model identity/version and credentials live in `.env`. Own factual, versioned prompts, multi-frame inputs, batching, timeouts, caching and failures. Preserve supporting timestamps and avoid invented actions. |
| P12 | Ons | Generate summaries through the HTTP LLM from captions and events, linked to source chunks. Begin with specified 10-minute/hour levels; extend to day-level summaries for long-range reasoning. Version prompts and provenance. |
| P13 | Gheith Mahmoud | Embed captions/summaries and write visual, caption and summary collections to Qdrant plus the lexical/BM25 index. Preserve filters and provenance. Supply compatible query encoders and retrieval-facing index interfaces. |
| P14 | Gheith Mahmoud | Validate complete metadata, vectors, lexical entries, evidence references and required summaries for an index revision. Return a validation result that P15 uses for atomic publication. |
| P15 | Mohamed Elgheith | Publish only validated revisions and complete their jobs. Integrate reprocessing and existing deletion/retention with every new artifact/index. Keep a valid prior revision usable during replacement. |
| P16 | Mohamed Elgheith | Last implementation feature for Mohamed Elgheith, after the other selected assignments. Implement Stage 2 simulated RTSP ingestion and worker scheduling with bounded indexing delay and stable timelines. Reuse the agreed indexing concurrency/recovery policy. |
| P17 | Mohamed Elgheith | Coordinate processing performance and reliability measurements. Each owner measures their stage's throughput, memory, costs and recovery; Ali owns perception/count/attribute accuracy. Record actual model/hardware settings. |

### Worker sequence and ownership

1. Gheith Mahmoud prepares timeline, chunks and frame references through P06.
2. Ali runs perception and activity/redundancy selection through P08-P09, coordinating final chunk boundaries with P06.
3. Gheith Mahmoud generates visual embeddings through P10.
4. Mohamed Elgheith generates VLM captions through P11.
5. Ons generates summaries through P12.
6. Gheith Mahmoud generates text embeddings and completes index validation through P13-P14.
7. Mohamed Elgheith publishes the revision and completes the job through P15.

Required representations must validate before publication. Externally served model unloading/resource coordination is explicit. VLM and LLM weights stay in their HTTP services.

<!-- pdf-page-break -->

## 2. Retrieval

Retrieval covers a question through a grounded answer with evidence. The interactive workflow runs in the FastAPI backend. It searches published, authorized index revisions and calls LLM/VLM services through HTTP.

### Planning, searching and grounding

| ID | Owner | Work and handoff |
| --- | --- | --- |
| R01 | Boutheina | Define query-plan, ranked-result and grounded-moment contracts. Agree the answer/evidence contract with Ons and processing references with P01. Deliver fixture requests/results and explicit errors. |
| R02 | Boutheina | Parse intent, cameras, absolute/relative time, objects, attributes, actions and aggregation. Validate structured plans and apply the sensitive-attribute filter. Resolve time against the correct camera/timeline. |
| R03 | Boutheina | Implement dense visual/text retrieval, BM25 search and typed SQL event/count queries. Use the encoders/index interfaces from P10/P13. Preserve retriever provenance. |
| R04 | Boutheina | Enforce authorization, camera/time filters and published-revision visibility in every search path. Handle unavailable/deleted recordings and stale candidates consistently. |
| R05 | Boutheina | Fuse results, expand queries, rerank and select candidate windows. Route counting to event queries and range summaries to summary retrieval. Own later cross-camera appearance/time queries with Ali's track outputs, subject to the specification's privacy rules. |
| R06 | Gheith Mahmoud | Implement baseline temporal grounding using query/frame embedding similarity, smoothing and thresholds. Return scored start/end moments in absolute and relative time using the original timeline. |
| R07 | Boutheina | Implement and evaluate the trained grounding model on QVHighlights/Charades-STA, adapt to UCA and compare with the baseline. Match the R06 application contract. |
| R08 | Ons | Migrate the existing answer loop to the OpenAI Agents SDK for Python (`openai-agents`), retaining configured HTTP inference, normalized answers, bounded tool calls and R11 checks. Follow [Agent runtime and streaming](Agent_Runtime_and_Streaming.md); the SDK runtime is implemented and remaining acceptance is tracked separately. Ons also owns the [LLM router](LLM_Router.md) shared by the agent, the R02 planner client and P12 summaries; the planning and search logic stay with their owners. |
| R09 | Ons | Adapt typed search, event, summary, grounding and inspection tools to R08 SDK orchestration; emit sanitized lifecycle events for chat cards. Preserve original intent, access, budgets and evidence provenance. |

Online LLM planning and tool calls can be developed with fixtures while the real index is being built. Report fixture integration separately from retrieval accuracy and model performance.

18 December agreement: use the OpenAI Agents SDK for Python in R08 and the [streaming chat contract](Agent_Runtime_and_Streaming.md) in R12. Existing implementations have started; migrate/extend them. Ons owns implementation and coordinates versioned stream/answer contracts with Boutheina (R01), R11 checking and R13 history. Ownership and live-data prerequisites are unchanged.

<!-- pdf-page-break -->

### Evidence, product and evaluation

| ID | Owner | Work and handoff |
| --- | --- | --- |
| R10 | Mohamed Elgheith | Expose query-time VLM verification through the shared adapter from P11. Inspect authorized candidate evidence on demand and return structured observations supporting R09. Query-time verification runs through the backend. |
| R11 | Ons | Generate English/French/Arabic answers, check citations and SQL-derived counts, calibrate confidence and implement abstention. Build coarse-to-fine long-range reasoning using P12 summaries and evidence tools. |
| R12 | Ons | Extend the existing chat with progressively streamed checked text, tool activity cards and working indicators; preserve player jumps, evidence, timeline, RTL, reset/correction and cancellation. Follow [Agent runtime and streaming](Agent_Runtime_and_Streaming.md); streaming is implemented; rendered/quality acceptance remains scoped in the tracker. |
| R13 | Ons | Implement durable query/history/tool/evidence records, user feedback, evidence export and query-purpose/returned-clip audit. Enforce existing roles and evidence-access rules in backend endpoints. |
| R14 | Mohamed Elgheith | Implement later standing-query rule management/status UI and worker-only scheduling/evaluation over new indexed outputs. Integrate the specified alerts and role policy. |
| R15 | Ons | Coordinate SurvQA question/label format, validation/test split, manual verification and evaluation tooling. All five members write and cross-check questions and evidence intervals. Maintain dataset/licence records. |
| R16 | Boutheina | Evaluate planner field accuracy, evidence retrieval and trained grounding; compare baselines/ablations. Gheith Mahmoud supplies baseline-grounding measurements and error analysis. |
| R17 | Ons | Evaluate answer accuracy, citation precision, faithfulness, abstention, multilingual behaviour and query latency. Maintain verified answer/evidence examples and safety checks. Own the stretch public long-video QA benchmark comparison. |
| R18 | Mohamed Elgheith | Coordinate full-system integration, access/deletion consistency, failure recovery and performance versus archive size. Assemble the running demo and release with module owners. |

### Required evaluation scope

The development clips support early integration. The cahier des charges still requires 5-8 camera-days of 2-8 hours each, with at least 20 hours total, and 400-600 SurvQA questions with at least 15% unanswerable. It also requires the named retrieval/grounding datasets and a scalability demonstration with an index of at least 50 hours.

The final Stage 2 delivery includes at least two features, including streaming ingestion or long-range reasoning. P16, P12/R11, R10 and R14 have explicit owners; their delivery order follows the baseline. R05 and R17 also assign the cross-camera query extension and stretch public long-video QA comparison, retaining their specified scope.

<!-- pdf-page-break -->

## Starting work and dependency handoffs

These recommendations reflect the inspected scaffold. Refresh them against the current checkout; assess component development and live integration separately.

| Team member | Work that can start | Prerequisite for live integration |
| --- | --- | --- |
| Mohamed Elgheith | Continue P11 integration as inputs arrive; progress R10, P15, P17, R14 and R18 according to readiness. P16 is last. | P11 needs P06/P09 outputs; P15 needs P14 validation. Check each tracker row for the remaining handoffs. |
| Ali | Start P07 using stored recordings; develop P08 on a known clip and draft frame contract. | Durable integration needs P01/P06 frame/timeline contracts, versioned configuration and P03. |
| Gheith Mahmoud | Start P05 and standalone P06. Draft P10/P13 interfaces and R06 fixtures. | Agree P01/R01; P09 feeds visual indexing, P11/P12 feed caption/summary indexing. |
| Boutheina | Start R01 and R02-R05 with fixture chunks/events/index payloads. Prepare R07 evaluation. | Live search needs P09 events, P10/P13 indexes and P15 publication. |
| Ons | Co-design R01; start R08/R12 with fixture tools. Draft P12 prompts and R15 protocol. | P11/P09 feed summaries; R03-R06/R10 and published data feed real answers. |

### Mohamed Elgheith implementation priority

Decision recorded on 17 December 2026. **P16, simulated RTSP ingestion, is Mohamed Elgheith's last implementation feature.** Finish the other selected assignments before starting P16. Keep their existing technical dependencies and readiness checks. This scheduling decision does not change ownership, the source specification or the required Stage 2 choices.

P11 integration, P15 publication, P17 processing evaluation, R10 verification, R14 standing queries and R18 core integration/release preparation take priority over P16 as their inputs become available. A blocked earlier task does not automatically promote P16 to the next feature.

R14 can be developed against newly indexed uploaded recordings. It does not need RTSP ingestion to begin. Its simulated-stream acceptance checks can follow P16 when applicable. R18 integration and release preparation can proceed earlier, with final regression, streaming measurements and release checks repeated after the last implemented feature.

### First integration milestones

1. Agree P01/R01 fixtures and versioned contracts for timestamps, storage, embedding spaces and citations. Follow the specification's contract approval process.
2. Connect P02-P03 to P06 and persist preparation outputs for one CITIC recording; expose unfinished stages honestly.
3. Integrate camera configurations, CV, embeddings, captions, summaries and indexes in order. Validate before publication.
4. Connect retrieval/grounding and the answer UI. Review evidence jumps, counts and unanswerable questions before reporting results.
5. Expand to required camera-days, benchmarks and Stage 2 features. Measure quality, runtime and scaling.

<!-- pdf-page-break -->

### Collaboration and upkeep

Use feature branches and small reviews. Owners propose migrations and interface changes; Mohamed Elgheith coordinates shared files, migration order and integration. Ownership guides coordination without adding approval requirements for ordinary authorized work.

Owners update module/model/configuration documentation, verification results and report sections. Everyone reviews another module, verifies SurvQA questions and presents their contribution. Handoffs record task ID, contract version, implemented scope, verification and dependencies. Keep temporary identity notes out of committed files.

The Markdown file is the editable team reference. The companion PDF is a dated export at `output/pdf/RecallCam_Team_Work_Split.pdf`. Update both when responsibilities or dependency expectations change; agents determine actual completion from code and recorded evidence.

### Project references

[Cahier des charges](RecallCam_Cahier_des_Charges.md), Sections 3, 7-12 and 14, defines scope and acceptance. [Architecture](Architecture.md), [Sequential pipeline](Sequential_Pipeline.md) and [PostgreSQL application design](PostgreSQL_App_Design.md) define boundaries, order and persistence. [Development](Development.md) records current status; [UI system](../DESIGN.md) controls frontend consistency. [Agent instructions](../AGENTS.md) define identity and readiness checks.

## Team testing update

Responsibilities and P16-last priority are unchanged. The [team-testing baseline](Team_Testing.md)
records one real published recording, user-reported chat success, the restored chat
layout and manual model health. HTTP model selection is environment-driven. Use the
tracker for remaining evaluation/deployment work rather than the initial scaffold
examples above. The team PDF is regenerated from this Markdown source.
