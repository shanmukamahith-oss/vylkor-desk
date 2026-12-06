"""Server-authenticated Google CX caller context and account-bound service tools."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request
from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from .customer_auth import identity_from_connection, is_supervisor, mac, read
from .service import Desk, DeskError, line, new_call_document
from .storage import Doc, FirestoreStore, MemoryStore, Store, now

E164 = re.compile(r"\+[1-9]\d{7,14}", re.ASCII)
SESSION_ID = re.compile(r"[A-Za-z0-9_.:/-]{1,260}", re.ASCII)
CODE = re.compile(r"\d{6}", re.ASCII)
REDACT_CODE = re.compile(r"(?<!\d)(?:\d[ -]?){5}\d(?!\d)")
CODE_CONTEXT = re.compile(r"code|digits|\bpin\b|verification|otp|कोड|குறியீடு|கோடு", re.I)
MONEY_CONTEXT = re.compile(r"refund|rupees?|रुप|ரூபாய்|₹|Rs\.?\s*\d", re.I)
CALL_WINDOW = 2 * 3600


def private_transcript(text: str, prompt: str = "") -> str:
    # A six-digit refund still needs the same deterministic routing as it does on the web.
    def protect(match: re.Match[str]) -> str:
        left = text[: match.start()].rsplit(",", 1)[-1][-36:]
        right = text[match.end() :].split(",", 1)[0][:12]
        if CODE_CONTEXT.search(left):
            return "[private digits]"
        return match.group() if MONEY_CONTEXT.search(left + right) else "[private digits]"

    text = REDACT_CODE.sub(protect, text.strip())
    if CODE_CONTEXT.search(prompt + " " + text):
        digits = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
        text = re.sub(
            r"\b(?:" + digits + r"[ ,.-]+){5}" + digits + r"\b", "[private digits]", text, flags=re.I
        )
    return text


def phone_ani(value: str) -> str:
    value = value.removeprefix("tel:").strip()
    return value if E164.fullmatch(value) else ""


async def find_profile(store: Store, phone: str) -> Doc:
    if not phone:
        return {}
    if isinstance(store, FirestoreStore):
        query = store.client.collection("users").where(filter=FieldFilter("phone", "==", phone)).limit(2)
        rows = await asyncio.to_thread(lambda: [doc.to_dict() or {} for doc in query.stream()])
    elif isinstance(store, MemoryStore):
        rows = [
            row
            for (collection, _), row in store.resources.items()
            if collection == "users" and row.get("phone") == phone
        ]
    else:
        raise DeskError("Customer profiles unavailable.", 503)
    return rows[0] if len(rows) == 1 else {}


def phone_router(desk: Desk) -> APIRouter:
    router = APIRouter()

    @router.get("/api/phone")
    async def hotline() -> Doc:
        number = os.getenv("VYLKOR_US_HOTLINE", "")
        return {"hotline": number if re.fullmatch(r"\+1[2-9][0-9]{9}", number) else None}

    @router.post("/api/me/phone-code")
    async def issue(request: Request) -> Doc:
        who = await identity_from_connection(request, desk.store)
        profile = await read(desk.store, "users", who["uid"])
        phone = phone_ani(str(profile.get("phone", "")))
        if not phone:
            raise HTTPException(409, "Save your service phone number before verifying a telephone call.")
        digits = f"{secrets.randbelow(1_000_000):06d}"
        expires = int(time.time()) + 300

        def remember(row: Doc) -> None:
            row.pop("boundSession", None)
            row.update(
                digest=mac("phone-code", who["uid"] + "|" + phone + "|" + digits),
                expires=expires,
                attempts=0,
                used=False,
            )

        await desk.store.resource("vylkor_phone_codes", who["uid"], remember)
        return {"code": digits, "expiresInSeconds": 300, "phoneEnding": phone[-4:]}

    @router.get("/api/supervisor/phone-calls")
    async def activity(request: Request) -> Doc:
        who = await identity_from_connection(request, desk.store)
        if not is_supervisor(who):
            raise HTTPException(403, "Supervisor access required.")
        store = desk.store
        rows: list[Doc]
        if isinstance(store, FirestoreStore):
            q = (
                store.client.collection("vylkor_phone_activity")
                .order_by("updatedAt", direction=firestore.Query.DESCENDING)
                .limit(12)
            )
            rows = await asyncio.to_thread(lambda: [r.to_dict() or {} for r in q.stream()])
        elif isinstance(store, MemoryStore):
            rows = sorted(
                [v for (c, _), v in store.resources.items() if c == "vylkor_phone_activity"],
                key=lambda r: str(r["updatedAt"]),
                reverse=True,
            )[:12]
        else:
            raise HTTPException(503, "Phone activity storage unavailable.")
        return {"calls": rows}

    return router


class PhoneCall:
    def __init__(self, desk: Desk, call: str, ani: str, turn: str):
        if not SESSION_ID.fullmatch(call):
            raise DeskError("A telephone platform session is required.", 403)
        if turn and not re.fullmatch(r"[0-9]{1,10}", turn):
            raise DeskError("Invalid telephone turn index.", 422)
        self.desk = desk
        self.ani = phone_ani(ani)
        self.sid = hashlib.sha256(mac("cx-session", call).encode()).hexdigest()[:32]
        self.ani_key = mac("cx-ani", self.ani)
        self.turn = turn

    def check_origin(self, doc: Doc) -> None:
        if doc.get("_phoneAni") != self.ani_key or doc.get("sourceChannel") != "google-cx":
            raise DeskError("Telephone session unavailable.", 403)

    async def start(self) -> Doc:
        store = self.desk.store

        def check(doc: Doc) -> Doc:
            self.check_origin(doc)
            if (
                doc.get("_phoneEnded")
                or doc["status"] in {"resolved", "completed"}
                or time.time() - int(doc.get("_phoneStarted", 0)) > CALL_WINDOW
            ):
                raise DeskError("The telephone session is no longer active.", 403)
            return doc

        try:
            return check(await store.get(self.sid))
        except KeyError:
            pass
        doc = new_call_document(self.sid, "AUTO", {}, [], store.name, secrets.token_urlsafe(32))
        doc.update(sourceChannel="google-cx", _phoneAni=self.ani_key, _phoneStarted=int(time.time()))
        if isinstance(store, MemoryStore):
            if self.sid not in store.docs:
                await store.create(doc)
            return check(await store.get(self.sid))
        if not isinstance(store, FirestoreStore):
            raise DeskError("Telephone call storage unavailable.", 503)
        today = datetime.now(UTC).date().isoformat()
        session = store.sessions.document(self.sid)
        usage = store.client.collection("vylkor_customer_usage").document(today)
        limit = max(0, min(24, int(os.getenv("VYLKOR_CALLS_PER_DAY", "24"))))

        def reserve(tx: Any) -> Doc:
            existing = session.get(transaction=tx)
            if existing.exists:
                return check(dict(existing.to_dict() or {}))
            count = int((usage.get(transaction=tx).to_dict() or {}).get("started", 0))
            if count >= limit:
                raise DeskError("The service allowance renews at 00:00 UTC.", 429)
            tx.set(usage, {"day": today, "started": count + 1}, merge=True)
            tx.create(session, doc)
            return doc

        return cast(
            Doc, await asyncio.to_thread(firestore.transactional(reserve), store.client.transaction())
        )

    async def lookup(self, verification_code: str) -> Doc:
        doc = await self.start()
        if doc.get("customerUid"):
            return {"recognized": True, "verified": True}
        profile = await find_profile(self.desk.store, self.ani)
        owner = str(profile.get("uid", ""))
        if not owner or not CODE.fullmatch(verification_code):
            return {
                "recognized": bool(owner),
                "verified": False,
                "message": "For private service, call from your saved number and use the six-digit code from your signed-in portal.",
            }
        digest = mac("phone-code", owner + "|" + self.ani + "|" + verification_code)

        def consume(row: Doc) -> None:
            if row.get("boundSession") == self.sid and hmac.compare_digest(
                str(row.get("digest", "")), digest
            ):
                return
            if (
                row.get("used")
                or int(row.get("expires", 0)) < time.time()
                or int(row.get("attempts", 0)) >= 5
            ):
                return
            row["attempts"] = int(row.get("attempts", 0)) + 1
            if hmac.compare_digest(str(row.get("digest", "")), digest):
                row.update(used=True, boundSession=self.sid)

        try:
            result = await self.desk.store.resource("vylkor_phone_codes", owner, consume)
        except KeyError:
            result = {}
        if result.get("boundSession") != self.sid or not hmac.compare_digest(
            str(result.get("digest", "")), digest
        ):
            return {"verified": False, "message": "The code was not accepted."}

        def bind(state: Doc) -> None:
            if state.get("customerUid") not in {"", owner}:
                raise DeskError("Account already paired.", 403)
            if state.get("_phoneEnded"):
                raise DeskError("Telephone session ended.", 409)
            state.update(customerUid=owner, customerProfile=profile)

        await self.desk.store.update(self.sid, bind)
        return {"recognized": True, "verified": True, "firstName": str(profile.get("name", "")).split(" ")[0]}

    async def caller_turn(self, utterance: str, previous_agent_reply: str) -> Doc:
        if not self.turn:
            raise DeskError("A platform turn index is required.", 422)
        await self.start()
        turn_key = "cx-" + self.turn
        utterance = private_transcript(utterance, previous_agent_reply)
        if not utterance:
            raise DeskError("A caller utterance is required.", 422)

        def prior(doc: Doc) -> None:
            if previous_agent_reply and not any(t["id"] == turn_key + "-agent" for t in doc["transcript"]):
                line(
                    doc,
                    "agent",
                    private_transcript(previous_agent_reply),
                    turn_key + "-agent",
                )

        if previous_agent_reply:
            await self.desk.store.update(self.sid, prior)
        state = await self.desk.input_text(self.sid, utterance, turn_key)
        return self.handoff_view(state)

    @staticmethod
    def handoff_view(state: Doc) -> Doc:
        case = state.get("escalation") or {}
        result: Doc = {"status": state["status"], "verifiedAccount": bool(state.get("customerUid"))}
        if case:
            result.update(
                reference=case.get("reference"),
                queue=case.get("route"),
                routing=case.get("routingStatus"),
                confirmation=case.get("confirmation"),
                callerConnected=case.get("callerConnected", True),
            )
        if state["status"] == "supervisor":
            latest = next((t for t in reversed(state["transcript"]) if t["speaker"] == "supervisor"), None)
            if latest:
                result.update(supervisorMessage=latest["text"], supervisorMessageId=latest["id"])
        return result

    async def handoff(self) -> Doc:
        try:
            state = await self.desk.store.get(self.sid)
        except KeyError:
            return {"status": "no_call"}
        self.check_origin(state)
        return self.handoff_view(state)

    async def end(self) -> Doc:
        try:
            state = await self.desk.store.get(self.sid)
        except KeyError:
            return {"status": "no_call"}
        self.check_origin(state)
        if state.get("_phoneEnded"):
            return self.handoff_view(state)
        return self.handoff_view(await self.desk.end_voice(self.sid))

    async def action(self, name: str, args: Doc) -> Doc:
        doc = await self.start()
        if name != "escalate_to_supervisor" and not doc.get("customerUid"):
            raise DeskError("Verify this caller using the signed-in portal code first.", 403)
        if not self.turn or not any(
            t["speaker"] == "caller" and t["id"] == "cx-" + self.turn for t in doc["transcript"]
        ):
            raise DeskError("Record the current caller turn before using service tools.", 409)
        if name == "escalate_to_supervisor" and doc.get("escalation"):
            case = doc["escalation"]
            return {
                "reference": case["reference"],
                "queue": case["route"],
                "routing": case["routingStatus"],
                "confirmation": case["confirmation"],
            }
        result = await self.desk.invoke(self.sid, name, args, call_id="cx-" + self.turn + "-" + name)
        return {
            k: result[k]
            for k in (
                "success",
                "status",
                "externalId",
                "confirmation",
                "spokenConfirmation",
                "ticketId",
                "slot",
                "bookingVerified",
                "zendeskId",
                "zendeskTicketId",
                "zendeskUrl",
                "sourceMode",
                "telemetry",
                "data",
                "error",
            )
            if k in result
        }

    async def activity(self, tool: str, status: str, result: Doc) -> None:
        entry = {
            "tool": tool,
            "status": status,
            "reference": result.get("reference") or result.get("externalId"),
            "turn": self.turn,
        }

        def stamp(row: Doc) -> None:
            events = row.get("events", [])
            if not events or events[-1] != entry:
                events = [*events[-11:], entry]
            row.update(callReference=self.sid[:10], updatedAt=now(), events=events)

        await self.desk.store.resource("vylkor_phone_activity", self.sid, stamp)
