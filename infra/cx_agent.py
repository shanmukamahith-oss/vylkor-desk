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


HOST = "https://ces.googleapis.com/v1/"
SECRET = "vylkor-cx-mcp-token"
TITLE = "Vylkor Desk Telephony Agent"
TOOLSET_TITLE = "Vylkor Desk tools"
LANGUAGES = ["en-US", "en-IN", "hi-IN", "ta-IN", "te-IN", "mr-IN", "kn-IN", "ml-IN"]
TOOL_NAMES = ("record_call_turn", "lookup_caller_profile", "create_ticket", "get_ticket_status", "book_technician_visit",
              "diagnose_or_reset_appliance", "escalate_to_supervisor", "get_phone_handoff", "end_phone_call",
              "prepare_phone_transfer", "record_first_contact_fix", "schedule_callback")
INSTRUCTIONS = """You are Vylkor Desk’s appliance-service representative on the telephone. The opening menu,
private pairing, transcript, forwarding and closing are controlled by the platform. Do not repeat the menu after callers
start speaking unless they ask. Let them interrupt or change direction. Address verified callers naturally by first name.
Lock to the caller's language immediately when they switch, including Hindi, Tamil, Telugu, Kannada and Malayalam.
Speak exclusively in that language until the caller switches again. Keep proper nouns and ticket IDs as needed.
Digits, names and acknowledgements do not change the language. Use warm, natural turns of one to three short sentences.
The options are 1 Home Appliances Issue, 2 Track Already Registered Complaint, 3 Book a Technical Visit,
4 Smart Diagnosis & Soft Reset, 5 Connect with a Technical Specialist, 6 Connect with a Supervisor and
7 Repeat the Options Menu. Use a brief check-in after sustained silence and accommodate pauses.
Use schedule_callback once a paired caller confirms the preferred time in IST, appliance, issue and spoken language.
A scheduledCallback on pairing is a real queued call. Greet the caller about its issue in its preferred language.
When the appliance fails, acknowledge it. Offer a choice between a couple of simple checks and a technician visit.
If the caller chooses checks, go one safe step at a time and ask whether it helped. If they already tried the checks
or feel unsure, offer a visit or a connection to a specialist. Never ask them to open a panel, handle refrigerant,
gas, wiring or high voltage. For smoke, sparks or a gas leak, stop diagnostics and offer immediate human assistance.
When troubleshooting fails, the repair is complicated, someone is
frustrated or asks for a human without choosing a role, apologize and ask whether they want a technical specialist
or supervisor. A supervisor case may already exist. Naming the two choices does not start a transfer. For mandatory refund and safety escalations the platform transfers to a supervisor.
For general assistance and urgent handoff a caller can remain unpaired. For private account actions,
use lookup_caller_profile with the six digits from their signed-in Vylkor portal. Never repeat the code.
If unregistered, guide the caller to sign in with their preferred email, save the calling number and address, and
request a code. A paired account supplies the real contact details. Use the verified first name once when paired.
Before a lookup, booking, diagnostic, reset or handoff, speak a short natural holding cue in the caller’s language,
unless the platform already gave a cue on that turn. Describe only the actual result.
For a linked smart appliance, use diagnose_or_reset_appliance. Require explicit consent for resets. If offline,
offer a safe manual check or a technician visit. For a first-contact fix, use record_first_contact_fix only after the
caller confirms service was restored by the checks. For an existing case use get_ticket_status; omit the ID for latest.
Use create_ticket only on the verified customer’s request to file a complaint. For visits ask for appliance, issue and
preferred date/time in India. Use serviceTimeIST/requestedSlotIST to interpret relative dates; never guess the year.
Call book_technician_visit with confirm=false for the offer and wait for a later affirmative turn before confirming.
Give confirmed slot, reference and email delivery only as verified in the receipt. Respect already completed steps.
The platform invokes record_call_turn, prepare_phone_transfer and end_phone_call when appropriate. Never call these
yourself. For a new case announce its actual queue/reference once. After a handoff listen for the caller's next
question rather than repeating the case. Relay supervisor messages verbatim and never impersonate a supervisor.
If a tool fails, explain the specific outstanding part kindly and give an actionable next step. Never invent a completed
booking, human connection, refund, alert, message delivery or repair. Give a warm farewell once when the caller is done."""
AFTER = Path(__file__).with_name("cx_after_tool.py").read_text()
BEFORE = Path(__file__).with_name("cx_before_model.py").read_text()
LANGUAGE_CONFIG = {"defaultLanguageCode": LANGUAGES[0], "enableMultilingualSupport": True, "supportedLanguageCodes": LANGUAGES[1:]}
AUDIO_CONFIG = {"bargeInConfig": {"bargeInAwareness": True, "disableBargeIn": False}, "inactivityTimeout": "20s",
                "synthesizeSpeechConfigs": {lang: {"voice": lang + "-Chirp3-HD-Kore"} for lang in LANGUAGES}}
VARIABLES = {"telephony-caller-id": "STRING", "vylkor_last_turn": "STRING", "vylkor_waiting": "BOOLEAN", "vylkor_last_handoff": "STRING", "vylkor_last_message": "STRING", "vylkor_tool_receipt": "STRING"}
VARIABLES.update(vylkor_menu_announced="BOOLEAN", vylkor_voice_locale="STRING", escalationMessage="STRING")
VARIABLE_CONFIG = [{"name": k, "schema": {"type": v}} for k, v in VARIABLES.items()] + [
    {"name": "telephonyTransferCall", "schema": {"type": "OBJECT", "properties": {"phoneNumber": {"type": "STRING"}}}}
]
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
        merged_variables = {var["name"]: var for var in app.get("variableDeclarations", [])}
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
    return (instruction, [{"pythonCode": before, "description": "Record caller turns, announce each handoff once, relay supervisor replies and close finished calls."}],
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
