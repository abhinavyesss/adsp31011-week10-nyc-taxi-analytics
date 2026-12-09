#!/usr/bin/env bash

# =====================================================================
# Builds the Docker image explicitly, pushes it to Artifact Registry and deploys it to Cloud Run.
# Run from Cloud Shell with: bash app/deploy.sh.
# Idempotent: Safe to re-run after code changes (each run pushes a new date-serial tag and redeploys).
# No keys are created or used - the app authenticates as the Cloud Run service account.
# =====================================================================
set -euo pipefail
cd "$(dirname "$0")"

# ---------------------------------------------------------------------
# 0. Settings (override any of them with env vars, e.g. SEMVER=v1.1.0 bash deploy.sh).
# ---------------------------------------------------------------------
PROJECT_ID="${PROJECT_ID:-handy-diorama-510901-t5}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-taxi-gemini-app}"
SA_NAME="${SA_NAME:-taxi-gemini-app-sa}"
REPO="${REPO:-adsp31011-w10-taxi}"
IMAGE_NAME="${IMAGE_NAME:-taxi-gemini-app}"
SEMVER="${SEMVER:-v1.0.0}"
TRACE="$(date +%Y%m%d-%H%M)"  # Date-serial tag, unique per run, so every deploy is traceable.
VERTEX_LOCATION="${VERTEX_LOCATION:-global}"
GEMINI_MODELS="${GEMINI_MODELS:-gemini-3.8-flash,gemini-3.7-flash}"  # Tried in order; the first available model wins.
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
# 1. Enable the APIs the app needs.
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

if [[ "${NEW_SA:-0}" == '1' ]]; then
    echo '>> Waiting 30s for IAM to propagate to the new service account...'
    sleep 30
fi

# ---------------------------------------------------------------------
# 3. Artifact Registry repository (created once) and Docker auth.
#    The repository is regional, in the same region as Cloud Run.
# ---------------------------------------------------------------------
if ! gcloud artifacts repositories describe "$REPO" --location="$REGION" >/dev/null 2>&1; then
    echo ">> Creating Artifact Registry repository $REPO..."
    gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" --quiet
fi
gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet

# ---------------------------------------------------------------------
# 4. Build, tag twice, push.
#    The --platform flag guarantees an amd64 image (what Cloud Run runs), even if built on an ARM laptop.
# ---------------------------------------------------------------------
echo '>> Building image...'
docker build --no-cache --platform linux/amd64 -t "${IMAGE_NAME}:${SEMVER}" .
docker tag "${IMAGE_NAME}:${SEMVER}" "${IMAGE}:${SEMVER}"
docker tag "${IMAGE_NAME}:${SEMVER}" "${IMAGE}:${TRACE}"

echo '>> Pushing image...'
docker push "${IMAGE}:${SEMVER}"
docker push "${IMAGE}:${TRACE}"
docker image ls "$IMAGE_NAME"

# ---------------------------------------------------------------------
# 5. Local proof: the container starts and Streamlit answers its health check.
#    Questions will not work locally (no service account inside a Cloud Shell container); that is tested on Cloud Run.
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
# 6. Deploy to Cloud Run by the TRACEABLE tag (never :latest).
#    The --set-env-vars flag uses '^@^' as the delimiter because GEMINI_MODELS itself contains commas.
#    The --max-instances flag caps cost if the public URL gets traffic, and --session-affinity keeps Streamlit's websocket on one instance.
# ---------------------------------------------------------------------
echo ">> Deploying $SERVICE from ${IMAGE}:${TRACE}..."
gcloud run deploy "$SERVICE" \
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
# 7. Record the URL and run the acceptance checks.
# ---------------------------------------------------------------------
URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
echo "$URL" > ../app_url.txt

echo '>> Acceptance checks...'
echo "HTTP status: $(curl -s -o /dev/null -w '%{http_code}' "$URL/_stcore/health")"  # Expect 200.
echo "Health body: $(curl -s "$URL/_stcore/health")"  # Expect ok.
echo "Running image: $(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(spec.template.spec.containers[0].image)')"
echo "Service account: $(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(spec.template.spec.serviceAccountName)')"
gcloud run revisions list --service "$SERVICE" --region "$REGION" --limit 3

echo ">> Deployed: $URL  (saved to app_url.txt - do not post it publicly)"
echo '>> Now open the URL and click the 4 required questions in the sidebar.'