"""Provision the authenticated, scale-to-zero telemetry path in the selected Vylkor project."""
from __future__ import annotations

import argparse
import json
import subprocess
import time


def provision(project: str, configuration: str, region: str) -> dict:
    prefix = ["gcloud", "--configuration=" + configuration, "--project=" + project, "--quiet"]

    def cli(*words: str) -> str:
        return subprocess.check_output([*prefix, *words], text=True).strip()

    def describe(*words: str) -> dict:
        return json.loads(cli(*words, "--format=json"))

    def exists(*words: str, name: str) -> bool:
        return name in cli(*words, "--format=value(name)").splitlines()

    topic, subscription = "vylkor-iot-telemetry", "vylkor-iot-telemetry-push"
    service = describe("run", "services", "describe", "vylkor-desk", "--region=" + region)
    if service["metadata"]["labels"].get("app") != "vylkor-desk":
        raise ValueError("Expected the existing Vylkor Desk service.")
    number = cli("projects", "describe", project, "--format=value(projectNumber)")
    url = f"https://vylkor-desk-{number}.{region}.run.app"
    endpoint = url + "/api/iot/pubsub-push"
    runtime = service["spec"]["template"]["spec"]["serviceAccountName"]
    account = "vylkor-iot-push@" + project + ".iam.gserviceaccount.com"
    cli("services", "enable", "pubsub.googleapis.com")
    cli("beta", "services", "identity", "create", "--service=pubsub.googleapis.com")
    if account not in cli("iam", "service-accounts", "list", "--format=value(email)").splitlines():
        cli("iam", "service-accounts", "create", "vylkor-iot-push", "--display-name=Vylkor IoT authenticated push")
    cli("iam", "service-accounts", "add-iam-policy-binding", account, "--role=roles/iam.serviceAccountTokenCreator",
        f"--member=serviceAccount:service-{number}@gcp-sa-pubsub.iam.gserviceaccount.com")
    # A freshly created service account can take a few seconds to propagate to Cloud Run.
    for attempt in range(6):
        binding = subprocess.run([*prefix, "run", "services", "add-iam-policy-binding", "vylkor-desk", "--region=" + region,
                                  "--role=roles/run.invoker", "--member=serviceAccount:" + account], capture_output=True, text=True)
        if binding.returncode == 0:
            break
        if "does not exist" not in binding.stderr or attempt == 5:
            raise RuntimeError(binding.stderr.strip())
        time.sleep(4 + 2 * attempt)
    full_topic = f"projects/{project}/topics/{topic}"
    if not exists("pubsub", "topics", "list", name=full_topic):
        cli("pubsub", "topics", "create", topic, "--labels=app=vylkor-desk", "--message-storage-policy-allowed-regions=" + region)
    existing = describe("pubsub", "topics", "describe", topic)
    if existing.get("labels", {}).get("app") != "vylkor-desk" or existing.get("messageStoragePolicy", {}).get("allowedPersistenceRegions") != [region]:
        raise ValueError("Existing telemetry topic differs from the Vylkor configuration.")
    cli("pubsub", "topics", "add-iam-policy-binding", topic, "--role=roles/pubsub.publisher", "--member=serviceAccount:" + runtime)
    options = ["--push-auth-service-account=" + account, "--push-auth-token-audience=" + url,
               "--push-endpoint=" + endpoint, "--expiration-period=never", "--ack-deadline=180",
               "--message-retention-duration=1d", "--min-retry-delay=10s", "--max-retry-delay=600s"]
    if exists("pubsub", "subscriptions", "list", name=f"projects/{project}/subscriptions/{subscription}"):
        previous = describe("pubsub", "subscriptions", "describe", subscription)
        if previous.get("topic") != full_topic or previous.get("labels", {}).get("app") != "vylkor-desk":
            raise ValueError("Existing subscription belongs to a different configuration.")
        cli("pubsub", "subscriptions", "update", subscription, *options)
    else:
        cli("pubsub", "subscriptions", "create", subscription, "--topic=" + topic, "--labels=app=vylkor-desk", *options)
    result = describe("pubsub", "subscriptions", "describe", subscription)
    assert result["topic"] == full_topic and result["pushConfig"]["pushEndpoint"] == endpoint
    assert result["pushConfig"]["oidcToken"] == {"serviceAccountEmail": account, "audience": url}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--configuration", default="vylkor-desk")
    parser.add_argument("--region", default="asia-south1")
    print(json.dumps(provision(**vars(parser.parse_args())), indent=2))
