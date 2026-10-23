# Deploy the read-only IAM agent

This guide covers the complete path from a fresh Google Cloud Shell to the authenticated web
interface. The GitHub Actions workflow builds and deploys the application after the one-time
Google Cloud setup.

## Updating an already working deployment to 3.4

Keep your existing GitHub Environment variables, including `WEB_GOOGLE_CLIENT_ID`.
**No new variable, Gmail password, OAuth client secret, or database is required.**
The new report actions and suggestion buttons work after redeploying. Gmail sending also
needs these one-time Google settings:

1. Open Cloud Shell in project `rapid-stage-506406-t4` and run:

   ~~~bash
   gcloud services enable gmail.googleapis.com \
     --project=rapid-stage-506406-t4 --quiet
   ~~~

2. In the same project, open **Google Auth Platform → Data Access → Add or remove scopes**.
   Add `https://www.googleapis.com/auth/gmail.send`; retain the existing basic identity scopes.
   The app requests `openid email` with the sending scope so the server can check the sender.
3. For personal Gmail testing, use **Audience → External → Testing** and add the Google account
   used to sign in to the app under **Test users**. Keep that account in
   `WEB_ANALYST_PRINCIPALS`. The email recipient does not need an app account.
4. Keep the existing Cloud Run base URL under the OAuth web client's **Authorized JavaScript
   origins**. This popup token flow does not introduce a redirect URI.
5. Run **Actions → Deploy read-only IAM agent → Run workflow**, branch **main**, environment
   **dev**. Reload your existing Cloud Run web page. Its `/healthz` should show version
   `3.4.0`.

The setup script now enables Gmail API for fresh installations too. Do not rerun all cloud
setup just to add this feature; the command above is sufficient for API enablement.
Google requires each sender to grant Gmail permission; the app cannot grant that consent
through a setup script. The first **Send email** click opens Google's consent popup when needed.
Choose the same Google account you used to sign in to the app.

