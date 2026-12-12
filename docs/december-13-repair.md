# December 13 incident repair

## Recorded incidents

The audit covered December 12, 2026, 23:30–23:59 IST (18:00–18:29 UTC). It used the production Firestore records, Mumbai Cloud Run request and application logs, Google Telephony Platform call metadata, and the regional Dialogflow conversation messages.

| Incident | Observed behavior and cause |
| --- | --- |
| Refrigerator callback | The user answered an earlier callback at 23:45. That original appointment already had its own Calendar/Gmail receipts. During the call, the user requested another callback in two minutes, affirmed, gave 11:52, and asked to proceed. The transcript contains five identical holding lines, four scheduling questions and one generic failure. None of the proposed follow-up times created a new callback. |
| Misleading tool results | The first scheduling invocation logged an error without an exception class. The following four logged success and lacked provider proof. The old flow treated a proposal hash as an external ID. It required a narrow affirmative and the previous agent text to match a programmed question. Its own holding message could invalidate that check. The live model also saw connection time as its time reference. |
| Browser transport and latency | The refrigerator test used one WebSocket with HTTP 101 for 301.00 s. There was no reconnect during the repetition. A separate measured Hindi turn took 1.380 s to the first provider PCM and 4.402 s from the last voiced microphone frame to rendered output. The old relay held PCM pending whole-turn transcript checks. The browser could also mute playback on local RMS alone, and the old activity detector used high sensitivities. |
| Startup | The earlier rollout's full HTTP readiness probe took 4.781 s. The application became ready at 4.490 s. Import profiling found Google Auth's requests transport and crypto stack still loaded on application startup. The recorded rollout intervals include platform startup and probe timing. |
| Real hotline transfer | A real incoming call connected at 23:38:25 and ended at 23:43:18 IST. Its 24-message regional record captured requests to loop in a supervisor, add one to a conference and call a live specialist. At 23:41:52 the caller requested the live technical specialist. The agent announced a handoff. The queue case existed, but there was no prepared destination, native transfer receipt or outbound call disposition. The narrow phrase matcher missed these requests. This call provides no evidence of an Indian carrier rejecting an attempted leg. |
| Staff controls | All five recorded staff conference WebSocket attempts returned HTTP 403. The old staff reply path wrote to a session transcript and field progress wrote to a booking. Neither furnished the requested per-update customer email and ticket history. |
| MCP connections | Nineteen optional standalone GET streams to the stateless MCP server consumed the full 300-second request timeout. Nineteen Cloud Run truncation warnings correlated to those streams. The telephone tool exchanges used POST. |

Google's standard phone channel is inbound. Its native transfer ends the active virtual-agent session. The provider call record can establish receipt of a transfer instruction where one exists. A physical destination ringing or answering requires separate downstream evidence. [Google Telephony Platform](https://docs.cloud.google.com/gemini-enterprise-cx/cx-agent-studio/deploy/google-telephony-platform)

## Changes to the recorded paths

- Browser microphone frames go straight to Gemini Live. Model PCM is streamed to the browser as it arrives. Transcript storage and customer paperwork run outside the audio relay. Only a native Gemini interruption clears queued playback during a call. The browser requests echo cancellation, noise suppression and automatic gain control. The Live configuration selects Kore, low start and end sensitivity, 250 ms of prefix audio, and 800 ms of silence. Reconnects use the same configuration and the provider's resumption handle when available.
- Browser and telephone workflows use a shared persona, menu numbering and service operations. Callbacks use the recorded customer turn time and the verified profile. A correction updates the same callback. A Calendar receipt, scheduled ring task and confirmation delivery state are tracked individually. Gmail delivery can still be pending when the agent confirms the appointment.
- Supervisors and technicians can email a customer from the case or assigned visit. The server checks ticket ownership, preserves the exact message, and records the update in customer history. The verified customer receives the email and both configured support addresses receive a copy. Repeating a staff submission with the same request ID reuses its delivery record.
- The staff browser audio component, conference WebSocket handler, audio-room provisioning and prerecorded clips were removed. The service still offers the customer Gemini browser call and the telephone channel’s native blind transfer.
- Cloud Run defers credential and geocoding imports and uses first-generation execution with startup CPU boost. The public US portal continues to redirect to Mumbai. The stateless telephone MCP endpoint handles POST tool exchanges and immediately declines standalone GET event streams.

## First repair deployment and repeatable checks

