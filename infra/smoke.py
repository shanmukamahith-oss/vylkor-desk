"""Run disposable, isolated sandbox calls through the deployed service."""
import argparse
import asyncio
import json
import time
from urllib.parse import urlsplit, urlunsplit

import httpx
import websockets


def smoke(base):
    with httpx.Client(base_url=base, timeout=35) as api:
        home = api.get("/")
        assert home.status_code == 200 and "Vylkor" in home.text and "/assets/" in home.text
        health = api.get("/api/health").raise_for_status().json()
        results = {}
        for scenario, expected in (("golden", "completed"), ("escalation", "escalated")):
            call = api.post("/api/sessions", json={}).raise_for_status().json()
            path = "/api/sessions/" + call["id"]
            headers = {"X-Session-Token": call["accessToken"]}
            api.post(path + "/demo", headers=headers, json={"scenario": scenario}).raise_for_status()
            statuses = []
            with api.stream("GET", path + "/events", headers=headers) as stream:
                stream.raise_for_status()
                for line in stream.iter_lines():
                    if line.startswith("data: "):
                        state = json.loads(line[6:])
                        statuses.append(state["status"])
                        if state["status"] == expected:
                            break
            readback = api.get(path, headers=headers).raise_for_status().json()
            assert readback["status"] == expected
            if scenario == "golden":
                assert readback["interruptions"] == 1 and readback["latencyMs"] is None
                assert len(readback["actions"]) == 8 and all(a["mode"] == "sandbox" for a in readback["actions"])
                assert all(a["status"] not in {"Running", "Failed", "Review needed"} for a in readback["actions"])
                assert api.get(path + "/slides", headers=headers).json()["slides"]
                assert "<section>" in api.get(path + "/slides/export", headers=headers).raise_for_status().text
            else:
                assert {"refund", "safety"} == {r["kind"] for r in readback["risks"]}
                assert api.post(path + "/takeover", headers=headers).json()["status"] == "supervisor"
            results[scenario] = {"status":expected, "events":len(statuses), "actions":len(readback["actions"])}
        threshold = {}
        for amount, expected in ((4500,"active"), (5500,"escalated")):
            call = api.post("/api/sessions", json={}).raise_for_status().json()
            read = api.post("/api/sessions/"+call["id"]+"/message", headers={"X-Session-Token":call["accessToken"]},
                           json={"text":f"I request a refund of ₹{amount}"}).raise_for_status().json()
            assert read["status"] == expected
            threshold[amount] = expected
        return {"health":health, "scenarios":results, "refundBoundary":threshold}


async def handshake(base):
    parts = urlsplit(base)
    target = urlunsplit(("wss" if parts.scheme == "https" else "ws",parts.netloc,"/ws/voice","",""))
    async with websockets.connect(target, open_timeout=15, max_size=65536) as ws:
        await ws.send(json.dumps({"type":"auth","sessionId":"invalid","token":"invalid"}))
        try:
            data = await asyncio.wait_for(ws.recv(), timeout=6)
            if isinstance(data, str):
                assert json.loads(data).get("type") in {"error","notice"}
        except websockets.ConnectionClosed as exc:
            assert exc.code in (1008, 4401, 4403, 1000)
    return "accepted websocket upgrade and rejected invalid session"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base_url")
    args = parser.parse_args()
    t = time.monotonic()
    result = smoke(args.base_url.rstrip("/"))
    result["voiceHandshake"] = asyncio.run(handshake(args.base_url))
    result["elapsedSeconds"] = round(time.monotonic()-t,1)
    print(json.dumps(result, indent=2))
