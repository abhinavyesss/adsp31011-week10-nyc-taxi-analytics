#!/usr/bin/env bash

# =====================================================================
# Building the Docker image explicitly, pushing it to Artifact Registry and deploying it to Cloud Run.
# Running from Cloud Shell with: bash app/deploy.sh.
# Idempotent: Safe to re-run after code changes (each run is pushing a new date-serial tag and redeploying).
# No keys are being created or used - the app is authenticating as the Cloud Run service account.
# =====================================================================
set -euo pipefail
cd "$(dirname "$0")"

# ---------------------------------------------------------------------
# Retrying a command every 2 seconds until it is succeeding, for transient network errors.
# Cloud Shell is sometimes refusing connections to Artifact Registry mid-push; a later attempt is usually succeeding.
# Docker is skipping layers that were already uploaded, so each retry is only resending what is missing.
# There is no attempt limit, so press Ctrl+C if the same non-network error keeps repeating (e.g. a permission error).
# ---------------------------------------------------------------------
retry() {
    local attempt=1

    until "$@"; do
        echo "   Attempt ${attempt} failed; retrying in 2s (Ctrl+C to stop)..." >&2
        sleep 2
        attempt=$(( attempt + 1 ))
    done
}

# ---------------------------------------------------------------------
# 0. Defining the settings (overriding any of them with env vars, e.g. SEMVER=v1.1.0 bash deploy.sh).
# ---------------------------------------------------------------------
PROJECT_ID="${PROJECT_ID:-handy-diorama-510901-t5}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-nyc-taxi-gemini-app}"
SA_NAME="${SA_NAME:-nyc-taxi-gemini-app-sa}"
REPO="${REPO:-adsp31011-week10-nyc-taxi-analytics}"
IMAGE_NAME="${IMAGE_NAME:-nyc-taxi-gemini-app}"
SEMVER="${SEMVER:-v1.0.0}"
TRACE="$(date +%Y%m%d-%H%M)"  # Creating a date-serial tag, unique per run, so every deploy is staying traceable.
VERTEX_LOCATION="${VERTEX_LOCATION:-global}"
GEMINI_MODELS="${GEMINI_MODELS:-gemini-3.8-flash,gemini-3.7-flash,gemini-3.5-flash-lite,gemini-3.1-pro-preview}"  # Listing the models users can pick from; the first is the default and the fallback order.
BQ_DATASET="${BQ_DATASET:-nyc_taxi}"
BQ_TABLE="${BQ_TABLE:-trips_analytical}"
BQ_LOCATION="${BQ_LOCATION:-US}"
MAX_GB_BILLED="${MAX_GB_BILLED:-10}"

SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
AR="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}"
IMAGE="${AR}/${IMAGE_NAME}"
ENV_VARS="^@^GOOGLE_CLOUD_PROJECT=${PROJECT_ID}@VERTEX_LOCATION=${VERTEX_LOCATION}@GEMINI_MODELS=${GEMINI_MODELS}@BQ_DATASET=${BQ_DATASET}@BQ_TABLE=${BQ_TABLE}@BQ_LOCATION=${BQ_LOCATION}@MAX_GB_BILLED=${MAX_GB_BILLED}"

gcloud config set project "$PROJECT_ID" --quiet
echo ">> Project: $PROJECT_ID | Region: $REGION | Image: $IMAGE | Tags: $SEMVER, $TRACE"

# ---------------------------------------------------------------------
# 1. Enabling the APIs the app is needing.
# ---------------------------------------------------------------------
echo '>> Enabling APIs...'
gcloud services enable \
    run.googleapis.com \
    artifactregistry.googleapis.com \
    aiplatform.googleapis.com \
    bigquery.googleapis.com \
    iam.googleapis.com \
    --quiet

# ---------------------------------------------------------------------
# 2. Creating a dedicated runtime service account (least privilege, no keys).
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

