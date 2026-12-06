# Vylkor Desk action hub

Gemini, the browser simulator and the MCP stdio server use the same tool catalog. The backend stores each action’s inputs, state and receipt in the session audit. Mode, source document IDs, excerpts and provider IDs travel with each result.

## Run the MCP server

From the repository root, after installing the project’s Python requirements, set an MCP client’s working directory to this project. Use the following command and environment for a local sandbox.

```sh
PYTHONPATH=mcp-servers VYLKOR_STORAGE=memory VYLKOR_CONNECTORS=sandbox .venv/bin/python -m vylkor_mcp
```

The server speaks MCP over standard input and output. Each process creates a fresh session. To attach to an existing Firestore session, supply its `VYLKOR_MCP_SESSION_ID` and `VYLKOR_MCP_SESSION_TOKEN` through the process’s private environment. When connected through an MCP client, call `tools/list` and then `tools/call`. The HTTP app and MCP share the action reservation, risk checks and audit store.

## Connect real providers

Set `VYLKOR_CONNECTORS=live` and `VYLKOR_STORAGE=firestore` for live execution. The Cloud Run service grants scoped sessions to callers and stores provider credentials in Secret Manager. Simulated golden calls use sandbox mode. The backend reserves each business action in Firestore before contacting the provider. A timeout or mismatched readback stays in the session audit for operator reconciliation.

| Provider | Required configuration | What the tool checks |
| --- | --- | --- |
| Appliance diagnostics | Firestore ADC. An enrolled physical bridge additionally needs `HOME_BRIDGE_URL`, `HOME_BRIDGE_TOKEN`, `HOME_DEVICE_MAP` | Firestore records persistently store prototype device state and reset counters. Physical bridge mode checks enrolled telemetry and completed operations |
| Ticketing | Firestore ADC. Optional Zendesk requires `ZENDESK_SUBDOMAIN` and either `ZENDESK_OAUTH_TOKEN` or both `ZENDESK_EMAIL` and `ZENDESK_API_TOKEN` | Firestore reads back the call-owned ticket or note. Zendesk checks external ID and private note readback |
| Google Calendar | Workspace OAuth, `GOOGLE_CALENDAR_ID`, optional `GOOGLE_DISPATCH_TO` for technician invites | Reads overlapping events on the dedicated calendar, inserts a one-hour IST visit and checks the returned event, session reference, confirmed status and times |
| Google Docs and Drive | Workspace OAuth, `GOOGLE_DRIVE_SOP_FOLDER_ID`, optional `GOOGLE_SERVICE_DOC_FOLDER_ID` | Fetches source passages and links. Each generated demo service document contains an opaque reference, appliance, appointment time and a clickable source from the dedicated policy folder. Reads back text, the policy link and the individual link-reader permission |
| Google Sheets | Workspace OAuth, `GOOGLE_SHEET_ID`, optional `GOOGLE_SHEET_RANGE` (default `Service!A:F`) and `GOOGLE_ESCALATION_SHEET_NAME` (default `Escalations`) | Reads back exact appended values and checks the highlight on escalation rows |
| Gmail | Workspace OAuth, `GOOGLE_RECEIPT_TO` | Restricts mail to the configured recipient, sends the receipt and records Gmail’s message ID. Acceptance does not establish inbox delivery. |
| Google Slides | Workspace OAuth, `GOOGLE_SLIDES_ID` for the live operations deck | Updates managed pages on the configured presentation, preserves other slides, and reads back all titles and metrics |

Workspace accepts a scoped `GOOGLE_WORKSPACE_ACCESS_TOKEN` or the complete trio `GOOGLE_WORKSPACE_CLIENT_ID`, `GOOGLE_WORKSPACE_CLIENT_SECRET` and `GOOGLE_WORKSPACE_REFRESH_TOKEN`. The provisioning script uses app-created Drive files and Calendar resources. Authorize the scopes requested by that script. Email recipients come from operator configuration.

### Booking and supervisor routing

`book_service_visit` owns the ticket, Calendar reservation, Sheets row, service Doc and Gmail receipt. Calendar success followed by a failed downstream step returns a partial receipt with the actual booked time and event ID. A second request for the same appointment reuses the persisted outcome. Booking evidence includes the owner-access Calendar and Gmail links and the judge-viewable ledger and service Doc. The public materials contain an opaque reference, appliance, times and status. Private transcripts stay in authorized session storage.

