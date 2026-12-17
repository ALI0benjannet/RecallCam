# P01 processing contracts

Version 1.0 · 17 December 2026 · Mohamed Elgheith

Use the [Pydantic models](../shared/src/recallcam_shared/contracts/) in Python and the [JSON Schema bundle](../configs/schemas/processing-v1.json) to inspect the wire format. The [synthetic recording](../tests/contracts/fixtures/) gives every stage the same camera, timeline and revision. P01 defines the records that stages exchange. It performs no decoding, inference, storage, queue dispatch or publication.

## Start with one example

The [source](../tests/contracts/fixtures/source.json) represents 20 seconds beginning at 10:00 local camera time. Its [fixture configuration](../tests/contracts/fixtures/config.json) uses two adjacent ten-second chunks for readability. The [initial processing policy](../configs/pipeline.yaml) still specifies two seconds of overlap. A separate test links one event to two overlapping chunks.

| What to inspect | Expected result |
| --- | --- |
| [Queue message](../tests/contracts/fixtures/queue_message.json) → [job context](../tests/contracts/fixtures/job.json) → [progress](../tests/contracts/fixtures/progress.json) | One job ID links a small message, an original object reference and a caption checkpoint. |
| [Active chunk](../tests/contracts/fixtures/indexed_chunk.json) | Track 57 crosses a line at 3 seconds. Follow the [event](../tests/contracts/fixtures/events.json) through the [caption](../tests/contracts/fixtures/captions.json) and [clip reference](../tests/contracts/fixtures/clip.json). |
| [Quiet chunk](../tests/contracts/fixtures/static_indexed_chunk.json) | The second ten seconds retain a visual vector and an explicit reason for skipping captioning. |
| [Summary](../tests/contracts/fixtures/summaries.json) | The final ten-minute window is truncated to the 20 seconds available. Both child chunks remain linked. This version scopes summaries to one source video and its relative clock. |
| [Validation result](../tests/contracts/fixtures/validation.json) | A deliberately missing BM25 entry for the active caption makes the revision ineligible for publication. The static skip is valid. |

These are invented records marked `fixture/1.0`. Their storage keys, model names, vector IDs and validation results are examples. No corresponding media or live index is required.

To inspect a single record, use the matching model's `model_validate_json` method on the file contents. For arrays such as `chunks.json`, validate each item with `Chunk.model_validate`. Use `model_dump_json(by_alias=True)` for exchange. JSON Schema clients should select the named definition, for example `#/$defs/IndexedChunk`, keeping the bundle as the reference root.

## Stage handoffs

| Producer | Records to exchange | Consumer |
| --- | --- | --- |
| Mohamed Elgheith · P02–P03 | [QueueMessage, JobContext, ProcessingJob, StageProgress and Checkpoint](../shared/src/recallcam_shared/contracts/jobs.py), [ProcessingConfig](../shared/src/recallcam_shared/contracts/processing_config.py) | API, worker and job status views |
| Gheith Mahmoud · P05–P06 | [CameraDayMapping, VideoSource, Chunk and FrameReference](../shared/src/recallcam_shared/contracts/preparation.py) | Perception and later chunk consumers |
| Ali · P07–P09 | [CameraConfiguration, Detection, Track and Event](../shared/src/recallcam_shared/contracts/perception.py), [FrameSelection](../shared/src/recallcam_shared/contracts/selection.py) | P06 final boundaries, P10 visual indexing, P11 captioning and P12 summaries |
| Gheith Mahmoud · P10, P13 | [EmbeddingReference](../shared/src/recallcam_shared/contracts/embeddings.py) for visual, caption and summary vectors | Index writers, validators and retrieval |
| Mohamed Elgheith · P11 | [CaptionRequest and Caption](../shared/src/recallcam_shared/contracts/captions.py) | HTTP adapter, summaries and text indexing |
| Ons · P12 | [SummaryRequest and Summary](../shared/src/recallcam_shared/contracts/summaries.py) | HTTP adapter, hierarchical summaries and text indexing |
| Gheith Mahmoud · P13–P14 | [IndexPayload, IndexedChunk and IndexValidationResult](../shared/src/recallcam_shared/contracts/indexing.py) | P15 publication and retrieval of published revisions |
| Processing and retrieval · P01/R01 | [ClipReference](../shared/src/recallcam_shared/contracts/evidence.py) | Boutheina and Ons reuse this evidence shape in query results and citations |

## Rules for producers and consumers

- Include `schema_version` and the producing module's `producer_version` on each independent record. Model and prompt versions describe inference separately. Reject unknown fields and serialize with JSON aliases such as `class`. Use Pydantic validation for cross-field rules that a JSON Schema reader cannot check.
- Resolve private objects by bucket and portable key. Use the original recording for indexing. A queue message contains a job UUID and versions. The worker resolves the durable context and secret-free configuration. Keep images, vector values and credentials out of the message.
- Scope outputs to the same video, camera and index revision. A chunk ID joins the canonical video UUID and a zero-padded index, starting at `-000000`. The same index can refer to different boundaries after reprocessing, so always resolve it in the correct revision. Use final boundaries before producing dependent records.
- Measure seconds from the original recording start. Use offset-aware ISO-8601 camera timestamps. Intervals include their start and exclude their end. A line crossing has a single instant. Dwell events span time. Check absolute time against the recording origin when joining independent records.
- Use one track ID per tracked object within a video. Overlapping chunks can reference the same event UUID. Count it once. Normalized points and boxes use the original viewpoint. Keep the configuration that defined the line or zone. The [controlled vocabulary](../shared/src/recallcam_shared/contracts/enums.py) contains eleven colours. Leave uncertain colours unset. Never attach face crops, face embeddings or protected attributes.
- Keep visual keyframes separate from VLM inputs. Preserve quiet time and its visual representation. Explain an empty VLM selection explicitly. A skipped call proves nothing about the absence of activity. Record the source of any reused caption and avoid repeating historical actions as new events.
- Preserve source chunks when summarizing, including higher levels. A wholly static window can use `static_selections` as its evidence. Supply one explicitly skipped selection with retained visual references per child chunk, all from the same camera, recording and revision. Describe the available coverage without claiming that nothing happened.
- Match vectors by embedding space, model version and dimension. An assembled indexed chunk is a view over linked records. A validation result describes one revision. P14 must inspect the actual stored data before P15 can publish it.

## Verification

17 December 2026 · The [contract tests](../tests/contracts/) and [runner tests](../tests/test_pipeline.py) passed locally with Python 3.12 and Pydantic 2.14.1. The schema matched the generated bundle. Ruff and Black passed for the contracts and these tests. These checks use synthetic data and an in-memory runner. They establish no live indexing, service availability or retrieval performance.

From the repository root with the development environment installed, run the following commands. With a running Compose backend, prefix each command with `docker compose exec backend`.

```sh
python -m pytest tests/contracts tests/test_pipeline.py
python -m recallcam_shared.contracts.export --check
```

After an intentional model change, regenerate the bundle with `python -m recallcam_shared.contracts.export`. Review the schema diff, fixtures and affected readers together. Never edit the generated bundle by hand.

## Contract history

| Date | Version | Change |
| --- | --- | --- |
| 17 December 2026 | 1.0 | Initial processing baseline authorized by Mohamed Elgheith. Extends the earlier worker context with typed recording, storage and revision identifiers. Includes the shared citation reference for R01. |

The [specification](RecallCam_Cahier_des_Charges.md#8-shared-data-contract) defines the freeze and change procedure. Record amendments here. After the v1 freeze, changes require a version bump and supervisor approval. Query plans, ranked candidates and answering contracts remain with R01.
