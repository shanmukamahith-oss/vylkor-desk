"""Record selected resource metadata in the authorized project without exporting credentials."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, UTC
import json
from pathlib import Path

import httpx
from workspace_auth import Vault


def receipt_queue_inventory(project: str, region: str, runtime: str, headers: dict[str, str]) -> dict | None:
    queue = "vylkor-fcr-receipts"
    url = f"https://cloudtasks.googleapis.com/v2/projects/{project}/locations/{region}/queues/{queue}"
    with httpx.Client(headers={**headers, "X-Goog-User-Project": project}, timeout=25) as client:
        response = client.get(url, params={"fields": "state,rateLimits,retryConfig"})
        if response.status_code == 404:
            return None
        config = response.raise_for_status().json()
        policy = client.post(url + ":getIamPolicy", json={}).raise_for_status().json()
        task_count = 0
        params = {"fields": "nextPageToken,tasks(scheduleTime)", "pageSize": "1000"}
        while True:
            page = client.get(url + "/tasks", params=params).raise_for_status().json()
            task_count += len(page.get("tasks", []))
            if not page.get("nextPageToken"):
                break
            params["pageToken"] = page["nextPageToken"]
    return {
        "queue": queue, "location": region, "state": config["state"],
        "rateLimits": config["rateLimits"], "retryConfig": config["retryConfig"],
        "queuedTasksAtReadback": task_count, "readAtUtc": datetime.now(UTC).isoformat(),
        "runtimeHasQueueEnqueuerRole": any(
            row["role"] == "roles/cloudtasks.enqueuer" and f"serviceAccount:{runtime}" in row["members"]
            for row in policy.get("bindings", [])
        ),
    }


def inventory(project: str, account: str, region: str) -> dict:
    vault = Vault(project, account)
    def cli(*args: str) -> list | dict:
        return json.loads(vault.run([*args, "--format=json"]))
    enabled = set(vault.run(["services","list","--enabled","--format=value(config.name)"]).decode().split())
    header = {"Authorization":"Bearer "+vault.run(["auth","print-access-token"]).decode().strip()}
    def count(url: str, key: str) -> int:
        total = 0
        page = ""
        while True:
            r = httpx.get(url, headers=header, params={"pageToken":page} if page else {}, timeout=25)
            r.raise_for_status()
            data = r.json()
            total += len(data.get(key, []))
            if not (page := data.get("nextPageToken", "")):
                return total
    ai = f"https://{region}-aiplatform.googleapis.com/v1/projects/{project}/locations/{region}"
    bq = f"https://bigqueryreservation.googleapis.com/v1/projects/{project}/locations/{region}"
    checks = {"vertexEndpoints":(ai+"/endpoints","endpoints"),"vertexIndexEndpoints":(ai+"/indexEndpoints","indexEndpoints"),
              "vertexIndexes":(ai+"/indexes","indexes"),"bigQueryReservations":(bq+"/reservations","reservations"),
              "bigQueryCapacityCommitments":(bq+"/capacityCommitments","capacityCommitments")}
    with ThreadPoolExecutor(max_workers=8) as pool:
        counts = {k:pool.submit(count,*spec) for k,spec in checks.items()}
        run = pool.submit(cli, "run","services","describe","vylkor-desk","--region="+region)
        images = pool.submit(cli,"artifacts","docker","images","list",f"{region}-docker.pkg.dev/{project}/vylkor-desk")
        revs = pool.submit(cli,"run","revisions","list","--service=vylkor-desk","--region="+region)
        buckets = pool.submit(cli,"storage","buckets","list")
        db = pool.submit(cli,"firestore","databases","describe","--database=(default)")
        service = run.result()
        revisions = [r["metadata"]["name"] for r in revs.result()]
        database = db.result()
        image_digests = [r["version"].split("/")[-1] for r in images.result()]
        bucket_count = len(buckets.result())
        resources = {k: future.result() for k,future in counts.items()}
    spec = service["spec"]["template"]
    revision_anno = spec["metadata"]["annotations"]
    service_anno = service["metadata"]["annotations"]
    container = spec["spec"]["containers"][0]
    bindings = {item["name"]: item["valueFrom"]["secretKeyRef"] for item in container.get("env", [])
                if "secretKeyRef" in item.get("valueFrom", {})}
    secrets = {env: ref["name"] for env, ref in bindings.items()}
    versions = {env: ref["key"] for env, ref in bindings.items()}
    queue = receipt_queue_inventory(project, region, spec["spec"]["serviceAccountName"], header) if "cloudtasks.googleapis.com" in enabled else None
    asset_types = {}
    if "cloudasset.googleapis.com" in enabled:
        data = vault.run(["asset","search-all-resources","--scope=projects/"+project,"--format=value(assetType)"])
        counts_by_type = Counter(data.decode().splitlines())
        kinds = ["compute.googleapis.com/Instance","container.googleapis.com/Cluster","sqladmin.googleapis.com/Instance",
                 "aiplatform.googleapis.com/Endpoint","aiplatform.googleapis.com/IndexEndpoint","aiplatform.googleapis.com/Index",
                 "alloydb.googleapis.com/Cluster","run.googleapis.com/Service","firestore.googleapis.com/Database"]
        asset_types = {key:counts_by_type[key] for key in kinds}
    return {"observedAtUtc":datetime.now(UTC).isoformat(), "project": project, "region":region,
          "cloudRun":{"readyRevision":service["status"]["latestReadyRevisionName"],"revisions":revisions,
            "traffic":[{"revision":r.get("revisionName"),"percent":r.get("percent")} for r in service["status"]["traffic"]],
            "serviceMin":int(service_anno.get("run.googleapis.com/minScale",0)), "serviceMax":int(service_anno.get("run.googleapis.com/maxScale",0)),
            "revisionMin":int(revision_anno.get("autoscaling.knative.dev/minScale",0)), "revisionMax":int(revision_anno.get("autoscaling.knative.dev/maxScale",0)),
            "cpu":container["resources"]["limits"]["cpu"],"memory":container["resources"]["limits"]["memory"],
            "requestBasedCPU":revision_anno.get("run.googleapis.com/cpu-throttling","true")=="true",
            "startupCpuBoost":revision_anno.get("run.googleapis.com/startup-cpu-boost","false")=="true",
            "timeoutSeconds":spec["spec"]["timeoutSeconds"],"concurrency":spec["spec"]["containerConcurrency"],
            "secretReferences":secrets, "secretVersions":versions},
          "firestore":{k:database.get(k) for k in ("type","locationId","databaseEdition","freeTier")},
          "assetSearchAcrossProject":asset_types, "artifactDigests":image_digests,"projectBuckets":bucket_count,"regionalProvisionedCapacity":resources,
          "firstContactReceiptQueue":queue,
          "projectApis":{a:a+".googleapis.com" in enabled for a in ["compute","container","sqladmin","alloydb","discoveryengine",
             "aiplatform","run","bigquery","firestore","secretmanager","gmail","calendar-json","sheets","slides","docs","drive","ces","dialogflow","smartdevicemanagement","cloudtasks","cloudscheduler"]},
          "scope":"Regional Cloud Run, Vertex, BigQuery capacity and Vylkor images. Project-wide Cloud Asset Inventory search, API enablement and buckets. Asset search is eventually consistent."}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project",required=True);parser.add_argument("--account",required=True)
    parser.add_argument("--region",default="us-central1");parser.add_argument("--out",type=Path)
    args=parser.parse_args()
    report=json.dumps(inventory(args.project,args.account,args.region),indent=2)+"\n"
    if args.out:
        args.out.write_text(report)
    else:
        print(report)
