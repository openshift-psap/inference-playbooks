# Merge queue

`main` lands work through a GitHub merge queue. Pull requests are promoted, not
merged directly: the queue builds a temporary group branch from the current
`main`, runs the required checks against that group, and only then lands it as a
squash commit.

## Why

Recipe pull requests mostly add disjoint directories, so conflicts are rare but
real: the shared files are the generated
[contributor label index](custom-label-index.yaml), `models/<id>/model.yaml`,
`engine-versions/index.yaml`, and edits to existing recipes and platform
overrides. Without a queue, a pull request that is green today becomes
unmergeable the moment another pull request lands, and the fix is a rebase plus a
fresh ten-minute CI run.

The queue removes both round trips:

- An out-of-date branch does not need updating. The group is built from the
  current `main`, so staleness has no effect on mergeability or on the checks
  that decide the merge.
- A conflicting pull request cannot be enqueued at all. If `main` moves between
  promotion and the group build, the pull request is dequeued before any check
  runs.

## Review policy

Review is optional for pull requests to `main`. A maintainer can promote a
pull request, including their own, without a second person's approval. Use
**Merge when ready** so the required checks run on the queue entry.

To configure this policy in **Settings → Rules → Rulesets**, set
`require-review` to **Disabled**. Keep `protect-main-direct-push` active: it
requires a pull request with zero required approvals and enforces the merge
queue and its status checks.

## Required checks

Only these checks gate the queue. Every one of them must run on `merge_group`:

| Context | Workflow | What it proves |
| --- | --- | --- |
| `verify` | `commit-signatures-queue.yml` | every commit about to land is GitHub-verified |
| `hardware-profiles` | `recipe-evidence.yml` | schema validation, schema-change gating for recipe PRs, flags, layout, raw-manifest conversion, generated label index |
| `build` | `pages.yml` | full test suite, catalog build, no tracked drift |

Deliberately not required, because they are either expensive or cannot report on
a queue entry:

- `contributor-bundles` — builds and scans the runner image for two
  architectures. It is skipped on `merge_group` and still runs on the pull
  request.
- `Native macOS` — path-scoped and the slowest job in the repository.
- `Model coverage` — its workflow carries a `paths:` filter. A required check
  that never starts stays "Expected" and hangs the queue.

Adding a required check means adding `merge_group:` to its workflow **and**
teaching `tools/ci_baseline.py` about the event. It rejects unknown events on
purpose.

Two details follow from how GitHub builds a queue entry:

- With `SQUASH` landing, the group head is a single-parent squash commit on the
  captured base, not a merge commit. The baseline resolver therefore accepts
  any commit that descends from the group base instead of requiring a second
  parent.
- The queue signature check is a separate workflow. Putting `merge_group:` in
  the same file as the `pull_request_target:` trigger produced a
  `startup_failure` on the first queue entry, with no jobs created, so the
  queue trigger stays isolated. The job id is still `verify`, which is what the
  ruleset requires.

## Mergeability probe

`mergeability-probe.yml` trial-merges every open pull request head with the
current default branch using `git merge-tree`. It publishes a `mergeability`
commit status on each head and one sticky comment on conflicting pull requests.

It is advisory. It is not a required check, does not block a merge, and does not
run pull request code: it fetches head refs as data and executes default-branch
tooling only. Its value is timing — `pull_request` workflows do not run at all on
a conflicted pull request, and no pull request event fires when `main` moves, so
without the probe a pull request can sit silently conflicted with stale green
checks.

## Operating notes

- Promote with `gh pr merge <number>` and no strategy, or the **Merge when
  ready** button. If required checks have not passed yet, this enables
  auto-merge and the queue entry follows.
- Landing is squash-only. Rebase is disabled, which keeps the
  "every pull request commit was verified" property meaningful.
- Merged branches are deleted automatically; `staging/all-pr-manifests` is not a
  pull request head and is unaffected.
- A queue entry that fails a required check is removed from the queue. Fix the
  branch and promote it again; there is no separate "update branch" step.
