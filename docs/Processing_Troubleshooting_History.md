# Processing troubleshooting history

Historical observations, preserved for diagnostics. The current acceptance result is
in [Team testing](Team_Testing.md); these failed attempts are not the current status.

## Caption output and provider migration

On 21 December the user's running job advanced through `prepare`, `perception` and
`visual_embeddings` (22 chunks), then failed at `captions` after 11/22 chunks because
the model returned track ID `"0"` as a `supporting_event_ids` value when no events were
supplied. `caption.v2` and the bounded correction retry were added on a feature branch.
After the worker reloaded, retrying the captured `caption.v1` job corrected the `["0"]`
reply and advanced to chunk 16/22, where the output said "enters" while citing only a
same-track `ZONE_EXIT` event; the correction retry repeated it. At that point the captioner was changed to attach the single supplied matching same-track entry/exit event before validation
and the correction message names that remedy. On 21 December the deployment was
switched to the larger hosted `gemini-3.5-flash-lite` VLM through Gemini's
OpenAI-compatible endpoint, the VLM adapter was extended to accept the
`/v1beta/openai` base, and the shared baseline moved to `recallcam-baseline/2`
(provider-managed VLM version). Jobs keep their captured model settings and need a fresh
Process job to use Gemini. A fresh Gemini job (`c4888b15…`) completed prepare,
perception and visual embeddings, then failed at captions chunk 0 with 0 committed
records after two HTTP 200 replies were rejected by caption validation; the previous
build logged only `CaptionOutputError`, so the exact validation reason is unknown.
Chunk 0 supplies four frames, two person tracks and one same-track `ZONE_EXIT` event.
The captioner now accepts Markdown-fenced JSON, adds explicit personal-attribute,
timestamp and fencing remedies to the correction prompt, and logs safe rejection
reasons. The worker was restarted; retry and the full local gate were pending at that
checkpoint. Later acceptance is recorded in Team testing.


The later source review removed automatic citation completion. The model must cite
supporting events itself or correct/remove the claim within its bounded retry.
Changing model/format handling never makes an unsupported event valid.
