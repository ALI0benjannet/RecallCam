# P13 text embeddings and search indexes (partial)

Owner: Gheith Mahmoud (P13). Code: [`text_indexing.py`](../worker/src/recallcam_worker/text_indexing.py), the [text embeddings stage](../worker/src/recallcam_worker/stages/text_embeddings.py), the shared [Qdrant adapter](../shared/src/recallcam_shared/indexes/qdrant.py), [BM25 weights](../shared/src/recallcam_shared/indexes/lexical.py) and the [E5 encoder](../shared/src/recallcam_shared/embeddings/e5.py). Contracts: P01 v1.0 `IndexPayload`, `EmbeddingReference`, `Caption`, `Summary`, `Track`, `Event` and `ProcessingConfig.text_embedding_model`. No contract change.

P13 writes every search entry of a revision: the P10 visual vectors, caption and summary vectors, and BM25 entries for captions and summaries. It also supplies the readers that R03 (Boutheina) plugs into its existing `VectorIndex`, `LexicalIndex` and `TextEncoder` ports.

## Collections

All indexes live in the Compose Qdrant service (1.19), reached over its REST API with `httpx`. No new client library is needed.

| Collection | Content | Point ID |
| --- | --- | --- |
| `visual_<space>` | P10 chunk vectors, named vector `dense`, cosine | P10 `embedding_id` |
| `caption_<space>` | E5 vector of each caption | UUIDv5 of caption, model@version and space |
| `summary_<space>` | E5 vector of each summary | UUIDv5 of summary, model@version and space |
| `lexical_bm25_v1` | BM25 sparse vector `bm25` of each caption and summary, IDF modifier | UUIDv5 of the caption or summary |

`<space>` is the configured `embedding_space`, lowercase with underscores. Each dense collection records its `embedding_space`, model, version and dimensions in the Qdrant collection metadata. Writing a different space into an existing collection is refused, and `embedding_space(collection)` returns it for R03's space check. A new model or version therefore needs a new space name and a new collection, never a mix (Architecture §7). These names are a **proposal**; R03 reads them from the configuration.

### Payload and filters

Every point's payload is the P01 `IndexPayload` (recording, camera, revision, relative and absolute time, `chunk_id` or `summary_id` with its child chunks, object classes, event types, zones and colours), plus:

- `kind`: `chunk` or `summary`;
- provenance: `embedding_type`, `embedding_id`, `caption_id` or `summary_id`.

`video_id`, `camera_id`, `index_revision_id`, `chunk_id` and `kind` have keyword indexes; `t_start_abs` and `t_end_abs` have datetime indexes. Every search turns the R04 scope into hard Qdrant filters: allowed cameras, published revisions, overlap with the time window and kind. An empty camera or revision set returns nothing without calling Qdrant.

Chunk payload facts come from P08: classes of the tracks overlapping the chunk and of their carried objects, their observed colours, and the types and zones of events that cite the chunk. A summary's facts are the union of its child chunks'.

## Models

| Use | Model |
| --- | --- |
| Captions, summaries, their queries | `intfloat/multilingual-e5-base`, 768 dimensions, MIT. Multilingual, as the specification asks for English, French and Arabic. Indexed texts get the `passage: ` prefix, queries `query: `. Mean pooling over the attention mask, L2-normalized. |
| Visual queries | The P10 SigLIP text tower ([Visual embeddings](Visual_Embeddings.md)). |
| Lexical | BM25 with k1 = 1.2, b = 0.75 and a fixed average length of 40 tokens. Tokens are case- and accent-folded words, so `velo` finds `vélo`. Qdrant computes the IDF over the collection. |

