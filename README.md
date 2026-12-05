# Vylkor Desk

A voice-enabled appliance service desk for a caller, a storefront kiosk, a field technician and the supervisor supporting them. Listen to a Hinglish service request, interrupt it to change the appointment, inspect the tool receipts, and take over a high-risk call.

**Build with Google Gemini · PS 03, Customer & Frontline Voice Agents**

**Team** Genz Innovators · **Team leader** Medam Shanmuka Mahith

![Vylkor supervisor console after the golden sandbox call](docs/console.png)

[Open the live Cloud Run console](https://vylkor-desk-491565698054.us-central1.run.app) · [Service health](https://vylkor-desk-491565698054.us-central1.run.app/api/health)

## Try the prototype

1. Open the console and choose **Golden demo**. The caller reports an AC cooling fault and interrupts to request tomorrow at 10 AM India time.
2. Open the execution log. Expand an action to see its inputs, receipt, mode and provider. The eight sandbox actions cover sensor read, soft reset, ticket, dispatch, warranty lookup, service ledger, receipt and weekly slide deck.
3. Trigger the **₹6,500 escalation**. The supervisor receives the refund and safety reasons. Take over the call to freeze autonomous actions and retain its context.
4. Open **Analytics** for the seven-day metrics and weekly slide preview or download. A dispatched visit counts as a first-contact miss. Unknown outcomes are excluded from the fix-rate denominator.
5. Start a fresh session and ask about an AC, refrigerator or washing-machine warranty in the transcript. Use the microphone for a real Gemini conversation when live access is configured.

Sandbox calls use a scripted transcript and isolated synthetic service records. Gemini microphone calls carry actual 16 kHz PCM input and native audio output. An operator can run live speech with sandbox connectors, then enable credentialed actions separately. The UI identifies the source of each action.

## Run locally

Use Python 3.12 and Node.js 22 with npm. One process serves the compiled console, API, SSE and WebSockets. The default local configuration needs no cloud credentials.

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
  Hub --> Home[Authorized Home device bridge]
  Hub --> Support[Zendesk]
  Hub --> Workspace[Workspace APIs]
  Hub --> SOP[Local SOP index / Drive / Vertex AI Search]
  Hub --> Fixtures[Deterministic sandbox receipts]
  Store --> Slides[Weekly aggregate slides]
```

* The browser streams microphone audio through an AudioWorklet. Local voice activity and upstream interruption notifications clear queued playback. The latency display measures server-side end-of-speech to first native audio; sandbox runs have no provider latency.
* Caller input is evaluated throughout the call. A hazard, refund above ₹5,000, or two consecutive angry turns pauses autonomous actions. Only the owner of the session can access its transcript and tool history. A private operator key gates public-cloud live voice access.
* Firestore transactions reserve live operations, advance the demo, and update aggregate daily counters. Uncertain writes keep a review receipt. An active SSE client can resume the sandbox sequence after an instance change.
* Cost comparison uses the brief’s ₹15 AI and ₹95 human assumptions. Dialect instructions cover 10+ languages. Language accuracy and the sub-700 ms latency goal require measured field trials.

## GCP deployment

Sign in to the authorized GCP account and export `VYLKOR_PROJECT`, `VYLKOR_ACCOUNT`, and optionally `VYLKOR_REGION` (default `us-central1`). The deployment selects the specified account and project on every cloud command.

```sh
infra/deploy.sh plan
infra/deploy.sh apply
.venv/bin/python infra/smoke.py "https://YOUR-SERVICE.run.app"
```

The plan inventories the five APIs, short-lived source staging, one Cloud Build, runtime and builder identities, Firestore Native Standard, a one-image Artifact Registry policy and the Cloud Run service. Cloud Run uses request-based billing, min 0, max 2, 1 vCPU, 512 MiB, concurrency 40 and timeout 300 seconds. Idle compute scales to zero. Retained data and images, build time, requests and live model calls can use credits. [Cloud Run pricing](https://cloud.google.com/run/pricing) · [Artifact Registry pricing](https://cloud.google.com/artifact-registry/pricing)

The deployment generates the private live-voice operator key in `.local/operator-key` with owner-only permissions. Keep it on the operator’s machine. The public console runs the sandbox without it.

## Connect live services

* **Gemini** uses Vertex with an authorized runtime identity, `GOOGLE_GENAI_USE_VERTEXAI=true`, project and location, or the Gemini Developer API with `GEMINI_API_KEY`. Override `GEMINI_LIVE_MODEL` as needed.
* **Twilio** requires `PUBLIC_BASE_URL`, `TWILIO_ACCOUNT_SID`, and `TWILIO_AUTH_TOKEN`. Point the inbound number’s POST webhook to `/api/twilio/voice`. Configure authorized callers and an optional supervisor number for a telephone transfer with a spoken briefing.
* **Zendesk, Workspace and Home** use explicit connector mode and server-side credentials. Home requires an enrolled Google Home/Matter bridge exposing the documented diagnostic and reset contract. Configure the permitted recipient, calendar, sheet, SOP folder, Zendesk tenant, and device allowlist before enabling live writes. [Connector operations and setup](mcp-servers/README.md)
* **Analytics exports** can use an existing on-demand BigQuery table and Pub/Sub topic through a separately invoked operator CLI. The regular demo uses session aggregates. [Analytics export](docs/analytics-export.md)

## Verification

[Deployment and verification report](docs/verification.md)
