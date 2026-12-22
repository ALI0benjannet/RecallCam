# Chat/health preview (historical)

The old `feat/chat-health-preview` combined the conversation refinement and manual
model-health branches for review. Their changes and this preview history are now
integrated into the [team-testing baseline](Team_Testing.md), as requested by the user.
Use main after the consolidated merge; the preview is no longer a separate setup.

See [conversation interface](Investigation_Interface.md), [model health](Manual_Model_Health.md)
and [normal runtime](Investigation_Runtime.md) for current behavior. The original
preview ran no automated or rendered checks; current verification is recorded with
the consolidated release, without retroactively treating the old branch as tested.
