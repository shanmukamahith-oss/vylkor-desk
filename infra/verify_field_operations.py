#!/usr/bin/env python3
"""Verify deployed V2 field and callback flows with a genuine signed-in owner's private QA state."""
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import time
from uuid import uuid4

import httpx

from verify_production_voice import customer_cookie


def private_write(path: Path, data: dict) -> None:
    temp = path.with_suffix(".tmp")
    with os.fdopen(os.open(temp,os.O_WRONLY|os.O_TRUNC|os.O_CREAT,0o600),"w") as output:
        json.dump(data,output,indent=2)
    os.replace(temp,path)


def verify(args: argparse.Namespace) -> None:
    # Each run has one journal. Retrying after interruption reuses the same callback.
    root = args.journal.expanduser().resolve()
    root.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    if root.exists() and root.stat().st_mode & 0o077:
        raise SystemExit("The receipt journal must be private (0600).")
    state = json.loads(root.read_text()) if root.exists() else {"tag":"VYLKOR-V2-QA-"+uuid4().hex[:10],"mode":args.mode}
    if state.get("mode") != args.mode:
        raise SystemExit("Use a different receipt journal for this operation.")
    private_write(root,state)
    base = args.base.rstrip("/")
    cookie = customer_cookie(args.storage_state,base)
    client = httpx.Client(base_url=base,timeout=60,follow_redirects=False,headers={"Origin":base,
                          "Cookie":"__Host-vylkor-session="+cookie})
    def ask(method: str, path: str, data: dict | None = None) -> dict:
        res = client.request(method,path,json=data)
        if not res.is_success:
            raise SystemExit(f"{method} {path} returned HTTP {res.status_code}. Rerun with the same journal after resolving it.")
        return res.json()
    def record(**fields) -> None:
        state.update(fields)
        private_write(root,state)
    def picks(path: str, key: str, wanted: str) -> dict:
        return next((d for d in ask("GET",path).get("items",[]) if d.get(key)==wanted),{})
    try:
        account = ask("GET","/api/me")
        user = account.get("user") or {}
        profile = account.get("profile") or {}
        if (user.get("email") != args.account or user.get("role") != "admin" or not profile.get("phone")
                or profile.get("uid") != user.get("uid") or profile.get("email") != args.account):
            raise SystemExit("A signed-in admin with its own complete service profile is required.")
        client.headers["X-CSRF-Token"] = account["csrfToken"]
        if args.mode == "callback":
            if "slot" not in state:
                record(slot=(datetime.now(UTC)+timedelta(minutes=10)).replace(microsecond=0).isoformat())
            if "callback" not in state:
                created = ask("POST","/api/callbacks",{"slot":state["slot"],"appliance":"Air conditioner",
                    "issue":state["tag"]+" · scheduled callback verification only","language":"Telugu","requestId":state["tag"]})
                if not created.get("calendarUrl"):
                    raise SystemExit("Calendar event readback missing.")
                record(callback=created["id"],calendarConfirmed=True)
            i = state["callback"]
            topic = "/api/callbacks/"+i
            if not state.get("manualRing"):
                current = picks("/api/callbacks","id",i)
                if current.get("status") != "ringing":
                    current = ask("POST","/api/admin/callbacks/"+i+"/ring",{})
                if current.get("status") != "ringing":
                    raise SystemExit("Immediate ring did not reach the portal.")
                record(manualRing=True)
            if "targetSlot" not in state:
                record(targetSlot=(datetime.now(UTC)+timedelta(seconds=95)).replace(microsecond=0).isoformat())
            if not state.get("moved"):
                moved=ask("POST",topic+"/reschedule",{"slot":state["targetSlot"]})
                if moved["status"]!="scheduled":raise SystemExit("Rebooked callback was not scheduled.")
                record(moved=True)
            if not state.get("taskRing"):
                until=time.monotonic()+205
                while time.monotonic()<until:
                    row=picks("/api/callbacks","id",i)
                    if row.get("status")=="ringing":
                        record(taskRing=True,ringObservedAt=datetime.now(UTC).isoformat())
                        break
                    time.sleep(2)
                if not state.get("taskRing"):
                    raise SystemExit("Timed out waiting for the real Cloud Tasks callback.")
            if not state.get("answered"):
                result=ask("POST",topic+"/answer",{})
                if result.get("dialect")!="TELUGU" or result.get("customerUid")!=user["uid"] or not result.get("accessToken"):
                    raise SystemExit("The preloaded answer session did not match the customer.")
                # Do not start a voice socket or log the bearer token.
                record(answered=True,preparedSessionId=result["id"])
        else:
            if not args.job:
                raise SystemExit("Supply one positively identified QA-only field visit reference.")
            ref=args.job
            if state.get("job",ref)!=ref:
                raise SystemExit("This journal belongs to a different visit.")
            job=picks("/api/admin/jobs","reference",ref)
            if (state["tag"] not in job.get("issue","") or args.qa_marker != state["tag"]
                    or not picks("/api/me/jobs","reference",ref)):
                raise SystemExit("Refusing to alter a visit without the exact private QA marker and owner.")
            if not job.get("technicianEmail"):
                ask("POST","/api/admin/jobs/"+ref+"/assign",{"email":args.account})
            record(job=ref)
            endpoint="/api/technician/jobs/"+ref
            for before,after in zip(("Assigned","En Route","Arrived","Diagnosing"),("En Route","Arrived","Diagnosing","Resolved")):
                current=picks("/api/technician/jobs","reference",ref)
                if current.get("technicianEmail")!=args.account:raise SystemExit("Assigned technician does not match.")
                if current.get("status")!=before:continue
                own=picks("/api/me/jobs","reference",ref)
                if own.get("status")!=before:raise SystemExit("Customer view did not reflect technician status.")
                payload={"status":after}
                if after=="Resolved":
                    if not own.get("completionOtp") or "completionOtp" in current:
                        raise SystemExit("OTP ownership failed.")
                    payload.update(otp=own["completionOtp"],partsCost=0,serviceCost=0)
                ack=ask("POST",endpoint+"/status",payload)
                if ack["status"]!=after:raise SystemExit("Technician step acknowledgement missing.")
                record(steps=[*state.get("steps",[]),after])
            final=picks("/api/me/jobs","reference",ref)
            if final.get("status")!="Resolved" or "completionOtp" in final:
                raise SystemExit("Resolved customer view failed verification.")
            if final.get("receiptStatus")!="sent":
                ack=ask("POST",endpoint+"/receipt",{})
                if ack.get("receiptStatus")!="sent":raise SystemExit("The provider receipts are pending.")
            record(invoiceAccepted=True)
        print("Verified",args.mode,"through deployed authenticated endpoints. Private receipt journal:",root)
    finally:
        client.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("callback","job"))
    p.add_argument("--base",required=True); p.add_argument("--account",required=True)
    p.add_argument("--storage-state",required=True,type=Path);p.add_argument("--journal",required=True,type=Path)
    p.add_argument("--job");p.add_argument("--qa-marker")
    verify(p.parse_args())
