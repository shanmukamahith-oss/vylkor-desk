# Vylkor Desk

A voice-enabled appliance service desk for a caller, a storefront kiosk, a field technician and the supervisor supporting them. Listen to a Hinglish service request, interrupt it to change the appointment, inspect the tool receipts, and take over a high-risk call.

**Build with Google Gemini · PS 03, Customer & Frontline Voice Agents**

**Team** Genz Innovators · **Team leader** Medam Shanmuka Mahith

![Live supervisor inbox showing the synthetic safety handoff before takeover](docs/live-handoff.png)

[Open the live Cloud Run console](https://vylkor-desk-491565698054.us-central1.run.app) · [Service health](https://vylkor-desk-491565698054.us-central1.run.app/api/health)

[Public proof folder](https://drive.google.com/drive/folders/1lyFSNBZK0ntlnhbaeoImmFvljR3ExrdC) · [Service & escalation ledger](https://docs.google.com/spreadsheets/d/1IikIGv4IQaVE3hZhgaLT66SSHL3Rd-BZui6lhF2NpQo/edit) · [Weekly operations deck](https://docs.google.com/presentation/d/10PG2xrWS4t_X1vxiJKlluKM8Fc5-2iAc4dMR7eF_tKo/edit) · [Sample policy document](https://docs.google.com/document/d/1-EsEw6k9T1YPh9kzoJ-qmhIQepxJu7NTSB-kdOATBlw/edit)

## Try the prototype

1. Choose **Start live judge demo**, then enable the microphone. Ask “Mera AC cooling nahi kar raha, kal subah 10 baje technician bhej do.” Choose a free appointment time if that slot is already booked.
2. Expand the **MCP execution console** to inspect the real ticket, Calendar event, public Sheet row and service document. Gmail returns an acceptance ID. The demo sends mail only to the configured mailbox. A booking error or partial result remains visible.
3. In a fresh call, open a paired supervisor window, then request a ₹6,500 refund. The caller stays in warm standby while Firestore pushes the case to the second window. Inspect the routing receipts and choose **Accept & Take Over Call**. An operator key opens the team-wide inbox. A guest sees only their own case.
4. Ask for device diagnostics, a soft reset, the AC warranty, or the weekly operations deck to exercise the other providers. Device state and tickets persist in Firestore. The deck uses seven days of Firestore counts.
5. **Golden demo** and the scripted escalation are repeatable sandbox scenarios. Their synthetic receipts are explicitly labeled.

The anonymous judge allowance is shared across the service and resets at midnight UTC. Each call has a 280-second voice limit. Public demo files contain service references, appliance categories, times and aggregate counts. The operational Drive folder, calendar, mail and transcripts require the appropriate account or session capability.

## Run locally

Use Python 3.12 and Node.js 22 with npm. Linux live voice also needs the `espeak-ng` executable for verified speech readback. The Cloud Run image includes it. One process serves the compiled console, API, SSE and WebSockets. The default local configuration needs no cloud credentials.

```sh
./run-local.sh
```

Open **http://127.0.0.1:8080**. For a specific interpreter, set `PYTHON_BIN`; for another port, set `PORT`. Copy `.env.example` to `.env` to configure providers. Local memory state resets when the process exits. Set `VYLKOR_STORAGE=firestore` and configure project-specific Application Default Credentials to persist local sessions. Cloud Run requires Firestore and uses its runtime service identity.

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/python -m mypy backend/*.py mcp-servers/vylkor_mcp/*.py
(cd frontend && npm ci && npm run build && npm run lint)
.venv/bin/python infra/smoke.py http://127.0.0.1:8080
```

For UI development run `npm run dev` from `frontend` alongside the backend. Vite proxies API requests and voice frames to port 8080.

## Architecture

```mermaid
flowchart LR
  Browser[Caller / technician / supervisor] -->|HTTPS / SSE| Desk[FastAPI on Cloud Run]
  Browser -->|PCM16 WebSocket| Voice[Voice bridge]
  Phone[Twilio Media Streams] -->|Signed G.711 audio| Voice
  Voice <-->|BidiGenerateContent| Gemini[Gemini Live]
  Voice --> Desk
  Desk --> Policy[Transcript policy and action reservations]
  Policy --> Store[(Firestore sessions and daily counters)]
  Policy --> Hub[MCP action hub]
  Hub --> Home[Firestore demo device state or enrolled Home bridge]
  Hub --> Support[Firestore ticketing or configured Zendesk]
  Hub --> Workspace[Workspace APIs]
  Hub --> SOP[Local SOP index / Drive / Vertex AI Search]
  Hub --> Fixtures[Deterministic sandbox receipts]
  Store --> Slides[Weekly aggregate slides]
```

* A browser AudioWorklet converts mono input to 16 kHz PCM16. The browser schedules 24 kHz output, clears playback on interruption and sends WebSocket heartbeats.
* The bridge handles every Gemini function call explicitly, records tool start and completion, and returns the matching function ID, name and provider receipt. It compares model output with permitted speech before release. When a model paraphrase could change a verified action, the server renders the vetted words with local speech synthesis. The console identifies the audio source.
* A safety hazard, refund above ₹5,000, sustained anger or explicit supervisor request opens a Firestore escalation and dispatches its notifications. The caller can continue speaking while the supervisor reviews the handoff. The team inbox and per-call capabilities enforce separate access scopes.
* Firestore transactions reserve actions and update daily counters. An ambiguous provider response retains a review receipt. Connected clients observe shared state through Firestore listeners. Dialect accuracy and conversational latency depend on the caller, network and provider.

## GCP deployment

The deployment pins the authorized account and project on each cloud command. The owner creates a Desktop OAuth client in the project's Google Auth Platform, adds their account as a test user if applicable, and downloads its JSON outside the checkout. The following setup uses the local machine's loopback callback, a PKCE challenge and Secret Manager. The three Workspace permissions cover app-created Drive files, app-created calendars, and Gmail send. On an empty GCP project, run `infra/deploy.sh build` first to enable the APIs, create the runtime identity and initialize Firestore. Reuse its printed immutable image with `VYLKOR_IMAGE` when running `apply`.

```sh
.venv/bin/python infra/workspace_auth.py --account "$VYLKOR_ACCOUNT" --project "$VYLKOR_PROJECT"
.venv/bin/python infra/provision_workspace.py --account "$VYLKOR_ACCOUNT" --project "$VYLKOR_PROJECT"
infra/deploy.sh plan
infra/deploy.sh apply
```

The deployer binds the Workspace secrets, operator key and fixed destination from Secret Manager to the dedicated runtime service account. Vertex Gemini Live uses the same service identity. A private operational folder holds the resources. A separate public reader directory provides shortcuts to the ledger, deck and approved policy documents. The hosted OAuth app is published to Production. Its offline owner grant was renewed after publication. Google has not independently verified the OAuth application. Judges never enter the OAuth flow. [Google OAuth token expiration](https://developers.google.com/identity/protocols/oauth2#expiration)

Cloud Run uses request-based CPU, min 0, max 2, 1 vCPU, 512 MiB, concurrency 40 and a 300-second timeout. Firestore Standard, Artifact Registry, Secret Manager, builds, active requests and model usage can incur charges. The application requires no idle VM, SQL instance, Kubernetes cluster or deployed vector index.

### Optional integrations

* A Google Home bridge requires an enrolled device and server credentials. The hosted prototype uses Firestore demo device state. Zendesk requires a configured tenant and queue credentials. The hosted prototype uses Firestore ticketing.
* Twilio Media Streams require a signed inbound webhook, configured caller allowlist and a Twilio number. Browser voice works independently.
* Analytics can export to an existing on-demand BigQuery table and Pub/Sub topic through a separately invoked operator CLI. [Connector setup](mcp-servers/README.md) · [Analytics export](docs/analytics-export.md)

## Verification

[Live release verification](docs/production-verification.md) · [Machine-readable voice and provider results](docs/live-verification.json) · [Resource inventory](docs/production-resources.json) · [Earlier sandbox release](docs/verification.md)
