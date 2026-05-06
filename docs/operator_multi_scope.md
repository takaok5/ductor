# Operator Multi-Scope Runbook

This runbook covers running multiple Telegram chats/topics against different
repositories at the same time.

## Scope model

A runtime scope is the combination of:

- transport (`tg` for Telegram)
- chat ID
- topic ID (`None` for a private/root chat)
- selected repository path / repo ID
- provider session ID

Telegram topics are the recommended operator surface for parallel work. Use one
topic per repository or workstream.

## Starting two parallel repo sessions

1. Create or open two Telegram topics.
2. In topic A, select repo A with `/repo`.
3. In topic B, select repo B with `/repo`.
4. Send normal prompts in each topic.

Default foreground capacity is two active scopes. A third distinct scope is
blocked/queued according to the runtime path while the first two continue.

## Context cues

The Telegram control keyboard and run summaries include a `Context:` line with:

- scope label
- repo/branch
- model
- short provider session ID
- short scope ID
- attachment state
- busy/ready state

Check this line before approving plans or switching repos.

## Repo switching guardrail

Changing repo in a busy scope is blocked when any of these are true:

- foreground process is active
- background task is active for that scope
- prompt is queued
- inflight recovery record exists
- Auto continua is enabled

Safe operator choices:

- start a new session/topic for the other repo
- wait for the scope to finish, then retry `/repo`
- cancel and keep the current repo

Do not restart/kill the bot just to switch repos.

## Plan mode

`/plan ...` creates a draft in the current scope and shows Approve/Cancel.

- Approve executes only if chat/topic, repo, scope ID, and provider session still
  match the draft.
- Cancel clears the draft.
- Approvals from another topic or after repo/session changes are refused.

If approval expires, create a fresh `/plan ...` in the intended topic.

## Auto continua and tasks

Auto continua and background task results are scoped. A result from topic A is
reinjected only into topic A when scope metadata matches. If a result appears
unexpectedly, check the `Context:` line and task details before continuing.

## Lunel mirror

Codex streaming writes:

- latest legacy mirror: `~/.ductor/stream_mirror.json`
- scoped mirrors: `~/.ductor/stream_mirrors/<scope>.json`
- global index: `~/.ductor/stream_mirror_index.json`

Lunel should use the index/scoped path when available and treat the legacy file
as latest-only compatibility.

## Rollout checklist

1. Verify `max_parallel_scopes` is set as intended; default is `2`.
2. Use two topics with different repos for smoke testing.
3. Confirm each topic's `Context:` line shows the expected repo/scope.
4. Start one prompt in each topic and confirm both can progress.
5. Try switching repo in a busy topic and confirm the guardrail blocks it.
6. Create `/plan ...` in one topic and approve from another; confirm it is
   refused.
7. Check `stream_mirror_index.json` lists both active scopes during Codex runs.