[Gmail scope documentation](https://developers.google.com/workspace/gmail/api/auth/scopes)
classifies `gmail.send` as sensitive. Use test users while testing; a public rollout may require
Google OAuth verification. The app requests sending access, without inbox-reading access.
The [Google token model](https://developers.google.com/identity/oauth2/web/guides/use-token-model)
uses a short-lived access token and does not require storing a refresh token.

### Test the complete flow

Use the browser interface at the Cloud Run base URL:

~~~text
Which users are riskiest?
Give me this data so I can download it.
Prepare a detailed professional report from this analysis as Word and PDF.
Create a PowerPoint presentation from this analysis.
Draft an email and attach the previous Excel you produced.
~~~

Suggested follow-up questions appear as buttons. Clicking one immediately sends its text and
anchors it to the result beneath which it appeared. For the email draft, enter the recipient,
edit the subject/body if needed, and choose the actual files in the attachment list. Select
**Preview email**, review the exact message and filenames, then click **Send email**.
Confirm the message in Gmail's Sent folder. A chat message such as "yes" never sends mail.

New report/email controls are in the browser UI. The optional Google Chat app continues to
answer IAM questions; its plain-text interface does not include these browser controls.

### Retention and limits

The deployment remains one Cloud Run instance and needs no Cloud SQL:
saved analysis snapshots last up to 30 minutes; downloadable files and email drafts last up to
15 minutes, subject to bounded capacity. The router sees the latest eight saved results.
All these stores are in memory, so a restart, new revision, or scale-to-zero can clear them
earlier. An expired file is reported as unavailable; it is not silently regenerated as a
different attachment.

Files are owner-bound. An email preview freezes the selected attachment bytes even if the
download expires afterward. Files are capped at 16 MB, drafts at eight attachments and 12 MB
of attachment content, and the complete MIME email at 20 MB. Gmail's own quotas still apply.
The app never retries a send automatically. If the outcome is uncertain after a timeout,
check Gmail Sent; that draft is locked against another send.

Exports use the already returned rows and their original scope and limits. Asking for a
download does not retrieve additional rows. For a larger or different report, ask for a new
analysis with the desired criteria first. PDF abbreviates long table cells; Excel/CSV retain
the returned values. PowerPoint summarizes the analysis and charts supported risk-score rows.

For a multi-instance production deployment or durable reports across restarts, replace the
in-memory stores with an owner-scoped persistent result/file store and a durable send ledger
before increasing Cloud Run's instance limit.

## Previous 3.3 query changes (still included)

No new environment variables, secrets, IAM roles, or database are required for catalog-first
routing, evidence coverage checks, or report exports. Keep the existing `dev` values. Run
**Actions > Deploy read-only IAM agent > Run workflow**, select branch `main` and environment
`dev`, and wait for success. Reload the existing Cloud Run web page.

Open the service's `/healthz` URL. It should show `"version":"3.4.0"`, the deployed revision, and
four MCP tools including `search_iam_catalog`. This confirms which code is serving requests;
health alone does not verify live Gemini or BigQuery access. Test these exact requests:

```text
Which users are riskiest, and why?
Tell me about user12.
Show MFA bypasses and stale access for user12.
Tell me about MFA bypasses.
```

Version 3.3 uses all retained dates by default. The server removes model-added rolling windows
and date filters when the user has not explicitly requested dates. The maximum-lookback setting
has been removed: an old `QUERY_MAX_LOOKBACK_DAYS` GitHub variable is ignored and can stay as-is.
An explicit request such as "in 2025" or "during the last 365 days" can still filter dates.
Existing identity authorization, row, step, and byte limits continue to apply. Answers report the
applied time scope and distinguish historical observations from current risk.

The plain "which users are the riskiest" request uses a governed plan grouped by identity and
sorted by maximum stored risk score, without asking Gemini to generate the plan. More complex
questions still use Gemini with the catalog and deterministic validators. A `query_planning`
error happens before BigQuery executes and is separate from a successful query returning no rows.

If a data question still fails, the response now names the stage and error category. From an
existing authenticated Cloud Shell checkout, inspect its reference without changing resources:

```bash
cd "${HOME}/multi-agent-iam-demo"
git pull --ff-only origin main
bash scripts/diagnose_iam_agent.sh
# To restrict the last seven days of logs to one response, supply its reference:
bash scripts/diagnose_iam_agent.sh cae4f48ad410
bash scripts/diagnose_iam_agent.sh d3057a9fd55d
```

Use a reference from a new response if the older logs have expired. The helper displays the
active account, service revision, runtime identity, and application errors. It does not change
permissions or query identity rows. `bigquery_permission`, `bigquery_not_found`, `bigquery_schema`,
`gemini_request_rejected`, and `gemini_permission` identify different failure categories; the
logged underlying exception supplies the specific cause. A greeting succeeding only verifies
the general-answer path, not the structured planning and BigQuery path.

## What changed from the remediation demo

The read-only application does not use:

- Cloud SQL or `CLOUD_SQL_INSTANCE`;
- Secret Manager or `DATABASE_SECRET`/`DATABASE_URL`;
- analyst/approver separation or any `*_APPROVER_PRINCIPALS` setting;
- an action queue, approval cards, or decision endpoint; or
- Saviynt/AD mutation permissions.

The only continuing billable data services are Cloud Run when handling requests, Gemini model
calls, and BigQuery queries/storage. Cloud Run is configured with zero minimum instances and one
maximum instance. Every BigQuery step is dry-run first and limited by
`QUERY_MAX_BYTES_BILLED`.

## Prerequisites

- You are signed into Cloud Shell with an account that can administer project
  `rapid-stage-506406-t4` (Owner is sufficient for this demo setup).
- The default GitHub branch contains this version of the repository.
- The `IAM_NEW_1` pipeline has created dataset `iam_data_dev` and its 22 outputs.
- You have an OAuth web client ID ending in `.apps.googleusercontent.com`. The client ID is not
  a secret. Do not use or upload the OAuth client secret.

## Step 1: run the one-time Cloud Shell setup

Open [Google Cloud Shell](https://shell.cloud.google.com/), then paste this entire block:

```bash
set -euo pipefail

gcloud config set project rapid-stage-506406-t4
gcloud config list --format='text(core.account,core.project)'
gcloud projects describe rapid-stage-506406-t4 \
  --format='table(projectId,projectNumber,lifecycleState)'

cd "${HOME}"
if [[ -d multi-agent-iam-demo/.git ]]; then
  git -C multi-agent-iam-demo pull --ff-only
else
  git clone https://github.com/sasidharmeka/multi-agent-iam-demo.git
fi

cd "${HOME}/multi-agent-iam-demo"
chmod +x setup_iam_agent.sh
./setup_iam_agent.sh 2>&1 | tee "${HOME}/setup_iam_agent.log"
```

The script is idempotent and performs these actions:

1. verifies the active account and target project;
2. enables Vertex AI, BigQuery, Cloud Run, Cloud Build, IAM, STS, and related APIs;
3. creates or reuses `iam-agent-deploy` and `iam-agent-runtime` service accounts;
4. grants the runtime account Gemini and read-only BigQuery access;
5. grants the deployer Cloud Run source-deployment permissions and Service Account User on the
   runtime account;
6. discovers the project's actual default Cloud Build account, grants it `roles/run.builder`,
   and gives the deployer `actAs` permission on it;
7. creates or safely updates the GitHub WIF pool/provider to trust both `IAM_NEW_1` and
   `multi-agent-iam-demo`;
8. binds this repository's WIF principal to the deployer; and
9. checks whether `iam_data_dev` exists and prints every GitHub Environment variable.

It does not start a background job. If Cloud Shell closes while it is running, that shell process
stops. Open a new shell and rerun the same block; completed steps are reused.

### How to recognize success

The last heading is:

```text
===== SETUP COMPLETE =====
```

and the command returns to a prompt without an `ERROR: setup failed` message. The full output is
also in `~/setup_iam_agent.log` for that Cloud Shell home directory.

## Step 2: create the GitHub `dev` Environment

Open the GitHub repository and go to:

**Settings > Environments > New environment > `dev`**

Create these Environment variables, not repository secrets:

| Variable | Value | Required |
| --- | --- | --- |
| `GCP_PROJECT_ID` | `rapid-stage-506406-t4` | Yes |
| `GCP_REGION` | `us-central1` | No; default shown |
| `WIF_PROVIDER` | Printed by the setup script; expected `projects/427442249843/locations/global/workloadIdentityPools/github-actions/providers/iam-repo` for this project | Yes |
| `DEPLOY_SERVICE_ACCOUNT` | `iam-agent-deploy@rapid-stage-506406-t4.iam.gserviceaccount.com` | Yes |
| `RUNTIME_SERVICE_ACCOUNT` | `iam-agent-runtime@rapid-stage-506406-t4.iam.gserviceaccount.com` | Yes |
| `CLOUD_RUN_SERVICE` | `iam-agent` | No; default shown |
| `GOOGLE_CLOUD_LOCATION` | `us-central1` | No; default shown |
| `GEMINI_MODEL` | `gemini-2.5-flash` | No; default shown |
| `BIGQUERY_PROJECT` | `rapid-stage-506406-t4` | Yes |
| `BIGQUERY_DATASET` | `iam_data_dev` | Yes |
| `QUERY_MAX_ROWS` | `500` | No; valid range 1-5000 |
| `QUERY_MAX_BYTES_BILLED` | `500000000` | No; 500 MB per query step |
| `QUERY_MAX_STEPS` | `6` | No; maximum 8 |
| `WEB_GOOGLE_CLIENT_ID` | Your existing OAuth web client ID | Yes |
| `WEB_ANALYST_PRINCIPALS` | Your exact Gmail or Workspace email; comma-separate multiple users | Yes |
| `CHAT_ANALYST_PRINCIPALS` | Workspace email(s), or leave blank if not using Google Chat | No |
| `QUERY_DEFAULT_SCOPE` | `/company` | No; default shown |

That is the complete variable list. In particular, do not create `DATABASE_SECRET`,
`CLOUD_SQL_INSTANCE`, `DATABASE_URL`, `CHAT_APPROVER_PRINCIPALS`, or
`WEB_APPROVER_PRINCIPALS`.

CSV, Excel, PDF, Word, and PowerPoint downloads require no additional GitHub or Cloud Run variables. They
are generated from the already-returned evidence and held briefly in application memory.

The workflow itself sets `ENABLE_WEB_UI=true`, discovers the final Chat audience URL, and enables
Google Chat request-token verification.

### Optional: set variables with GitHub CLI

If `gh` is installed and authenticated in Cloud Shell, replace the two placeholders and paste:

```bash
export WEB_CLIENT_ID='YOUR_CLIENT_ID.apps.googleusercontent.com'
export ANALYST_EMAIL='YOUR_GOOGLE_ACCOUNT_EMAIL'
export REPOSITORY='sasidharmeka/multi-agent-iam-demo'

gh variable set GCP_PROJECT_ID --env dev --repo "${REPOSITORY}" --body 'rapid-stage-506406-t4'
gh variable set GCP_REGION --env dev --repo "${REPOSITORY}" --body 'us-central1'
gh variable set WIF_PROVIDER --env dev --repo "${REPOSITORY}" \
  --body 'projects/427442249843/locations/global/workloadIdentityPools/github-actions/providers/iam-repo'
gh variable set DEPLOY_SERVICE_ACCOUNT --env dev --repo "${REPOSITORY}" \
  --body 'iam-agent-deploy@rapid-stage-506406-t4.iam.gserviceaccount.com'
gh variable set RUNTIME_SERVICE_ACCOUNT --env dev --repo "${REPOSITORY}" \
  --body 'iam-agent-runtime@rapid-stage-506406-t4.iam.gserviceaccount.com'
gh variable set CLOUD_RUN_SERVICE --env dev --repo "${REPOSITORY}" --body 'iam-agent'
gh variable set GOOGLE_CLOUD_LOCATION --env dev --repo "${REPOSITORY}" --body 'us-central1'
gh variable set GEMINI_MODEL --env dev --repo "${REPOSITORY}" --body 'gemini-2.5-flash'
gh variable set BIGQUERY_PROJECT --env dev --repo "${REPOSITORY}" --body 'rapid-stage-506406-t4'
gh variable set BIGQUERY_DATASET --env dev --repo "${REPOSITORY}" --body 'iam_data_dev'
gh variable set QUERY_MAX_ROWS --env dev --repo "${REPOSITORY}" --body '500'
gh variable set QUERY_MAX_BYTES_BILLED --env dev --repo "${REPOSITORY}" --body '500000000'
gh variable set QUERY_MAX_STEPS --env dev --repo "${REPOSITORY}" --body '6'
gh variable set WEB_GOOGLE_CLIENT_ID --env dev --repo "${REPOSITORY}" --body "${WEB_CLIENT_ID}"
gh variable set WEB_ANALYST_PRINCIPALS --env dev --repo "${REPOSITORY}" --body "${ANALYST_EMAIL}"
gh variable set QUERY_DEFAULT_SCOPE --env dev --repo "${REPOSITORY}" --body '/company'
```

Do not paste an OAuth client secret into any command or GitHub setting.

## Step 3: verify the OAuth web client

In project `rapid-stage-506406-t4`:

1. Open **Google Auth Platform > Branding** and complete the app name, support email, and
   developer contact.
2. Under **Audience**, choose **External** for personal Gmail testing, keep the app in Testing,
   and add every test Gmail address.
3. Under **Clients**, open the Web application client whose ID is in
   `WEB_GOOGLE_CLIENT_ID`.
4. Add the exact Cloud Run base URL to **Authorized JavaScript origins** after the first deploy.
   Use only `https://HOST`, with no trailing slash or path.

If the service has already been deployed, get the base URL in Cloud Shell:

```bash
gcloud run services describe iam-agent \
  --project=rapid-stage-506406-t4 \
  --region=us-central1 \
  --format='value(status.url)'
```

For a first deployment when no URL exists, temporarily use `http://localhost:8080` as an origin,
deploy, add the resulting Cloud Run base URL, and then reload the page. Redeployment is needed
only if the client ID itself changes; changing the allowed origin in the same OAuth client does
not change the Cloud Run environment variable.

## Step 4: deploy from GitHub Actions

1. Open **Actions** in `sasidharmeka/multi-agent-iam-demo`.
2. Select **Deploy read-only IAM agent**.
3. Click **Run workflow**, select `dev`, and run it.
4. Open the successful job summary. It shows the web URL, health URL, and optional Chat endpoint.

The workflow runs compilation, Ruff, and tests before authenticating with WIF. It then deploys a
single scale-to-zero Cloud Run service from source. No JSON service-account key is used.

Run it again only after code or deployment-variable changes. Normal browser requests wake Cloud
Run automatically.

## Step 5: test the web interface

Open the base Cloud Run URL shown in the workflow summary. Sign in using an exact email listed in
`WEB_ANALYST_PRINCIPALS`, then try:

```text
What is shadow access?
Who are the ten riskiest users?
Why is user12 risky?
Show user12's timeline.
Compare MFA bypasses by application.
Which Finance users have stale access?
Show the riskiest users by application and export as CSV.
Analyze user16 and give me Excel and PDF reports.
Compare MFA bypasses by application in a Word document.
```

The first question can be answered generally. The other questions cause MCP catalog discovery,
a typed Gemini plan, deterministic SQL compilation, a BigQuery dry run, a bounded query, and a
grounded response. An explicit CSV, Excel/XLSX, PDF, Word/DOCX, or PowerPoint/PPTX request adds download buttons
below the answer. Download the files within 15 minutes; a Cloud Run instance restart also clears
them. The endpoint re-verifies the signed-in Google account and never returns another user's
report.

## Step 6: optionally configure Google Chat

The web interface is sufficient for personal Gmail testing. Google Chat app discovery usually
requires a supported Workspace account and may be restricted by a Workspace administrator.

In **Google Chat API > Configuration**:

1. provide an app name, description, and any publicly reachable HTTPS avatar image;
2. enable interactive features and direct messages;
3. under Triggers, choose a common HTTP endpoint for all triggers;
4. enter `https://YOUR_CLOUD_RUN_HOST/google-chat/events`;
5. choose the HTTP endpoint URL as the authentication audience;
6. restrict Visibility to the Workspace accounts listed in `CHAT_ANALYST_PRINCIPALS`;
7. set the app status to live/available and save; and
8. find the app under **New chat** at [chat.google.com](https://chat.google.com).

All message, added-to-space, and removed-from-space events use the same endpoint. There is no
approval trigger because the application is read-only.

## Verify everything from a new Cloud Shell

If the original shell closed, open a new one and paste:

```bash
set -u
PROJECT_ID='rapid-stage-506406-t4'
REGION='us-central1'

gcloud config set project "${PROJECT_ID}"
gcloud config list --format='text(core.account,core.project)'

echo '===== ENABLED APIS ====='
gcloud services list --enabled --project="${PROJECT_ID}" \
  --filter='name:(aiplatform.googleapis.com OR bigquery.googleapis.com OR cloudbuild.googleapis.com OR run.googleapis.com)' \
  --format='table(config.name)'

echo '===== SERVICE ACCOUNTS ====='
gcloud iam service-accounts describe \
  "iam-agent-deploy@${PROJECT_ID}.iam.gserviceaccount.com" \
  --project="${PROJECT_ID}" --format='value(email)'
gcloud iam service-accounts describe \
  "iam-agent-runtime@${PROJECT_ID}.iam.gserviceaccount.com" \
  --project="${PROJECT_ID}" --format='value(email)'

echo '===== BUILD ACCOUNT ====='
gcloud builds get-default-service-account --project="${PROJECT_ID}"

echo '===== WIF PROVIDER ====='
gcloud iam workload-identity-pools providers describe iam-repo \
  --workload-identity-pool=github-actions \
  --location=global \
  --project="${PROJECT_ID}" \
  --format='yaml(name,state,attributeMapping,attributeCondition)'

echo '===== BIGQUERY OUTPUTS ====='
bq --project_id="${PROJECT_ID}" ls "${PROJECT_ID}:iam_data_dev"

echo '===== CLOUD RUN ====='
gcloud run services describe iam-agent \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --format='table(metadata.name,status.url,status.latestReadyRevisionName)'

SERVICE_URL="$(gcloud run services describe iam-agent \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --format='value(status.url)' 2>/dev/null || true)"
if [[ -n "${SERVICE_URL}" ]]; then
  curl --fail --silent --show-error "${SERVICE_URL}/healthz"
fi
```

A healthy response includes `"mode":"read-only"`, `"version":"3.4.0"`, the revision, and the four
MCP tool names.

View recent application logs with:

```bash
gcloud run services logs read iam-agent \
  --project=rapid-stage-506406-t4 \
  --region=us-central1 \
  --limit=100
```

## Common failures

| Failure | Cause and fix |
| --- | --- |
| `gcloud config list account project` says unrecognized arguments | Use `gcloud config list --format='text(core.account,core.project)'` as shown above. |
| API prompt asks `Would you like to enable?` | Enter `y`, or rerun `setup_iam_agent.sh`; it enables all required APIs non-interactively. |
| Resource is `NOT_FOUND` during an early diagnostic | The old setup had not created it. Run the new idempotent setup script; Cloud SQL is no longer expected. |
| `client is not authorized` despite Owner appearing in Console | Confirm the active CLI email and exact project with `gcloud config list`; refresh Cloud Shell authorization or run `gcloud auth login` if it is the wrong identity. Organization deny policies can still override Owner. |
| WIF `credential is rejected by the attribute condition` | The provider does not trust `sasidharmeka/multi-agent-iam-demo`. Rerun the setup script and inspect the WIF provider verification output. |
| Build says caller cannot act as a service account | The deployer lacks Service Account User on the project's selected Cloud Build account. The new setup script discovers and grants this exact binding. |
| BigQuery dataset/table not found | Run the `IAM_NEW_1` full pipeline and confirm its target is `rapid-stage-506406-t4.iam_data_dev`. |
| BigQuery permission denied | Confirm the runtime account has BigQuery Job User and Data Viewer and the Cloud Run revision uses that runtime account. |
| Query rejected due to bytes | Narrow the time range/question or deliberately increase `QUERY_MAX_BYTES_BILLED` and redeploy. |
| Sign-in says origin is not allowed | Add the exact Cloud Run base URL under the OAuth Web client's Authorized JavaScript origins. |
| Sign-in succeeds but chat says unauthorized | Add the exact verified email to `WEB_ANALYST_PRINCIPALS` or `CHAT_ANALYST_PRINCIPALS`, then redeploy. |
| Google Chat app cannot be found | Confirm Workspace support, Chat API Visibility, live status, and administrator policy; personal Gmail can use the separate browser interface. |
| Health is good but an answer fails | Read Cloud Run logs; common causes are missing pipeline outputs, a query byte cap, or Vertex AI quota/permissions. |

## Optional cleanup of the old Cloud SQL demo

The refactored service does not automatically delete the old `iam-agent-db` instance or
`IAM_AGENT_DATABASE_URL` secret. Cloud SQL can continue billing while it exists, even when unused.

First deploy this read-only version successfully and confirm its Cloud Run configuration has no
`DATABASE_URL` or Cloud SQL attachment:

```bash
gcloud run services describe iam-agent \
  --project=rapid-stage-506406-t4 \
  --region=us-central1 \
  --format=export | grep -E 'DATABASE_URL|cloudsql|IAM_AGENT_DATABASE_URL' || true
```

If that prints nothing and you do not need the old demo state, these commands are destructive and
Google Cloud will ask for confirmation:

```bash
gcloud sql instances delete iam-agent-db \
  --project=rapid-stage-506406-t4

gcloud secrets delete IAM_AGENT_DATABASE_URL \
  --project=rapid-stage-506406-t4
```

Deleting the instance permanently removes its databases unless you first export or back them up.
These cleanup commands are never executed by the application, setup script, or deployment
workflow.


## Persistent workspace and scheduled automations (October 2026)

The dark workspace saves full visible question/answer exchanges in Firestore separately
from the bounded model context. New Chat creates an independent conversation; the left
sidebar reopens existing conversations and supports renaming. The history endpoint pages
through 50 exchanges at a time. Conversations previously cleared while using the old
in-memory UI cannot be reconstructed after a server restart. Report files use private Cloud Storage when `REPORTS_GCS_BUCKET` is configured; new
deployments require it so automation downloads survive restarts. Editable Gmail sessions
remain process-local; saved drafts must be previewed again before a reviewed send.

Before the first deployment of this feature, run the following in Cloud Shell **as a
project administrator**, from a checkout of this repository:

```bash
export GCP_PROJECT_ID=rapid-stage-506406-t4
export GCP_REGION=us-central1
export RUNTIME_SERVICE_ACCOUNT="iam-agent-runtime@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
export DEPLOY_SERVICE_ACCOUNT="iam-agent-deploy@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
export REPORTS_GCS_BUCKET="${GCP_PROJECT_ID}-iam-reports"
bash scripts/setup_workspace.sh
```

Use the actual account names from your GitHub Environment if they differ. This idempotent
setup enables Firestore and Cloud Scheduler, creates the default native Firestore database
only when absent, gives the runtime Firestore read/write access, and gives the deployer
scheduler-management and runtime-service-account attachment permissions. It does not remove
or overwrite existing data. The database location is set only when first created.

Set the same `REPORTS_GCS_BUCKET` in your GitHub Environment variables.

Then run **Actions → Deploy read-only IAM agent → Run workflow → dev (or prod)**.
The deployment workflow enables `WORKSPACE_PERSISTENCE_ENABLED` and
`FIRESTORE_CONVERSATIONS_ENABLED`, deploys the app, creates/updates one Cloud Scheduler
job per service, and configures its exact OIDC audience and expected service account.
The dispatcher endpoint is public at the transport layer just like the existing web UI,
but rejects requests without a verified Google token for that scheduler identity and audience.
Never use a browser token, a static shared secret, or an unauthenticated timer.

In **Automations**, create a named analysis with an hourly, daily, or weekly schedule and
an IANA time zone. Use **Run now** to test immediately, **Run history** to read saved results,
and **Open result chat** to continue the analysis. Edit, pause/resume, and archive are supported.
A paused automation can still be tested with Run Now. The app selects a suitable report format by default;
explicit format requests or form selections override automatic selection. Files are downloadable from run history.
Automatic email uses the owner’s Gmail account after one-time offline sending consent;
see [Gmail setup](#automatic-gmail-setup). It also applies to Run Now. Existing reviewed
Gmail sending remains available. Refresh tokens are encrypted in Firestore; access tokens
are temporary and not persisted. Model action tools stay disabled during scheduled analysis; only
the explicitly saved delivery configuration authorizes the server-side send.

Operational behavior:

- Up to 20 active/unarchived definitions per account; the dispatcher claims up to five due
  tasks each minute. A Firestore transaction and 10-minute lease prevent overlapping runs.
- Each analysis has a 195-second deadline. Schedules advance when claimed. Failed or interrupted
  occurrences are not automatically replayed; later scheduled occurrences continue. Use Run Now
  after a failure. This avoids duplicated expensive analyses from dispatcher retries.
- Daily/weekly schedules use the configured zone; nonexistent DST local times are skipped.
  A repeated local time during the autumn clock change can run twice. Hourly means one hour
  from saving/resuming the schedule. UI timestamps show the configured zone.
- The owner's current IAM grants are checked for every run. No owner identity can be supplied
  by the browser API. One account cannot list, read, rename, run, or edit another account's data.
- The original Cloud Run maximum of one instance is retained. This feature adds Firestore
  reads/writes and one Scheduler dispatch per minute, plus Gemini/BigQuery costs per analysis.
- History and saved automation runs are retained until an administrator removes them. Run history
  displays the latest 30 runs for a definition; archival stops future runs and preserves data.
- Without the persistence flag, offline development uses process memory and the UI explicitly
  warns that data will reset. Without scheduler configuration, the UI says timed runs are not
  connected; Run Now remains available. Production should use both.

If schedules do not fire, check the job's last execution in Cloud Scheduler, the configured
OIDC audience, and Cloud Run logs. If Firestore requests fail, verify the default database
exists and the runtime account has `roles/datastore.user`. The deployment fails with an
instruction to run the setup script if it cannot manage the dispatcher job.


## Automatic Gmail setup

1. Enable `gmail.googleapis.com` and `secretmanager.googleapis.com` in the OAuth client's
   project (the workspace setup script includes both). Use the existing **Web application**
   OAuth client whose ID is `WEB_GOOGLE_CLIENT_ID`.
2. Add the exact deployed service URL plus `/web/gmail/callback` to that client's
   **Authorized redirect URIs**. For this deployment:
   `https://iam-agent-fcptehyn4q-uc.a.run.app/web/gmail/callback`.
   Keep the existing Authorized JavaScript origin for sign-in. The workflow sets the
   matching `GMAIL_OAUTH_REDIRECT_URI` on Cloud Run.
3. Configure the consent screen for `openid`, `email`, and
   `https://www.googleapis.com/auth/gmail.send`. External apps in Testing must list their
   test users; their offline grants expire after seven days with Gmail scope. For durable
   production use, publish the consent configuration and complete any Google verification
   required for this sensitive scope. Revocation or account policy can still require reconnecting.
4. Store the OAuth client secret in Secret Manager. Generate a separate Fernet key using
   `python3 -c 'import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'`
   and store it as a second secret. Never commit or paste these values into chat, GitHub
   variables, or automation definitions. Grant the runtime service account
   `roles/secretmanager.secretAccessor` on each specific secret.
5. Set GitHub Environment variables `GMAIL_OAUTH_CLIENT_SECRET_SECRET` and
   `GMAIL_TOKEN_ENCRYPTION_KEY_SECRET` to the respective `secret-name:numeric-version`
   references. Set both together. Deploy using **Deploy read-only IAM agent**.
   The workflow mounts these secrets and removes the obsolete SMTP password mount.
6. Sign in, open Automations, select **Connect Gmail for automatic sending**, and consent
   using that same account. Save recipients and enable automatic email. Test with Run Now
   and check both run history and Gmail Sent.

Keep the encryption key stable across deployments. Changing it without migrating existing
ciphertext makes old connections unreadable and requires users to reconnect. Firestore
connection/state records must remain server-only; never expose them through client rules.
Disconnect stops future sends, but a send already submitted to Gmail may finish. A failed
remote revocation is shown in the UI with instructions to remove access in Google Account.
This setup is application administration; users need no SMTP credentials or app passwords.


## Separate evaluation dashboard

Deploy the owner-only evaluation service with **Actions → Deploy IAM evaluation dashboard**.
It reuses the existing Google Cloud environment and creates `iam-evaluation` as a separate
Cloud Run service. Add its URL to the OAuth client's Authorized JavaScript origins.
See [EVALUATION.md](EVALUATION.md) for Firestore permissions, test tiers, review and release gates.
