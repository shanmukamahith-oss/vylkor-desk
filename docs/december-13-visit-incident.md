# December 13 web visit incident

The Mumbai voice service returned five errors while a signed-in customer tried to arrange a technician visit on December 13, 2026. The Firestore session had no visit offer, dispatch action, or confirmed appointment. The incident was inspected in Cloud Run and Firestore before the repair.

| Time in India | Cloud Run tool | Recorded exception |
| --- | --- | --- |
| 14:10:41.004 | `book_service_visit` | `DeskError` 422 |
| 14:11:06.094 | `book_service_visit` | `DeskError` 422 |
| 14:11:22.660 | `book_service_visit` | `DeskError` 422 |
| 14:12:00.463 | `book_service_visit` | `DeskError` 422 |
| 14:12:46.252 | `book_service_visit` | `DeskError` 422 |

The original log retained the tool name, exception class and status. It omitted the raw arguments and exception text. Replaying all five recorded caller-turn prefixes against the incident code raised the same message, `A technician visit needs a request from the customer.` The consent check missed a caller accepting a visit suggested by the agent, including times spoken in Telugu. All five attempts stopped before a Calendar or Zendesk booking operation.

At 14:08 the model issued two complaint calls after the customer described two appliances. Both returned success against the same durable ticket. The agent spoke as though it had opened two. At 14:09 it answered an unfinished question. Voice detection used 800 ms of end silence. After the customer switched languages, the stored preference remained English. The Telugu transcript included both Malayalam and Gujarati characters.

At 14:12 the caller declined contact from a senior technician. The native manual-escalation path accepted a model request without requiring affirmative evidence from the caller. The resulting manual case had no safety or refund flags. The native tool result and a separate priority announcement could each trigger a spoken response. The call-ID digest matched the escalation arguments `MANUAL_REQUEST` and `callback=true`. Cloud Run also recorded a later escalation-tool `ValueError` and two background `ValueError` events without exception messages or stack traces. The case had already committed. All seven downstream routing receipts eventually succeeded and the action settled at 14:14:02 IST. A replay using those receipts did not reproduce the exception. Its precise source line cannot be recovered from the historical records.

Customer contact details, raw conversation, authentication material, and private provider responses remain in their authorized systems.

## Booking and conversations after the repair

A signed-in caller can ask which visit times are available. The desk checks the dispatch calendar and the Firestore reservation ledger, then holds up to five available one-hour visits for that conversation for ten minutes. Choosing one releases the other holds. The desk checks availability again at booking. A competing reservation, an external calendar edit, or a provider outage must result in an accurate explanation. A confirmed appointment requires a durable booking and its Calendar event. Customer email has its own delivery result. Optional Workspace paperwork and Zendesk synchronization have separate outcomes.

A symptom report now opens a troubleshooting conversation. The complaint tool checks the customer's recorded words for consent, and the manual escalation tool checks them for an affirmative handoff request. Safety hazards and refunds above the configured threshold retain automatic escalation. A declined supervisor contact can be followed by a visit request in the same utterance.

Gemini Live uses Kore with low start and end sensitivity and 1,300 ms of end silence. The bridge recognizes an unfinished clause and allows one audible response per caller turn. For Telugu, Hindi, Tamil and Kannada, the bridge checks the native output transcript before releasing the corresponding audio. If the response contains another script or a known internal status phrase, it requests a corrected response. This check adds some latency to those replies.

## Hosted replay

On the first repaired Mumbai revision, a signed-in non-owner reported the fan and AC symptoms through the web microphone path. The agent asked which appliance to start with. Firestore showed zero tickets, bookings or escalations. A two-clause audio fixture included a measured 950 ms pause. Browser playback began after the final clause, with zero audio starts or renders in the gap. The five replies after the customer switched languages used Telugu. The only Latin text belonged to the booking reference. All eight audio generations used native Kore, with zero overlapping starts.

Google Calendar and the reservation ledger both showed an existing December 14 appointment at 10:00 AM IST belonging to a different customer. The availability tool excluded it and the agent explained the conflict in Telugu. It offered 5:00 PM. The combined request for a 5:00 PM booking and no senior phone call exposed a second consent bug. The live error included a source line and the reason code `caller_consent_required`. The first revision applied a Telugu negative from the earlier phone sentence to the later affirmative visit request. Its next affirmative turn successfully booked the visit. Calendar, Zendesk and the recipient's Gmail inbox independently confirmed delivery. The replacement booking parser treats the two clauses separately and retains explicit or conditional refusals of the visit itself.

The automated 5:00 PM reservation was then cancelled and independently checked before reusing that slot. The customer's original 10:00 AM reservation remained confirmed. Replaying identical Telugu audio on the next revision created the 5:00 PM visit on the first native booking invocation. The private and public Calendar events, Zendesk #109 and the actual customer's Gmail message all matched. The initial spoken receipt failed its script checks twice. The final voice change supplies a short local-language readback derived from the verified visit, keeps provider IDs in the interface and lets the same native Kore voice speak the time. A customer can also ask to hear the confirmed appointment again.

### Verified appointments

| Time in India | Hosted verification | Booking reference | Zendesk |
| --- | --- | --- | --- |
| December 14 at 10:00 AM | Occupied. Excluded from availability and reported to the caller. The existing appointment was independently rechecked. | Existing customer record protected | — |
| December 14 at 5:00 PM | First explicit request created the appointment. After the voice repair, the original signed-in session resumed and played a 7.56-second Telugu confirmation without another booking. | `VD-009E3E3C19B2` | #109 |
| December 15 at 10:00 AM | First explicit request and first native booking invocation succeeded on the final release. The browser played and drained an 8.24-second Telugu confirmation of the time and email delivery. | `VD-05D2EF3FE899` | #110 |

The final Mumbai revision is `vylkor-desk-00017-lhq`, built from `2330c53`. It served 100% of traffic with zero minimum instances, a maximum of two and startup CPU boost enabled. The existing US address redirected to Mumbai on all six checked routes. Google Telephony Platform version `vylkor-01c5dacb00` was bound to the existing hotline with all 12 MCP tools, including availability. This verification checked the deployed hotline configuration through Google's API.

The frozen runtime passed 363 Python tests, strict mypy across 50 source files, all nine browser audio-worklet tests, strict TypeScript, frontend lint and the production build. The loopback browser suite passed all 16 coverage groups. Repository and history scans found no secret matches.

For both final appointments the customer's inbox showed the matching ticket and visit time. The signed-in mailbox was the recipient, and both the service owner and Zendesk support were copied. Independent Zendesk reads confirmed the same requester for #109 and #110. Each booking had one successful parent booking action, one Firestore ticket, and matching private and public Calendar events. The tested Telugu turns contained zero leaked Indic scripts or robotic status phrases, and the browser recorded zero overlapping audio starts. On the repeated 950 ms pause test, the first audible reply began 1.70 seconds after the caller's final clause.

The customer could read their own tickets. Admin settings and the supervisor inbox returned HTTP 403. After logout all three endpoints returned HTTP 401 and the portal displayed Google sign-in. At 15:38 IST, the Firestore allowance showed 21 of 24 starts remaining. Exactly three individually verified automated admissions had received a credit. Resuming the 5:00 PM call reused its existing admission.
