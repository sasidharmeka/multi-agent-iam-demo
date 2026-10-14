# IAM testing and evaluation dashboard

The repository provides an independent Cloud Run service (`iam-evaluation`) with three tiers:

1. **Components**: run the fixed offline pytest suite from the dashboard. These tests use
   simulated providers and check authorization, catalog validation, SQL compilation, MCP,
   reports, email controls, workspace behavior and evaluation boundaries. Pytest pass/fail
   results are persisted, including skipped tests. The component runner accepts no shell
   command, path or arbitrary test upload.
2. **Trajectories and answers**: run eight smoke cases or the 132-case versioned benchmark
   in `benchmarks/iam_cases.json`. The real repository orchestrator and MCP service run against
   the configured Gemini model and BigQuery dataset. Cases cover all 22 concepts, general IAM
   questions, typo handling, follow-ups, user filters and actual unauthorized principals.
   Deterministic assertions inspect component ordering, concepts, entity filters, data intent,
   source attribution and authorization. Optional Gemini judging rates correctness,
   groundedness, coherence and fluency from the actual answer/evidence and available references.
3. **Human review**: inspect case outputs, evidence and traces, record 1–5 correctness,
   groundedness and clarity ratings, plus approve/reject/needs-work and comments.

## Deploy your separate URL

Evaluation-related pushes to `main` automatically deploy to the `dev` GitHub Environment.
The workflow always updates the same `iam-evaluation` service, keeping its URL stable.
Manual **Actions → Deploy IAM evaluation dashboard → Run workflow** remains available,
including explicit `prod` deployments. Existing variables are reused:
`GCP_PROJECT_ID`, `GCP_REGION`, `WIF_PROVIDER`, `DEPLOY_SERVICE_ACCOUNT`,
`RUNTIME_SERVICE_ACCOUNT`, `WEB_GOOGLE_CLIENT_ID`, `BIGQUERY_PROJECT`, `BIGQUERY_DATASET`,
`GEMINI_MODEL`, `GOOGLE_CLOUD_LOCATION`, and `QUERY_DEFAULT_SCOPE`.

Optional variables:
- `EVAL_CLOUD_RUN_SERVICE`: defaults to `iam-evaluation`; cannot equal `CLOUD_RUN_SERVICE`.
- `EVAL_RUNTIME_SERVICE_ACCOUNT`: use a dedicated service account, or reuse the existing runtime.

The runtime needs the existing Gemini access, BigQuery Job User plus dataset read permission,
and Firestore read/write (`roles/datastore.user`). Firestore's default database must already
exist; the existing workspace setup provides it. This workflow does not create a database.
The deploy identity needs the same Cloud Run source-build/deployment and service-account
impersonation permissions used by the existing deployment. An optional release gate also
requires Firestore read access for the deploy identity.

The workflow summary prints the new service URL. **Add that exact URL to Authorized
JavaScript origins on your existing Google OAuth web client** once before the first sign-in. Subsequent workflow runs reuse the same service URL;
you do not add an OAuth origin for each new revision. Keep the service name, project and
region unchanged. Reuse the
existing client ID; no Gmail scope or new email consent is needed for this dashboard.

The public page contains only the sign-in shell. Every evaluation read, execute, export and
review API verifies a Google ID token and permits **only `sasi02.meka@gmail.com`**. There is
no auth-disable switch or browser-supplied principal override. The account restriction does
not change the existing IAM web app's analyst allowlist. No direct browser Firestore access
is used; do not enable permissive Firestore security rules.

## Running and interpreting evaluations

Select **Run component tests**, or choose a smoke/full benchmark and **Start run**. Model
judging is optional. Each live case has an isolated conversation, with setup turns for
follow-ups. The evaluation runtime uses the same code revision as its deployment, rather
than calling an arbitrary URL. It does not populate production chat history or send email.
This first benchmark evaluates analysis paths; export/email workflows are covered by the
component suite, not live delivery tests.

