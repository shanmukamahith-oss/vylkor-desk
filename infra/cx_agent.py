"""Configure the US Vylkor CX Agent Studio application, verify its MCP tools, and version it."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path

import httpx

from workspace_auth import Vault

# This script also runs directly under infra/, outside the application package.
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.call_menu import SERVICE_PERSONA


HOST = "https://ces.googleapis.com/v1/"
SECRET = "vylkor-cx-mcp-token"
TITLE = "Vylkor Desk Telephony Agent"
TOOLSET_TITLE = "Vylkor Desk tools"
LANGUAGES = ["en-US", "en-IN", "hi-IN", "ta-IN", "te-IN", "mr-IN", "kn-IN", "ml-IN"]
TOOL_NAMES = ("record_call_turn", "lookup_caller_profile", "create_ticket", "get_ticket_status", "book_technician_visit",
              "diagnose_or_reset_appliance", "escalate_to_supervisor", "get_phone_handoff", "end_phone_call",
              "record_first_contact_fix", "schedule_callback", "get_available_visit_slots")
INSTRUCTIONS = SERVICE_PERSONA + """
On this telephone channel the platform records each completed caller turn and supplies current IST, menu and account
state. Private account actions require the six-digit code from the caller's own signed-in Vylkor profile. Never speak
that code. Paired profiles already provide the actual name and contacts. Help unpaired callers with general issues.
For future callback requests invoke schedule_callback immediately with the requested time, issue and language.
A symptom report starts a conversation. Ask what happens, then offer quick troubleshooting or a technician visit.
Open a complaint only on a clear request or acceptance. When asked for times call get_available_visit_slots and
read only the returned local times, respecting their hold expiry. Let the caller choose. A declined escalation
leaves visit booking available. Frustration alone never requests a supervisor.
For a requested field visit invoke book_technician_visit with confirm=true once the time and appliance are known.
Look up complaints with get_ticket_status; use diagnose_or_reset_appliance for devices. Explicitly requested resets
may execute; a request for diagnosis alone does not authorize a reset. Confirm a first-contact fix only when the
caller confirms service was restored. Respect the verified refund and safety escalation policies.
The platform records caller turns and ends a telephone session only on goodbye or actual disconnection.
A final statement such as “I have no further questions. Goodbye.” closes through the platform. If the caller
continues with a request in the same utterance, answer it and keep the call open.
Option 5 requests urgent technical specialist contact. Option 6 requests urgent supervisor contact. Confirm
the saved priority and service reference, offer direct follow-up by phone or email, and continue helping.
Use only the recorded delivery results. For an unpaired caller, explain how to verify the portal profile when
a customer email is needed. Never give a caller staff contact details or claim anyone has joined the line.
Use your own words for dialogue, including partial failures. Avoid filler or repeating the menu after welcome.
"""
AFTER = Path(__file__).with_name("cx_after_tool.py").read_text()
BEFORE = Path(__file__).with_name("cx_before_model.py").read_text()
LANGUAGE_CONFIG = {"defaultLanguageCode": LANGUAGES[0], "enableMultilingualSupport": True, "supportedLanguageCodes": LANGUAGES[1:]}
AUDIO_CONFIG = {"bargeInConfig": {"bargeInAwareness": True, "disableBargeIn": False}, "inactivityTimeout": "20s",
                "synthesizeSpeechConfigs": {lang: {"voice": lang + "-Chirp3-HD-Kore"} for lang in LANGUAGES}}
VARIABLES = {"telephony-caller-id": "STRING", "vylkor_last_turn": "STRING", "vylkor_waiting": "BOOLEAN", "vylkor_last_handoff": "STRING", "vylkor_last_message": "STRING", "vylkor_tool_receipt": "STRING"}
VARIABLES.update(vylkor_menu_announced="BOOLEAN", vylkor_voice_locale="STRING")
VARIABLE_CONFIG = [{"name": k, "schema": {"type": v}} for k, v in VARIABLES.items()]
DEFAULTS = {"languageSettings": LANGUAGE_CONFIG, "audioProcessingConfig": AUDIO_CONFIG,
            "loggingSettings": {"conversationLoggingSettings": {"disableConversationLogging": True}},
            "variableDeclarations": VARIABLE_CONFIG}


class Ces:
    def __init__(self, vault: Vault):
        token = vault.run(["auth", "print-access-token"]).decode().strip()
        self.http = httpx.Client(base_url=HOST, timeout=65,
                                 headers={"Authorization": "Bearer " + token, "x-goog-user-project": vault.project})

    def request(self, method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict:
        response = self.http.request(method, path, json=body, params=params)
        if not response.is_success:
            message = response.json().get("error", {}).get("message", "CES request failed")
            raise RuntimeError(f"{method} {path}: HTTP {response.status_code}: {message}")
        result = response.json()
        if "/operations/" not in result.get("name", ""):
            return result
        operation = result["name"]
        for _ in range(90):
            if result.get("done"):
                if result.get("error"):
                    raise RuntimeError(str(result["error"]))
                return result.get("response", {})
            time.sleep(2)
            result = self.http.get(operation).raise_for_status().json()
        raise RuntimeError(f"Poll the existing operation before retrying: {operation}")

    def get(self, path: str) -> dict:
        return self.request("GET", path)

    def patch(self, resource: dict, updates: dict, mask: str) -> dict:
        body = {"name": resource["name"], **updates}
        if resource.get("etag"):
            body["etag"] = resource["etag"]
        return self.request("PATCH", resource["name"], body, {"updateMask": mask})


def app_resources(ces: Ces, project: str, phase: str) -> tuple[dict, dict]:
    parent = f"projects/{project}/locations/us"
    app = next((x for x in ces.get(parent + "/apps").get("apps", []) if x["name"] == parent + "/apps/vylkor-desk"), None)
    if app is None:
        if phase != "app":
            raise RuntimeError("Create the US Vylkor app first.")
        app = ces.request("POST", parent + "/apps", {"displayName": TITLE,
                          "description": "Customer support and live service dispatch for Vylkor Desk.", **DEFAULTS},
                          {"appId": "vylkor-desk"})
    app = ces.get(app["name"])
    if app.get("displayName") != TITLE:
        raise RuntimeError("Existing app ID has a different display name.")
    if phase in {"app", "version", "tools"}:
        merged_variables = {var["name"]: var for var in app.get("variableDeclarations", [])
                            if var["name"] not in {"telephonyTransferCall", "escalationMessage", "PHONE_GATEWAY_TRANSFER"}}
        merged_variables.update({var["name"]: var for var in VARIABLE_CONFIG})
        audio = {**app.get("audioProcessingConfig", {}), **AUDIO_CONFIG}
        updates = {"languageSettings": LANGUAGE_CONFIG, "audioProcessingConfig": audio,
                   "variableDeclarations": list(merged_variables.values())}
        if any(app.get(key) != val for key, val in updates.items()):
            app = ces.patch(app, updates, "language_settings,audio_processing_config,variable_declarations")
        if not app.get("loggingSettings", {}).get("conversationLoggingSettings", {}).get("disableConversationLogging"):
            app = ces.patch(app, {"loggingSettings": DEFAULTS["loggingSettings"]},
                            "logging_settings.conversation_logging_settings.disable_conversation_logging")
    root_name = app.get("rootAgent")
    if not root_name:
        roots = ces.get(app["name"] + "/agents").get("agents", [])
        root = next((r for r in roots if r["displayName"] == "Vylkor telephone representative"), None)
        if root is None:
            root = ces.request("POST", app["name"] + "/agents", {"displayName": "Vylkor telephone representative",
                                                               "instruction": INSTRUCTIONS})
        root_name = root["name"]
        app = ces.patch(app, {"rootAgent": root_name}, "root_agent")
    return app, ces.get(root_name)


def ingress(vault: Vault, number: str, create: bool) -> str:
    if create:
        if SECRET not in vault.names():
            vault.run(["secrets", "create", SECRET, "--replication-policy=user-managed", "--locations=us-central1",
                       "--labels=app=vylkor-desk", "--data-file=-"], secrets.token_urlsafe(48).encode())
        members = [f"vylkor-runtime@{vault.project}.iam.gserviceaccount.com", f"service-{number}@gcp-sa-ces.iam.gserviceaccount.com"]
        for member in members:
            vault.run(["secrets", "add-iam-policy-binding", SECRET, "--member=serviceAccount:" + member,
                       "--role=roles/secretmanager.secretAccessor", "--format=none"])
    version = vault.run(["secrets", "versions", "list", SECRET, "--filter=state:ENABLED", "--sort-by=~createTime",
                         "--limit=1", "--format=value(name.basename())"]).decode().strip()
    if not version:
        raise RuntimeError("The Google CX ingress credential has no enabled version.")
    return f"projects/{number}/secrets/{SECRET}/versions/{version}"


def runtime_behavior(catalog: list) -> tuple[str, list[dict], list[dict]]:
    # The registration IDs use raw MCP names; model and callback execution use Google's prefixed display names.
    names = {item["mcpTool"]["name"]: item["displayName"] for item in catalog}
    selected = {name: names[name] for name in TOOL_NAMES}
    placeholder = "tool_names = {}  # Filled from the live CES catalog."
    replacement = "tool_names = " + repr(selected)
    before = BEFORE.replace(placeholder, replacement)
    after = AFTER.replace(placeholder, replacement)
    instruction = re.sub(r"\b(" + "|".join(TOOL_NAMES) + r")\b", lambda match: selected[match[0]], INSTRUCTIONS)
    return (instruction, [{"pythonCode": before, "description": "Record caller turns, report verified urgent service cases, and close finished calls."}],
            [{"pythonCode": after, "description": "Save the actual service receipt for the current turn."}])


def attach_tools(ces: Ces, app: dict, root: dict, number: str, secret_version: str) -> tuple[dict, list]:
    region = os.getenv("VYLKOR_REGION", "asia-south1")
    if not re.fullmatch(r"[a-z]+-[a-z]+[0-9]", region):
        raise ValueError("Invalid Cloud Run region.")
    endpoint = f"https://vylkor-desk-{number}.{region}.run.app/mcp"
    spec = {"serverAddress": endpoint,
            "customHeaders": {"X-Vylkor-Call": "$context.session_id", "X-Vylkor-ANI": "$context.variables.telephony-caller-id",
                              "X-Vylkor-Turn": "$context.turn_index"},
            "apiAuthentication": {"apiKeyConfig": {"keyName": "X-Vylkor-MCP-Key", "requestLocation": "HEADER",
                                                    "apiKeySecretVersion": secret_version}}}
    timeout = "45s"
    collection = app["name"] + "/toolsets"
    toolset = next((s for s in ces.get(collection).get("toolsets", []) if s["displayName"] == TOOLSET_TITLE), None)
    if toolset is None:
        toolset = ces.request("POST", collection, {"displayName": TOOLSET_TITLE, "mcpToolset": spec, "timeout": timeout}, {"toolsetId": "vylkor-desk"})
    elif toolset.get("mcpToolset") != spec or toolset.get("timeout") != timeout:
        toolset = ces.patch(toolset, {"mcpToolset": spec, "timeout": timeout}, "mcp_toolset,timeout")
    catalog = ces.request("POST", toolset["name"] + ":retrieveTools", {"bypassPersistenceConfig": True}).get("tools", [])
    remote = {tool.get("mcpTool", {}).get("name") for tool in catalog}
    missing = set(TOOL_NAMES) - remote
    if missing:
        raise RuntimeError("Live CES tool discovery is missing " + ", ".join(sorted(missing)))
    # Bind the named toolset only after Google itself has discovered every required schema.
    binding = [{"toolset": toolset["name"], "toolIds": list(TOOL_NAMES)}]
    instruction, callbacks, after_callbacks = runtime_behavior(catalog)
    updates = {"instruction": instruction, "beforeModelCallbacks": callbacks, "afterToolCallbacks": after_callbacks, "toolsets": binding}
    if any(root.get(k) != v for k, v in updates.items()):
        ces.patch(root, updates, "instruction,before_model_callbacks,after_tool_callbacks,toolsets")
    actual = ces.get(root["name"])
    if (actual.get("beforeModelCallbacks") != callbacks or actual.get("afterToolCallbacks") != after_callbacks
            or set(actual["toolsets"][0].get("toolIds", [])) != set(TOOL_NAMES)):
        raise RuntimeError("Google's root agent readback did not match the configured callback and tools.")
    return toolset, catalog


def publish_version(ces: Ces, app: dict, toolset: dict, catalog: list) -> dict:
    contract = [(tool["mcpTool"]["name"], tool["mcpTool"].get("inputSchema", {})) for tool in catalog]
    instruction, callbacks, after_callbacks = runtime_behavior(catalog)
    payload = [instruction, callbacks, after_callbacks, DEFAULTS, toolset["mcpToolset"], sorted(contract, key=lambda x: x[0])]
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:10]
    label = "Vylkor telephone service " + digest
    coll = app["name"] + "/versions"
    candidates = ces.get(coll).get("appVersions", [])
    version = next((v for v in candidates if v["displayName"] == label), None)
    if version is None:
        version = ces.request("POST", coll, {"displayName": label, "description": "US phone agent with authenticated Vylkor MCP."},
                              {"appVersionId": "vylkor-" + digest})
    result = ces.get(version["name"])
    snapshot = result.get("snapshot", {})
    agents = snapshot.get("agents", [])
    if not any(agent.get("beforeModelCallbacks") == callbacks and agent.get("afterToolCallbacks") == after_callbacks for agent in agents):
        raise RuntimeError("Version readback did not contain the Vylkor caller guard.")
    return result


def validation_channel(ces: Ces, app: dict, version: dict) -> dict:
    collection = app["name"] + "/deployments"
    channel_id = "vylkor-release-validation"
    name = collection + "/" + channel_id
    current = next((row for row in ces.get(collection).get("deployments", []) if row["name"] == name), None)
    if current is None:
        ces.request("POST", collection, {"displayName": "Vylkor release validation API", "channelProfile": {"channelType": "API"},
                    "appVersion": version["name"]}, {"deploymentId": channel_id})
    elif current.get("channelProfile", {}).get("channelType") != "API":
        raise RuntimeError("The validation deployment ID belongs to another channel type.")
    elif current.get("appVersion") != version["name"]:
        ces.patch(current, {"appVersion": version["name"]}, "app_version")
    actual = ces.get(name)
    if actual.get("appVersion") != version["name"]:
        raise RuntimeError("The API validation channel is not serving the published version.")
    return actual


def phone_channel(ces: Ces, app: dict, version: dict, deployment_id: str, expected_number: str) -> dict:
    name = app["name"] + "/deployments/" + deployment_id
    region = app["name"].split("/apps/")[0]
    df = "https://us-dialogflow.googleapis.com/"

    def bound_profile() -> str:
        records = ces.get(df + "v2beta1/" + region + "/phoneNumbers").get("phoneNumbers", [])
        active = [r for r in records if r.get("phoneNumber") == expected_number and r.get("lifecycleState") == "ACTIVE"]
        if len(active) != 1 or not active[0].get("conversationProfile"):
            raise RuntimeError("The expected Google telephone number has no unique active conversation profile.")
        profile = active[0]["conversationProfile"]
        agent = ces.get(df + "v2/" + profile).get("automatedAgentConfig", {}).get("agent")
        if agent != name:
            raise RuntimeError("The active number's conversation profile points to a different deployment.")
        return profile

    original = ces.get(name)
    channel = original.get("channelProfile", {})
    if (original.get("displayName") != "Vylkor Desk Phone" or channel.get("channelType") != "GOOGLE_TELEPHONY_PLATFORM"
            or channel.get("disableDtmf") or channel.get("disableBargeInControl")):
        raise RuntimeError("The existing Vylkor telephone channel or its controls did not match.")
    profile = bound_profile()
    if original.get("appVersion") != version["name"]:
        ces.patch(original, {"appVersion": version["name"]}, "app_version")
    actual = ces.get(name)
    if actual.get("appVersion") != version["name"] or actual.get("channelProfile") != channel or bound_profile() != profile:
        raise RuntimeError("The phone deployment, controls or number association failed readback.")
    return actual


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["app", "tools", "version"])
    parser.add_argument("--project", required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--configuration", default="vylkor-desk")
    parser.add_argument("--validation-channel", action="store_true", help="Bind the published version to an API-only test channel.")
    parser.add_argument("--phone-deployment", help="Update the version of this existing Google telephone deployment.")
    parser.add_argument("--phone-number", help="Require this active E.164 number and its current conversation profile.")
    args = parser.parse_args()
    if args.phone_deployment or args.phone_number:
        if (args.phase != "version" or not re.fullmatch(r"[A-Za-z0-9_-]+", args.phone_deployment or "")
                or not re.fullmatch(r"\+[1-9][0-9]{7,14}", args.phone_number or "")):
            parser.error("Updating an existing phone binding requires version, --phone-deployment and --phone-number.")
    vault = Vault(args.project, args.account)
    vault.cmd.insert(1, "--configuration=" + args.configuration)
    number = vault.run(["projects", "describe", args.project, "--format=value(projectNumber)"]).decode().strip()
    ces = Ces(vault)
    try:
        app, root = app_resources(ces, args.project, args.phase)
        secret_version = ingress(vault, number, args.phase == "app")
        print("US app:", app["name"], "root agent:", root["name"], flush=True)
        if args.phase in ("tools", "version"):
            toolset, catalog = attach_tools(ces, app, root, number, secret_version)
            print("Verified Google MCP toolset:", toolset["name"], "tools:", ", ".join(TOOL_NAMES), flush=True)
            if args.phase == "version":
                version = publish_version(ces, app, toolset, catalog)
                print("Verified version:", version["displayName"], version["name"])
                if args.validation_channel:
                    print("API validation deployment:", validation_channel(ces, app, version)["name"])
                if args.phone_deployment:
                    actual = phone_channel(ces, app, version, args.phone_deployment, args.phone_number)
                    print("Verified active Google telephone deployment:", actual["name"], args.phone_number, flush=True)
    finally:
        ces.http.close()


if __name__ == "__main__":
    main()
