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

At 14:12 the caller declined contact from a senior technician. The native manual-escalation path accepted a model request without requiring affirmative evidence from the caller. The resulting manual case had no safety or refund flags. The native tool result and a separate priority announcement could each trigger a spoken response. Cloud Run also recorded a later escalation-tool `ValueError` and two background `ValueError` events without exception messages or stack traces.

Customer contact details, raw conversation, authentication material, and private provider responses remain in their authorized systems.

## Booking and conversations after the repair

A signed-in caller can ask which visit times are available. The desk checks the dispatch calendar and the Firestore reservation ledger, then holds up to five available one-hour visits for that conversation for ten minutes. Choosing one releases the other holds. The desk checks availability again at booking. A competing reservation, an external calendar edit, or a provider outage must result in an accurate explanation. A confirmed appointment requires a durable booking and its Calendar event. Customer email has its own delivery result. Optional Workspace paperwork and Zendesk synchronization have separate outcomes.

A symptom report now opens a troubleshooting conversation. The complaint tool checks the customer's recorded words for consent, and the manual escalation tool checks them for an affirmative handoff request. Safety hazards and refunds above the configured threshold retain automatic escalation. A declined supervisor contact can be followed by a visit request in the same utterance.

Gemini Live uses Kore with low start and end sensitivity and 1,300 ms of end silence. The bridge recognizes an unfinished clause and allows one audible response per caller turn. For Telugu, Hindi, Tamil and Kannada, the bridge checks the native output transcript before releasing the corresponding audio. If the response contains another script or a known internal status phrase, it requests a corrected response. This check adds some latency to those replies.
