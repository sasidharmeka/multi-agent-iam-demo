# Group 1 implementation plan

Status: **in progress**. This document describes proposed work, not deployed functionality.

## Baseline (main branch, 3.4)

- `ConversationStore` in `iam_agent/conversation.py` is bounded and **in-memory**.
- `ActionResolver` in `iam_agent/actions.py` uses deterministic keyword checks plus Gemini structured actions.
- The browser sends a per-tab `conversation_id`; reports, results, and email previews currently have short-lived, process-local storage.
- Email sending requires an explicit reviewed preview and confirmed user action. Scheduled sending must not bypass this safety model.

## Stage A — Conversation reliability and persistence

- [x] Improve ActionResolver prompt for typo-heavy requests and contextual references (initial prompt-only change; **not** complete typo support).
- [ ] Add routing regression tests for misspellings, shortened email drafts, follow-up explanations, and exports.
- [x] Add an initial Firestore-backed store with owner-scoped hashed document paths and bounded reads; **not yet production-validated**.
- [ ] Complete Firestore schema and lifecycle design (stable message IDs, active state, tag indexes, pagination, ownership tests).
- [ ] Complete persistent conversation CRUD, pagination, and server-side authorization for all new endpoints (currently only get/append/list backend methods exist).
- [ ] Add tags (domains, topics, entities, concepts, intents) validated against the semantic catalog; store message and conversation tags.
- [ ] Retrieve recent turns plus relevant tagged history, bound context size, and preserve active entities/time filters/last result.
- [ ] Route selected context to resolver, retriever, planner, and answerer.
- [ ] Implement conversation sidebar: list, create, reopen, rename, continue; do not mix owners.
- [ ] Handle missing/expired result references explicitly. Do not assume persistence of conversation text makes short-lived report bytes permanent.
- [ ] Test concurrent writes, replay, authorization isolation, cost/latency, and Cloud Run restarts.

## Implementation note

The Firestore backend is opt-in with `FIRESTORE_CONVERSATIONS_ENABLED=true`. Enabling it requires Firestore database provisioning and Cloud Run runtime permissions; do not enable in production until migration, owner-isolation tests, concurrency behavior, and end-to-end tests pass. This branch is **not deployed**.

## Stage B — Scheduled automations

- [ ] Add Chat and Automations navigation (only one primary view visible at a time).
- [ ] Define authenticated automation CRUD, schedule/timezone, authorized scope, recipient allowlist, delivery mode, and pause state.
- [ ] Create shared Cloud Scheduler trigger + authenticated worker, with per-execution unique IDs and durable run states.
- [ ] Reuse existing deterministic IAM query planning, validation, authorization, and evidence-based reporting.
- [ ] Generate saved report and email draft, pending approval record, and notification count (unresolved approvals, not unread messages).
- [ ] Add edit/review/approve/reject and task history UI.

## Stage C — Delivery and reliability

- [ ] Implement automatic delivery **only** with explicit opt-in, validated recipient and data scope, and secure sending credentials.
- [ ] For approval mode, prohibit sending until the authenticated user explicitly approves the exact reviewed content and attachments.
- [ ] Enforce idempotency and reconcile uncertain send outcomes without blind retry.
- [ ] Add audit trail, failure notifications, retry limits, tests, and operational metrics.

## Non-goals

- Group 2 (cross-user caching, advanced semantic memory, token optimization) remains deferred.
- No IAM mutation/remediation is authorized.
- Do not mark stages complete until integration tests and deployment checks pass.
