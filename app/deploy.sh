#!/usr/bin/env bash

# =====================================================================
# Deploys the Streamlit + Gemini app to Cloud Run. Run from Cloud Shell with: bash app/deploy.sh.
# Idempotent: Safe to re-run after code changes (it just redeploys).
# No keys are created or used - the app authenticates as the Cloud Run service account.
# =====================================================================
set -euo pipefail
cd "$(dirname "$0")"

# ---------------------------------------------------------------------
# 0. Settings (override any of them with env vars, e.g. GEMINI_MODELS=... bash deploy.sh).
# ---------------------------------------------------------------------
PROJECT_ID="${PROJECT_ID:-handy-diorama-510901-t5}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-taxi-gemini-app}"
SA_NAME="${SA_NAME:-taxi-gemini-app-sa}"
VERTEX_LOCATION="${VERTEX_LOCATION:-global}"
GEMINI_MODELS="${GEMINI_MODELS:-gemini-3.8-flash,gemini-3.7-flash}"  # Tried in order; the first available model wins.
BQ_DATASET="${BQ_DATASET:-nyc_taxi}"
BQ_TABLE="${BQ_TABLE:-trips_analytical}"
BQ_LOCATION="${BQ_LOCATION:-US}"
MAX_GB_BILLED="${MAX_GB_BILLED:-10}"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud config set project "$PROJECT_ID" --quiet
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"

# ---------------------------------------------------------------------
# 1. Enable the APIs the app and the build need.
# ---------------------------------------------------------------------
echo '>> Enabling APIs...'
gcloud services enable \
    run.googleapis.com \
    cloudbuild.googleapis.com \
    artifactregistry.googleapis.com \
    aiplatform.googleapis.com \
    bigquery.googleapis.com \
    iam.googleapis.com \
    --quiet

# ---------------------------------------------------------------------
# 2. Dedicated runtime service account (least privilege, no keys).
# ---------------------------------------------------------------------
if ! gcloud iam service-accounts describe "$SA_EMAIL" >/dev/null 2>&1; then
    echo ">> Creating service account $SA_EMAIL..."
    gcloud iam service-accounts create "$SA_NAME" --display-name='Taxi Gemini app (Cloud Run runtime)' --quiet
    NEW_SA=1
fi

echo '>> Granting runtime roles...'
for ROLE in roles/bigquery.dataViewer roles/bigquery.jobUser roles/aiplatform.user; do
    gcloud projects add-iam-policy-binding "$PROJECT_ID" \
        --member="serviceAccount:${SA_EMAIL}" \
        --role="$ROLE" \
        --condition=None \
        --quiet >/dev/null
    echo "   $ROLE"
done

# Source deploys build with the default compute service account; newer projects need run.builder on it.
# TODO: If your build already works, this is harmless; if it fails with a permission error, this is why.
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
    --role='roles/run.builder' \
    --condition=None \
    --quiet >/dev/null || echo '   (could not grant roles/run.builder to the build account - continuing)'

if [[ "${NEW_SA:-0}" == '1' ]]; then
    echo '>> Waiting 30s for IAM to propagate to the new service account...'
    sleep 30
fi

# ---------------------------------------------------------------------
# 3. Build from source and deploy.
#    The --set-env-vars flag uses '^@^' as the delimiter because GEMINI_MODELS itself contains commas.
#    The --max-instances flag caps cost if the public URL gets traffic, and --session-affinity keeps Streamlit's websocket on one instance.
# ---------------------------------------------------------------------
echo ">> Deploying $SERVICE to Cloud Run ($REGION)..."
gcloud run deploy "$SERVICE" \
    --source . \
    --region "$REGION" \
    --service-account "$SA_EMAIL" \
    --allow-unauthenticated \
    --set-env-vars "^@^GOOGLE_CLOUD_PROJECT=${PROJECT_ID}@VERTEX_LOCATION=${VERTEX_LOCATION}@GEMINI_MODELS=${GEMINI_MODELS}@BQ_DATASET=${BQ_DATASET}@BQ_TABLE=${BQ_TABLE}@BQ_LOCATION=${BQ_LOCATION}@MAX_GB_BILLED=${MAX_GB_BILLED}" \
    --memory 1Gi \
    --cpu 1 \
    --min-instances 0 \
    --max-instances 3 \
    --timeout 300 \
    --session-affinity \
    --quiet

# ---------------------------------------------------------------------
# 4. Record the URL for submission.
# ---------------------------------------------------------------------
URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
echo "$URL" > ../app_url.txt
echo ">> Deployed: $URL  (saved to app_url.txt - do not post it publicly)"