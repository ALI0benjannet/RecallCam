# Gemini 3.5 Flash Lite spot check

29 December 2026 · `gemini-3.5-flash-lite` through Google's OpenAI-compatible
endpoint. **Motion was the clearest error.** A person walked left across four
frames, but the caption explicitly called them stationary. Treat motion and
fine clothing details as claims to verify against the frames.

## Fresh observations

I checked the outputs against [CITIC-MTMC](CITIC_Development_Footage.md)
capture 1. Each sequence used four JPEGs at one-second intervals, 480 pixels
wide, in chronological order. Times below are offsets from the source start.
The direct requests used the repository prompts at temperature zero. No
private footage, frame files, credentials or application records are included.

| Check | Expected from the sample | Gemini response | Seconds |
| --- | --- | --- | ---: |
| P11 · HallSeg 30–33 s | One person walking left, blue trousers, dark shirt | Clothing correct. Called them stationary and described a dark cap that the frames do not clearly establish. | 2.09 |
| P11 · HallWide 60–63 s | Empty lobby, no visible change | Correct on occupancy and movement. | 1.92 |
| R10 · HallSeg 30–33 s | Blue trousers present | Yes, cited frames 1–4. | 2.20 |
| R10 · same sequence | Red trousers absent | No, cited frames 1–4. | 8.42 |
| R10 · HallSeg 30 s alone | Door entry cannot be inferred | Abstained with no supporting frames. | 1.35 |
| R14 · saved HallSeg caption, 24–34 s | Blue trousers explicitly described | Matched the supplied candidate with a verbatim quote. | 1.03 |
| R14 · same caption | Red trousers unsupported | No match. | 1.11 |

The two R10 clothing explanations also described the person as standing.
Correct yes/no answers can coexist with misleading explanations. In saved
HallSeg captions, the same seat was called grey at 24–34 s and purple at
32–42 s. The shade is ambiguous. This is a consistency issue, not proof
that the model invented an object.

These are seven selected checks, with related questions sharing evidence.
They cannot establish an accuracy rate. P11 used [caption.v3](../configs/prompts/caption.v3.md)
without track/event hints. R10 used [inspect.v3](../configs/prompts/inspect.v3.md)
with manually selected frames. Two HTTP 503 responses required a retry
(HallWide and blue trousers). Times cover the successful requests only.
R14 used [standing_query.v1](../configs/prompts/standing_query.v1.md) with the
worker's Decisions JSON schema. An exploratory JSON-only request returned
the wrong structure for the positive case and was excluded. Preserve the schema.
This bypassed retrieval, the agent loop, scheduling and delivery. No alerts were sent.

## Existing deployment measurements

Read-only snapshot on 29 December of six published recordings processed on
26–27 December. These figures exclude the fresh calls above.

| Measure | Recorded result |
| --- | --- |
| P17 source duration | 1,673.27 s across six jobs |
| Worker attempts | 6 successful, 12 interrupted. All six jobs ultimately succeeded. |
| Combined attempt time | 1,564 s including interrupted attempts, about 1.07 source seconds per active second. Queue and retry gaps excluded. |
| Worker CPU and memory | 1,990.9 CPU seconds, maximum sampled RSS about 1,190 MiB, Linux aarch64 with 10 visible CPUs |
| Indexing VLM | 102 requests, 2 failed, 582 s cumulative. 100 reported usage, 699,427 input and 10,846 output tokens. |
| Indexing LLM | 7 requests, 0 failed, 13 s cumulative. All reported usage, 17,942 input and 2,020 output tokens. |
| P11 stored outputs | 84 generated captions and 128 static skips across 212 chunks |
| R10 tool history | 3 successful calls and 1 failure. No correctness labels. |
| R14 event rule | One completed evaluation with 2 matches. Two notifications marked sent, one attempt each. Inbox receipt was not independently checked. |

The [P17 measurement limits](Processing_Metrics.md#limits-and-remaining-work)
apply. The snapshot cannot establish provider cost, GPU usage, causes of all
interruptions or performance on a representative camera-day. For formal
accuracy, use independently reviewed time ranges with positive, negative and
unanswerable cases, plus the actual retrieved candidates. Keep these development
samples separate from held-out evaluation.
