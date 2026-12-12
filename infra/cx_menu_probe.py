"""Exercise one input on the pinned GTP deployment and save a sanitized provider receipt."""
from __future__ import annotations

import argparse
import base64
import json
from datetime import UTC, datetime
import os
from pathlib import Path
import re
import subprocess
import wave

import httpx

from cx_agent import Ces
from workspace_auth import Vault


def nodes(value):
    if isinstance(value, str) and len(value) < 100_000 and value.lstrip().startswith(("{", "[")):
        try:
            decoded = json.loads(value)
        except ValueError:
            return
        yield from nodes(decoded)
    if isinstance(value, list):
        for child in value:
            yield from nodes(child)
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from nodes(child)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("project", "account", "deployment", "version", "session", "step"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--ani-file", type=Path, help="Private portal test JSON with approved ani and/or code.")
    parser.add_argument("--expect-target", choices=["specialist", "supervisor"])
    parser.add_argument("--output", required=True, type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dtmf", choices=list("1234567"))
    group.add_argument("--text")
    group.add_argument("--wav", type=Path)
    group.add_argument("--pair", action="store_true")
    group.add_argument("--welcome", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9-]{1,64}", args.session) or not re.fullmatch(r"vylkor-[a-f0-9]{10}", args.version):
        parser.error("Use the release session name and immutable published version ID.")
    if args.output.exists():
        parser.error("A receipt exists. Inspect it before initiating another input.")
    private = {}
    if args.ani_file:
        if args.ani_file.stat().st_mode & 0o077:
            parser.error("Restrict the private input file to the current user.")
        private = json.loads(args.ani_file.read_text())
    project = args.project
    vault = Vault(project, args.account)
    vault.cmd.insert(1, "--configuration=vylkor-desk")
    ces = Ces(vault)
    app = f"projects/{project}/locations/us/apps/vylkor-desk"
    dep = app + "/deployments/" + args.deployment
    actual = ces.get(dep)
    if actual.get("appVersion") != app + "/versions/" + args.version:
        raise ValueError("The requested version is not bound to this deployment.")
    channel = actual["channelProfile"]
    if channel["channelType"] != "GOOGLE_TELEPHONY_PLATFORM" or channel.get("disableDtmf") or channel.get("disableBargeInControl"):
        raise ValueError("Telephone channel with keypad and barge-in required.")
    inputs = []
    config = {"deployment": dep, "timeZone": "Asia/Kolkata", "useToolFakes": False,
              "outputAudioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000}}
    if private.get("ani"):
        inputs.append({"variables": {"telephony-caller-id": private["ani"]}})
    if args.welcome:
        inputs.append({"event": {"event": "welcome"}})
    elif args.pair:
        code = private.get("code", "")
        if not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("A fresh portal-issued six digit code is required.")
        inputs.append({"dtmf": code + "#"})
    elif args.wav:
        with wave.open(str(args.wav), "rb") as sound:
            if (sound.getframerate(), sound.getsampwidth(), sound.getnchannels()) != (16000, 2, 1):
                raise ValueError("Use 16 kHz mono 16-bit PCM WAV.")
            inputs.append({"audio": base64.b64encode(sound.readframes(sound.getnframes())).decode()})
        config["inputAudioConfig"] = {"audioEncoding": "LINEAR16", "sampleRateHertz": 16000}
    else:
        inputs.append({"dtmf": args.dtmf} if args.dtmf is not None else {"text": args.text})
    destination = ""
    if args.expect_target:
        secret = {"specialist": "TECHNICAL_SPECIALIST_FORWARD_NUMBER", "supervisor": "SUPERVISOR_FORWARD_NUMBER"}[args.expect_target]
        destination = vault.run(["secrets", "versions", "access", "latest", "--secret=" + secret]).decode().strip()
        if not re.fullmatch(r"\+[1-9][0-9]{7,14}", destination):
            raise ValueError("The requested handoff destination is unavailable.")
    os.umask(0o077)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    receipt = {"session": args.session, "step": args.step, "pinnedVersion": args.version, "deployment": dep,
               "provider": "Google CES runSession, native GTP deployment", "physicalCall": False, "startedAt": datetime.now(UTC).isoformat(),
               "input": "keypad pairing" if args.pair else "welcome" if args.welcome else "dtmf" if args.dtmf is not None
               else "synthetic speech audio" if args.wav else "text", "started": True}
    args.output.write_text(json.dumps(receipt, indent=2))
    try:
        res = ces.http.post(app + "/sessions/" + args.session + ":runSession", json={"config": config, "inputs": inputs}, timeout=150)
        receipt["httpStatus"] = res.status_code
        if not res.is_success:
            error = res.json().get("error", {})
            message = str(error.get("message", ""))
            for value in [*private.values(), destination]:
                if isinstance(value, str) and value:
                    message = message.replace(value, "[private]")
            receipt["providerError"] = re.sub(r"\+?\d[\d ().-]{4,}\d", "[number]", message)[:800]
        res.raise_for_status()
        outputs = res.json().get("outputs", [])
        audio = b"".join(base64.b64decode(out["audio"]) for out in outputs if out.get("audio"))
        ends = [out["endSession"].get("metadata", {}) for out in outputs if "endSession" in out]
        tools = []
        details = []
        verified_names = []
        for node in nodes(outputs):
            for key in ("toolCall", "toolResponse"):
                tool = node.get(key)
                if not isinstance(tool, dict):
                    continue
                name = tool.get("displayName") or tool.get("toolsetTool", {}).get("toolId") or tool.get("tool", "")
                tools.append([key, name])
                if key == "toolResponse":
                    for candidate in nodes(tool):
                        if candidate.get("pairing") and candidate.get("verifiedAccount") and candidate.get("firstName"):
                            verified_names.append(str(candidate["firstName"]))
                        details += [{k: candidate[k] for k in ("selectedOption","verifiedAccount","transferStatus","prepareTransfer",
                                     "reference","queue","pairing","offerHumanChoice","target") if k in candidate}]
        receipt.update(audioBytes=len(audio), nonSilentAudio=bool(any(audio)), endSession=bool(ends), tools=tools,
                       turnIndices=sorted({out["turnIndex"] for out in outputs if "turnIndex" in out}),
                       providerFields=[d for d in details if d])
        if args.pair and verified_names:
            reply = " ".join(out.get("text", "") for out in outputs).casefold()
            receipt["pairedGreetingUsedFirstName"] = any(name.casefold() in reply for name in verified_names)
        if args.expect_target:
            receipt["expectedTarget"] = args.expect_target
            receipt["destinationMatched"] = any(node.get("phoneNumber", node.get("phone_number")) == destination for node in nodes(ends))
            receipt["sessionEscalated"] = any(node.get("sessionEscalated", node.get("session_escalated")) is True for node in nodes(ends))
        elif not args.pair:
            # Never persist sensitive transfer dialogue. This non-forwarding evidence contains QA inputs only.
            replies = [out["text"] for out in outputs if out.get("text")]
            for i, reply in enumerate(replies):
                reply = re.sub(r"\+?\d[\d\s().-]{7,}\d", "[number]", reply)
                reply = re.sub(r"[\w.\-+]+@[\w.\-]+\.[A-Za-z]{2,}", "[account email]", reply)
                replies[i] = reply[:1500]
            receipt["replies"] = replies
    except (httpx.HTTPError, ValueError, subprocess.SubprocessError) as exc:
        receipt["errorType"] = type(exc).__name__
        raise
    finally:
        ces.http.close()
        receipt["finishedAt"] = datetime.now(UTC).isoformat()
        args.output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({k:v for k,v in receipt.items() if k not in {"replies","tools","providerFields"}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
