#!/usr/bin/env bash
# Build the image, push it, and point the web service and the daily job at it.
# Usage: scripts/deploy-gcp.sh <project-id> [region]
set -euo pipefail

PROJECT="${1:?usage: scripts/deploy-gcp.sh <project-id> [region]}"
REGION="${2:-europe-north1}"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT}/elforecast/app:$(date +%Y%m%d-%H%M%S)"

gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
docker build -t "$IMAGE" .
docker push "$IMAGE"

gcloud run jobs update elforecast-job --project "$PROJECT" --region "$REGION" --image "$IMAGE"
gcloud run deploy elforecast-api --project "$PROJECT" --region "$REGION" --image "$IMAGE"
gcloud run services describe elforecast-api --project "$PROJECT" --region "$REGION" \
  --format 'value(status.url)'
