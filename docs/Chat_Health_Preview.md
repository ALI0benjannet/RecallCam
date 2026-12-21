# Chat and model-health review preview

`feat/chat-health-preview` combines two separate features for manual review. It is not
a production/main merge or a claim of automated verification.

| Change | Feature branch | Implementation commit |
| --- | --- | --- |
| Conversation layout, separate context controls, collapsible public Activity | `feat/investigate-chat-layout` | `2135805` |
| Manual tiny model checks and real-request health observations | `feat/manual-model-health` | `bace72c` |

Both start from main `6ffb6c3`, which contains the runtime wiring that Mohamed Elgheith
reported testing and approved for merge. The preview preserves both feature histories.
The only integration conflict was adjacent additions in DESIGN.md; both sections were kept.

No new tests, browser checks, provider requests or stack rebuild/start were performed by
the agent. Regression definitions were updated where behavior changed, but not run.

To review the combined application, keep this branch checked out and run:

```sh
docker compose up -d --build
```

Open Investigate: context should sit above the right evidence panel on desktop, the
composer should contain just the question, and Activity should expand actual public
progress/tool events. On small screens the context can expand above the conversation.
Reason remains required; each question is still independent.

Opening the app should not send model probes. Model status starts Not checked unless an
observation already exists. Refresh models/individual checks send tiny explicit prompts;
real model requests update last-observed state. Refresh metrics only reads app metrics.
Local `.env` is private and already prepared; other teammates configure their own keys.

Detailed behavior and manual checklists:

- [Conversation interface](Investigation_Interface.md)
- [Manual model health](Manual_Model_Health.md)
- [Normal runtime](Investigation_Runtime.md)

After user review, update each feature's recorded verification and integrate latest main
on that feature branch before its own merge. Do not treat the preview branch as approval
to merge either unverified feature. Automated verification remains pending until the
normal local gate is run or its omission is explicitly authorized by the user.
