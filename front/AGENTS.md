# RecallCam frontend

Reuse [root instructions](../AGENTS.md) already in context. Consult them once if missing. Answer follow-ups from current context. Read only missing sections. Batch related lookups from root, e.g. `python scripts/context.py docs DESIGN#recording-player Playback_Preparation#user-flow-and-permissions` for player behavior.

## UI work

- For design, implementation and review, reuse the existing [product context](../PRODUCT.md) and [design system](../DESIGN.md). Load only missing sections, the relevant [Impeccable playbook](../.agents/skills/impeccable/SKILL.md) and its required references per [project guidance](../docs/Impeccable.md). For a small fix, start with the existing component and shared tokens.
- Reuse Tailwind tokens, shadcn/ui, the authenticated shell, shared API client, forms and notifications. Keep the forest/sage palette, Manrope, 252px sidebar, accessible mobile drawer and current RecallCam camera mascot. Use Lucide for ordinary UI icons.
- Support keyboard focus, accessible controls, responsive layouts, loading, empty, error/retry, pending and permission states. Show inline field errors and top-right Sonner feedback, including login. Confirm changes only after server success. Use real footage and metrics.
- Preserve role and route guards, server authorization and shared JWT handling. Keep secrets and internal hostnames out of browser code. Use the same-origin API proxy.

## Consult only the affected feature

- **Investigation** — Keep live and saved routes on the shared adaptive workspace. Preserve checked streaming, public activity, required reason, camera/period context, cancellation, correction, read-only history, evidence layout and citations. Keep private reasoning and arguments hidden. Consult [streaming](../docs/Agent_Runtime_and_Streaming.md) only for that behavior.
- **Recordings** — For [uploads](../docs/Recording_Library.md), preserve timezone validation, transfer/storage progress, private links and admin deletion. Keep [processing](../docs/Indexing_Queue.md) and [playback preparation](../docs/Playback_Preparation.md) explicit and separate. Reuse RecordingPlayer and PlaybackPreparationPanel. Keep the full frame visible, scope keyboard shortcuts to the player and preserve private playback state across link renewal. Keep telemetry off. Distinguish network and decoding errors.
- **Health and audit** — Preserve [manual model checks](../docs/Manual_Model_Health.md), gaps in measured samples, unknown usage, retry totals and the 24-hour activity window. Playback presence is distinct from indexing readiness. Use API-resolved audit names.
- **Deployment** — Consult [Containers](../docs/Containers.md) only for deployment changes. For acceptance status use the relevant [team testing](../docs/Team_Testing.md) section.

For frontend-only iterations run `python scripts/check.py front` from the repo root. Check the changed flow at relevant sizes. Reuse verified results and keep output brief. Follow the root full validation gate before merging. Reuse its result for the same tested revision. Update shared UI guidance only when its conventions change.