`escalate_to_supervisor` opens a first-class `escalations` record, pauses autonomous service writes, and keeps the call available for takeover. Safety routes to the Safety & Field Emergency Supervisor, refunds above ₹5,000 to Billing & Refund Approval, and sustained anger or an explicit handoff to Frontline Escalation. Gmail alerts and highlighted Sheets rows run concurrently. Set `GOOGLE_SUPERVISOR_EMAIL` and `PUBLIC_BASE_URL` for private, high-priority alerts and the supervisor deep link. An optional `GOOGLE_SUPERVISOR_EMAIL_<REASON>` selects a dedicated address. Requested callbacks use `GOOGLE_ESCALATION_CALENDAR_ID` or the configured dispatch calendar. Optional Zendesk escalation uses `ZENDESK_ESCALATION_GROUP_ID` or a route-specific suffix. Every routed attempt retains its own receipt.

Cloud Run instances use Firestore snapshot subscriptions for open sessions and inboxes. The `vylkor_connector_proofs` collection records the most recent verified provider receipt for the status display, including external ID, time and source mode. Firestore-backed appliance state is labeled `LIVE GCP FIRESTORE` and carries `physicalTelemetry: false`.

### Home bridge contract

Google Home exposes native Android and iOS Home APIs. The included adapter expects an independently enrolled customer-controlled Home or Matter bridge. Real appliances require that bridge and device-specific reset support. [Google Home APIs](https://developers.home.google.com/apis)

Set `HOME_DEVICE_MAP` to an operator-owned JSON mapping, for example `{"AC":"living-room-ac"}`. The adapter sends a bearer token over HTTPS to the configured bridge and percent-encodes the mapped device ID.

1. `GET /devices/{id}/sensors` must return the exact `deviceId`, a nonempty `sensors` object, boolean `resetAllowed` and boolean `hazard`. Returning an ISO `observedAt` is recommended.
2. With an explicit reset, the adapter requires `resetAllowed=true` and `hazard=false`. It sends `POST /devices/{id}/soft-reset` with a stable `Idempotency-Key` header and a call-specific `sessionRef`. The bridge must deduplicate that key and return `operationId`.
3. A second sensor read must report the matching `lastResetOperationId` and `resetState="completed"`. The tool returns a review condition if the bridge only acknowledges the request or the operation remains in progress. The bridge owns device enrollment, device-specific safety checks and timestamp accuracy.

### SOP grounding

For an out-of-box sandbox, the local index contains six illustrative policy and service passages for ACs, refrigerators and washing machines. Live grounding uses an existing Vertex AI Search data store, configured Drive folder, or an operator-provided local export. Selection uses that order. A failed configured source produces an error and preserves its evidence boundary.

* **Drive and Docs.** Mark files in the selected folder using Drive app properties `appliance` (one of `AC`, `refrigerator`, `washing machine`) and `kind` (`warranty` or `sop`). Descriptive filenames such as “AC warranty” and “Washing machine SOP” are also recognized. Search ranks matching text passages and returns source links.
* **On-demand local snapshot.** Run the command below in the configured environment. It collects up to 40 matching Google Docs, writes a private file atomically, and retains the document link on each passage. Set `VYLKOR_SOP_DIR` to that directory, then clear the Drive folder and Vertex settings for local retrieval.
* **Existing Vertex AI Search store.** Set `VERTEX_SEARCH_DATA_STORE_ID`, `GOOGLE_CLOUD_PROJECT` and `VERTEX_SEARCH_LOCATION` (`global`, `us` or `eu`). Supply Search-authorized ADC or `VERTEX_SEARCH_ACCESS_TOKEN`, with the Discovery Engine API already available in the target project. Only the existing serving configuration is queried. Use a store restricted to approved SOPs and warranty documents. [Search API](https://cloud.google.com/generative-ai-app-builder/docs/reference/rest/v1/projects.locations.collections.dataStores.servingConfigs/search)

```sh
PYTHONPATH=mcp-servers .venv/bin/python -m vylkor_mcp.sync_sops /path/to/private-sop-index
```

## Verification

The test suite opens a real MCP stdio connection and exercises the sandbox record chain. Mock HTTP transports cover live request formats, provider readback, failed verification, and timeouts. These tests make no external writes.

```sh
.venv/bin/python -m pytest -q mcp-servers/tests
```
