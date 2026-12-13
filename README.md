# Vylkor Desk

[Open Vylkor Desk](https://vylkor-desk-491565698054.asia-south1.run.app) · [Connected device node](https://vylkor-desk-491565698054.asia-south1.run.app/device-node) · [Service ledger](https://docs.google.com/spreadsheets/d/1IikIGv4IQaVE3hZhgaLT66SSHL3Rd-BZui6lhF2NpQo/edit) · [Weekly operations report](https://docs.google.com/presentation/d/10PG2xrWS4t_X1vxiJKlluKM8Fc5-2iAc4dMR7eF_tKo/edit) · [Service documents](https://drive.google.com/drive/folders/1lyFSNBZK0ntlnhbaeoImmFvljR3ExrdC)

Vylkor Desk helps customers troubleshoot appliances, arrange a technical specialist visit, and track an existing complaint by voice or text. Genz Innovators built the service for Build with Google Gemini, PS 03.

The V3 release connects appliance telemetry in Mumbai to the voice service, technician dispatch and customer notifications. Its verification report follows one E4 fault from a paired AC probe to a customer-confirmed appointment and final invoice. [V3 release and A–N verification](docs/final-max-v3-verification.md)

The December 13 visit incident report traces five failed bookings from the customer conversation through the backend consent check. [Visit incident and verification](docs/december-13-visit-incident.md) · [Earlier voice release](docs/final-v2-2026-12-13.md)

The original submission report includes the judge walkthrough and historical customer journeys. [Submission readiness report](docs/submission-readiness.md)

![Vylkor Desk customer sign-in and supported appliances](docs/customer-portal.png)

## Connected appliances

Pair a Wi-Fi bridge, Android IR bridge or browser collector from **Connected device node**. Each appliance has its own key and command log. Copy the key when it is issued. Rotate or revoke it from the device drawer.

The **Live Hardware Telemetry Probe** lets judges follow an example AC reading through the deployed Pub/Sub subscription, Firestore twin and Gmail alert. Its measurements are labelled as samples. For a physical appliance, use the bridge snippets and the readings from its own sensors. Electrical thresholds in this release assume a 230 V installation. Set a commissioned bridge's permitted actions to match its actual hardware.

Option 4 reads that customer's paired appliance. A remote command has an execution receipt only after its bridge returns an acknowledgement. Use **Talk to Vylkor About This Alert** to open a fault from its email and start a conversation with that device selected.

## Getting service

1. Open the customer portal and choose **Sign in with Google**. The customer client uses basic Google identity. Enter your service phone number and address. **Detect my location** adds a navigation pin and suggests an address for you to review. You can also preview your typed address in Maps.
2. Start a call or type an issue. The representative uses your profile and recent service records, asks diagnostic questions and offers safe checks. For a visit, ask which times are available or give a preferred date and time in India. For a callback, give the requested time. The desk uses the contact details saved on your profile. For a previous complaint, ask about its ticket ID or your latest booking.
3. A confirmed visit creates a Firestore ticket, a linked Zendesk ticket, a Calendar appointment, a Google Doc and a service-ledger row. It also refreshes the weekly operations deck. The customer’s confirmation includes a calendar invite, a service summary attachment and proof links. An unscheduled complaint receives a complaint summary with its visit status. Customer mail goes to the verified account and copies the service owner and Zendesk support. Dispatch staff receive the job details separately.
4. On the web and hotline, options 5 and 6 open an urgent specialist or supervisor case and keep the conversation open. Safety hazards and refunds above the configured threshold also open urgent cases. Staff receive a private alert and the customer receives an acknowledgement with a case reference. Written staff replies and field updates appear in the customer’s private ticket history.

Browser calls use Gemini Live’s Kore voice for the whole session, including reconnects. The browser sends 16 kHz microphone audio and plays 24 kHz model audio. Gemini detects interruptions. Customer receipts and staff emails use the authenticated customer profile.

The browser and Google telephone agent offer the same seven options. Speak a choice or use the telephone keypad.

| Key | Service |
| --- | --- |
| 1 | Home Appliances Issue |
| 2 | Track Already Registered Complaint |
| 3 | Book a Technical Visit |
| 4 | Smart Diagnosis & Soft Reset |
| 5 | Request urgent technical specialist follow-up |
| 6 | Request urgent supervisor follow-up |
| 7 | Repeat the Options Menu |

India callers can start browser voice without an international telephone charge. The public US hotline is **+1 (218) 270-9087**. The service accepts both US and Indian customer numbers. To enable a separately provisioned public Indian line, bind `INDIA_HOTLINE_NUMBER` in Secret Manager. An optional `INDIA_SIP_URI` identifies an operator-provisioned SIP trunk.

Customer sign-in uses Google Identity. A customer can schedule a callback in IST and track a visit. At the scheduled time the portal rings, and the ready email carries a one-tap join link and calendar invitation. A verified caller can also pick up a due callback on the hotline. Staff roles unlock the technician queue and supervisor tools. Administrators manage assignments, working hours, the refund threshold and targeted QA cleanup. Technician completion uses a customer OTP and produces a service receipt.

Cloud Run and Vertex use Mumbai. The telephone channel remains in the Google US multi-region. The default daily limit covers 24 admitted calls across both channels. Cloud Run scales to zero. [December 13 incident and verification](docs/december-13-repair.md) · [Earlier V2 verification](docs/v2-verification.md)

The catalog covers air conditioners, refrigerators, televisions, washing machines, microwave and convection ovens, water purifiers, water heaters, chimneys and hobs, dishwashers, coolers and fans, inverters and stabilizers, and pumps and motors.

## Judge walkthrough

- Sign in using your regular browser. Open **Connected device node** in a second tab on the same account, choose **Browser collector** and **Connect this browser**. Return to the service desk and ask “Check my connected AC” or “Please restart the AC collector.” The companion shows the acknowledged command and its latest sample. Browser collectors report their own uptime and available network metrics. Temperature, current, pressure, error codes and RSSI require a sensor that reports them.
- For an AC without a connected node, tell the representative that cooling has stopped and the remote sensors have stopped responding. The service checks your account’s appliance record, reports whether a current reading is available and asks a troubleshooting question.
- In the call view, interrupt Kore with a Hinglish or Tanglish troubleshooting request. The acoustic panel shows the microphone’s measured noise floor in dBFS, the processing capabilities reported by the browser and the last measured playback cutoff after a Gemini interruption. Authorized supervisors can enable street or workshop noise in the diagnostics drawer. [Measured trials](docs/production-verification.md)
- The supervisor inbox shows routing for safety hazards, sustained anger and refund requests over ₹5,000. Staff can accept the case, review its transcript and email the customer. Each message appears in the customer’s ticket history. Expand **Telephone MCP activity** to inspect recent calls through the CX integration.
- **24/7 Google-Hosted US Voice Hotline** · [+1 (218) 270-9087](tel:+12182709087). Google issued this Standard PSTN number for **Vylkor Desk Phone**. For private ticket and booking tools, call from the number saved on your profile and obtain a five-minute code under **Verify phone call** in the signed-in portal. Unpaired callers can report a safety issue or request a refund escalation. [Channel verification](docs/production-verification.md)
- **Ticketing** uses Firestore and the live Zendesk OAuth connector. The release test created **#ZD-22**, read its open status and updated the same ticket to urgent in **Billing & Refund Supervisor**. The signed-in **Supervisor inbox → Service connectors** shows **ZENDESK LIVE** and links to the ticket. [Verification report](docs/production-verification.md) · [Ticket #ZD-22, agent access required](https://hcltechnologies-17985.zendesk.com/agent/tickets/22)

## Architecture

```mermaid
flowchart LR
  Client[Customer portal] -->|Google Identity Services| Google[Google identity]
  Google -->|Signed ID token| App[FastAPI on Cloud Run]
  Client <-->|Secure cookie / HTTP / SSE| App
  Client <-->|PCM audio over WebSocket| Bridge[Gemini Live voice bridge]
  Bridge <-->|Kore voice and function calls| Vertex[Vertex AI]
  Bridge --> App
  CX[Google CX Agent Studio] <-->|Authenticated Streamable HTTP MCP| App
  Node[Wi-Fi bridge, Android IR, browser or labelled probe] <-->|Key or signed-in session / command ACK| App
  App -->|Persist measured event| Twin[(Firestore device twin and commands)]
  App -->|Publish| Topic[Cloud Pub/Sub Mumbai]
  Topic -->|Authenticated push| Alerts[Cloud Run anomaly rules]
  Alerts --> Twin
  Alerts -->|Proactive customer alert| Mail
  Alerts -->|Critical incident| Supervisor
  App --> Store[(Firestore profiles, calls, tickets and bookings)]
  App --> Zendesk[Zendesk Support via confidential OAuth]
  App --> Providers[Google Workspace under the owner's grant]
  Providers --> Mail[Customer and dispatch mail]
  Providers --> Visits[Calendar, Docs and Sheets]
  Store --> Metrics[Seven-day operations]
  Metrics --> Deck[Google Slides]
  Supervisor[Authorized supervisor] <-->|Signed-in inbox and takeover| App
```

Customer sign-in verifies Google's signature, audience, issuer, verified email and the browser's nonce. The server issues a signed, revocable Secure, HttpOnly, SameSite=Lax cookie and checks a CSRF token on HTTP writes. A Google subject ID owns the profile and service history. The supervisor role uses the configured verified account. Operators can bind a separate dispatch mailbox through `VYLKOR_DISPATCH_SECRET_SUFFIX` when deploying. The backend Workspace grant and Vertex service identity stay on the server. [Google ID-token verification](https://developers.google.com/identity/gsi/web/guides/verify-google-id-token)

Public visit and Workspace records contain limited service references and appointment information. Personal address, phone, coordinates, contact details and transcripts belong in private customer records and authorized email. The dispatch event is shared with the customer. A separate Google calendar publishes only an opaque service reference and the visit time. The customer receives links to both events and a portable calendar invitation.

## Run and verify

Use Python 3.12 and Node.js 22. Copy `.env.example` to a local `.env` and supply the project's provider configuration. Customer sign-in requires a Web application client with the site's exact origin. A development origin must also be registered with Google when testing sign-in locally.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
(cd frontend && npm ci && npm run build && npm run lint)
.venv/bin/python -m pytest -q
.venv/bin/python -m mypy backend/*.py mcp-servers/vylkor_mcp/*.py
./run-local.sh
```

For Cloud Run, set `VYLKOR_PROJECT` and `VYLKOR_ACCOUNT` to the authorized project and account. Keep the existing offline Workspace grant. A new installation can initialize the owner grant with `infra/workspace_auth.py`. Use a separate web client for Google Identity Services and configure its exact HTTPS JavaScript origin. In Google Calendar, make only the app-created **Vylkor Desk Service References** calendar publicly readable with event details. Verify its anonymous calendar feed before enabling customer bookings.

```sh
.venv/bin/python infra/customer_identity.py --account "$VYLKOR_ACCOUNT" --project "$VYLKOR_PROJECT" --client-id "$GOOGLE_IDENTITY_CLIENT_ID"
.venv/bin/python infra/provision_workspace.py --account "$VYLKOR_ACCOUNT" --project "$VYLKOR_PROJECT"
# Initialize the US CX app and its dedicated service credential before deploying Cloud Run.
.venv/bin/python infra/cx_agent.py app --project "$VYLKOR_PROJECT" --account "$VYLKOR_ACCOUNT"
infra/deploy.sh plan
infra/deploy.sh apply
.venv/bin/python infra/cx_agent.py version --project "$VYLKOR_PROJECT" --account "$VYLKOR_ACCOUNT"
.venv/bin/python infra/smoke.py https://vylkor-desk-491565698054.asia-south1.run.app
```

The service uses request-based CPU, zero minimum instances, a maximum of two instances, one vCPU, 512 MiB and a 900-second request timeout with startup CPU boost. Secret Manager holds authentication and Workspace credentials. Web and phone starts share one Firestore counter capped at 24 per UTC day. Active requests, builds, model use, storage and secrets may incur charges. [Resource inventory](docs/production-resources.json) · [Verification report](docs/production-verification.md)

### Zendesk and connected devices

In Zendesk Admin Center, open **Apps and integrations → APIs → OAuth clients** and create a **Confidential** client named **Vylkor Desk** under an active support agent or administrator. Allow `tickets:read tickets:write users:read users:write` for customer and ticket operations and `groups:read` for group lookup. The connector looks up **Technical Specialist Priority Desk**, **Billing & Refund Supervisor**, **Safety & Field Emergency Supervisor** and **Frontline Escalation Supervisor** by exact group name. [Zendesk OAuth grants](https://developer.zendesk.com/api-reference/ticketing/oauth/grant_type_tokens/) · [Zendesk group lookup](https://developer.zendesk.com/api-reference/ticketing/groups/groups/#autocomplete-groups)

Store the tenant prefix, client identifier and one-time client secret directly in Secret Manager as `ZENDESK_SUBDOMAIN`, `ZENDESK_OAUTH_CLIENT_ID` and `ZENDESK_OAUTH_CLIENT_SECRET`. With enabled versions of all three, `infra/deploy.sh apply` binds them to Cloud Run and removes the legacy authentication bindings. The connector sends a JSON `client_credentials` request to the tenant's `/oauth/tokens` endpoint with a space-delimited `scope` string. It requests a separate token for group lookup and keeps the bearer tokens in memory.

To link a real Nest thermostat, supply `SDM_PROJECT_ID`, `SDM_CLIENT_ID`, `SDM_CLIENT_SECRET`, `SDM_REFRESH_TOKEN` and an `SDM_DEVICE_MAP` JSON object mapping Google subject ID → appliance → SDM device ID. Redeploy to bind the completed group. Google SDM supplies the traits it exposes for the linked device. Collector restarts use the paired node command channel.

### Telephone deployment

In the `us` multi-region, **Vylkor Desk Telephony Agent → Deploy → Vylkor Desk Phone** identifies Google deployment `04086a37-27ab-4e38-a756-be1c35c43f2a`. The active Standard PSTN deployment has DTMF keypad input and caller interruptions enabled. The agent records priority contact requests and continues speaking while the specialist or supervisor follows up separately. Set `US_HOTLINE_NUMBER=+12182709087` when binding the issued number on Cloud Run. The portal reads it from `/api/phone`. To publish a later version to this existing phone deployment, pass both `--phone-deployment` and `--phone-number` to the `infra/cx_agent.py version` command. [Google Telephony Platform guide](https://docs.cloud.google.com/gemini-enterprise-cx/cx-agent-studio/deploy/google-telephony-platform)

The customer portal features a kitchen photograph by Max Vakhtbovych. [Photograph](https://www.pexels.com/photo/interior-of-modern-minimalist-kitchen-with-glossy-cabinets-7061668/) · [Pexels license](https://www.pexels.com/license/)
