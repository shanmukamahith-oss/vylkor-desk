#!/usr/bin/env bash
# Deploys one project-specific service. No account, project or billing defaults are changed.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${VYLKOR_PROJECT:?Set the confirmed GCP project ID}"
: "${VYLKOR_ACCOUNT:?Set the confirmed GCP account}"
region="${VYLKOR_REGION:-asia-south1}"
project="$VYLKOR_PROJECT"
account="$VYLKOR_ACCOUNT"
service=vylkor-desk
repo=vylkor-desk
receipt_queue=vylkor-fcr-receipts
runtime="vylkor-runtime@${project}.iam.gserviceaccount.com"
builder="vylkor-builder@${project}.iam.gserviceaccount.com"
apis=(pubsub.googleapis.com ces.googleapis.com dialogflow.googleapis.com run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com firestore.googleapis.com aiplatform.googleapis.com secretmanager.googleapis.com calendar-json.googleapis.com gmail.googleapis.com sheets.googleapis.com drive.googleapis.com docs.googleapis.com slides.googleapis.com bigquery.googleapis.com geocoding-backend.googleapis.com cloudtasks.googleapis.com)
cloud() { gcloud --quiet --account="$account" --project="$project" "$@"; }
source infra/conference_iam.sh
ensure_receipt_queue() {
  local names action=create
  names="$(cloud tasks queues list --location="$region" --format='value(name.basename())')"
  if grep -Fxq "$receipt_queue" <<< "$names"; then action=update; fi
  cloud tasks queues "$action" "$receipt_queue" --location="$region" \
    --max-concurrent-dispatches=1 --max-dispatches-per-second=0.2 \
    --max-attempts=12 --max-retry-duration=86400s --min-backoff=45s --max-backoff=3600s --max-doublings=7
  cloud tasks queues add-iam-policy-binding "$receipt_queue" --location="$region" \
    --member="serviceAccount:$runtime" --role=roles/cloudtasks.enqueuer --format=none
  local callbacks=vylkor-scheduled-callbacks
  action=create
  if grep -Fxq "$callbacks" <<< "$names"; then action=update; fi
  cloud tasks queues "$action" "$callbacks" --location="$region" --max-concurrent-dispatches=2 \
    --max-dispatches-per-second=2 --max-attempts=10 --max-retry-duration=86400s --min-backoff=10s --max-backoff=3600s
  cloud tasks queues add-iam-policy-binding "$callbacks" --location="$region" \
    --member="serviceAccount:$runtime" --role=roles/cloudtasks.enqueuer --format=none
}
number="$(cloud projects describe "$project" --format='value(projectNumber)')"
bucket="gs://vylkor-build-${number}-${region}${VYLKOR_STAGE_SUFFIX:-}"
cat <<PLAN
Account $account, project $project, region $region
APIs: ${apis[*]}
Resources: Cloud Run $service (authenticated customer service, request billing, service/revision min 0 and max 2, 1 vCPU, 512Mi, concurrency 40, timeout 300s)
Firestore Native Standard (default); sessions, registries, queue, device state, receipts and quota; Artifact Registry $repo with one-image retention
One on-demand Cloud Build; temporary restricted source bucket $bucket and one source archive
On-demand Cloud Tasks queues for first-contact receipts and scheduled customer callbacks
Runtime and build service accounts with scoped IAM; Cloud Logging build output
Vertex uses the Cloud Run service identity. Customer calls share a daily allowance.
Workspace uses dedicated resources and pinned Secret Manager versions. The team inbox requires an authorized Google account.
Zero minimum compute instances. Stored images/data, builds, active requests and model usage are metered.
PLAN
case "${1:-plan}" in
  plan) exit 0 ;;
  receipt-queue)
    cloud iam service-accounts describe "$runtime" --format=none
    cloud services enable cloudtasks.googleapis.com
    ensure_receipt_queue
    exit 0 ;;
  build|apply) ;;
  *) echo "Use plan, build, apply, or receipt-queue." >&2; exit 2 ;;
