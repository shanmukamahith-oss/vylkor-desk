#!/usr/bin/env bash
# Deploys one project-specific service. No account, project or billing defaults are changed.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${VYLKOR_PROJECT:?Set the confirmed GCP project ID}"
: "${VYLKOR_ACCOUNT:?Set the confirmed GCP account}"
region="${VYLKOR_REGION:-us-central1}"
project="$VYLKOR_PROJECT"
account="$VYLKOR_ACCOUNT"
service=vylkor-desk
repo=vylkor-desk
runtime="vylkor-runtime@${project}.iam.gserviceaccount.com"
builder="vylkor-builder@${project}.iam.gserviceaccount.com"
apis=(run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com firestore.googleapis.com aiplatform.googleapis.com)
cloud() { gcloud --quiet --account="$account" --project="$project" "$@"; }
number="$(cloud projects describe "$project" --format='value(projectNumber)')"
bucket="gs://vylkor-build-${number}-${region}${VYLKOR_STAGE_SUFFIX:-}"
cat <<PLAN
Account $account, project $project, region $region
APIs: ${apis[*]}
Resources: Cloud Run $service (public sandbox, request billing, service/revision min 0 and max 2, 1 vCPU, 512Mi, concurrency 40, timeout 300s)
Firestore Native Standard (default); two Vylkor collections; Artifact Registry $repo with one-image retention
One on-demand Cloud Build; temporary restricted source bucket $bucket and one source archive
Runtime and build service accounts with scoped IAM; Cloud Logging build output
Vertex native voice requires a private operator key. Sandbox connectors by default.
Zero minimum compute instances. Stored images/data, builds, active requests and model usage are metered.
PLAN
[[ "${1:-plan}" = "apply" ]] || exit 0
if [[ "$(cloud billing projects describe "$project" --format='value(billingEnabled)')" != "True" ]]; then
  echo "Existing billing must already be enabled for the confirmed project." >&2; exit 1
fi
cloud services enable "${apis[@]}"
for attempt in 1 2 3 4 5; do
  if services="$(cloud run services list --region="$region" --format='value(metadata.name)')"; then break; fi
  [[ "$attempt" != 5 ]] || exit 1
  sleep 8
done
if grep -Fxq "$service" <<< "$services" && [[ "$(cloud run services describe "$service" --region="$region" --format='value(metadata.labels.app)')" != vylkor-desk ]]; then
  echo "Existing service name belongs to a different application." >&2; exit 1
fi

umask 077
mkdir -p .local
tmpdir="$(mktemp -d)"
stage_owned=false
object=""
cleanup() {
  if [[ -n "$object" ]]; then cloud storage rm "$object" --format=none || true; fi
  if [[ "$stage_owned" = true ]]; then cloud storage buckets delete "$bucket" --format=none || true; fi
  rm -rf "$tmpdir"
}
trap cleanup EXIT
# Reads lists first, so a permission failure cannot be interpreted as an absent resource.
repo_names="$(cloud artifacts repositories list --location="$region" --format='value(name.basename())')"
if ! grep -Fxq "$repo" <<< "$repo_names"; then
  cloud artifacts repositories create "$repo" --repository-format=docker --location="$region" --labels=app=vylkor-desk
elif [[ "$(cloud artifacts repositories describe "$repo" --location="$region" --format='value(labels.app)')" != vylkor-desk ]]; then
  echo "Repository name already belongs to a different application." >&2; exit 1
fi
cloud artifacts repositories set-cleanup-policies "$repo" --location="$region" --policy=infra/cleanup.json --no-dry-run
dbs="$(cloud firestore databases list --format='value(name.basename())')"
if ! grep -Fxq '(default)' <<< "$dbs"; then
  [[ -z "$dbs" ]] || { echo "Another Firestore database exists; verify the free quota before creating a database." >&2; exit 1; }
  cloud firestore databases create --database='(default)' --type=firestore-native --edition=standard --location="$region"
