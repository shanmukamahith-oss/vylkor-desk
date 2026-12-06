# Live release verification · December 6, 2026

[Public prototype](https://vylkor-desk-491565698054.us-central1.run.app) · [Public evidence folder](https://drive.google.com/drive/folders/1lyFSNBZK0ntlnhbaeoImmFvljR3ExrdC) · [Connector status](https://vylkor-desk-491565698054.us-central1.run.app/api/connectors)

Three synthetic callers entered through the anonymous judge route on Cloud Run revision `vylkor-desk-00003-ln6`. Each scenario ran once on that revision. The barge-in trial also ran on the final serving revision. Gemini Live received actual 16 kHz PCM input over the public WebSocket. The booking and refund each produced a provider function call, a matching start/completion pair in the browser protocol and Cloud Logging, and durable Firestore receipts.

## A · Appointment

The caller requested a technician in Hinglish for an AC cooling fault. Google Calendar independently returned a confirmed one-hour appointment for **December 7, 2026 at 10 AM IST**. The Firestore ticket identified the same call, the public ledger contained `BOOKED`, and Google Docs returned the generated service document.

| Provider | Reference | Readback |
| --- | --- | --- |
| Gemini | `call_2660029045227074600` | Matched `book_service_visit` start and completion |
| Firestore | `VKT-0547AF8B0D702E` | Ticket ownership matched the session |
| Calendar | `vd0a7332402db83bf51472085cdcc6ce` | Confirmed event and visit time. [Calendar event · owner access](https://www.google.com/calendar/event?eid=dmQwYTczMzI0MDJkYjgzYmY1MTQ3MjA4NWNkY2M2Y2UgZGRjNDFmOWRhZDdiMzQ4Y2MxODA2ZjZjYzY5N2QyOTJjY2Y2NmY0NmFmMTdjMzVkODY1ODdmZjhjOGE4YzMxYkBn) |
| Sheets | `Service!A2:D2` | Public reference `VD-88882322F354`. [Booking row](https://docs.google.com/spreadsheets/d/1IikIGv4IQaVE3hZhgaLT66SSHL3Rd-BZui6lhF2NpQo/edit#gid=0&range=A2%3AD2) |
| Docs | `1dXo4M26KV7miDk8ZJuTR56CuzDA-SfT3rbQilcJDkNM` | Matched the public reference. [Service document](https://docs.google.com/document/d/1dXo4M26KV7miDk8ZJuTR56CuzDA-SfT3rbQilcJDkNM/edit) |
| Gmail | `1a24a54e47279979` | The booking email appeared with an Inbox label in the authorized mailbox. Its subject, ticket and appointment time matched. |

The client received 1,200,112 bytes of 24 kHz PCM carrying the complete server-verified confirmation. This run used synthesized receipt speech. First released audio arrived 8,164 ms after caller speech ended, including approximately five seconds for the provider workflow.

After the voice trial, the booking document was enriched in place with the AC warranty source. The verified Drive and Docs lookup matched the appliance, document, original public reference and parent folder. A fresh Docs read verified the actual hyperlink and an anonymous export matched the completed text. Subsequent bookings use the same lookup automatically.

## B · Refund and warm handoff

The ₹6,500 refund triggered escalation `ESC-B2D4CE56962B`, assigned to the **Billing & Refund Approval Supervisor**. Gemini called `escalate_to_supervisor` with ID `call_12035145559131641275`. Firestore watchers observed waiting and takeover. The caller heard the case reference and queue, sent a second utterance on the same WebSocket and received a standby reply. The supervisor accepted the call. A separate operator browser confirmed the transcript and both dispatch receipts. The case was hidden before operator authentication and after locking the console.

| Provider | Reference | Readback |
| --- | --- | --- |
| Gmail | `1a24a54bb4707e68` | The urgent alert was visible in the authorized Inbox with the billing team and a private console deep link. |
| Sheets | `Escalations!A2:D2` | `ESCALATED` was present and all four cells retained the highlight. [Escalation row](https://docs.google.com/spreadsheets/d/1IikIGv4IQaVE3hZhgaLT66SSHL3Rd-BZui6lhF2NpQo/edit#gid=1065870668&range=A2%3AD2) |
| Firestore | `ESC-B2D4CE56962B` | Independent document read returned the assigned team, accepted status and verified routing. |

A separate synthetic gas-leak request used the renewed production grant and a paired browser on revision `00005-lm5`. Before takeover the browser displayed the incoming banner for `ESC-8F6CBB4C34F9` and scheduled 640 Hz and 835 Hz alert tones in a running AudioContext. The assigned team was Safety & Field Emergency Supervisor. Gmail accepted `1a24a5b1dbc02d01` and Sheets confirmed `Escalations!A3:D3`. The caller saw the paired supervisor accept. A signed-out observer received 403 for the inbox and case, and 404 for the transcript. This was a typed hazard test. Physical speaker volume was unmeasured. [Waiting banner](live-handoff.png) · [Safety escalation row](https://docs.google.com/spreadsheets/d/1IikIGv4IQaVE3hZhgaLT66SSHL3Rd-BZui6lhF2NpQo/edit#gid=1065870668&range=A3%3AD3)

## C · Barge-in

A muted Chromium AudioContext had played 104 ms when the caller interrupted. The browser stopped three source nodes with **496 ms** still queued. The server issued a clear and Firestore recorded one interruption. Gemini answered the caller's new question with native audio. Both turns were neutral and produced zero tool actions. Measured speech-end to released audio was 2,778 ms and 2,143 ms. On the final serving revision, Chromium stopped four sources with 690 ms still queued after 110 ms of playback. Gemini replied to the new question on the same connection. Speech-end to native audio measured 2,500 ms and 2,368 ms. Both runs exceeded the 700 ms target.

## Other connected tools

* **Appliance state.** A reset of the demo AC changed its persisted reset count from zero to one. A second session read operation `RST-fc3caa640ee5b951` from the same Firestore device document. The UI labels it `LIVE GCP FIRESTORE`. It represents a demo appliance, without physical SDM enrollment.
* **Drive and Docs.** Authenticated warranty lookup matched an anonymous text export of the AC policy. [AC warranty](https://docs.google.com/document/d/1yZm4AcjwSYcd5KfLtRaT1-l5u4UWLfHrI9OnpanOLGs/edit)
* **Slides.** The app updated the dedicated presentation from the live seven-day Firestore aggregate. All ten expected headings and metric strings matched its anonymous PowerPoint export. The 07:49 UTC snapshot showed 10 calls, 4 completions, 0% first-contact fix and 989 ms mean latency. These are counters for the demo workspace. [Operations deck](https://docs.google.com/presentation/d/10PG2xrWS4t_X1vxiJKlluKM8Fc5-2iAc4dMR7eF_tKo/edit)
* **Zendesk.** The owner selected Firestore ticketing. Zendesk is displayed as unavailable. Private Calendar, Gmail and Firestore links require provider access. The public ledger, documents and slides expose sanitized evidence.

## Voice and escalation changes

The previous bridge could release an operational claim before a provider result. The revised bridge reserves the action, executes it, persists its result, emits tool controls and replies to Gemini with the matching function ID and name. The bridge releases approved native speech, or uses local speech synthesis for the exact trusted words. A failed or uncertain step remains visible. Retries use durable reservations, and cancellation suppresses stale feedback without resubmitting a write.

Escalation previously terminated the frontend audio connection and event stream. Firestore now pushes a first-class escalation while the voice bridge stays in standby. The frontend clears queued output on barge-in, sends heartbeats, signals transport failures, and handles explicit takeover. Browser takeover supports a supervisor's typed replies. Telephone transfer requires a separately configured Twilio line.

The browser capture worklet integrates samples into 20 ms, 16 kHz PCM16 frames and bounds the sample amplitude. Output plays at 24 kHz. The voice panel sends a heartbeat every 12 seconds and shows a reconnect message if the server stops responding. A regression test covers cancellation before a tool starts. Another verifies that interruption after dispatch preserves the provider result and suppresses stale speech. A partially completed booking reports which steps succeeded.

## Serving release

Revision `vylkor-desk-00007-kd6` received 100% of Cloud Run traffic. The deployment uses the production-mode OAuth client and a new owner grant pinned to Secret Manager. A direct check of the immutable registry image matched all 32 application, connector, catalog and compiled frontend files against the release workspace. The image contained zero unexpected application files. The first three voice trials ran on revision 00003, the paired waiting-banner test ran on 00005, and the barge-in verification ran again on 00007.

On the serving revision, a signed-out judge session read the AC warranty and regenerated the deck with **16 calls, 6 completions and 1,338 ms mean voice latency**. An anonymous export matched all ten expected slide strings. Nine live connectors returned verified status.

The final Python suite passed 99 tests. Strict mypy checked 22 source files. The frontend passed TypeScript, the Vite production build and ESLint. The WebSocket regression suite covers failed or mismatched receipts, cancellations, standby speech and takeover. Browser and Gmail checks used synthetic requests. A packaged Golden demo regression surfaced when macOS resource-fork metadata was parsed as an additional policy document. The bundled loader now selects its declared catalog, and the full release build packages allowlisted sources. The final public smoke test completed all eight Golden demo actions, exported the sandbox slides, accepted supervisor takeover, kept a ₹4,500 refund active and escalated ₹5,500. The public WebSocket rejected an invalid session.

## Cloud cost and credentials

Cloud Run uses request-based CPU, zero minimum instances at service and revision level, maximum two, 1 vCPU, 512 MiB, concurrency 40, and a 300-second timeout. An inventory across the project found one Cloud Run service and one Firestore Standard database. It found zero Compute Engine VMs, GKE clusters, Cloud SQL instances, provisioned Vertex model endpoints and vector-index endpoints. Regional BigQuery capacity commitments and reservations were both zero. Temporary build buckets were removed. Model calls, active requests, storage and builds remain billable. [Resource inventory](production-resources.json)

Five dedicated Secret Manager secrets supply the runtime with an operator capability, fixed email destination and the three OAuth credentials. Secret access is granted to the Cloud Run service account per secret. Vertex uses its service identity. The original Testing refresh-token version was disabled after switching the service to the Production grant. Google has not independently verified the OAuth client. Judges use the public Cloud Run entry without authorizing their own Google accounts.

Gitleaks scanned the staged release and all Git history with zero findings. An additional scan compared the enabled operator and OAuth credential values against the staged and historical Git blobs. It found zero exact matches and zero credential files. The repository includes a placeholder `.env.example`.

## Reproducing verification

The commands below run against real configured services. A books a visit and sends a confirmation. B alerts the configured supervisor and accepts the new case. A tests tomorrow at 10 AM IST and can succeed only when that slot is free. The public UI accepts other explicit appointment times. Each verifier writes local WAVs and a private detailed report under `.local/voice-verification/`.

```sh
.venv/bin/python infra/verify_production_voice.py https://vylkor-desk-491565698054.us-central1.run.app A
.venv/bin/python infra/verify_production_voice.py https://vylkor-desk-491565698054.us-central1.run.app B
.venv/bin/python infra/verify_production_voice.py https://vylkor-desk-491565698054.us-central1.run.app C
```

[Machine-readable results](live-verification.json) · [Cloud inventory](production-resources.json)
