# P08/P09 recording-end bounds

## Observed failure

HallSeg's job `734b2d92-66a0-4331-9993-678b9541087b` failed P14's timeline check:
`Track lies off the recording timeline.` The original duration was 172.736 seconds;
track 8 ended at 172.800 seconds, a 64 ms overrun. All other eight validation checks
passed. The revision stayed staged and was not published.

The old P08 implementation extended a track's last decoded observation by one nominal
CV period: `last_t + 1 / cv_fps`. P09 duration events did the same. This assumes the
entire sampling interval fits inside the source. At 5 FPS, a final observation at
172.600 produced an end of 172.800. Actual decoded timestamps can also differ from
nominal requested slots on variable-frame-rate/MPEG footage. A complete nominal slot
therefore does not guarantee that its decoded frame has a complete period remaining.
The calculation existed before the recent serving/notification features. Whole-grid
synthetic durations and tracks ending earlier do not expose this edge case.

## Producer correction

- Both `PerceptionEngine` and `EventExtractor` now require a positive, finite recording
  end. The production stage supplies the earlier of the source/container duration and
  the actual video-stream end, using the original P06 timeline.
- A shared helper caps the estimated support interval at that end. Actual observations
  at or beyond the exclusive bound fail early; they are not moved or silently hidden.
- Track/event absolute endpoints are calculated from the corrected relative endpoint.
- P09 applies minimum stop/dwell/loiter duration **after** clipping, preventing a final
  partial interval from falsely reaching a duration threshold.
- Activity selection uses the real last observation when the track closes in its batch.
  It does not recover that timestamp by subtracting a nominal period from a capped end.
- The source bound is saved in checkpoints and checked on restoration; P09 also binds
  the sampling rate. P08 producer/state versions are 0.2/3; P09 versions are 0.2/2.
  Legacy unbounded checkpoints are rejected rather than mixed with the new policy.
- P01 contracts and P14 validation/tolerances are unchanged. No environment variable,
  schema migration, detector change or model download is required.

## Existing failed recordings

This corrects newly generated outputs. It does not rewrite a failed revision's saved
tracks, event manifests, captions or indexes. A normal Retry preserves successful stage
checkpoints and would therefore reuse the old invalid perception output. Create a fresh
explicit processing request/revision for affected recordings after deploying the fix.
Do not widen P14 tolerance, edit a published snapshot or mark the old job successful.
No job was re-enqueued and no footage/model request was made during this correction.

## Verification

35 focused tests passed with synthetic/oracle detections, including partial intervals,
correct absolute endpoints, duration thresholds, out-of-range rejection, checkpoint
resume and a stage-level shifted-decoded-timestamp case that verifies selection timing.
The full isolated local gate passed: **1,351 Python tests passed, 3 skipped**,
**10 frontend tests**, lint/format, contracts, migrations/schema drift, container
checks, production build and disposable cleanup. The fix was integrated from
main `1b9fd0a` on `feat/p08-recording-end-boundaries`. No real detector/provider run or production-data
mutation is claimed.