`model_version` is the pinned Hugging Face revision. Both encoders need the `embeddings` runtime, which the worker Docker target installs from [`requirements-worker.lock`](../requirements-worker.lock) (see [P10 dependencies](Visual_Embeddings.md#dependencies)). The backend `app` image does not have it yet: R03 query encoding needs either that runtime in the backend or an encoding service, to be agreed with Boutheina and Mohamed Elgheith.

The BM25 IDF is computed over all recordings in the lexical collection, not only over the searcher's scope. Scores therefore compare well within one search, not across collections. The fixed average length keeps a document's weights independent of indexing order. Both choices are tied to `bm25-v1`; a change means a new lexical collection.

## For Boutheina (R03)

```python
from recallcam_shared.indexes.qdrant import QdrantIndex, QdrantLexicalIndex
from recallcam_shared.embeddings.e5 import E5Encoder
from recallcam_shared.embeddings.siglip import SigLIPEncoder
from recallcam_shared.embeddings.vectors import collection_name

index = QdrantIndex.from_settings(settings)                # VectorIndex
text = E5Encoder(config.text_embedding_model, device=settings.embedding_device)
visual = SigLIPEncoder(config.visual_embedding_model, device=settings.embedding_device)

DenseRetriever(Retriever.DENSE_CAPTION, text, index,
               collection_name("caption", config.text_embedding_model.embedding_space))
DenseRetriever(Retriever.DENSE_SUMMARY, text, index,
               collection_name("summary", config.text_embedding_model.embedding_space),
               kind="summary")
DenseRetriever(Retriever.DENSE_VISUAL, visual, index,
               collection_name("visual", config.visual_embedding_model.embedding_space))
LexicalRetriever(QdrantLexicalIndex(index))                 # kind="summary" for summaries
```

The encoders load their weights once; keep one instance per process. Use the configuration of the published revisions being searched.

**Chunk lookup for `PostgresEventStore`.** Without a lookup, an event match shows the event's own span with a 5-second margin and cites every chunk of the event ([Hybrid retrieval](Hybrid_Retrieval.md)). `qdrant_chunk_lookup` reads the chunk payloads P13 already stored, so no PostgreSQL chunk table is needed for this:

```python
from recallcam_shared.indexes.qdrant import qdrant_chunk_lookup

lookup = qdrant_chunk_lookup(index, [
    collection_name("visual", config.visual_embedding_model.embedding_space),   # every chunk
    collection_name("caption", config.text_embedding_model.embedding_space),
])
PostgresEventStore(session_factory, chunk_lookup=lookup)
```

It matches `video_id`, `index_revision_id`, `chunk_id` and `kind="chunk"` (summary points are never returned) and tries the collections in order. A chunk of an unpublished revision is found too: the event store's scope already limits events to published revisions. One Qdrant request per cited chunk; enough for the event counts R03 returns, to be measured on real camera-days.

## Stored inputs

[`index_sources.py`](../worker/src/recallcam_worker/index_sources.py) reads only committed stages of the same job, through the P11 loader for the P06/P09 handoff (which checks job, recording, clock and stage ownership):

| Stage | Reads |
| --- | --- |
| P10, `StoredVisualSource` | Final chunks, their `FrameSelection`, and the selected frame JPEGs from `videos/{id}/indexes/{rev}/frames/`, each downloaded once into a scratch folder under `DATA_DIR/visual` that is removed after the call. |
| P13, `StoredIndexSource` | The same handoff with tracks and events, every P10 batch manifest in order, P11 caption outputs (a caption or an explicit skip per chunk) and P12 summaries from PostgreSQL. The captions and summaries stages must have succeeded. |

P13 refuses to run when visual embeddings or caption outputs do not cover exactly the final chunks, a chunk has two visual embeddings, or a P10 batch is missing or reordered.

`configured_visual_stage(factory, storage, settings)` and `configured_text_stage(factory, storage, settings)` build the stages with SigLIP or E5 from the job's configuration on `EMBEDDING_DEVICE`, and the configured Qdrant, like `configured_caption_stage`. The [production runtime](Full_Processing_Pipeline.md) now registers both factories with all other stages and claim-bound publication; full-flow acceptance remains pending.

## Stage, batches and checkpoints

The stage creates the four collections if needed, then writes chunk batches (`chunks_per_batch`, 64 by default) and then summary batches (64). Captions and summaries go to the encoder `ProcessingConfig.batch_size` at a time. Each batch upserts its points with `wait=true`, then writes a manifest at `videos/{video_id}/indexes/{revision}/text_embeddings/{batch:06d}.json`, with the point IDs per collection and the caption and summary `EmbeddingReference` records. A resumed job skips committed batches; a replayed batch overwrites the same point IDs, so nothing is duplicated. Progress counts chunks plus summaries, in `records`.

Inputs are checked before anything is written. The stage fails explicitly when:

- a chunk is not `final`, or its visual embedding or caption belongs to another chunk, recording or time range;
- the visual embedding's model differs from `visual_embedding_model`, or the text encoder differs from `text_embedding_model`;
- a track or event belongs to another recording;
- a summary cites an unknown chunk;
- a chunk or summary repeats, no chunk is given, or the sources belong to another job.

A chunk without a caption (an explicitly skipped static chunk) gets only its visual point. P14 checks that this is allowed.

## Deletion and cleanup

`QdrantIndex.delete(collection, video_id=..., revision_id=...)` is now called by [P15 worker cleanup](Index_Cleanup.md) for inventoried destinations on deletion/retention and superseded revisions. The configured P13 factory registers targets and uses P03 fenced index/storage wrappers. Direct component tests stay independent. Production registration is connected; real indexing/publication acceptance remains pending.

## Pending

- **Stage registration.** The stored inputs and configured runs exist; registration in `STAGES` waits for the other stages and P15.
- **Query encoders in the backend** (see Models).
- **Cleanup integration:** remaining production stage uploads must be fenced before activation; see P15 above.
- **P14** validates these collections against the manifests before P15 publishes.
- **Quality.** Model and BM25 parameters are unevaluated on surveillance captions; that needs R16 and SurvQA.

## Status

21 December 2026 · `qdrant_chunk_lookup`: one test against the Compose Qdrant with throwaway visual and caption collections (collection order and fallback, other revision, other recording, unknown chunk, a summary point citing the chunk, absent collection) and one for the empty collection list.

18 December 2026, on `feat/p13-text-embeddings-indexes`, based on main `c72de28`:

- 13 tests on the P01 synthetic recording, with a fake encoder and a fake index: tokens and BM25 weights, chunk and summary payloads, points and references per collection, every input check, the stage's batches, manifests and resume, no registration in `STAGES`, filter construction, unreachable Qdrant.
- One test against the Compose Qdrant 1.19.2 with throwaway collections, read through Boutheina's real `DenseRetriever` and `LexicalRetriever`. It covers collection metadata, refusal of another space, idempotent replay, camera, time and kind filters (including a window ending exactly at a chunk start and a UTC window), French accent-insensitive BM25, summaries, stored payloads and revision deletion.
- One opt-in test with the real model (`RECALLCAM_E5_TEST=1`), passed in a temporary container: `intfloat/multilingual-e5-base` at revision `d128750597153bb5987e10b1c3493a34e5a4502a`, CPU PyTorch. "quelqu'un à vélo près de l'entrée", "camionnette garée" and "cyclist near the door" each score higher on the matching English caption.

No real captions, P15 publication or retrieval quality were tested.

## Query-serving handoff

[Query embedding services](Query_Embedding_Services.md) now serve the same pinned
E5/SigLIP encoders through HTTP. Compose and `.env.example` supply the matching
query identities/spaces/collections. This supersedes the earlier unresolved query
encoder hosting choice; serving acceptance is recorded in that document. Index
formats, P13 ownership and processing-time embedding execution are unchanged.
