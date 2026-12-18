# P10 visual embeddings (partial)

Owner: Gheith Mahmoud (P10). Code: [`visual_embedding.py`](../worker/src/recallcam_worker/visual_embedding.py), the [visual embeddings stage](../worker/src/recallcam_worker/stages/visual_embeddings.py), the shared [vector helpers](../shared/src/recallcam_shared/embeddings/vectors.py) and the [SigLIP encoder](../shared/src/recallcam_shared/embeddings/siglip.py). Contracts: P01 v1.0 [`EmbeddingReference`](../shared/src/recallcam_shared/contracts/embeddings.py) and `ProcessingConfig.visual_embedding_model`. No contract change.

For each final chunk, the stage embeds the frames that P09 retained (`FrameSelection.visual_frame_ids`) and pools them into one chunk vector. [P13](Text_Indexes.md) writes those vectors to the visual collection. R03 searches it with the text encoder of the same model.

## Model

| Setting | Value |
| --- | --- |
| Baseline | `google/siglip-base-patch16-256-multilingual`: SigLIP image and text towers in one space, 768 dimensions, Apache-2.0. The specification's baseline is CLIP or SigLIP. The multilingual text tower takes English, French and Arabic queries without translation. |
| `model_version` | The Hugging Face revision that is loaded. Pin it to a commit hash in the processing configuration, so a resumed job and the query encoder use the same weights. |
| `embedding_space` | Name of the vector space, for example `siglip-base-256-multilingual`. A new model, version or preprocessing gets a new space, so it gets a new collection. |
| Device | `EMBEDDING_DEVICE`: `auto` picks CUDA, then Apple MPS, then CPU. An explicit `cuda` or `mps` fails if that device is missing, instead of falling back silently. |
| Text queries | Padded to 64 tokens, as SigLIP was trained. Other padding lowers the similarity scores. |

`SigLIPEncoder` implements both the P10 `ImageEncoder` and the R03 `TextEncoder` protocol. The backend can therefore build the query encoder from the same `ModelSettings`. The encoder must match the job's configuration snapshot (model, version, space, dimensions), or the stage refuses to run.

### Dependencies

The runtime (PyTorch, transformers, Pillow, sentencepiece) is the optional `embeddings` extra in [`pyproject.toml`](../pyproject.toml). It is **not** in the shared image: the other services do not need it, and CPU PyTorch adds about 1 GB. Install it with `pip install -e ".[embeddings]"` where embeddings run. Weights download once to the `HF_HOME` model cache.

**Proposal for Mohamed Elgheith:** install the extra in the worker image only (a separate build stage or target), with pinned versions in a lock file, before the stage is registered.

## What it produces

| Output | Rule |
| --- | --- |
| Frame vectors | One per retained frame, L2-normalized. A frame shared by overlapping chunks is encoded once. Kept with its `frame_id`, `t` and `t_abs` for grounding (R06). |
| Chunk vector | `mean` (default) or `max` of the unit frame vectors per dimension, then L2-normalized. Dot product equals cosine similarity. |
| `EmbeddingReference` | Type `visual`, the chunk's `chunk_id` and time range in relative and absolute time, model, version, space, dimensions and pooling. `embedding_id` = `point_id` = UUIDv5 of revision, chunk, model@version, space and pooling: a replay writes the same point. |
| Collection | `visual_<space>`, lowercase with underscores, for example `visual_siglip_base_256_multilingual`. One collection per embedding space (proposal for P13). |
| Batch manifests | JSON at `videos/{video_id}/indexes/{revision}/visual_embeddings/{batch:06d}.json`, with the references, the chunk vectors and the frame vectors. `load_manifest` reads them back as validated records. Recording deletion already removes them. |

## Batching and checkpoints

Chunks are processed in order of `chunk_index`, `chunks_per_batch` per checkpoint (32 by default). Inside a batch, images go to the encoder `ProcessingConfig.batch_size` at a time. After a restart the stage resumes after its last committed batch and rewrites identical manifests for any replayed batch. Progress counts chunks.

## Input checks

The stage fails with an explicit error instead of writing partial evidence when:

- a chunk is not `final`, or its selection belongs to another chunk, recording or revision;
- the frames supplied differ from `visual_frame_ids`, repeat a frame, lie outside the chunk or come from another recording;
- the same frame ID carries different metadata in two chunks;
- the encoder returns the wrong number of vectors, the wrong size, a zero or a non-finite vector;
- a chunk appears twice, no chunk is given, or the sources belong to another job.

## Pending

- **Stage registration.** `sources` must load the P06 frame images and the P09 selections from storage. It is not registered in `STAGES` until every stage and P15 publication exist.
- **R06 frame density.** The R06 baseline compares the query to one frame per second. P10 embeds only the retained keyframes (one per 2 s on the P06 grid, fewer after P09). Denser frame vectors for grounding are to be agreed with Boutheina (R07 must match R06).
- **Encoder comparison.** The specification asks to compare encoders and to adapt one to UCA. That needs the P05 camera-days and the R16 evaluation set.

## Status

18 December 2026, on `feat/p10-visual-embeddings`, based on main `0c38178`:

- 17 tests with a deterministic fake encoder: pooling, normalization, collection names, encoder and configuration matching, shared frames encoded once, encoder batches, stable IDs, every input check, manifests, resume after a checkpoint, no registration in `STAGES`, device selection.
- One opt-in test with the real model (`RECALLCAM_SIGLIP_TEST=1`), passed in a temporary container: `google/siglip-base-patch16-256-multilingual` at revision `8952a4eafcde3cb7ab46b1dd629b33f8784ca9c6`, PyTorch 2.16.0 CPU, transformers 4.57.6, protobuf 7.37.0. Synthetic red and blue images match "a red image" / "une image rouge" and "a blue image" / "une image bleue" better than the other colour; every vector has 768 dimensions and unit norm.
- Indicative CPU throughput, 16 threads, synthetic 640x360 JPEGs: 32 images in 5.2 s, **6.2 images/s**. One retained frame every 2 s over an 8-hour camera-day is 14,400 frames, about 39 minutes on this CPU (12x real time) before P09 removes redundant frames. Not measured on real footage, a GPU or the reference machine.

No real footage, P09 selection, Qdrant write or retrieval quality was tested.
