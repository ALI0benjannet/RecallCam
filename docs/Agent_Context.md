# Agent context

Run `python scripts/context.py` from the root with the arguments below. Python 3.9+,
no packages, network, generated index or model required. Substitute `python3` on macOS or
`py -3` on Windows. Use only missing context. The [root rules](../AGENTS.md) always apply.

| Arguments | Result |
| --- | --- |
| `find query planning` | Match all terms in task names, guides, assignments or recorded feature descriptions. |
| `task P12 R11` | Full assignments and current tracker fields, related input checks and guide paths. Relative links in rows start in docs/. |
| `owner "Gheith Mahmoud"` | Assigned work, recorded states and scheduling guidance. Use the full name. |
| `docs playback` | Find matching paths. Exact guide names give line-numbered headings. |
| `docs Standing_Queries#rule-modes spec#M4` | Read both sections including subsections. Quote headings with spaces. Use a heading line number after # to disambiguate. |
| `docs Feature_Status#application-foundations` | Look up application features outside the P/R tables. |
| `git` | Read the complete short branch procedure. No Git operations. |
| `check` | Check task coverage, owners, guide paths and specification modules. Included in full validation. |

If the ID is unknown, start with `find` and a specific keyword.
For an unavailable CLI, use e.g. `rg -n '^\| P12 ' docs/{Feature_Status,Team_Work_Split}.md`
or editor search, then the routing row below. Search headings directly in a known file.
Use [the tracker](Feature_Status.md) for evidence, [the split](Team_Work_Split.md)
for responsibilities, and [the specification](RecallCam_Cahier_des_Charges.md) for acceptance.
Check source, contracts, migrations and test evidence before claiming readiness.
Never treat a related task's state as proof of a live handoff. P01 fixtures contain
metadata only. Report the snapshot and limits when planning.

## Direct paths outside tracked tasks

| Need | Read only the affected section |
| --- | --- |
| Setup and operations | [Development](Development.md), [architecture](Architecture.md), [containers](Containers.md), [validation](CI_and_Deployment.md) |
| Access and storage | [Permissions](Authentication_and_Admin.md), [database](PostgreSQL_App_Design.md), [library](Recording_Library.md), [playback](Playback_Preparation.md), [retention](Recording_Retention.md) |
| Pipeline | [Order](Sequential_Pipeline.md), [recovery](Worker_Orchestration.md#connecting-a-stage), [contracts](Processing_Contracts.md), [settings](Processing_Configuration.md) |
| Investigation | [Runtime and streaming](Agent_Runtime_and_Streaming.md), [watch rules](Standing_Queries.md), [encoders](Query_Embedding_Services.md) |
| UI | [Frontend rules](../front/AGENTS.md), [product](../PRODUCT.md), [design](../DESIGN.md), [Impeccable](Impeccable.md) |

## Verification

29 Dec 2026 · The full local gate passed with 1,800 Python tests, 3 skipped,
13 frontend tests, typecheck, production build and cleanup. All 35 task lookups,
five owners and 78 guide outlines resolved. Median task output was 169 words.
These are retrieval checks. Model behavior, total session costs and code quality
across different agents were not measured.

## Routing

Edit only the lookup hints here when task coverage changes. Related IDs are prompts
to check inputs or interfaces, including conditional ones. They impose no new dependency,
approval or priority. Follow the requested step and actual contracts. Filename stems
refer to docs/*.md. Module hints are starting points. Cross-cutting requirements
include scope (§3), privacy (§4), contracts (§8), datasets (§9), performance (§10),
evaluation (§11) and deliverables (§14).

| Task | Guides | Related IDs to check | Spec |
| --- | --- | --- | --- |
| P01 | Processing_Contracts | - | M1 |
| P02 | Indexing_Queue Processing_Configuration | P01 | M7 |
| P03 | Worker_Orchestration Sequential_Pipeline | P01 P02 | M1 |
| P04 | Containers CI_and_Deployment System_Health | - | M7 |
| P05 | Camera_Days CITIC_Development_Footage | - | M1 |
| P06 | Video_Preparation | P01 P05 | M1 |
| P07 | Camera_Lines_and_Zones | P01 | M2 |
| P08 | Perception Perception_Timeline_Bounds | P01 P06 P07 | M2 |
| P09 | Events Activity_Selection | P06 P07 P08 | M2 |
| P10 | Visual_Embeddings Query_Embedding_Services | P06 P09 | M3 |
| P11 | VLM_Captions Private_Frame_Loading | P06 P09 | M3 |
| P12 | Summaries | P09 P11 | M6 |
| P13 | Text_Indexes Query_Embedding_Services | P10 P11 P12 | M3 |
| P14 | Index_Validation | P13 | M3 |
| P15 | Index_Publication Index_Cleanup | P03 P14 | M3 |
| P16 | Camera_Simulator Indexing_Queue | P02 P03 P06 | M7 |
| P17 | Processing_Metrics Perception_Evaluation | P05 P15 | M1 |
| R01 | Query_Contracts | P01 | M4 |
| R02 | Query_Planning | R01 | M4 |
| R03 | Hybrid_Retrieval Query_Embedding_Services | R01 R02 R04 P09 P10 P13 P15 | M4 |
| R04 | Retrieval_Authorization | P15 R01 | M4 |
| R05 | Fusion_Ranking | R03 R04 P08 | M4 |
| R06 | Baseline_Grounding Temporal_Grounding_Service | P06 P10 R01 | M5 |
| R07 | Trained_Grounding | R06 P05 | M5 |
| R08 | Answer_Agent Agent_Runtime_and_Streaming LLM_Router | R01 R09 | M6 |
| R09 | Agent_Tools | R03 R04 R05 R06 R08 R10 | M6 |
| R10 | Clip_Inspection Live_VLM_Verification | P11 R04 R09 | M6 |
| R11 | Grounded_Answers | P12 R08 R09 | M6 |
| R12 | Investigation_Interface Agent_Runtime_and_Streaming | R08 R09 R11 R13 | M7 |
| R13 | Query_History | R04 R08 | M7 |
| R14 | Standing_Queries | P15 P16 | M7 |
| R15 | SurvQA | P05 | M6 |
| R16 | Retrieval_Evaluation | R02 R03 R05 R06 R07 R15 | M4 |
| R17 | Answer_Evaluation | R11 R15 | M6 |
| R18 | Team_Testing Full_Processing_Pipeline Investigation_Runtime | P15 P17 R16 R17 | M7 |
