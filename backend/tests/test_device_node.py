import asyncio
from concurrent.futures import ThreadPoolExecutor
import secrets
import time

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import customer_auth as auth
from backend import device_sdm
from backend.devices import (Enrollment, NodeError, Sample, accept_sample, device_bearer_request,
                             device_router, diagnose_or_reset, execute_command, register)
from backend.service import Desk
from backend.storage import MemoryStore
from backend.text_intent import intent
from vylkor_mcp import ToolError


def sample(boot, seconds=10, **fields):
    return {"bootId": boot, "measuredAtMs": int(time.time()*1000), "sensors": {"uptimeSeconds": seconds}, **fields}


def signed_app(monkeypatch):
    from fastapi.responses import JSONResponse
    from fastapi import HTTPException, Request
    app = FastAPI()
    store = MemoryStore()
    @app.middleware("http")
    async def csrf(req: Request, handler):
        if req.method == "POST" and not device_bearer_request(req):
            try:
                auth.verify_csrf(req)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return await handler(req)
    app.include_router(device_router(store))
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://testserver")
    identity = {"uid":"owner-phone-acceptance", "email":"owner@example.net", "name":"Service Owner"}
    session_id = secrets.token_hex(20)
    store.resources["customer_sessions", auth.hashlib.sha256(session_id.encode()).hexdigest()] = {
        **identity, "expires":time.time()+180, "revoked":False}
    client = TestClient(app, base_url="https://testserver")
    client.cookies.set(auth.SESSION, auth.signed("session", session_id, 120))
    return client, {"Origin":"https://testserver","X-CSRF-Token":auth.mac("csrf",session_id)}, store


def test_browser_roundtrip_and_owned_soft_reset(monkeypatch):
    client, headers, store = signed_app(monkeypatch)
    with client:
        enrolled = client.post("/api/devices/enroll", headers=headers, json={"appliance":"AC"}).json()
        did = enrolled["id"]
        with client.websocket_connect("/ws/device-node/"+did,headers={**headers, "Cookie":auth.SESSION+"="+client.cookies.get(auth.SESSION)}) as ws:
            assert ws.receive_json()["node"]["id"] == did
            boot = secrets.token_hex(12)
            ws.send_json(sample(boot))
            with ThreadPoolExecutor(1) as pool:
                for operation in ("diagnose", "soft_reset"):
                    cid=secrets.token_hex(16)
                    req={"operation":operation,"requestId":cid,"requestedAtMs":int(time.time()*1000)}
                    assert ws.receive_json()["node"]["online"]
                    future=pool.submit(client.post,"/api/devices/"+did+"/commands",headers=headers,json=req)
                    while not (cmd:=ws.receive_json()["command"]):
                        pass
                    assert cmd["id"]==cid and cmd["previousBootId"]==boot
                    if operation=="soft_reset": boot=secrets.token_hex(12)
                    ws.send_json(sample(boot,0 if operation=="soft_reset" else 15,ack=cid))
                    result=future.result(timeout=4).json()
                    assert result["operationId"]==cid and result["target"]=="browser telemetry node"
                    assert result["resetVerified"]==(operation=="soft_reset")
                    assert client.post("/api/devices/"+did+"/commands",headers=headers,json=req).json()["operationId"]==cid
            ws.close()
            for _ in range(50):
                if not store.resources["appliances",did]["attached"]:
                    break
                time.sleep(.01)
        saved=store.resources["appliances",did]
        assert saved["attached"] is False and saved["lastCommand"]["sample"]["bootId"]==boot
        assert client.get("/api/devices/"+did).json()["sourceMode"]=="LIVE CONNECTED TELEMETRY NODE"
        assert "keyHash" not in client.get("/api/devices/"+did).json()
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/device-node/"+did,headers={"Origin":"https://foreign.invalid"}):
                pass


