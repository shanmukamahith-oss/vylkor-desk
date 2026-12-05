# Vylkor Desk action hub

Gemini, the browser simulator and the MCP stdio server use the same tool catalog. The backend stores each action’s inputs, state and receipt in the session audit. Mode, source document IDs, excerpts and provider IDs travel with each result.

## Run the MCP server

From the repository root, after installing the project’s Python requirements, set an MCP client’s working directory to this project. Use the following command and environment for a local sandbox.

```sh
PYTHONPATH=mcp-servers VYLKOR_STORAGE=memory VYLKOR_CONNECTORS=sandbox .venv/bin/python -m vylkor_mcp
```

The server speaks MCP over standard input and output. Each process creates a fresh session. To attach to an existing Firestore session, supply its `VYLKOR_MCP_SESSION_ID` and `VYLKOR_MCP_SESSION_TOKEN` through the process’s private environment. When connected through an MCP client, call `tools/list` and then `tools/call`. The HTTP app and MCP share the action reservation, risk checks and audit store.

## Connect real providers

Set `VYLKOR_CONNECTORS=live` for a private operator session and configure the relevant provider below. Simulated golden calls keep sandbox mode. Keep credentials and exported customer documents outside source control. Each live tool performs a single write attempt and validates the receipt. After a timeout or mismatched readback, inspect the actual provider record before issuing another write.

| Provider | Required configuration | What the tool checks |
| --- | --- | --- |
| Google Home or Matter bridge | `HOME_BRIDGE_URL`, `HOME_BRIDGE_TOKEN`, `HOME_DEVICE_MAP` | Reads enrolled telemetry and checks the completed operation after reset |
| Zendesk | `ZENDESK_SUBDOMAIN` and `ZENDESK_OAUTH_TOKEN`, or `ZENDESK_EMAIL` with `ZENDESK_API_TOKEN` | Reads a ticket by its call-specific external ID and checks a private note via the comments API |
| Google Calendar | Workspace OAuth, `GOOGLE_CALENDAR_ID`; optional `GOOGLE_DISPATCH_TO` for the technician’s invite | Checks availability, inserts a one-hour IST visit and reads its ID, session reference, status and start |
| Google Docs and Drive | Workspace OAuth, `GOOGLE_DRIVE_SOP_FOLDER_ID` for search | Fetches source text and links; generated service documents have their text checked after writing |
| Google Sheets | Workspace OAuth, `GOOGLE_SHEET_ID`, optional `GOOGLE_SHEET_RANGE` (default `Service!A:F`) | Appends raw values, then reads back the exact written range |
| Gmail | Workspace OAuth, `GOOGLE_RECEIPT_TO` | Restricts mail to the configured recipient, sends the receipt and records Gmail’s message ID. Acceptance does not establish inbox delivery. |
| Google Slides | Workspace OAuth | Creates the presentation, assembles the operations slides and reads all written titles and metrics back |

Workspace accepts a scoped `GOOGLE_WORKSPACE_ACCESS_TOKEN` or the complete trio `GOOGLE_WORKSPACE_CLIENT_ID`, `GOOGLE_WORKSPACE_CLIENT_SECRET` and `GOOGLE_WORKSPACE_REFRESH_TOKEN`. Enable the individual Workspace APIs you intend to use. Authorize the required scopes for those tools on accessible resources. Common scope suffixes under `https://www.googleapis.com/auth/` are `calendar`, `drive.readonly`, `documents`, `spreadsheets`, `gmail.send`, and `presentations`. A caller-supplied address cannot override the receipt destination.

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
