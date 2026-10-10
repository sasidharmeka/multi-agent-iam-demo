# Group 1 — Conversation, automation and reviewed email

This document distinguishes **implemented** features from **production prerequisites**
and deliberately deferred functionality. Code on a branch is not a deployed service.

## Conversation experience

- Existing web workspace has authenticated chat CRUD, rename, reopen, pagination,
  a Chat/Automations navigation layout, and editable saved email drafts.
- `WorkspaceStore` supports development-only memory or durable Firestore, with
  principal-scoped documents.
- `ConversationStore` and the Firestore backend hold bounded model context.
  New context selection retains recent exchanges plus lexically related earlier
  exchanges. Firestore examines up to 150 recent turns, never arbitrary users'
  conversations.
- Conversation turns record entities, domains, catalog concepts, and answer mode.
  These are heuristic relevance tags, not embeddings or ML-classified intent.
- Previously generated result references can expire. Conversation persistence
  does not make short-lived result objects permanent.
- Typo tolerance is initially prompt-driven, not a proven normalizer; ongoing
  regression coverage and quality evaluation are required.

## Scheduled IAM analyses

- Authenticated automation create/edit/pause/resume/archive/run and run history.
- IANA timezone validation, hourly/daily/weekly recurrence, and daylight-saving
  scheduling.
- Cloud Scheduler OIDC + verified internal Cloud Run tick worker.
- Owner authorization rechecked before query execution; IAM workflow is read-only.
- Firestore transactions claim jobs with short leases to avoid duplicate claims.
- Scheduled runs can regenerate report attachments and an email draft.
- Pending email approvals are owner-scoped records. The badge reflects pending
  approvals, not whether the Automations tab was opened.
- Users can reject an approval or prepare an editable draft. Preview and an
  explicit Gmail confirmation are required. A confirmed send changes the
  linked approval state; failed/uncertain sends are not blindly retried.
- Automatic unattended Gmail delivery is **not enabled**. It would require
  an independently authorized sender identity and secure delegated credentials,
  recipient policy, audit retention, and separate consent/configuration.

## Durability and deployment prerequisites

- Set `WORKSPACE_PERSISTENCE_ENABLED=true` after Firestore is provisioned and
  the Cloud Run service account has `roles/datastore.user`.
- Set `FIRESTORE_CONVERSATIONS_ENABLED=true` to persist the bounded planner
  context across instances. The workspace history store is separate.
- For durable scheduled attachments, choose a private GCS bucket and set
  GitHub Environment variable `REPORTS_GCS_BUCKET` to its **bucket name**.
- Run `scripts/setup_workspace.sh` as a project administrator with
  `GCP_PROJECT_ID`, `RUNTIME_SERVICE_ACCOUNT`,
  `DEPLOY_SERVICE_ACCOUNT` and optional `REPORTS_GCS_BUCKET` exported.
  The script creates missing cloud prerequisites and grants the runtime access.
- With no report bucket, report bytes remain process-local, can expire after
  15 minutes, and may not be available to later approvals.
- Keep the report bucket private, apply retention/lifecycle policies, and
  restrict access to the runtime service account. Never put OAuth tokens into
  Firestore, GCS objects or audit events.
- The deployment workflow must pass compile, Ruff, pytest and browser tests
  before updating Cloud Run. Verify GitHub Environment variables separately.

## Validation

Run locally:

```bash
python -m pip install -r requirements-dev.txt
python -m compileall -q iam_agent iam_mcp main.py
ruff check iam_agent iam_mcp tests main.py
python -m pytest -q
```

Browser tests: `python -m unittest discover -s ui_tests -v` after Playwright
and Chromium are installed.

## Remaining limitations

- No opt-in unattended Gmail sender or domain-wide delegated credential setup.
- Report-file lifecycle and regulated-data retention should be configured before
  storing real enterprise IAM datasets.
- Missing formal evaluation: groundedness, hallucination, relevance, intent
  accuracy, latency/cost and long-duration load testing.
- Cached full data results are not durable across process restarts.
- Scheduler, IAM scope, and storage IAM need real GCP staging verification.
- No automated IAM remediation or write privileges are included.