def test_hardware_ingest_key_restriction_freshness_and_rotation(monkeypatch):
    client,headers,store=signed_app(monkeypatch)
    with client:
        data={"kind":"hardware","appliance":"AC"}
        enrolled=client.post("/api/devices/enroll",headers=headers,json=data).json()
        did=enrolled["id"]; token=enrolled["deviceToken"]
        ingest="/api/devices/"+did+"/telemetry"
        packet=sample(secrets.token_hex(16),sensors={"ambientC":24,"coilC":9,"compressorAmps":3.2,
                    "refrigerantKpa":808.0,"errorCodes":["E4-LOW-COOLING"],"wifiRssiDbm":-64})
        device=TestClient(client.app,base_url="https://testserver")
        ok={"Authorization":"Bearer "+token}
        assert device.post(ingest,headers=ok,json=packet).status_code==200
        assert device.post(ingest,headers=ok,json={**packet,"measuredAtMs":int((time.time()-120)*1000)}).status_code==422
        assert device.post(ingest,headers={**ok,"Origin":"https://elsewhere.invalid"},json=packet).status_code==403
        assert device.post(ingest,headers={"Authorization":"Bearer "+'a'*43},json=packet).status_code==401
        assert device.post("/api/devices/"+did+"/commands",headers=ok,json={}).status_code==403
        assert device.get("/api/devices/"+did,headers=ok).status_code==401
        assert client.get("/api/devices/"+did).json()["sample"]["sensors"]==packet["sensors"]
        assert token not in str(store.resources["appliances",did])
        assert client.post("/api/devices/enroll",headers=headers,json=data).json()["deviceToken"]!=token
        assert device.post(ingest,headers=ok,json=packet).status_code==401


@pytest.mark.asyncio
async def test_reset_needs_changed_boot_owned_target_and_consent():
    store=MemoryStore(); owner="owner"
    enrolled=await register(store,owner,Enrollment(appliance="AC",kind="hardware"))
    did,token=enrolled["id"],enrolled["deviceToken"]
    boot=secrets.token_hex(12)
    def accept(fields):return store.resource("appliances",did,lambda d:accept_sample(d,Sample(**fields),kind="hardware",credential=token))
    await accept(sample(boot))
    with pytest.raises(NodeError,match="unavailable"):
        await execute_command(store,did,"different-user","soft_reset",secrets.token_hex(16))
    state={"customerUid":owner,"transcript":[{"speaker":"caller","text":"Do not reset my AC."}]}
    with pytest.raises(ToolError,match="explicitly"):
        await diagnose_or_reset(store,state,{"operation":"soft_reset","appliance":"AC"},"my-call")
    assert intent({"transcript":[{"speaker":"caller","text":"Check my AC sensors"}]},"Check my AC sensors")[0]=="diagnose_or_reset_appliance"
    job=asyncio.create_task(execute_command(store,did,owner,"soft_reset","request-123456789"))
    await asyncio.sleep(.02)
    with pytest.raises(NodeError,match="requires a new"):
        await accept(sample(boot,ack="request-123456789"))
    await accept(sample(secrets.token_hex(12),0,ack="request-123456789"))
    assert (await job)["resetVerified"]


