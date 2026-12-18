# R10 private frame loading

Owner: Mohamed Elgheith. Component verified within the scope below. Supplements
[clip inspection](Clip_Inspection.md), without enabling the live query route.

## Wiring and authorization

[`PrivateClipFrameSource`](../backend/src/recallcam_backend/query/frame_loading.py)
implements the existing `ClipFrameSource` port. For application use:

```python
frame_source = PrivateClipFrameSource(
    PostgresInspectionOriginals(factory, caller, plan), S3Storage(settings), settings
)
inspector = VLMClipInspector(http_vlm_client, frame_source)
```

The PostgreSQL resolver checks the current active account/role, R04 scope and the P15
catalogue in a fresh transaction, with a statement timeout. It requires the current
published revision and matching camera. The whole candidate must fit the planned
time range and the original recording timeline. Bucket/key/hash/size come from
application metadata; originals are scoped to `videos/{video_id}/`. There is no
unpublished-recording switch, model-selected storage key or signed URL decoder input.
Candidates extending beyond the question's period must be narrowed/grounded first.

The resolver checks again before returning frames. Revocation or a changed original
during staging/decoding prevents the subsequent VLM request. R09 still checks again
after inference. Caller/plan wiring and live authorized candidates remain pending
Boutheina's R03–R05 and the complete published index. No fixture substitutes for them.

## Bounded decoding

The source is staged into a private temporary directory under `DATA_DIR`. The new S3
read uses a separate client, no retries, [remaining-budget socket timeouts](https://docs.aws.amazon.com/botocore/latest/reference/response.html#botocore.response.StreamingBody.set_socket_timeout) and declared/
actual byte checks. It closes the response/client on all exits without mutating the
shared client's configuration. The staged file must match its registered SHA-256;
FFprobe dimensions and duration must also match.

FFmpeg selects sparse frames at uniform targets inside the candidate. The source rate
only reduces excessive targets for short clips. Actual timestamps come from decoded
PTS with `-copyts`, minus the probed container start. Recording-relative times become
absolute times using registered metadata. `MediaInfo.container_start` is an internal
probe field, not a P01 contract change. No nominal frame index is invented.

Decoded timestamps must be monotonic and inside the candidate. Duplicate timestamps
are collapsed. PNGs retain aspect ratio and report actual resized dimensions. Frame IDs
are deterministic from producer, source hash, video/revision, actual time and dimensions.
Their storage pointers remain empty because the frames are transient. The stored
original is preserved; staged media and frames are removed before returning, including
on failure. Missing or invalid evidence raises `ToolError`, never an empty success.

This is foreground query-time work, not worker indexing or background conversion.
Uniform sparse inspection does not replace Ali's P09 activity/redundancy selection
and cannot prove absence across the entire clip.

| Setting or bound | Default/purpose |
| --- | --- |
| `INSPECTION_MAX_ORIGINAL_BYTES` | 536870912 (512 MiB), complete original staging cap |
| `INSPECTION_MAX_EDGE` | 480 pixels on the longest output edge, configurable 64–1920 |
| `VLM_MAX_FRAMES`, `VLM_MAX_IMAGE_BYTES` | Existing frame-count and per-image bounds |
| Candidate span | At most 150 seconds, optionally lower in the inspector |
| Source pixels | At most 33,554,432, checked before decoding |
| FFmpeg diagnostics | 64 KiB; overflow kills/reaps the process and withholds raw diagnostics |

These are implementation bounds. Large originals fail explicitly; no truncated file
is treated as complete. Staging the full original can be costly. Retained-frame or
clip-artifact adapters can optimize this later. A shared deadline covers lookup,
download, checksum, probe and decoding. FFmpeg is killed/reaped on timeout; network
timeouts are per-operation/inactivity bounds, so a blocked operation can overrun wall
time before control returns. Late results are rejected before inference. No model
speed or quality result is implied.

## Verification

Generated-media tests cover MP4, MPEG, nonzero container origins, VFR, deterministic
timestamps/IDs, checksum/scope/size failures, cleanup, deadlines and diagnostic limits.
Synthetic published metadata exercises account, publication and query-time scope checks.
The full local gate also tests a real private object-storage stream with generated media.
Decoder-to-inspector HTTP integration uses explicitly mocked responses.

18 December 2026: the existing CITIC dataset was located locally in three captures
with five camera views each. A read-only copy of `capture1/HallSeg.mp4` (172.736 s)
was checked on the 30–34 s interval. The loader returned PNG frames at source times
30, 31, 32 and 33 s, all 480 × 384 and below the configured image-byte limit, with
scratch cleanup confirmed. This isolated check used synthetic IDs and a declared
synthetic recording clock. It did not create cameras, upload footage, publish an
index, call a model or measure semantic quality. The original dataset was preserved.

A direct Downloads mount stalled the first Docker extraction attempt. The isolated
test container was cleared with a graceful engine restart after confirming no other
workloads were running. Passing a temporary copy into the container avoided that
mount; application loading already uses private local scratch. The interrupted local
gate was discarded, with no leftover project containers/volumes.

The final `python3 scripts/check.py` passed on macOS ARM64: **725 tests passed**, one
pretrained-model opt-in test skipped, all 37 frozen contracts matched, migration 0008
had no schema drift, and Ruff/Black, frontend typechecking/production build, service
checks and disposable cleanup passed. All 22 new loader cases ran, including the real
S3 stream against isolated storage and the synthetic PostgreSQL authorization cases.
The scope is component behavior, not live retrieval, index quality or model accuracy.
No dependency or migration change was needed. The two inspection settings were added
to `.env.example`, Compose and the ignored local `.env` without replacing existing values.

The configured local LM Studio API on port 1234 refused connections during the
earlier session. A [later real Qwen smoke check](Live_VLM_Verification.md) started the
localhost server and connected this decoder to actual inference, recording remaining
quality/filter limitations. No external provider received footage,
and no dataset bytes or generated frames are committed.
