# Prototype verification · December 5, 2026

[Public console](https://vylkor-desk-491565698054.us-central1.run.app) · [Health endpoint](https://vylkor-desk-491565698054.us-central1.run.app/api/health) · [Source repository](https://github.com/shanmukamahith-oss/vylkor-desk)

## Deployed speech

The serving revision used Vertex AI with `gemini-3.8-live` and sandbox business connectors. Synthetic spoken input traversed the public browser WebSocket, Cloud Run and Google’s native audio model. Input was mono 16 kHz PCM16. The bridge received native 24 kHz PCM output. Server latency measures elapsed time from the last voiced input frame received to the first response audio frame processed. End-user playback also depends on the client and network.

| Deployed call | First audio | Result |
| --- | ---: | --- |
| Spoken greeting | 678 ms | Received 24,960 native audio bytes. Session completed with two transcript rows. |
| Spoken refrigerator warranty request | 1,293 ms | Gemini invoked the warranty tool. The sandbox returned the refrigerator policy. A spoken interruption reporting a burning smell cleared playback and escalated the call. |

The sub-700 ms target was reached on the greeting. The tool-assisted call exceeded it. These two observations do not establish a percentile or a latency guarantee. An earlier test with the 2.5 model returned native audio in 1,652 ms. The final configuration selects 3.8 Live. [Google model reference](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/gemini/3-8-live)

## Console and actions

* Cloud health returned Firestore storage, configured voice and sandbox connectors. The public landing page and WebSocket upgrade worked. A connection with an invalid capability was rejected.
* An actual Chromium browser completed the golden call with eight finalized receipts, one interruption, ticket `ZD-3332542` and a technician visit on December 6 at 10 AM IST. The weekly preview contained three slides and exported a 1,148-byte HTML document.
* The ₹6,500 refund and burning-smell demo raised two risk reasons before any tool action ran. Supervisor control persisted through a page refresh. A separate direct Firestore REST read independently confirmed the escalation, the two risk records, and zero actions.
* Independent refund checks kept ₹4,500 active and escalated ₹5,500. Two consecutive angry caller turns also triggered the tested policy. Partial updates to one turn did not double-count it.
* Browser tests exercised all three roles, receipt expansion, a deck download and session recovery. Eight widths from 320 to 1440 px passed the horizontal-overflow check. The deployed browser journeys reported zero page or console errors.
* Local browser tests with a synthetic microphone exercised 20 ms PCM frames, Web Audio playback, local barge-in cancellation, mute, noise filtering and cleanup. Optional sandbox narration uses an available on-device browser voice.

## Automated checks

| Check | Result |
| --- | --- |
| Python API, session state, tools, voice transport, guardrails, analytics | 66 passed |
| Strict mypy across backend and connector source | 17 source files passed |
| TypeScript production build, Vite, ESLint | Passed |
| Official MCP stdio initialization, discovery and invocation | Passed; 11 tools registered |
| Signed Twilio requests, G.711 conversion and supervisor briefing | Passed with controlled fixtures |
| Credentialed Workspace, Zendesk, Home bridge, BigQuery and Pub/Sub request contracts | Mock HTTP transport tests passed |

The deployed golden scenario produces synthetic ticket, calendar, ledger, mail, slide and device records. Actual customer email, calendar appointments, carrier calls and physical resets require the corresponding operator integrations. Language instructions cover Hinglish, Tanglish and additional Indic languages. Field accuracy across accents, dialects and noisy sites remains unmeasured. The ₹15/₹95 cost comparison is illustrative.

## GCP and credit controls

Project `project-c8f3baec-98c4-44c8-90d`, region `us-central1`, public service `vylkor-desk`, revision `vylkor-desk-00002-qkb`. The release used the GCP project and GitHub owner selected in Chrome. The previous CLI project received no deployment.

* Cloud Run had 100% of traffic on the current revision. Service and revision scaling limits were 0–2, request-based CPU billing was enabled, and the resource limits were 1 vCPU, 512 MiB, 40 concurrent requests and 300 seconds.
* The Native Standard Firestore database reported free-tier eligibility. Artifact Registry contained one image of 93,465,343 bytes and an enforced cleanup policy. Temporary build staging buckets were removed.
* A read-only regional inventory returned zero Vertex AI endpoints, vector indexes, index endpoints, BigQuery reservations and capacity commitments. The Compute Engine, GKE, Cloud SQL Admin and AlloyDB APIs were disabled. A direct VM-list request returned SERVICE_DISABLED, so an independent count of VMs was unavailable. No such resources were provisioned by this deployment.
* Initial deployment attempts encountered API propagation and automatic source restaging. The deployment was adjusted to submit the exact restricted GCS object. Its generated temporary source files were removed. Cloud Build recorded one successful build, `75957713-9102-4544-819c-29251599bcf8`.
* Stored data, images, active requests and model calls remain usage-metered. No dollar amount or remaining promotional balance was inferred. [Resource inventory](resources.json)

## Public source verification

GitHub confirmed public visibility under `shanmukamahith-oss/vylkor-desk`. A fresh HTTPS clone reproduced the release commit and tree. An independent anonymous GitHub Trees API read matched all 62 tracked paths, file modes and blob hashes. All 66 Python tests passed from that checkout. Gitleaks 8.30.1 reported zero findings in both the staged release and its Git history. Separate checks verified exclusion of the actual operator key, local environment and credential files.

## Reproduce

Run the README’s local test commands and `infra/smoke.py` against the chosen URL. A private native-voice check uses `.venv/bin/python infra/verify_voice.py https://vylkor-desk-491565698054.us-central1.run.app` on the operator machine. It sends one short spoken greeting. Keep the operator key, OAuth credentials and session capabilities outside source control.
