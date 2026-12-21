# Impeccable for RecallCam

The project-local [Impeccable skill](../.agents/skills/impeccable/SKILL.md) supplies
frontend design, critique, accessibility, responsive-layout and polish guidance.
It is installed for this repository, rather than a developer's global account.
Codex discovers project skills under `.agents/skills`; agents that do not discover
this folder must read the linked `SKILL.md` through the project instructions.

## Use it

On Codex, use `$impeccable polish front/src/app/system-health/page.tsx`,
`$impeccable audit front/src/app/queue/page.tsx`, or
`$impeccable critique front/src/components/processing-history.tsx` as examples.
The target must be within the requested task. The skill is available on the next
turn; reload the coding tool if its skill picker has not refreshed.

For frontend work, read `PRODUCT.md`, `DESIGN.md`, `front/AGENTS.md` and the skill,
then load only the relevant playbook and its required references. Treat RecallCam's
application screens as **Operate** surfaces. Use the skill's context launcher once
per session as documented by `SKILL.md`; Windows has an accompanying `.cmd` launcher.
The launcher can download its upstream engine on first use. If it is unavailable,
follow the skill's documented fallback and read existing project context directly.

Keep these project decisions authoritative:

- Preserve the forest/sage palette, Manrope, shared Tailwind tokens and shadcn/ui.
- Reuse existing components and keep Sonner notifications at the top-right.
- Preserve permissions, evidence links and loading/error/empty states. Never add
  invented footage, measurements, claims or working processing/search flows.
- Refine within the requested scope. Installation does not authorize a redesign
  or rewriting `PRODUCT.md`/`DESIGN.md`; those files already contain agreed context.
- Work in the current agent session. Do not spawn or delegate to sub-agents unless
  the user explicitly requests it, even if an upstream playbook suggests delegation.
- Use available screenshots/browser tools when appropriate and report verification
  limits honestly. Keep RecallCam's existing feature-branch and local-check workflow.

This is a manual skill installation: no automatic hooks, background service, native
agent registration, browser extension or additional npm dependency is configured.
It does not alter the existing local validation pipeline. Run the normal full local
gate for application code changes; the skill does not replace it.

## Version and updates

- Upstream: [pbakaus/impeccable](https://github.com/pbakaus/impeccable).
- Installed skill version: **4.13.16**.
- Pinned commit: `ba1ff6f68a9f5ac8b0ef3275214765a0ec41a83f`.
- Licence/notices: [upstream provenance](../.agents/skills/impeccable/UPSTREAM.md).

Keep the skill directory, provenance and agent-guide links together in Git so all
teammates receive the same version. The upstream skill files are unchanged. Updates
are explicit: inspect a chosen upstream revision, reinstall with the skill-installer
helper into a temporary directory, then review the replacement diff on its own feature
branch. Do not run a broad installer that rewrites hooks or other agents' configuration
as a side effect of ordinary UI work. Keep screenshots, caches and other runtime
artifacts out of Git; agent tooling is excluded from application Docker images.

Installation checks cover the skill's metadata, referenced files, launcher presence,
licence/provenance and project-guide links. They do not establish rendered UI quality
or exercise the upstream engine. This installation changes no application code.