The initial repair release was `2a53ecf`. Cloud Build produced image `sha256:3e2c9df7ca49e3b8bf784f861825a9cf84e7e02558bdda810a8193f0265cf548`. Mumbai revision `vylkor-desk-00008-gfw` and US revision `vylkor-desk-00026-6n6` each served 100% of regional traffic. Service and revision limits were 0–2. CPU boost, request billing, Mumbai Vertex and the shared 24-start daily cap were verified. Six legacy URLs redirected to the matching Mumbai path and query. The hosted JavaScript and audio worklet matched the local production build byte for byte. The existing public telephone deployment was updated to `vylkor-57878c911b`.

The initial repair passed 272 Python tests. Strict mypy passed for 45 source files. ESLint, TypeScript, the production build and all four AudioWorklet tests passed. The Chromium portal test exercised all seven menu choices, staff email replies, customer history, role restrictions, visit workflow, and ready-email callback entry across desktop and mobile layouts. It used a loopback fixture.

| Startup measurement | Earlier release | December 13 repair |
| --- | ---: | ---: |
| Matched fresh local process to successful HTTP health, median of six runs | 581 ms | 497 ms |
| Mumbai deployment instance start to application ready | 4.490 s | 3.765 s |
| Mumbai deployment instance start to successful HTTP probe | 4.781 s | 4.723 s |

The cloud figures are individual rollout starts. In this repair rollout, the first successful HTTP probe landed about 0.96 s after application startup. The measured full cold start exceeded the requested 1.5 s.

## Telephone transfer

The published Google version matches the source instructions, both callbacks and twelve Mumbai MCP tool contracts. On the native Google validation channel, the original request to add a third person produced a spoken explanation and left the call open. On the next turn, the caller’s original request to call a live technical specialist produced an HTTP 200 terminal handoff. A separate keypad 6 test produced the supervisor handoff. Another single native session switched through Hindi, Tamil and Telugu. Each spoken troubleshooting response used the requested script in its provider transcript. A final keypad 5 input on the same session produced the specialist handoff. Both provider payloads carried the configured private E.164 destination, the native end-session signal, and escalation status. Independent Firestore readback confirmed the case, document, ledger, Zendesk write and Gmail alert for each.

At 00:31:47 IST, the Mac Phone app attempted an actual call to the public hotline. At 00:32:18 the Apple calling service recorded “Transport did not become available when dialing call” with an Apple IDS session error, code 4. Google recorded no incoming call for this attempt. Carrier acceptance, ringing and pickup in India remain unverified. The original incoming call contained no attempted transfer or Google rejection code. Google's Standard GTP guide requires E.164 and describes ending the virtual-agent leg without documenting a destination-country guarantee. CX Agent Studio cannot reconnect an ended session. Scheduled callbacks use the portal and ready email. Cellular outbound dialing would require another connected telephony service. [Google GTP configuration](https://docs.cloud.google.com/gemini-enterprise-cx/cx-agent-studio/deploy/google-telephony-platform) · [Google handoff behavior](https://docs.cloud.google.com/gemini-enterprise-cx/agent-assist/handoff-cxas)

The retired browser media path also lost its runtime permissions. The release revoked the dedicated publisher/subscriber bindings on its 24 audio topics and 48 subscriptions.

## Staff email and customer history

The repaired production supervisor and technician views had no join control. The signed-in staff test sent a supervisor message, a technician message and an “En Route” status update on one isolated ticket. The three underlying Firestore entries had different Gmail message IDs. The test ticket and visit were archived after verification; the delivery records were preserved. Each message was opened in the customer's Gmail inbox. Expanded headers showed the verified ticket owner's address in To and both required addresses in Cc. All three bodies contained the exact recorded message, ticket ID and status. The signed-in customer’s history showed all three messages as emailed. This test used zero voice admissions.

## Issues caught in the first live retest

On the first repaired release, a real Mac speaker fed a normally paced refrigerator complaint to the GVSS Chrome session’s physical microphone. Both clauses survived a 550 ms pause. Continuous workshop noise alone caused zero interruptions during the opening. Speaking over the reply produced a Gemini interruption and a measured 203 ms from speech onset to rendered silence. Opening first PCM took 398 ms after the opening request. Setting up the Gemini connection took 4.432 s from web socket creation. A Hindi turn took 1.483 s from the end of the actual microphone sample to rendered speech, compared with the earlier 4.402 s sample. The per-turn client metric from recognition to first PCM excludes much of that time.

The first spoken two-minute request was recorded at 00:30:48 IST and booked for 00:32:48 IST. Calendar, the scheduled ring task and Gmail accepted it. The production Firestore database is in us-central1, while the application is in Mumbai. Serial cross-region reads and commits around Calendar and Cloud Tasks made the callback tool take 16.652 s; first response audio arrived in 17.024 s after the final transcript. The clock correction exposed two separate issues. Speech recognition initially heard 11:00. A clearer repetition transcribed both “11:52 at night” and “11:52 PM tonight”, but the first parser matched the earlier unqualified time and saved 11:52 AM. The model announced PM. The original signed-in customer's appointment and provider receipts were checked independently to identify this discrepancy.

