#!/usr/bin/env bash
# Run once as a project administrator in Cloud Shell before deploying this feature.
# Re-running preserves existing databases, conversations and scheduler jobs.
set -euo pipefail
: "${GCP_PROJECT_ID:?Set GCP_PROJECT_ID}"
: "${RUNTIME_SERVICE_ACCOUNT:?Set RUNTIME_SERVICE_ACCOUNT}"
: "${DEPLOY_SERVICE_ACCOUNT:?Set DEPLOY_SERVICE_ACCOUNT}"
GCP_REGION="${GCP_REGION:-us-central1}"
gcloud services enable firestore.googleapis.com cloudscheduler.googleapis.com \
  gmail.googleapis.com secretmanager.googleapis.com \
  --project="${GCP_PROJECT_ID}"
if ! gcloud firestore databases describe --database='(default)' \
  --project="${GCP_PROJECT_ID}" >/dev/null 2>&1; then
  gcloud firestore databases create --database='(default)' \
    --location="${GCP_REGION}" --type=firestore-native --project="${GCP_PROJECT_ID}"
fi
gcloud projects add-iam-policy-binding "${GCP_PROJECT_ID}" \
  --member="serviceAccount:${RUNTIME_SERVICE_ACCOUNT}" --role=roles/datastore.user \
  --condition=None --quiet
gcloud projects add-iam-policy-binding "${GCP_PROJECT_ID}" \
  --member="serviceAccount:${DEPLOY_SERVICE_ACCOUNT}" --role=roles/cloudscheduler.admin \
  --condition=None --quiet
# Required to attach the OIDC identity; normally already present for Cloud Run deployment.
gcloud iam service-accounts add-iam-policy-binding "${RUNTIME_SERVICE_ACCOUNT}" \
  --project="${GCP_PROJECT_ID}" --member="serviceAccount:${DEPLOY_SERVICE_ACCOUNT}" \
  --role=roles/iam.serviceAccountUser --condition=None --quiet
if [[ -n "${REPORTS_GCS_BUCKET:-}" ]]; then
  # A private bucket is required for durable scheduled report attachments.
  if ! gcloud storage buckets describe "gs://${REPORTS_GCS_BUCKET}" >/dev/null 2>&1; then
    gcloud storage buckets create "gs://${REPORTS_GCS_BUCKET}" \
      --project="${GCP_PROJECT_ID}" --location="${GCP_REGION}" \
      --uniform-bucket-level-access
  fi
  gcloud storage buckets add-iam-policy-binding "gs://${REPORTS_GCS_BUCKET}" \
    --member="serviceAccount:${RUNTIME_SERVICE_ACCOUNT}" \
    --role="roles/storage.objectAdmin"
fi
printf '%s\n' 'Workspace services are ready. Run the Deploy read-only IAM agent workflow next.'
