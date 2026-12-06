# Vylkor Desk

[Open Vylkor Desk](https://vylkor-desk-491565698054.us-central1.run.app) · [Service ledger](https://docs.google.com/spreadsheets/d/1IikIGv4IQaVE3hZhgaLT66SSHL3Rd-BZui6lhF2NpQo/edit) · [Weekly operations report](https://docs.google.com/presentation/d/10PG2xrWS4t_X1vxiJKlluKM8Fc5-2iAc4dMR7eF_tKo/edit) · [Service documents](https://drive.google.com/drive/folders/1lyFSNBZK0ntlnhbaeoImmFvljR3ExrdC)

Vylkor Desk helps customers troubleshoot appliances, arrange a technical specialist visit, and track an existing complaint by voice or text. Genz Innovators built the service for Build with Google Gemini, PS 03.

![Vylkor Desk customer sign-in and supported appliances](docs/customer-portal.png)

## Getting service

1. Open the customer portal and choose **Sign in with Google**. The customer client uses basic Google identity. Enter your service phone number and address. You can also attach coordinates with the location picker.
2. Start a call or type an issue. The representative uses your profile and recent service records, asks diagnostic questions and offers safe checks. If a specialist visit is appropriate, confirm the address and requested slot. For a previous complaint, ask about its ticket ID or your latest booking.
3. A confirmed visit produces a Firestore ticket, Calendar event, service summary and ledger row. The customer receives an HTML email with an Add to Google Calendar link and an ICS attachment. The dispatch team receives the job details, contact number and navigation link. Booking, dispatch and escalation mail copies the configured service owner.
4. A high-value refund, safety issue, sustained anger or request for a human routes to the appropriate supervisor. The customer can continue speaking in standby. If the connection breaks while waiting, the signed-in customer can reopen the same case from **My tickets & bookings**. An authorized supervisor can accept the call and reply through the console. Ticket and booking history is private to the signed-in customer.

Calls use Gemini Live’s Kore voice throughout. The browser streams 20 ms, 16 kHz microphone frames and schedules 24 kHz playback. The voice panel displays model first-byte time and booking workflow duration separately. First byte measures the first native function call or audio output for that turn. A prepared audio cue uses the same call’s Kore voice while booking runs.

The catalog covers air conditioners, refrigerators, televisions, washing machines, microwave and convection ovens, water purifiers, water heaters, chimneys and hobs, dishwashers, coolers and fans, inverters and stabilizers, and pumps and motors.

## Architecture

```mermaid
flowchart LR
  Client[Customer portal] -->|Google Identity Services| Google[Google identity]
  Google -->|Signed ID token| App[FastAPI on Cloud Run]
  Client <-->|Secure cookie / HTTP / SSE| App
  Client <-->|PCM audio over WebSocket| Bridge[Gemini Live voice bridge]
  Bridge <-->|Kore voice and function calls| Vertex[Vertex AI]
  Bridge --> App
  App --> Store[(Firestore profiles, calls, tickets and bookings)]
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
infra/deploy.sh plan
infra/deploy.sh apply
.venv/bin/python infra/smoke.py https://vylkor-desk-491565698054.us-central1.run.app
```

The service uses request-based CPU, zero minimum instances, a maximum of two instances, one vCPU, 512 MiB and a 300-second request timeout. Secret Manager holds authentication and Workspace credentials. Signed-in sessions share a configurable daily call allowance, initially 24 per UTC day. Active requests, builds, model use, storage and secrets may incur charges. [Resource inventory](docs/production-resources.json) · [Verification report](docs/production-verification.md)

The customer portal features a kitchen photograph by Max Vakhtbovych. [Photograph](https://www.pexels.com/photo/interior-of-modern-minimalist-kitchen-with-glossy-cabinets-7061668/) · [Pexels license](https://www.pexels.com/license/)
