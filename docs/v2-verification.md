# Vylkor Desk V2 release verification

**12 December 2026 · Build with Google Gemini PS 03 · Team Genz Innovators**

The customer portal and Gemini Live use Mumbai. The Google Telephony Platform channel remains in the US multi-region and calls the authenticated Mumbai MCP endpoint. The public hotline is **+1 (218) 270-9087**. [Customer portal](https://vylkor-desk-491565698054.asia-south1.run.app) · [Device node](https://vylkor-desk-491565698054.asia-south1.run.app/device-node)

## Voice and telephony

| Check | Observation |
| --- | --- |
| Vertex availability | A real session with the project's `gemini-3.8-live` model produced audio from `asia-south1`. The separately probed 2.5 native-audio model was unavailable there. |
| Direct model latency | On one client-network comparison, Mumbai setup took 871 ms and the first audio arrived 487 ms after sending the turn. Iowa took 2,252 ms and 809 ms respectively. These timings exclude browser microphone capture, the Cloud Run relay and playback. |
| Cloud startup | CPU startup boost is enabled. Browser-only traffic no longer constructs the FastMCP session manager or imports the Gemini Live client at startup. Cloud Run’s HTTP startup probe uses `/healthz`. Use `/api/health` for external checks. Early Mumbai cold-instance readiness took several seconds and exceeded the 1.2-second target. |
| Google phone channel | Google read back native GTP deployment `04086a37-27ab-4e38-a756-be1c35c43f2a`, published version `vylkor-73b8f0cec7`, and the active public number. The platform discovered 12 MCP tools. The toolset deadline is 45 seconds. |
| First interaction and menu | The live pinned channel returned non-silent welcome audio on the first provider invocation. Tests exercised each of the seven options by DTMF, natural-language text and synthesized spoken audio. One spoken specialist request saved the case but missed the native transfer on the first run. After moving dispatch work off the response path, a fresh spoken request produced the expected escalated end-session and matched the private destination. Both target numbers were compared privately. |
| Provider concurrency | Two new Google CES sessions returned HTTP 429 during parallel testing. Both succeeded on a serialized retry. A successful Google `runSession` checks the channel, routing and audio. It cannot establish when a mobile handset rings or whether a human answers. |
| Language switching | One deployed CX conversation switched from English to Hindi, Tamil and Telugu. All three provider transcripts used the requested script and contained no English sentence. Spoken appliance terms can be loanwords. |
| Indian telephone access | On the project's GTP setup form, the Standard PSTN option exposed no country or Indian number selection. Google documents Standard PSTN for the US multi-region and separate SIP virtual identifiers. A public Indian number was not issued. The portal shows the US hotline, Indian browser calling, private transfer availability and SIP readiness. [Google GTP provisioning](https://docs.cloud.google.com/gemini-enterprise-cx/cx-agent-studio/deploy/google-telephony-platform) |
| Subscriber identity | Tests matched canonical US and Indian formats, national Indian numbers and international dialing prefixes. A portal verification code protects private history. Ambiguous duplicate profiles stay unpaired. |

## Customer and staff workflows

| Check | Observation |
| --- | --- |
| Google sign-in | The existing customer OAuth client accepted the Mumbai JavaScript origin. The Medam owner signed in on the first flow with identity-only scopes. The existing popup client has no redirect endpoint to migrate. |
| Field and callback access | Mumbai returned 401 for unauthenticated private operations. Local browser tests exercised all role views, menu frames, ring and reschedule, technician progress, wrong and correct OTPs, invoice states, logout and anonymous refresh. |
| Workspace and Zendesk | The hosted readback verified Zendesk agent/ticket access and the configured Google resources. Instrumented booking tests separately injected HTTP 401, 402 and 403. Each completed the Firestore booking, Calendar and Workspace steps, customer confirmation and technician dispatch with no fictitious Zendesk ID. |
| Owner QA cleanup | Exact owner-bound predicates identified one test profile address and the matching 6 December 2099 booking and ticket. Private recoverable backups were saved locally before cleanup. The initial production readback found zero matching records. |
| Automated coverage | The combined Python suite passed 284 tests. Strict mypy passed on 45 sources. Frontend lint, strict TypeScript and Vite production build passed. Three PCM worklet tests passed. The local Chromium walkthrough exercised the built SPA, including the mobile and desktop layouts. |

The production daily limit remains 24 shared admissions per UTC day. Web admission waits until Gemini setup and the browser audio handshake succeed. A resumed session uses its original admission. Customer and staff audio use a separate relay during a human conference. Signed Cloud Tasks schedule callback rings and reconcile deferred provider work. No external telephone carrier or SMS vendor was added.