fi
[[ "$(cloud firestore databases describe --database='(default)' --format='value(type)')" = FIRESTORE_NATIVE ]]
[[ "$(cloud firestore databases describe --database='(default)' --format='value(databaseEdition)')" = STANDARD ]]
[[ "$(cloud firestore databases describe --database='(default)' --format='value(freeTier)')" = True ]]
sa_list="$(cloud iam service-accounts list --format='value(email)')"
for id in vylkor-builder vylkor-runtime; do
  if ! grep -Fxq "${id}@${project}.iam.gserviceaccount.com" <<< "$sa_list"; then
    cloud iam service-accounts create "$id" --display-name="Vylkor Desk ${id#vylkor-}"
  fi
done
cloud projects add-iam-policy-binding "$project" --member="serviceAccount:$runtime" --role=roles/datastore.user --condition=None --format=none
cloud projects add-iam-policy-binding "$project" --member="serviceAccount:$runtime" --role=roles/aiplatform.user --condition=None --format=none
cloud projects add-iam-policy-binding "$project" --member="serviceAccount:$builder" --role=roles/logging.logWriter --condition=None --format=none
cloud artifacts repositories add-iam-policy-binding "$repo" --location="$region" --member="serviceAccount:$builder" --role=roles/artifactregistry.writer --format=none
# The staging bucket is dedicated to this project's on-demand Vylkor builds.
buckets="$(cloud storage buckets list --format='value(name)')"
if grep -Fxq "${bucket#gs://}" <<< "$buckets"; then
  echo "Staging bucket exists. Set VYLKOR_STAGE_SUFFIX to an unused short suffix." >&2; exit 1
else
  cloud storage buckets create "$bucket" --location="$region" --uniform-bucket-level-access --public-access-prevention --soft-delete-duration=0
  stage_owned=true
fi
cloud storage buckets add-iam-policy-binding "$bucket" --member="serviceAccount:$builder" --role=roles/storage.objectViewer --format=none
python3 infra/package_source.py "$tmpdir/source.tar.gz"
digest="$(shasum -a 256 "$tmpdir/source.tar.gz" | cut -c1-16)"
image="$region-docker.pkg.dev/$project/$repo/desk:$digest"
object="$bucket/source/$digest.tar.gz"
cloud storage cp "$tmpdir/source.tar.gz" "$object"
cp infra/cloudbuild.yaml "$tmpdir/build.yaml"
cat >> "$tmpdir/build.yaml" <<BUILD
source:
  storageSource:
    bucket: "${bucket#gs://}"
    object: "source/$digest.tar.gz"
BUILD
cloud builds submit --no-source --region="$region" --config="$tmpdir/build.yaml" --service-account="projects/$project/serviceAccounts/$builder" --substitutions="_IMAGE=$image" --suppress-logs
cloud storage rm "$object"
object=""
cloud storage buckets delete "$bucket"
stage_owned=false
python3 - "$tmpdir/env.json" "$project" "$region" <<'PY'
import json
import os
from pathlib import Path
import secrets
import sys
keyfile = Path(".local/operator-key")
if not keyfile.exists():
    with os.fdopen(os.open(keyfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
        stream.write(secrets.token_urlsafe(32))
values = {"VYLKOR_STORAGE":"firestore","GOOGLE_CLOUD_PROJECT":sys.argv[2],"GOOGLE_CLOUD_LOCATION":sys.argv[3],
          "GOOGLE_GENAI_USE_VERTEXAI":"true","VYLKOR_CONNECTORS":"sandbox",
          "VYLKOR_LIVE_ACCESS_KEY":keyfile.read_text().strip()}
values["GEMINI_LIVE_MODEL"] = os.getenv("GEMINI_LIVE_MODEL") or "gemini-3.8-live"
Path(sys.argv[1]).write_text(json.dumps(values))
PY
cloud run deploy "$service" --image="$image" --region="$region" --service-account="$runtime" \
  --allow-unauthenticated --min=0 --max=2 --min-instances=0 --max-instances=2 --cpu=1 --memory=512Mi \
  --concurrency=40 --timeout=300 --cpu-throttling --no-cpu-boost --env-vars-file="$tmpdir/env.json" --labels=app=vylkor-desk
cloud run services describe "$service" --region="$region" --format='value(status.url)'