if [[ "${NEW_SA:-0}" == '1' ]]; then
    echo '>> Waiting 30s for IAM to propagate to the new service account...'
    sleep 30
fi

# ---------------------------------------------------------------------
# 3. Creating the Artifact Registry repository (once) and configuring Docker auth.
#    The repository is being kept regional, in the same region as Cloud Run.
# ---------------------------------------------------------------------
if ! gcloud artifacts repositories describe "$REPO" --location="$REGION" >/dev/null 2>&1; then
    echo ">> Creating Artifact Registry repository $REPO..."
    gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" --quiet
fi
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet

# ---------------------------------------------------------------------
# 4. Building, tagging twice and pushing the image.
#    The --platform flag is guaranteeing an amd64 image (what Cloud Run is running), even if it is being built on an ARM laptop.
# ---------------------------------------------------------------------
echo '>> Building image...'
docker build --no-cache --platform linux/amd64 -t "${IMAGE_NAME}:${SEMVER}" .
docker tag "${IMAGE_NAME}:${SEMVER}" "${IMAGE}:${SEMVER}"
docker tag "${IMAGE_NAME}:${SEMVER}" "${IMAGE}:${TRACE}"

echo '>> Pushing image (retrying automatically on network errors)...'
retry docker push "${IMAGE}:${SEMVER}"
retry docker push "${IMAGE}:${TRACE}"
docker image ls "$IMAGE_NAME"

# ---------------------------------------------------------------------
# 5. Proving locally that the container is starting and Streamlit is answering its health check.
#    Questions are not working locally (no service account is available inside a Cloud Shell container); they are being tested on Cloud Run.
# ---------------------------------------------------------------------
echo '>> Local container check...'
docker rm -f taxi-local >/dev/null 2>&1 || true
docker run -d --name taxi-local -p 8080:8080 -e GOOGLE_CLOUD_PROJECT="$PROJECT_ID" "${IMAGE_NAME}:${SEMVER}" >/dev/null
for _ in $(seq 1 20); do
    if curl -sf localhost:8080/_stcore/health >/dev/null; then
        break
    fi
    sleep 1
done
echo "   Local health: $(curl -s localhost:8080/_stcore/health || echo 'FAILED')"
docker ps --filter name=taxi-local
docker rm -f taxi-local >/dev/null

# ---------------------------------------------------------------------
# 6. Deploying to Cloud Run by the TRACEABLE tag (never :latest).
#    The --set-env-vars flag is using '^@^' as the delimiter because GEMINI_MODELS is carrying commas itself.
#    The --max-instances flag is capping cost if the public URL is getting traffic, and --session-affinity is keeping Streamlit's websocket on one instance.
# ---------------------------------------------------------------------
echo ">> Deploying $SERVICE from ${IMAGE}:${TRACE}..."
retry gcloud run deploy "$SERVICE" \
    --image "${IMAGE}:${TRACE}" \
    --region "$REGION" \
    --service-account "$SA_EMAIL" \
    --allow-unauthenticated \
    --port 8080 \
    --set-env-vars "$ENV_VARS" \
    --labels "app-version=${SEMVER//./-}" \
    --memory 1Gi \
    --cpu 1 \
    --min-instances 0 \
    --max-instances 3 \
    --timeout 300 \
    --session-affinity \
    --quiet

# ---------------------------------------------------------------------
# 7. Recording the URL and running the acceptance checks.
# ---------------------------------------------------------------------
URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
echo "$URL" > ../app_url.txt

echo '>> Acceptance checks...'
echo "HTTP status: $(curl -s -o /dev/null -w '%{http_code}' "$URL/_stcore/health")"  # Expecting 200.
echo "Health body: $(curl -s "$URL/_stcore/health")"  # Expecting ok.
echo "Running image: $(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(spec.template.spec.containers[0].image)')"
echo "Service account: $(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(spec.template.spec.serviceAccountName)')"
gcloud run revisions list --service "$SERVICE" --region "$REGION" --limit 3

echo ">> The app is deployed at $URL."