One case is executed per authenticated HTTP request and saved before the browser requests
another. Stop pauses after the current case; closing the page stops subsequent cases. Resume
continues pending runs. A transactional Firestore lease prevents concurrent execution of the
same run. An interrupted worker is not automatically retried: start a new run, preserving
completed results from the old run. Runs are not untracked background tasks on Cloud Run.

Run/case documents persist in `iam_evaluation_runs`. Stored data include analysis results
and evidence, so access is owner-restricted. Detailed telemetry records span IDs, component
names, duration/status, token counts and BigQuery job IDs/bytes. It never records bearer
credentials, raw prompts, SQL parameter values or rows in trace metadata. Evidence appears
separately in the protected case result. Oversized evidence is explicitly omitted to stay
within Firestore's document limit.

The dashboard shows assertion rates, per-check rates, judge averages, latency, model token
usage, judge token usage, BigQuery bytes, failures and review progress. **USD cost is
unavailable**, rather than a fabricated estimate, until model/BigQuery prices are configured.
Judge failure is also unavailable, never a perfect score. Source attribution checks are
structural, not proof of factual groundedness; use judging and human inspection as well.

Version comparisons show the selected run next to a baseline. Compare the same benchmark
and dataset snapshot: live data changes can change answers independent of code changes.
General IAM questions have reference answers; live analytical facts are judged against
returned evidence, not invented fixed risk scores. Expand reference datasets with verified
facts from a frozen dataset for stronger correctness regression tests.

## Release gate

Dashboard status is `blocked` for critical assertion failures or critical rejected reviews,
`awaiting_review` for unfinished/unapproved cases, and `passed` after completion and approval.
A model rating alone never approves a release.

To enforce this in deployment, set `EVAL_APPROVED_RUN_ID` in the IAM deployment's GitHub
Environment. `Deploy read-only IAM agent` then requires a completed, approved **full** benchmark
with the exact `GITHUB_SHA` and BigQuery dataset before changing the live service. Leave the
variable unset while bootstrapping. For a gated release, deploy the candidate commit to the
evaluation service first, run/review it, then deploy that same commit to the IAM service.

## Relationship to Google ADK

This is the three-tier **ADK-style methodology applied to the existing custom orchestrator**.
It does not migrate the agent to ADK or claim that the custom traces are ADK-native events.
The protected ADK reference export uses EvalSet-shaped reference conversations for cases
with reference answers, for later use with an ADK-compatible agent. Live tool trajectories
remain the repository's observed instrumentation. An actual `adk eval` integration would
need a compatible ADK agent adapter and framework/version validation; it is not silently
substituted for the current execution model.

## Local verification

```bash
python -m pip install -r requirements-dev.txt
python -m ruff check iam_agent iam_mcp iam_eval tests main.py evaluation_main.py
python -m pytest -q
uvicorn evaluation_main:app --port 8081
```

Local dashboard operation needs Google ADC and the same Gemini, BigQuery and Firestore
permissions as deployment, plus `WEB_GOOGLE_CLIENT_ID` and the localhost origin registered
on the OAuth client. Tests use dependency injection and simulated identities; the deployed
service always uses verified Google tokens and persistent Firestore.

## Failure diagnosis and targeted reruns

New runs capture each proposed/repaired plan's structural choices, validation rejection code,
reason and (for unknown fields/metrics) allowed alternatives. The expanded case shows
**Failure diagnosis** and **Attempted plans and rejection reasons**; JSON exports include
`diagnostics`. Error metadata includes the workflow stage and reference for log correlation.
Objectives/purposes and arbitrary string filter values are omitted or redacted; numeric values,
dates and synthetic `userN` identities remain visible. No bearer credentials or raw SQL rows
are added to trace metadata. This instrumentation does not relax validation or change plans.

**Rerun this case** creates a new, isolated one-case run using the selected original case and
its setup turns. It runs against the currently deployed evaluation revision and uses the
original run's judge setting. Previous results/reviews are unchanged. Component runs use their
existing fixed suite and do not offer this action. Older runs cannot recover diagnostics that
were never captured; rerun only the affected case to collect them. A rerun may produce a
different plan, so its failure reason is evidence for the new execution, not proof of the old one.
