# Implementation plans

`plans/` holds versioned, reviewed design and implementation plans for work
that spans more than one change. A plan records intent and decisions; it is not
an operational contract. Current behavior is defined by code, schemas, and the
documents under `docs/`.

Use `plans/` for work such as a multi-step refactor, a new CI or evidence
pipeline, or a change with explicit prerequisites and a separately reviewed
implementation PR. Keep runbooks, contracts, and user-facing procedures in
`docs/`; plans link to them instead of copying them.

## Naming and status

One file per plan: `plans/<topic>.md`, using a lowercase hyphenated slug. Reuse
the existing file when a plan changes. Do not add dates to the filename; the
status header and Git history carry the timeline.

Every plan starts with these lines:

```text
Status: proposed
Tracking issue: #123
Implementation PR: none yet
```

`Status` is one of:

- `proposed` — under review; not agreed.
- `accepted` — agreed direction, implementation not merged.
- `implemented` — implementation merged and linked.
- `superseded` — replaced by another plan, which must be linked.

`Tracking issue` and `Implementation PR` are required. Use `none yet` only
while no link exists, and fill them in before moving to `accepted` or
`implemented`. Do not use `implemented` for partially landed work; keep the plan
`accepted` and list what remains in `Decisions`.

Changing a plan's status is part of the change that earns it. A plan PR may be
opened for review before a tracking issue exists; create one only when the
repository needs a durable owner for the work.

## Required sections

Each plan contains, in this order:

- **Scope** — what the plan changes and which components own it.
- **Non-goals** — work explicitly excluded, so reviewers can reject scope creep.
- **Design** — the chosen approach, its boundaries, and its failure modes.
- **Dependencies** — prerequisites, linked issues and PRs, configuration or
  infrastructure the plan assumes, and what must merge first.
- **Acceptance** — observable conditions that show the work is complete, with
  the tests or checks that prove them.
- **Decisions** — agreed choices, rejected alternatives, and open questions.

`plans/_template.md` is the starting point. Keep sections short enough to review
and specific enough to implement. Link to issues, PRs, and `docs/` pages rather
than restating them.

## Relationship to `docs/`

- `docs/` owns operational and behavioral documentation for shipped behavior.
- `plans/` owns proposed or in-progress direction and the reasoning behind it.

When a plan is implemented, update the relevant `docs/` page and mark the plan
`implemented`. Do not move a plan into `docs/`; keep the decision record and let
`docs/` describe the resulting system.

## CI behavior

A pull request whose complete diff stays under `plans/` runs the lightweight
checks only: PR change classification, commit signature verification, and the
secret scan. Build, schema/manifest validation, benchmark packaging, and
deployment checks are skipped because plan documents are not deployment inputs.

Any non-`plans/` path, including a deletion, a rename out of `plans/`, or a mixed
diff, runs the full pull-request pipeline. That includes changes to this
convention, the classifier, and the workflows. Merge-queue entries and
main-branch runs always take the full path. The required check contexts are
unchanged, so plans-only PRs still report the same successful required checks.

Adding a plan file does not authorize implementation. The implementation PR is
separate and follows the normal review path.