The next source release prioritizes explicit AM/PM in repeated clock expressions and supplies the saved weekday, date, time and IST day label to Gemini. The callback service submits independent, named provider operations concurrently and saves their receipts together. Firestore returns the winning committed transaction result without a redundant read. A generation check in the Gmail send claim prevents a stale worker from sending an earlier time after a correction. An unacknowledged Gmail submission stays recorded for reconciliation. The regression suite exercises a correction while email is being sent, stale workers, partial provider failure, and resuming the same request without a duplicate send.

## Final source checks

The final runtime source is `0e91f41`. Its full suite passed 280 Python tests. Strict mypy passed all 45 source files. US revision `vylkor-desk-00027-qr7` also served the final image at 100%. Both regional services retained the 0–2 limits and verified configuration. The frontend bundle and AudioWorklet are identical to the ones exercised in the first hosted repair. The release scans checked staged files and reachable Git history with Gitleaks, and separately checked for the project's known secret values and private forwarding numbers.

Mumbai revision `vylkor-desk-00009-zj7` served the final image `sha256:51943a8a1de7acdffaf3a70089454592c889e264b6fa4510d80193239b78b79b` at 100% traffic. Measured from Cloud Run's instance start timestamp, the application was ready at 3.260 s and the HTTP probe passed at 3.696 s. Compared with the incident baseline, the probe passed 1.085 s sooner. The full cold start still exceeded 1.5 s.

## Final hosted refrigerator test

At 00:41:58 IST the signed-in customer spoke a request for a callback in two minutes. The agent booked 00:43:58 on the first request. The same customer then spoke “11:52 at night. 11:52 p.m. tonight.” The same callback ID advanced to generation 2, with its new private Calendar event at **23:52 IST, December 13**. The replaced Calendar event was cancelled. Each generation has an independently journaled Calendar event, scheduled ring task and Gmail acknowledgement. Gemini confirmed 11:52 PM IST today. The transcript contained zero instances of the original holding phrase or repeated scheduling question.

| Live measurement | First repair | Final release |
| --- | ---: | ---: |
| First callback request, service execution | 16.652 s | 6.849 s |
| Clock correction, service execution | 26.161 s | 8.244 s |
| Two-minute request, last voiced sample to first rendered reply | — | 8.671 s |
| Clock correction, last voiced sample to first rendered reply | — | 10.273 s |

The write timings include confirmed external work. Each end-to-end timing also includes speech endpointing, model processing and audio playout. Both write turns exceeded the 1 s response target.

After proof collection, only the two appointments created by this repair test were archived. Both Calendar events were verified cancelled, all twelve known task IDs across their six generations returned 404, and all six Gmail acknowledgement receipts remained intact. The four staff test records were separately archived. The customer's original failed December 12 refrigerator test and other customers' records were preserved.

The final Hindi turn took **1.359 s** from the last voiced microphone sample to the first rendered reply (baseline 4.402 s). A deliberate transport drop closed only the active browser voice socket. The same signed-in browser reconnected in 4.583 s with the original session ID and call deadline, a Google resumption handle, the Kore voice and the existing Hindi language preference. It then answered a fresh Hindi question about the same refrigerator. Both sides of the reconnect used native Gemini audio; no browser speech engine or recorded voice participated.

At 00:44 IST on December 13, the Firestore admissions counter read **4 used and 20 available out of 24**. Five individually verified automated starts and the customer-authorized failed 23:45 refrigerator start were credited once. Re-running reconciliation applied zero additional credits. The existing daily allowance resets at 00:00 UTC (05:30 IST).

On the final physical-microphone test, the browser measured −46 dBFS of background noise. Both refrigerator clauses separated by 550 ms were recognized as one utterance. Across ten native audio responses and 406 PCM packets there was one server interruption, during deliberate speech over an active reply, and zero during noise alone. The interruption arrived 257 ms after microphone onset; the browser reported rendered silence 21 ms later (278 ms total). The Hindi reply after reconnection took 1.272 s. On the initial connection, socket creation to Gemini setup took 3.375 s, socket creation to the first rendered greeting took 5.047 s, and the ready signal to rendered greeting took 0.477 s. These figures describe this controlled acoustic trial.

Both final booking emails were opened in the non-owner customer's signed-in Gmail inbox. They showed 12:43 AM and 11:52 PM respectively, the customer's actual address in To, the two required Cc addresses, and calendar attachments.
