# Feature branches

Use the `feat/` prefix for every new feature branch. Include the task ID when available and a descriptive name, for example `feat/p03-worker-orchestration`.

1. Check the working tree and fetch `origin`. Preserve unrelated work. Start a new feature with `git switch --no-track -c feat/p03-worker-orchestration origin/main`. When resuming, switch to the existing feature branch.
2. Implement the feature, update its documentation and [status](Feature_Status.md), and run `python scripts/check.py` successfully before declaring code ready. See [local validation](CI_and_Deployment.md) for prerequisites and failure handling. Keep commit messages short. Push with `git push -u origin HEAD`.
3. Before merging, fetch again and run `git merge origin/main` **on the feature branch**. Resolve conflicts there, preserving teammates' changes. If a conflict needs a product decision, leave the merge pending and explain it.
4. Run `python scripts/check.py` again if new main changes were integrated, then push the updated branch. Confirm that `git merge-base --is-ancestor origin/main HEAD` succeeds and the remote feature tip matches the tested commit. If main advances, repeat the sync and checks.
5. Merge only the tested feature when checks pass and any required reviews are complete. Respect repository branch protection. For a direct fast-forward, use `git push origin HEAD:main` without force. If the push is rejected, fetch and reassess. Never overwrite remote work.
6. Fetch and verify that the feature landed on remote main. Update local main with a fast-forward. Start the next requested feature from that updated base on a fresh branch.
