# Decide whether standalone Forge import requests need production dispatch

Status: proposed
Tracking issue: #231
Implementation PR: none yet

## Scope

Identify any standalone consumer of `tools/forge_import_check.py handle-event`
that needs to dispatch production imports. For each such consumer, record why
the AWS webhook and the supported manual `benchmark-import-pr.yml` workflow
do not meet its need.

## Non-goals

No general processor extraction, infrastructure change, or change to manual imports.

## Design

If no consumer needs production dispatch, keep the existing runbook guidance:
the CLI has no durable PR owner and cannot admit a production workflow run.
Remove the runbook's reference to #245 as pending implementation and record
the decision in #231. No handler change is needed.

Only if a consumer needs it, verify the webhook signature over the raw CLI
payload and submit the request to the existing worker queue. The worker
revalidates requester permission, the current head, pinned selection, and the
current App-owned action before reserving the whole PR. Keep the action check
distinct from the execution check that records the outcome. Use the worker's
existing dispatch, run admission, bounded watch, and recovery path.

## Dependencies

#234 and #278 have merged. The [import check contract](../docs/forge-import-check.md)
describes the shipped ownership and recovery behavior.

## Acceptance

Record the consumer finding. If none qualifies, verify the documented limits,
manual workflow pointer, and retirement of the tracking reference; stop there.
If CLI routing is needed, verify with focused tests that:

- Concurrent CLI and AWS deliveries for one PR, including different check IDs
  or heads, produce at most one active owner and one dispatch.
- Invalid signatures, unauthorized requesters, stale actions or selections,
  and unavailable durable state cannot trigger dispatch.
- A lost dispatch response or watch handoff recovers without a second dispatch.
  If execution-check creation succeeds but its confirmation read fails, recovery
  must not reset another owner or an attempt that may already have dispatched.
  Recovery preserves the execution outcome on its original check and establishes
  a fresh action before releasing PR ownership.

## Decisions

The open question is which standalone consumer, if any, requires production
dispatch. A CLI implementation depends on that finding.