@pytest.mark.asyncio
async def test_sdm_requires_owner_mapping_and_reads_only_real_supported_traits(monkeypatch):
    monkeypatch.setenv("SDM_DEVICE_MAP",'{"owner":{"AC":"thermostat345"}}')
    for k in ("SDM_PROJECT_ID","SDM_CLIENT_ID","SDM_CLIENT_SECRET","SDM_REFRESH_TOKEN"): monkeypatch.setenv(k,"fixture")
    assert device_sdm.binding("other","AC")==""
    assert device_sdm.binding("owner","AC")=="thermostat345"
    async def provider(req):
        if req.url.host=="oauth2.googleapis.com":
            return httpx.Response(200,json={"access_token":"provider-token"})
        assert req.method=="GET" and req.headers["authorization"]=="Bearer provider-token"
        assert req.url.path=="/v1/enterprises/fixture/devices/thermostat345"
        return httpx.Response(200,json={"name":"enterprises/fixture/devices/thermostat345","traits":{
            "sdm.devices.traits.Temperature":{"ambientTemperatureCelsius":23.5},
            "sdm.devices.traits.Connectivity":{"status":"ONLINE"}}})
    original=httpx.AsyncClient
    monkeypatch.setattr(device_sdm.httpx,"AsyncClient",lambda **kw:original(transport=httpx.MockTransport(provider),**kw))
    state={"customerUid":"owner","transcript":[{"speaker":"caller","text":"Please reset my AC"}]}
    result=await diagnose_or_reset(MemoryStore(),state,{"operation":"diagnose","appliance":"AC"},"test")
    assert result["sourceMode"]=="LIVE GOOGLE SDM" and result["sensorReadings"]=={"ambientC":23.5,"connectivity":"ONLINE"}
    with pytest.raises(ToolError,match="no supported reset"):
        await diagnose_or_reset(MemoryStore(),state,{"operation":"soft_reset","appliance":"AC"},"test")


@pytest.mark.asyncio
async def test_typed_diagnosis_reads_publisher_ack_and_records_source(monkeypatch):
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    store = MemoryStore()
    desk = Desk(store)
    sid = (await desk.create(customer_profile={"uid": "device-owner"}))["id"]
    node = await register(store, "device-owner", Enrollment(appliance="AC", kind="hardware"))
    key = ("appliances", node["id"])
    boot = secrets.token_hex(12)

    async def publish(packet):
        await store.resource(*key, lambda row: accept_sample(row, Sample(**packet), kind="hardware", credential=node["deviceToken"]))

    await publish(sample(boot, sensors={"ambientC": 24.2}))
    caller = asyncio.create_task(desk.message(sid, "Please check my AC sensors."))
    async with asyncio.timeout(2):
        while not (pending := store.resources[key].get("pending")):
            await asyncio.sleep(.01)
        await publish(sample(boot, ack=pending["id"], sensors={"ambientC": 24.3, "coilC": 12.4}))
        await caller
    action = (await store.get(sid))["actions"][-1]
    assert action["success"] and action["tool"] == "diagnose_or_reset_appliance"
    receipt = action["payload"]["result"]
    assert receipt["externalId"] == pending["id"]
    assert receipt["sensorReadings"] == {"ambientC": 24.3, "coilC": 12.4}
    assert store.proofs["telemetry"]["sourceMode"] == "LIVE CONNECTED TELEMETRY NODE"
    assert "24.3 °C" in (await store.get(sid))["transcript"][-1]["text"]


@pytest.mark.asyncio
async def test_reported_remote_fault_without_node_records_owned_check_and_never_resets(monkeypatch):
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    store = MemoryStore()
    desk = Desk(store)
    sid = (await desk.create(customer_profile={"uid": "customer-a"}))["id"]
    await desk.message(sid, "You can help to fix my air conditioner.")
    fault = "Cooling is not coming and the remote sensors are also not working."
    await desk.message(sid, fault)
    state = await store.get(sid)
    result = state["actions"][-1]["payload"]["result"]
    assert result["success"] and result["sourceMode"] == "firestore-diagnostic-record"
    assert not result["liveReadingAvailable"] and "sensorReadings" not in result
    assert "current sensor reading" in state["transcript"][-1]["text"]
    assert "telemetry" not in store.proofs and "firestore" in store.proofs
    row = store.resources["appliance_diagnostics", result["externalId"]]
    assert (row["owner"], row["sessionId"]) == ("customer-a", sid)
    assert (await diagnose_or_reset(store, state, {"operation":"diagnose","appliance":"AC"}, sid))["checkedAt"] == row["checkedAt"]
    await desk.message(sid, "Please restart my AC.")
    assert "offline" in (await store.get(sid))["actions"][-1]["payload"]["result"]["error"]