esac
if [[ "$1" = apply ]]; then
  [[ -r .local/workspace-resources.json ]] || { echo "Complete infra/provision_workspace.py before deploying." >&2; exit 1; }
fi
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
cloud projects add-iam-policy-binding "$project" --member="serviceAccount:$runtime" --role=roles/serviceusage.serviceUsageConsumer --condition=None --format=none
cloud projects add-iam-policy-binding "$project" --member="serviceAccount:$builder" --role=roles/logging.logWriter --condition=None --format=none
cloud artifacts repositories add-iam-policy-binding "$repo" --location="$region" --member="serviceAccount:$builder" --role=roles/artifactregistry.writer --format=none
image="${VYLKOR_IMAGE:-}"
if [[ -n "$image" && "$image" != "$region-docker.pkg.dev/$project/$repo/desk@"sha256:* ]]; then
  echo "VYLKOR_IMAGE must identify an immutable image in this Vylkor repository." >&2; exit 2
fi
if [[ -z "$image" ]]; then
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
  identity="$(cloud artifacts docker images describe "$image" --format='value(image_summary.fully_qualified_digest)')"
  [[ -n "$identity" ]]
  image="$identity"
fi
if [[ "$1" = build ]]; then
  echo "Ready image: $image"
  exit 0
fi
ensure_receipt_queue
ensure_conference
if [[ -z "${VYLKOR_US_HOTLINE:-}" ]] && grep -Fxq "$service" <<< "$services"; then
  VYLKOR_US_HOTLINE="$(cloud run services describe "$service" --region="$region" --format=json | python3 -c 'import json,sys; e=json.load(sys.stdin)["spec"]["template"]["spec"]["containers"][0].get("env",[]); print(next((v.get("value","") for v in e if v["name"]=="VYLKOR_US_HOTLINE"),""))')"
  export VYLKOR_US_HOTLINE
fi
python3 - "$tmpdir/env.json" "$project" "$region" "$number" "$account" "$receipt_queue" <<'PYENV'
import json
import os
import re
from pathlib import Path
import sys
env = json.loads(Path(".local/workspace-resources.json").read_text())["env"]
allowed = {"GOOGLE_DRIVE_SOP_FOLDER_ID", "GOOGLE_SERVICE_DOC_FOLDER_ID", "GOOGLE_CALENDAR_ID",
           "GOOGLE_SHEET_ID", "GOOGLE_SLIDES_ID", "GOOGLE_PUBLIC_CALENDAR_ID", "GOOGLE_PROOF_DOC_ID", "GOOGLE_PROOF_FOLDER_ID",
           "GOOGLE_ESCALATION_SHEET_NAME", "GOOGLE_SHEET_RANGE"}
if set(env) != allowed or not all(isinstance(v,str) and v for v in env.values()):
    raise SystemExit("Incomplete or unexpected workspace resource manifest.")
env.update({"VYLKOR_STORAGE":"firestore","VYLKOR_SUPERVISOR_ACCOUNT":sys.argv[5],"GOOGLE_CLOUD_PROJECT":sys.argv[2],"GOOGLE_CLOUD_LOCATION":sys.argv[3],
            "VYLKOR_VERTEX_LOCATION":os.getenv("VYLKOR_VERTEX_LOCATION",sys.argv[3]),"GOOGLE_GENAI_USE_VERTEXAI":"true","VYLKOR_CONNECTORS":"live",
            "VYLKOR_NOMINATIM_URL":"","VYLKOR_CALLS_PER_DAY":"24","VYLKOR_CALLBACK_TASK_QUEUE":"vylkor-scheduled-callbacks","VYLKOR_FCR_TASK_QUEUE":sys.argv[6],
            "PUBLIC_BASE_URL":f"https://vylkor-desk-{sys.argv[4]}.{sys.argv[3]}.run.app",
            "GEMINI_LIVE_MODEL":os.getenv("GEMINI_LIVE_MODEL") or "gemini-3.8-live"})
