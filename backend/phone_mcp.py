"""Authenticated Google CX service tools over the official MCP Streamable HTTP transport."""

from __future__ import annotations

import hmac
import os
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .phone import PhoneCall
from .phone_runtime import PhoneDesk
from .service import Desk, DeskError
from .storage import Doc
from .voice_facts import error_reason


class PhoneEndpoint:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        req = Request(scope)
        expected = os.getenv("VYLKOR_MCP_TOKEN", "")
        given = req.headers.get("x-vylkor-mcp-key", "")
        if not given and req.headers.get("authorization", "").startswith("Bearer "):
            given = req.headers["authorization"][7:]
        if len(expected) < 32 or not hmac.compare_digest(given.encode(), expected.encode()):
            res = JSONResponse(
                {"error": "MCP service authentication required."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"},
            )
            await res(scope, receive, send)
            return
        if req.method == "GET":
            # This stateless server only answers client requests. An unused standalone
            # SSE stream otherwise occupies a Cloud Run request until its timeout.
            res = JSONResponse({"detail": "Send MCP requests using POST."}, status_code=405,
                               headers={"Allow": "POST", "Cache-Control": "no-store"})
            await res(scope, receive, send)
            return
        await self.app({**scope, "path": "/mcp", "raw_path": b"/mcp"}, receive, send)


def phone_mcp(desk: Desk) -> tuple[FastMCP[Any], PhoneEndpoint]:
    desk = PhoneDesk(desk.store)
    base = os.getenv("PUBLIC_BASE_URL", "")
    domain = urlsplit(base).netloc
    hosts = [domain] if domain else ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*", "testserver"]
    server = FastMCP(
        "Vylkor Desk telephone service",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=[base] if base else ["http://testserver", "http://localhost:*"],
        ),
        max_request_body_size=32768,
    )

    async def run(tool: str, fn: Callable[[PhoneCall], Awaitable[Doc]]) -> Doc:
        request = server.get_context().request_context.request
        if not isinstance(request, Request):
            raise ValueError("Telephone request context unavailable.")
        call = PhoneCall(
            desk,
            request.headers.get("x-vylkor-call", ""),
            request.headers.get("x-vylkor-ani", ""),
            request.headers.get("x-vylkor-turn", ""),
        )
        started = time.monotonic()
        status = "failed"
        try:
            try:
                result = await fn(call)
            except DeskError as exc:
                status = "declined"
                if tool not in {"end_phone_call", "get_phone_handoff"}:
                    await call.activity(tool, status, {})
                if tool in {"book_technician_visit", "get_available_visit_slots", "create_ticket", "escalate_to_supervisor"}:
                    return {"success": False, "status": "error", "reasonCode": error_reason(str(exc))}
                raise
            if "verified" in result:
                status = "verified" if result["verified"] else "verification required"
            else:
                status = str(result.get("status") or result.get("routing") or
                             ("verified" if result.get("success") else "unconfirmed"))
            if tool != "get_phone_handoff" and status != "no_call":
                await call.activity(tool, status, result)
            return result
        finally:
            # Index Cloud Run tool timing without recording the caller, arguments or transcript.
            print(json.dumps({"event":"phone_tool_timing", "tool":tool, "status":status,
                              "elapsedMs":round((time.monotonic() - started) * 1000)}), flush=True)

    @server.tool()
    async def record_call_turn(utterance: str, previous_agent_reply: str = "") -> Doc:
        """Record a real caller turn and apply service policy. Return the verified urgent case, staff and customer email delivery receipts, or the requested menu workflow."""
        return await run(
            "record_call_turn", lambda c: c.caller_turn(utterance[:1800], previous_agent_reply[:800])
        )

    @server.tool()
    async def lookup_caller_profile(verification_code: str = "") -> Doc:
        """Recognize the inbound telephone number. Pair a private customer account using its current portal verification code."""
        return await run("lookup_caller_profile", lambda c: c.lookup(verification_code))

    @server.tool()
    async def verify_phone_contact(email: str = "", name: str = "", service_address: str = "", city: str = "",
                                   state: str = "", postal_code: str = "", callback_phone: str = "",
                                   verification_code: str = "") -> Doc:
        """Verify a caller-requested mailbox code. Collect guest contact/address only as needed for service."""
        from .phone_identity import verify_contact
        return await run("verify_phone_contact", lambda c: verify_contact(
            c, email=email, name=name, service_address=service_address, city=city, state=state,
            postal_code=postal_code, callback_phone=callback_phone, verification_code=verification_code))

    @server.tool()
    async def create_ticket(appliance: str, issue: str) -> Doc:
        """Open the verified caller's complaint after their explicit request. A complaint alone schedules no visit."""
        return await run("create_ticket", lambda c: c.action("create_ticket", {"appliance": appliance, "issue": issue}))

    @server.tool()
    async def get_ticket_status(ticket_id: str = "") -> Doc:
        """Read the verified caller's ticket, booking or escalation. Omit the ID for the latest service case."""
        return await run(
            "get_ticket_status",
            lambda c: c.action("get_ticket_status", {"ticket_id": ticket_id} if ticket_id else {}),
        )

    @server.tool()
    async def diagnose_or_reset_appliance(
        appliance: str, operation: Literal["diagnose", "soft_reset"] = "diagnose", device_id: str = ""
    ) -> Doc:
        """Read the verified caller's linked device or submit its requested, acknowledged soft reset."""
        return await run(
            "diagnose_or_reset_appliance",
            lambda c: c.action(
                "diagnose_or_reset_appliance", {"appliance": appliance, "operation": operation, **({"device_id":device_id} if device_id else {})}
            ),
        )

    @server.tool()
    async def send_appliance_remote_command(appliance: str, operation: Literal["POWER_CYCLE", "IR_POWER_TOGGLE", "IR_SET_TEMP", "IR_SET_MODE", "IR_SET_FAN_SPEED"],
                                            device_id: str = "", temperature_c: int | None = None, mode: str = "", fan_speed: str = "") -> Doc:
        """Send the verified caller's exact confirmed command to the inspected device. Report only its acknowledged result and latency."""
        args: Doc = {"appliance": appliance, "operation": operation}
        args.update({k:v for k,v in {"device_id":device_id, "temperature_c":temperature_c, "mode":mode, "fan_speed":fan_speed}.items()
                     if v is not None and v != ""})
        return await run("send_appliance_remote_command", lambda c: c.action("send_appliance_remote_command", args))

    @server.tool()
    async def get_available_visit_slots(date: str) -> Doc:
        """Read actual IST visit times for the requested day. Any caller can preview open times. Only verified accounts receive a temporary hold."""
        return await run("get_available_visit_slots", lambda c: c.action("get_available_visit_slots", {"date": date}))

    @server.tool()
    async def book_technician_visit(appliance: str, slot: str, issue: str, confirm: bool = True) -> Doc:
        """Book a requested specialist visit using the paired profile and requested time. The caller’s direct request is their approval."""
        return await run(
            "book_technician_visit",
            lambda c: c.action(
                "book_service_visit" if confirm else "prepare_service_visit",
                {"appliance": appliance, "slot": slot, "issue": issue},
            ),
        )

    @server.tool()
    async def schedule_callback(slot: str, appliance: str, issue: str, language: str) -> Doc:
        """Schedule an in-app callback immediately on a paired caller's request, using the previous issue and preferred language."""
        return await run("schedule_callback", lambda c: c.schedule_callback(slot, appliance, issue, language))

    @server.tool()
    async def escalate_to_supervisor(
        reason: Literal["HIGH_VALUE_REFUND", "SAFETY_HAZARD", "CUSTOMER_ANGER", "MANUAL_REQUEST"]
    ) -> Doc:
        """Read the urgent supervisor case and its verified email receipts. Continue helping the caller until they say goodbye."""
        return await run(
            "escalate_to_supervisor", lambda c: c.action("escalate_to_supervisor", {"reason": reason})
        )

    @server.tool()
    async def record_first_contact_fix(appliance: str, resolution: str) -> Doc:
        """Record the customer's confirmed successful troubleshooting and issue their final service summary."""
        return await run("record_first_contact_fix",
                         lambda c: c.action("record_first_contact_fix", {"appliance": appliance, "resolution": resolution}))

    @server.tool()
    async def get_phone_handoff() -> Doc:
        """Read the existing handoff status. Staff replies are sent by email."""
        return await run("get_phone_handoff", lambda c: c.handoff())

    @server.tool()
    async def end_phone_call() -> Doc:
        """Close the voice connection once on a caller farewell or carrier disconnect. An open supervisor case stays open."""
        return await run("end_phone_call", lambda c: c.end())

    return server, PhoneEndpoint(server.streamable_http_app())