if hotline := os.environ.get("US_HOTLINE_NUMBER") or os.environ.get("VYLKOR_US_HOTLINE"):
    if not re.fullmatch(r"\+1[2-9][0-9]{9}", hotline):
        raise SystemExit("A US hotline must be a claimed Google PSTN number in E.164 format.")
    env["US_HOTLINE_NUMBER"] = hotline
    env["VYLKOR_US_HOTLINE"] = hotline
if sip := os.getenv("INDIA_SIP_URI"):
    env["INDIA_SIP_URI"] = sip
Path(sys.argv[1]).write_text(json.dumps(env))
PYENV
bindings=""
bind_secret() {
  local key="$1" name="vylkor-$2" version
  version="$(cloud secrets versions list "$name" --filter=state:ENABLED --sort-by='~createTime' --limit=1 --format='value(name.basename())')"
  [[ "$version" =~ ^[0-9]+$ ]] || { echo "No active version of $name" >&2; exit 1; }
  bindings="${bindings:+$bindings,}$key=$name:$version"
}
bind_secret GOOGLE_IDENTITY_CLIENT_ID identity-client-id
bind_secret VYLKOR_SESSION_SIGNING_KEY session-signing-key
bind_secret GOOGLE_SUPERVISOR_EMAIL supervisor-email
bind_secret GOOGLE_DISPATCH_TO "${VYLKOR_DISPATCH_SECRET_SUFFIX:-supervisor-email}"
bind_secret GOOGLE_WORKSPACE_CLIENT_ID workspace-client-id
bind_secret GOOGLE_WORKSPACE_CLIENT_SECRET workspace-client-secret
bind_secret GOOGLE_WORKSPACE_REFRESH_TOKEN workspace-refresh-token
bind_secret VYLKOR_MCP_TOKEN cx-mcp-token
remove_bindings="VYLKOR_OPERATOR_SECRET,GOOGLE_RECEIPT_TO,ZENDESK_EMAIL,ZENDESK_API_TOKEN"
secret_names="$(cloud secrets list --format='value(name.basename())')"
optional_group() {
  local group_bindings="" key version enabled=true
  for key in "$@"; do
    if ! grep -Fxq "$key" <<< "$secret_names"; then enabled=false; break; fi
    version="$(cloud secrets versions list "$key" --filter=state:ENABLED --sort-by='~createTime' --limit=1 --format='value(name.basename())')"
    if ! [[ "$version" =~ ^[0-9]+$ ]]; then enabled=false; break; fi
    group_bindings="${group_bindings:+$group_bindings,}$key=$key:$version"
  done
  if [[ "$enabled" == true ]]; then
    for key in "$@"; do
      cloud secrets add-iam-policy-binding "$key" --member="serviceAccount:$runtime" --role=roles/secretmanager.secretAccessor --format=none
    done
    bindings="$bindings,$group_bindings"
  else
    for key in "$@"; do remove_bindings="$remove_bindings,$key"; done
  fi
}
optional_group ZENDESK_SUBDOMAIN ZENDESK_OAUTH_CLIENT_ID ZENDESK_OAUTH_CLIENT_SECRET
optional_group TECHNICAL_SPECIALIST_FORWARD_NUMBER SUPERVISOR_FORWARD_NUMBER
optional_group INDIA_HOTLINE_NUMBER
optional_group SDM_PROJECT_ID SDM_CLIENT_ID SDM_CLIENT_SECRET SDM_REFRESH_TOKEN SDM_DEVICE_MAP
cloud run deploy "$service" --image="$image" --region="$region" --service-account="$runtime" \
  --allow-unauthenticated --min=0 --max=2 --min-instances=0 --max-instances=2 --cpu=1 --memory=512Mi \
  --concurrency=40 --timeout=300 --cpu-throttling --cpu-boost --startup-probe=httpGet.path=/healthz,periodSeconds=1,timeoutSeconds=1,failureThreshold=120 --env-vars-file="$tmpdir/env.json" --remove-secrets="$remove_bindings" --update-secrets="$bindings" --labels=app=vylkor-desk
cloud run services describe "$service" --region="$region" --format='value(status.url)'
