# Vylkor Desk hotline verification

December 13, 2026 · India Standard Time

This review follows the public US hotline +1 (218) 270-9087 through Google Telephony Platform to its telephone MCP service in Mumbai. The archive review preceded changes to source code, settings or deployments. The rows below identify which results were observed on Google, in the recipient mailbox, on the customer portal, or only under regression testing.

## Release

The active Google number points to **Vylkor Desk Phone** and immutable version `vylkor-afd07025ca`. The root instruction went from 4,754 to 1,860 characters. The app now uses Asia/Kolkata, with 13 phone tools and a language-specific Kore voice. The US conversation profile, number binding, authenticated Mumbai destination, callbacks, tools, voices, keypad, barge-in and configuration matched all 18 API checks. Mumbai serves **vylkor-desk-00021-6wt** at 100% traffic. Image `sha256:1fafd2c26843dc7601c23b978b193abcf85f14ae7be05cad1487164ac4e4509d` came from the runtime source at `ab5d5ded3d14d0f3d68be5115d3700957932058c`. The US Cloud Run revision remains `vylkor-desk-00032-w5l` and redirects the six checked portal routes to Mumbai.

## Findings from the previous hotline

 The authorized project returned 86 completed Dialogflow conversation records on the bound telephone profile and 375 message records. Twenty-eight records had telephony connection metadata. Only 22 conversations returned message records. The remaining 64 returned zero messages. Six of those still had telephony metadata. CES returned no detailed conversations and its conversation logging was disabled. Firestore contained 42 telephone sessions, including 24 associated with an automated QA credit, and 25 escalation records. Mumbai Cloud Run retained 700 telephone MCP HTTP requests across 14 revisions. These datasets have different retention and coverage and cannot be joined one-to-one. Raw transcripts and customer identifiers are deliberately excluded from this report.

 A stored caller line fell in exactly one Mumbai tool POST for 63 distinct requests. Median elapsed request time was 3.792 s, p95 23.202 s and maximum 30.486 s. Nineteen additional method assignments were possible from exclusive native test windows and exact RPC cardinality, including 16 recorded-turn RPCs (median 3.641 s), two account lookups (1.422 and 2.437 s) and one create-ticket call (1.111 s). Some of those samples overlap the Firestore correlation. The slowest POST overall was a 36.372 s booking. Its 29.94 s booking journal shows Calendar returned at 09:22:14.33 UTC on December 13, the Doc at :24.84, Zendesk at :29.79 and customer Gmail at :33.39. A subsequent 4.585 s POST returned the same 13,994-byte response size. Only one Calendar booking appears in the ledger. The size match alone does not identify the second method. Four historical booking journals ranged from 8.01–29.94 s, median 9.35 s. Three unique tracking POSTs took 4.166–4.626 s versus 0.08–1.67 s for the nine internal tracking journals. Escalation journal durations span multi-turn reconciliation and must not be used as PSTN reply times.

 The original before-model hook requested a remote journal write for virtually every caller utterance. A normal turn then read the session, wrote the prior reply and language separately, computed UI metrics and awaited another activity transaction. Urgent routing waited for independent document/ledger work, Zendesk and email dependency stages before answering. Core booking waited for optional exports before Gmail. Closing could synchronously dispatch an entire final case. Some callback outputs exposed the full operation payload. Registered ANI matching queried one exact canonical string, omitted previously formatted records and offered no verified guest checkout. The old priority and closing emails had a summary but no calendar attachment in the absence of a booked visit. Earlier booking work could be recorded as complete before optional work was separately recoverable if the core-first path was enabled without a phone-specific finalization guard.

 The carrier transcripts include one agent reply mixing Devanagari and Telugu and five mixing Devanagari with Latin. The separate Firestore archive contains four agent turns with both Telugu and Devanagari, and two with Telugu and Tamil. Mixed scripts are observations, and cross-surface counts can overlap. Historic carrier text contains transfer references, repetition prompts and technical labels. The archive records three unsuccessful device operations and two unsuccessful visit preparations. The archive does not identify the cause of each unsuccessful operation. Four phone sessions lacked the terminal Firestore marker. A missing marker does not establish a dropped carrier call. The four successful historical visit bookings do not establish universal first-attempt booking success.

 STT end-of-speech, model latency, transcontinental transit, TTS onset and far-end audio playback were not individually timestamped. Historical phone model-first-byte, interruption and latency counters are empty/zero. Carrier message create/send times are ingestion timestamps. The 68 historic roughly 301-second GETs are passive SSE connection lifetimes, not 301-second caller waits. There is no conclusive retained handset evidence for first-dial reliability, a clipped greeting, natural pause/barge-in cutoff, a transfer actually dropping the call, unintended DTMF recognition, or a particular Gujarati/Malayalam glyph appearing inside Telugu. Provider replay, real backend effects and a physical handset call must be reported distinctly.

The 350 historical POSTs that returned HTTP 200 had a median of 8.7 ms and p95 of 9.058 s including protocol setup and catalog reads. The 139 candidate business POSTs had median 3.397 s and p95 21.490 s. Endpoint timing combines server work and remote I/O. Google logged 84 carrier connection events during the audit window. It accepted 28 and rejected 56 for quota exhaustion. Of the 56, 55 named Gemini 3.8 Flash and one cited the CES project/region/model token limit. Four additional in-call quota errors, three MCP initialization errors and a provider server error occurred. Rejected connects clustered on December 9–10. The project exposed 1,000 RunSession LLM tokens per minute per region/base model and 10 simultaneous bidirectional sessions. Per-client usage series did not identify a caller responsible for the bursts.

The old pinned agent used America/Los_Angeles for an Indian scheduling workflow. Once the agent had selected a language, it could miss a later switch. The Marathi menu was missing. One old native provider replay returned zero audio before turn completion on goodbye. Its capture ended at the first completion marker, so it cannot establish everything the handset played. Twelve of 25 historical escalations lacked a recorded customer-email success, although all 25 had a staff-email and ledger success.

## Matched response measurements

These times run from the final input packet to the first non-silent Google output packet. Native text and keypad inputs isolate service time from speech recognition. Native speech runs are identified separately. An acknowledgement and a confirmed answer can have different timestamps. The sample size is one per reported operation and version. The old public agent was `vylkor-01c5dacb00`. The f2 measurements used `vylkor-f2b690a707`, the earlier four-slot preview used `vylkor-fd654f4551`, and the subsequent pairing and public keypad checks used `vylkor-7d111d2ee1`. The final public greeting and the three-slot result were measured on `vylkor-afd07025ca`. After 7d the managed change broadened filtering of Google playback annotations. The Mumbai booking integration stayed on the same reviewed image.

| Turn | Before (s) | After (s) | Evidence and timing boundary |
| --- | ---: | ---: | --- |
| Greeting | 2.834 | 2.779 | Old public agent and final public afd agent, ordinary anonymous native start after a quota cooldown. Both returned non-silent opening audio. On a separate 7d test the greeting arrived in 1.826 s. |
| Fan troubleshooting | 10.035 | 9.640 | Same typed symptom played through Google TTS on the old version and f2. This excludes the caller microphone and ASR endpoint. |
| Real openings after pairing | 21.929 | 19.831 | Old version and f2. Each caller first had to establish ownership before hearing inventory. |
| First unpaired slot response | 16.084 | 0.371 | The old first response requested identity. The final public afd agent acknowledged an anonymous availability query before reading actual openings. |
| Unpaired afternoon inventory | — | 8.659 | Final public afd, with no ANI or email. On December 16, 12:00, 13:00 and 16:00 remained open after the 14:00 booking. The result transcript arrived at 8.544 s. The older agent provided no inventory on the unpaired turn. |
| Booking, first audible response | 53.317 | 0.346 | The old call first heard the confirmed booking. On 7d the caller first heard an acknowledgement, followed by a confirmed result. |
| Booking confirmation | 53.317 | 32.427 | Matched old and repaired public GTP paths. The new customer declined escalation and accepted one offered visit once. This value is the first non-silent confirmation packet. The earlier f2 booking had taken 35.446 s. |
| Specialist urgency, first audio | 38.199 | 3.358 | The old first audio was the confirmed result. On public 7d a progress acknowledgement played before that result. On the earlier f2 test it started at 3.335 s. |
| Specialist urgency, confirmed result | 38.199 | 11.841 | Final Mumbai backend, public 7d. The later audio gave the urgent outcome. On f2 it had taken 10.743 s. Staff and customer Gmail receipts followed asynchronously. |
| Supervisor urgency, first audio | — | 3.352 | f2 native keypad 6. The confirmed response followed at 10.378 seconds. |
| Registered callback, first audio | — | 0.339 | Final Mumbai backend. Corrected one-generation callback, result audio at 11.341 s, turn completed at 12.850 s. The earlier run had produced two confirmation emails. |
| Availability after declining escalation | — | 9.515 | Public 7d paired caller. Acknowledgement at 0.336 s. The actual inventory began at 9.515 s. |
| Device diagnosis result | — | 23.016 | After a voluntary urgent handoff, the registered caller received matching live telemetry from their authorized browser node. |
| Soft reset result | — | 24.725 | Same browser node. Matching action acknowledgement and changed boot ID. |
| Registered goodbye | — | 9.187 | Public 7d on the repaired Mumbai backend. Audible farewell before the terminal event at 9.469 s. |

The f2 streaming diagnostic for the fan turn attributed 6.506 s to tool spans, 1.558 s to model spans and 1.936 s to TTS spans. The final afternoon preview attributed 7.923 s to tool spans and 1.594 s to TTS spans. These spans can overlap. They include part of the utterance after first audio. They cannot isolate network transit or the caller’s acoustic endpointer. On the final Mumbai revision, the 14:00 booking tool recorded 25.854 s of server work and the availability tool 3.411 s. Across 27 recorded turns the median Mumbai tool time was 2.868 s, with a range of 2.752–8.968 s. Two tracking tools took 4.607 s and 5.242 s. The earlier f2 booking tool recorded 24.658 s. Core provider writes and the US–Mumbai tool path still take seconds.

## Customer workflows

**Troubleshooting and identity.** An unpaired fan caller received safe basic help before a ticket was created. The registered non-owner caller paired with their own portal code. A separate unregistered caller received a real, single-use email challenge and completed verification on the phone. The dynamic guest identity and the registered account remained distinct. A callback that rings a portal requires a linked portal account.

**Booking.** The public 7d agent made one real 14:00 IST visit for December 16 after the registered caller declined an optional escalation and accepted an offered time once. An earlier paired test verified a separate 17:00 visit. Firestore ownership, the private and reference Calendar entries, the actual recipient inbox, the service document, the ledger and the deck were read independently. The recipient checked the sender, their own To address, both required CCs, service summary, ticket reference and invitation. A later question about preparing for the visit received advice without a second booking. The deck is shared. Its provider timestamp shows it was updated, without attributing an aggregate value to a specific call.

**Priority requests.** Keypad and spoken requests for options 5 and 6 reused the existing urgent case. Independent Zendesk reads found the technical-specialist queue and the supervisor queue at their respective routing times. Gmail accepted separate staff and customer mail for each destination. The customer received the acknowledgements with both CCs and attachments. The staff mailbox contained both distinct priority subjects and the matching service reference. Firestore, the staff queue and Sheets recorded urgency. The phone stayed connected for a later question.

**Language and release checks.** On the final public version Google recognized 16 kHz recordings of Hindi, Tamil and Telugu on one call and answered the fan question in each requested script using the corresponding Kore voice. A Telugu goodbye produced 243,840 non-silent audio bytes before the native end signal. A first candidate had returned a generic busy response because a managed callback raised a missing-variable error. That version was rolled back. A later candidate mixed morning openings into an afternoon request. The pre-booking validation found four real afternoon slots. After the customer booked 14:00, the final public agent correctly offered the three remaining openings to an anonymous caller with no caller ID.

**Resolution.** One verified guest confirmed the fan worked. Firestore recorded resolution, and the actual guest inbox received the final summary and calendar task. The initial Zendesk create marked the QA ticket solved. Ingesting the support-CC copy reopened it eight seconds later, while the earlier reconciliation journal still reported success. A guarded update verified the exact ticket, owner, email-copy audit and absence of human edits, then restored solved. A later independent GET confirmed it. The phone worker now re-reads the ticket and requester after its audit before recording success.

**Interrupted speech and keypad pairing.** During release testing, Google attached a playback-interruption annotation to key 3 and to a six-digit keypad code. That annotation reached the conversation model as caller text. One turn played a busy fallback, and pairing incorrectly tried numeric values for a string code. The corrected extraction kept genuine digits and discarded the annotation. In Google audio testing version 7d passed both actual interruptions. The final afd release generalized the annotation filter and repeated the live interrupted 2-to-3 routing test. Public digit 3 selected visits. Private six-digit verification returned personal complaint tracking for the correct customer without a validation error.

**Live device.** The first fresh, safe fan reset test was declined before a device command was issued. The recorded caller had given an explicit two-sentence authorization. The earlier classifier recognized only an initial imperative. A separate check also showed that a waiting voluntary human follow-up blocked an owned device even before takeover. The repaired telephone path accepted a verified customer’s explicit request on that same type of waiting case. Both diagnosis and reset had matching device-side operation IDs, and the registered test browser node’s boot ID changed. Firestore measured 10.226 s and 10.004 s respectively. The actual reset reply began after 24.725 s. Human takeover and safety controls retain priority.

**Callbacks.** On the first registered test, the portal rang at 16:44 IST, the genuine ready email linked to that callback, and the signed-in customer connected and ended it. That request had created two confirmation emails. The call had treated a quoted time inside a Google playback annotation as new customer speech, and the two scheduling paths used different second precision. After the correction, a single request and goodbye produced one scheduled callback generation, one confirmation email and one Calendar event at 17:02 IST. It rang in the signed-in portal at 17:02 and the customer received one separate ready message with its matching one-tap link and invitation. No second generation appeared after the farewell.

**Keypad and spoken menu.** Google routed all seven native digits and all seven natural choices across the explicitly identified repair snapshots. The final immutable version returned matched ASR, the correct route and non-silent speech for natural choices 1, 2, 3, 4 and 7 in paced streaming. A second check on the final public deployment sent a complete 16 kHz recording for each choice and independently confirmed all five actual routes. Spoken goodbye returned 96,000 audio bytes and the native terminal signal. Choices 5 and 6 had been exercised by both keypad and actual speech with the corresponding provider side effects. An earlier rapid overlapping stream produced split recognition and several outputs without matching audio. A separate continuous public call split the short phrase “I have a home appliance issue” into two ASR fragments even after the previous audio had finished. The same waveform had been recognized correctly in an uninterrupted validation run. Both resulting prompts asked relevant troubleshooting questions. That run failed the clean single-turn recognition check. The paced results and the interruption test are recorded separately.

## Carrier and production constraints

Google returned native audio, DTMF and session events in controlled tests. Two outgoing Mac cellular relay attempts produced no matching incoming Google carrier event. The customer elected to do the physical handset test after delivery. First-dial pickup, an unclipped first syllable, actual handset echo and interruption cutoff remain open. Multiple controlled test connections also returned RESOURCE_EXHAUSTED before audio, including an initial language test, menu test and private paced-speech validation. Their error responses gave no per-limit attribution. On final public Google audio, a 550 ms mid-sentence pause preserved both halves of the fan problem in one turn. Under a deliberate menu interruption, the provider emitted its barge-in signal 753 ms after the incoming speech began. The last old menu packet arrived 1 ms before that signal. These are the measured phone-provider timings.

The managed service exposes inactivity timeout, keypad and barge-in controls. Its published API does not expose a timer for the acoustic speech endpoint. A fallback can speak after certain in-session failures. An upstream refusal before a session opens cannot play that fallback. [Google voice and speech settings](https://docs.cloud.google.com/gemini-enterprise-cx/cx-agent-studio/voice) · [Google CES API reference](https://docs.cloud.google.com/gemini-enterprise-cx/cx-agent-studio/reference/rpc/google.cloud.ces.v1beta)

## Application freeze, accounting and publication

The freeze comparison begins at `c278ee436bd89334d65a06ba6a5a7688d63990e3`. All 39 frontend files, the Web/Mobile Gemini Live transport and the AudioWorklet have identical Git blobs. The shared booking, authorization, email, callback, device consent and first-contact-resolution paths were checked against the web branch of the old source, with dedicated regression coverage. The frontend lint/build, all nine AudioWorklet tests and the loopback Chromium portal workflow passed. All ten published frontend assets matched the built files byte-for-byte. 420 Python tests passed. Strict mypy checked 55 source files. Gitleaks and exact credential/private-destination checks were clean. Nine historical blobs had Indian mobile-shaped example literals, all in test fixtures or earlier form placeholders. The staged release tree had none. The source diff statistics appear below.

When QA closed at 17:10:20 IST, 33 admissions and 29 individual credits left **20 of 24** available. One more hotline call began at 17:15:48 IST and completed. It matched none of the named automation sessions, the callback web admission or an explicit QA label. On the December 13 UTC usage ledger the live counter read **19 of 24** available at 17:51:13 IST. QA credits are transactional, tied to admitted test sessions, and idempotent. One additional credit applied specifically to the owner's documented 14:07 IST failed test. Its booking and audit history were preserved. The permanent cap is 24. Cloud Run minimum/maximum are 0/2 with startup CPU boost. The resource inventory found no idle VM, GKE, SQL, provisioned model endpoint or reserved BigQuery capacity. Google denied quota request `vylkor-phone-gemini38-uscentral1-20261213`. Cloud Quotas and Service Usage both returned the effective US Gemini 3.8 Flash rate of 1,000 tokens/minute after the request for 12,000. The separate throughput limit can still reject calls before an agent answers. [Google's CES quotas and US mapping](https://docs.cloud.google.com/gemini-enterprise-cx/cx-agent-studio/resources/quotas).

## Verification checklist

Each row names the observation that supports it. Customer inbox inspection, provider-side execution, automated regressions and a physical handset supply different evidence. The status reflects what was actually checked.

### Forensic coverage and latency baseline

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 1 | Inventory every accessible completed carrier conversation and returned message. | HISTORICAL | Google returned 86 completed Dialogflow records on the bound phone profile. Twenty-two had 375 messages in total. Twenty-eight had telephony connection metadata, including six of the 64 empty records. |
| 2 | Determine whether native CES traces or recorded audio exist for these calls. | HISTORICAL | CES returned zero detailed conversations. Its conversation logging was disabled. Carrier-message coverage is incomplete. |
| 3 | Inventory all Mumbai service requests on the telephone MCP endpoint. | HISTORICAL | Historical Cloud Run export contained 700 requests across 14 serving revisions. |
| 4 | Separate passive HTTP streams from telephone action latency. | HISTORICAL | 68 historical GET streams lasted about 301 seconds. Later 405 GETs had a 2.5 ms median. |
| 5 | Correlate recorded customer-turn commits to one non-overlapping tool request. | HISTORICAL | 63 unique POST windows matched a stored caller line. Median 3.792 s, p95 23.202 s, maximum 30.486 s. |
| 6 | Identify the longest Mumbai service POST and its constituent writes. | HISTORICAL | One 36.372 s booking POST contained a 29.94 s booking action. Calendar completed about 19 s before customer Gmail. |
| 7 | Measure baseline tracking action duration separately from its transport. | HISTORICAL | Nine journaled tracking actions ranged from 0.08 to 1.67 s. Three uniquely enclosing POSTs ranged from 4.166 to 4.626 s. |
| 8 | Determine what the archived telephony metrics establish about STT and TTS. | HISTORICAL | No per-stage phone sample timestamps. Existing session model-first-byte, interruption and latency counters were zero across all 42 phone records. |
| 9 | Distinguish previous automation from potentially real callers. | HISTORICAL | 42 Firestore phone sessions audited. 24 have evidence of QA credit. The other 18 cannot all be classified as human calls. |
| 10 | Trace escalation elapsed times without treating multi-turn workflow duration as voice latency. | HISTORICAL | 26 escalation journals had median 16.28 s and maximum 1611.12 s. Includes later reconciliation where applicable. |

### Carrier connection, audio and turn-taking

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 11 | Check that the newly published version is pinned to the telephone deployment. | PUBLISHED CONFIG | Read the ACTIVE public number, its conversation profile, phone deployment and immutable CES snapshot through Google APIs. |
| 12 | Read back the binding from the public Google number to that deployment. | PUBLISHED CONFIG | Read the ACTIVE public number, its conversation profile, phone deployment and immutable CES snapshot through Google APIs. |
| 13 | Complete an ordinary incoming carrier call on the first attempt. | HANDSET UNVERIFIED | The Mac registered an outgoing dial request. No matching Google carrier ingress event was found in the test window. |
| 14 | Hear the complete greeting from its first syllable on a real handset. | HANDSET UNVERIFIED | The Mac registered an outgoing dial request. No matching Google carrier ingress event was found in the test window. |
| 15 | Pause briefly mid-symptom and finish without the agent interrupting. | PUBLIC GOOGLE AUDIO | In 16 kHz input, 550 ms separated the two halves of a fan symptom. Google recognized both halves as one substantive utterance, made one recorded-turn call and raised no barge event. The reply contained 637,440 audio bytes and began 6.639 s after the full input ended. |
| 16 | Interrupt a long spoken menu and hear the current agent audio stop. | PUBLIC GOOGLE AUDIO | The final public menu was still speaking when a 16 kHz caller utterance began. Google emitted barge_in after 753 ms. The last menu packet arrived 1 ms before that signal. The next turn had separate response audio. Handset playback delay was unmeasured. |
| 17 | Confirm that the deployed channel still accepts DTMF and allows barge-in. | PUBLISHED CONFIG | The GTP deployment accepts keypad input, permits barge-in and uses moderate noise suppression. The pinned app enables barge-in awareness. |
| 18 | Compare timed deployed greeting and conversational turns with the baseline. | NATIVE GOOGLE AUDIO | Baseline and repaired Google deployments returned audible greetings and fan advice. The matched timings and sample sizes appear in the latency table. |
| 19 | Hear an acknowledgement before a potentially long booking or lookup completes. | NATIVE GOOGLE AUDIO | The unsigned availability preview, a priority request and a callback produced a short audible acknowledgement before a separate result. The provider emitted different text and audio events for the two parts. |
| 20 | Keep speech filler and a plain acknowledgement off the telephone MCP critical path. | VERIFIED LOCAL | Local before-model callback tests exercise the pure conversational fast path. |

### Caller identity and dynamic customer access

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 21 | Normalize international and domestic Indian caller-number representations. | LOCAL REGRESSION | Telephone identity tests exercised domestic and international number formats, shared numbers and unauthenticated access using isolated fixtures. |
| 22 | Keep US and other valid international numbers in their own country namespace. | LOCAL REGRESSION | Telephone identity tests exercised domestic and international number formats, shared numbers and unauthenticated access using isolated fixtures. |
| 23 | Match a unique stored contact with a legacy formatted phone number. | LOCAL REGRESSION | Telephone identity tests exercised domestic and international number formats, shared numbers and unauthenticated access using isolated fixtures. |
| 24 | Refuse ambiguous ANI matches across multiple owners. | LOCAL REGRESSION | Telephone identity tests exercised domestic and international number formats, shared numbers and unauthenticated access using isolated fixtures. |
| 25 | Prevent caller ID alone from disclosing private customer records or addresses. | LOCAL REGRESSION | Telephone identity tests exercised domestic and international number formats, shared numbers and unauthenticated access using isolated fixtures. |
| 26 | Recognize a registered caller on the published phone path and verify ownership. | NATIVE GOOGLE + FIRESTORE | On immutable 7d, native option 2 and six keyed digits produced an authenticated tracking reply. Google appended a real interruption marker. The phone verified the correct registered account. The final afd change broadened the playback-annotation filter. |
| 27 | Allow an unregistered caller to troubleshoot without a contact form. | HOSTED GOOGLE | The unpaired native session entered troubleshooting immediately and received fan-specific advice. |
| 28 | Require a verified customer email before binding newly supplied contact details. | CUSTOMER INBOX + FIRESTORE | An unregistered QA caller received an actual Gmail challenge and completed it through the native telephone session. Firestore then bound the guest identity and the guest’s mailbox. The existing registered profile was preserved. |
| 29 | Use the correct guest customer rather than an owner-mailbox fallback. | CUSTOMER INBOX + FIRESTORE | An unregistered QA caller received an actual Gmail challenge and completed it through the native telephone session. Firestore then bound the guest identity and the guest’s mailbox. The existing registered profile was preserved. |
| 30 | Decline a portal-ring callback for a guest without a linked Google portal account. | VERIFIED LOCAL | Regression checks both automatic and explicit callback paths and zero scheduling side effects. |

### Seven choices by both input methods

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 31 | DTMF 1 enters appliance troubleshooting. | PUBLIC GTP KEYPAD | On the public fd and 7d versions, native digit 1 returned the troubleshooting route with synthesized audio. |
| 32 | DTMF 2 enters existing complaint tracking. | PUBLIC GTP KEYPAD | Public fd and 7d accepted native digit 2 and returned complaint tracking. On 7d an audible acknowledgement preceded the lookup. |
| 33 | DTMF 3 enters technician booking. | PUBLIC GTP KEYPAD | On public 7d, digit 3 interrupted option 2. The backend received only the keypad input and returned 263,040 bytes for the technical-visit route without a busy fallback. On immutable afd private validation, the same interruption returned 341,760 bytes. |
| 34 | DTMF 4 enters smart diagnosis or reset. | PUBLIC GTP KEYPAD | On public 7d, native digit 4 returned the device diagnostics menu. The registered phone subsequently exercised the live browser-node commands through the same version. |
| 35 | DTMF 5 creates a technical specialist follow-up and keeps the session open. | NATIVE GOOGLE + ZENDESK | Key 5 and a natural spoken specialist request stayed on the same GTP call. Zendesk independently returned the urgent technical-specialist group and verified requester. |
| 36 | DTMF 6 creates a supervisor follow-up and keeps the session open. | NATIVE GOOGLE + ZENDESK | Key 6 and a natural spoken supervisor request reached Frontline Escalation Supervisor on the existing case. The call remained connected and Zendesk did not create a duplicate ticket. |
| 37 | DTMF 7 reads the seven choices once more. | PUBLIC GTP KEYPAD | On public 7d, native digit 7 played all seven options once and kept the same call open. The menu repetition created no service request. |
| 38 | Spoken appliance-issue intent enters choice 1 without saying a digit. | PUBLIC SPEECH / MIXED | On final public afd, one complete native audio request correctly selected option 1 and returned 134,400 PCM bytes. In continuous streaming the same phrase was split and mistranscribed across two turns. Both prompts remained relevant. The clean private streaming run selected 1 and returned 101,760 non-silent bytes. |
| 39 | Spoken complaint-tracking intent enters choice 2. | PUBLIC GOOGLE AUDIO | Google transcribed the complete natural complaint-tracking request on final public afd, selected 2, and returned 341,760 PCM bytes. The normally paced validation stream also selected option 2. |
| 40 | Spoken technician-visit intent enters choice 3. | PUBLIC GOOGLE AUDIO | On final public afd, Google recognized the complete 16 kHz utterance, selected option 3 and returned 347,520 non-silent audio bytes without fallback. The normally paced validation stream returned 343,680 bytes. |
| 41 | Spoken diagnosis or soft-reset intent enters choice 4. | PUBLIC GOOGLE AUDIO | On final public afd, Google recognized the complete 16 kHz utterance, selected option 4 and returned 266,880 non-silent audio bytes without fallback. The normally paced validation stream returned 266,880 bytes. |
| 42 | Spoken technical specialist intent enters choice 5. | NATIVE GOOGLE + ZENDESK | Key 5 and a natural spoken specialist request stayed on the same GTP call. Zendesk independently returned the urgent technical-specialist group and verified requester. |
| 43 | Spoken supervisor intent enters choice 6. | NATIVE GOOGLE + ZENDESK | Key 6 and a natural spoken supervisor request reached Frontline Escalation Supervisor on the existing case. The call remained connected and Zendesk did not create a duplicate ticket. |
| 44 | A spoken request to repeat the choices enters choice 7 exactly once. | PUBLIC GOOGLE AUDIO | On final public afd, Google recognized the complete 16 kHz utterance, selected option 7 and returned 814,080 non-silent audio bytes without fallback. The normally paced validation stream returned 804,480 bytes. Option 7 enumerated all seven choices. |

### Troubleshooting, tracking and device work

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 45 | Respond empathetically and clarify the fault before offering a booking. | HOSTED + FIRESTORE | The controlled fan call received relevant troubleshooting and a choice, with no saved complaint or booking before the customer requested service. |
| 46 | Do not create a ticket merely because a caller names an appliance. | HOSTED + FIRESTORE | The controlled fan call received relevant troubleshooting and a choice, with no saved complaint or booking before the customer requested service. |
| 47 | Offer safe basic checks or a technician visit as a genuine customer choice. | HOSTED + FIRESTORE | The controlled fan call received relevant troubleshooting and a choice, with no saved complaint or booking before the customer requested service. |
| 48 | Recognize aliases across the repository's appliance category catalog. | VERIFIED LOCAL | Appliance category and appointment parser regressions exercise aliases through the service policy. |
| 49 | Create a complaint once when a verified caller explicitly requests it. | REGRESSION + HISTORICAL | Local complaint-workflow tests exercise explicit opening and repeat suppression. The historical trace contains a create-ticket request. The release guest QA created a resolved case through first-contact resolution. This run has no separately verified standalone telephone complaint-opening result. |
| 50 | Look up existing records by caller ownership when no ticket ID is spoken. | PUBLIC GTP + PROVIDERS | After identity verification, a lookup by registered caller with no reference returned one owned open ticket. The separate lookup with its explicit reference returned the ticket and matching 17:00 visit. Zendesk independently confirmed the requester and open status. |
| 51 | Look up a supplied complaint reference and protect another customer's records. | PUBLIC GTP + OWNED RECORD | After the caller verified their portal identity with a keyed code, the public telephone agent returned the correct existing test visit for the explicitly supplied reference, December 16 at 17:00 IST. Isolated ownership regressions cover rejection for another account. |
| 52 | Use a real connected device and return acknowledged diagnosis and reset results. | DEVICE ACK + FIRESTORE | After a voluntary priority request, the registered caller explicitly requested diagnosis and a soft reset of the test fan browser node. Both operation IDs matched device acknowledgements and the boot ID changed at 11:29:38 UTC. The test did not issue a physical appliance command. |

### Calendar availability, booking and recipient proof

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 53 | Ask for availability and return verified Calendar/Firestore-backed future slots. | PUBLIC GTP + CALENDAR | Before the new booking, the afternoon test returned 12:00, 13:00, 14:00 and 16:00 IST. After the 14:00 booking, the final public agent returned only 12:00, 13:00 and 16:00. The unauthenticated call placed no holds. Both sets matched independent Calendar and Firestore reads. |
| 54 | Measure deployed slot lookup elapsed time separately from the spoken turn. | CLOUD LOGS + AUDIO | On the paired release sample, get_available_visit_slots ran for 3.817 s in Mumbai. The full turn with pairing, generated speech and transport took 19.831 s to first audio. |
| 55 | Anchor relative dates and spoken clock times to the caller turn in India time. | VERIFIED LOCAL | Telephone booking and appointment time regressions cover relative and explicit phrasing. |
| 56 | Hold offered times across instances and reject overlapping or expired selections. | VERIFIED LOCAL | Existing visit transaction regressions cover session-bound hold and overlap handling. |
| 57 | Book an offered slot on the first unambiguous customer acceptance. | PUBLIC GTP + OWNED BOOKING | After one acceptance on public 7d, the caller heard the acknowledgement in 0.346 s and the actual confirmation in 32.427 s. One matching 14:00 IST December 16 visit was stored. |
| 58 | Verify both an owned Firestore booking and the matching actual Calendar event. | INDEPENDENT PROVIDERS | The owned Firestore visit and Google Calendar receipt matched the newly booked December 16 14:00 IST appointment. An earlier paired run also independently matched the distinct 17:00 visit. |
| 59 | Verify booking Gmail To and both required Cc addresses for the actual customer. | CUSTOMER INBOX | The signed-in recipient opened the booking email. Sender, actual recipient, both required CCs, the matching ticket summary, invitation and Workspace link were present. |
| 60 | Verify a genuine visit .ics, service summary, ticket and matching Workspace links. | CUSTOMER INBOX | The signed-in recipient opened the December 16 14:00 visit email. Sender, real To, both CCs, visit invitation, ticket #119, service summary and Workspace link matched the actual booking. |
| 61 | Keep Calendar and customer mail successful while optional exports finish later. | INDEPENDENT PROVIDERS | Core booking, Calendar and Gmail succeeded. An authenticated Cloud Task completed the separate Docs, ledger, field dispatch and Slides work. |
| 62 | Recover an interrupted enqueue and avoid resending customer mail during reconciliation. | VERIFIED LOCAL | Injected first enqueue failure and replayed worker both preserve a single Calendar event and Gmail message. |

### Priority escalation and direct follow-up

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 63 | Persist a requested technical specialist case as urgent in the correct queue. | INDEPENDENT PROVIDERS | The Google keypad 5 QA produced an urgent Firestore case, a verified Zendesk specialist group and two accepted Gmail messages. |
| 64 | Persist a requested supervisor case as urgent in the correct queue. | NATIVE GOOGLE + ZENDESK | Key 6 and a natural spoken supervisor request reached Frontline Escalation Supervisor on the existing case. The call remained connected and Zendesk did not create a duplicate ticket. |
| 65 | Verify high priority and correct group in Zendesk or explicit Firestore fallback. | PROVIDERS + INBOX | Independent Zendesk reads verified the specialist and supervisor groups at their respective routing times. Each target had distinct customer and staff Gmail message IDs. Recipient inbox readback is recorded separately. |
| 66 | Verify priority case presence in the staff inbox and ledger. | INDEPENDENT PROVIDERS | Firestore supervisor-inbox records, Google Sheets and separate Gmail staff and customer receipts were observed for the paired urgency test. |
| 67 | Verify the customer acknowledgement and separate staff urgent alert both reach Gmail. | BOTH RECIPIENT INBOXES | The signed-in staff inbox contained two distinct [URGENT HIGH PRIORITY] alerts for the same test reference. Their subjects named the Technical Specialist Priority Desk and the Frontline Escalation Supervisor. The customer separately opened both acknowledgements and checked their headers and attachments. |
| 68 | Parallelize independent staff and customer notification attempts after routing prerequisites. | LOCAL + LIVE RECEIPTS | Source dispatches independent staff and customer email work concurrently after routing prerequisites. Distinct provider IDs were recorded for the specialist case. |
| 69 | Measure deployed urgency persistence separately from eventual email completion time. | HOSTED + FIRESTORE | GTP emitted a key-5 acknowledgement at 3.335 s. Staff and customer acceptance came 16.784 s and 18.356 s after case creation. |
| 70 | Preserve the exact refund threshold and allow voluntary escalation to be declined. | VERIFIED LOCAL | Existing policy and telephone consent regressions cover mandatory refund/safety routing and explicit refusal. |
| 71 | Continue into booking after a caller explicitly declines an optional escalation. | PUBLIC GTP + REAL BOOKING | The registered customer explicitly declined escalation and asked for appointment times. Google acknowledged the request in 0.336 s, returned availability, then confirmed the selected visit at the next acceptance. |
| 72 | Announce the opaque urgent reference, promise follow-up and continue without transferring. | NATIVE GOOGLE AUDIO | On key 5 Google emitted an audible acknowledgement, the correct urgent reference and a direct follow-up promise. The caller continued the same session. |

### Language, scripts and pronunciation

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 73 | Switch to Hindi and keep the next substantive answer in Hindi. | PUBLIC GOOGLE AUDIO | On the final public version Google transcribed the caller’s Hindi question and replied with relevant fan guidance using only that script and its configured Kore locale. The captured stream contained 673,920 non-silent PCM bytes. |
| 74 | Switch to Tamil and keep the next substantive answer in Tamil. | PUBLIC GOOGLE AUDIO | On the final public version Google transcribed the caller’s Tamil question and replied with relevant fan guidance using only that script and its configured Kore locale. The captured stream contained 846,720 non-silent PCM bytes. |
| 75 | Switch to Telugu and keep the next substantive answer in Telugu. | PUBLIC GOOGLE AUDIO | On the final public version Google transcribed the caller’s Telugu question and replied with relevant fan guidance using only that script and its configured Kore locale. The captured stream contained 779,520 non-silent PCM bytes. |
| 76 | Preserve Kannada when the caller requests and continues in Kannada. | LOCAL + CONFIG | Kannada language locking and Kannada Kore voice are configured. The recorded three-language native test covered Hindi, Tamil and Telugu. |
| 77 | Reject or repair a foreign-script fragment within a single-language response. | REGRESSION + GOOGLE AUDIO | Mixed-script responses are checked before speech. Under native Hindi, Tamil and Telugu speech input, the returned customer-facing answers used only their selected script. Controlled examples do not cover every possible reply. |
| 78 | Avoid reading backend field names and raw operational status to the caller. | REGRESSION + GOOGLE AUDIO | Phone tool payloads use compact typed fields and separate speech. The checked multilingual and urgency responses excluded internal JSON keys or backend status strings. |
| 79 | Pronounce an Indian locality, customer name and grouped reference intelligibly. | HANDSET UNVERIFIED | Provider speech/text preserved service references. Human intelligibility of names, locality and each grouped character has no independent handset rating. |

### Callbacks, closing and email parity

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 80 | Create one scheduled callback at the requested India-local time. | PUBLIC GTP + CALENDAR | After one request and the caller’s goodbye, the corrected hotline kept exactly one callback generation and one accepted confirmation. Calendar independently returned the requested 17:02 IST appointment and correct attendee. First acknowledgement audio came at 0.339 s and the confirmation text at 11.262 s. |
| 81 | Verify the same callback has a portal ring and a working one-tap join link. | LIVE PORTAL + CUSTOMER INBOX | The 16:44 test callback was answered through its Gmail link on the intended signed-in portal. The call reached Connected and Listening, then ended cleanly. For the separate 17:02 callback the customer saw the ring and verified its matching one-tap link, then dismissed the ring. |
| 82 | Verify that callback confirmation mail contains the intended time and .ics. | CUSTOMER INBOX + LIVE PORTAL | At 17:02 IST the owner-scoped callback row was ringing at generation 1. The customer saw one scheduling confirmation and one separate ready email with that callback’s one-tap link and invitation. The earlier same-account callback also completed an actual one-tap answer. |
| 83 | Answer a post-booking question without repeating the appointment or booking it twice. | PUBLIC GTP + FIRESTORE | On the later public run the next question received a different useful response in 5.928 s. Only one 14:00 IST booking was present. The earlier 17:00 run also handled a follow-up without creating another booking. |
| 84 | Answer a post-escalation question without re-announcing or routing the case again. | NATIVE GOOGLE AUDIO | After both priority routes the same caller asked an ordinary follow-up and received a relevant answer. Repeating each requested destination reused the existing case. |
| 85 | Close with one warm farewell and a provider end-session signal on goodbye. | PUBLIC GOOGLE AUDIO | On final public afd a spoken goodbye produced 96,000 audio bytes and native endSession=true. A prior Telugu farewell on f2 also produced 243,840 non-silent bytes before the terminal signal. |
| 86 | Recognize complete closing utterances while leaving a thank-you plus a question open. | VERIFIED LOCAL | Full-utterance telephone regressions cover English and local-language goodbye forms. |
| 87 | Attach an unscheduled follow-up or completed-case .ics and summary without implying a visit. | CUSTOMER INBOX | The actual recipients opened priority and resolved-case email and verified attached calendar items, summary and references. Unscheduled notices use a calendar task. The booking receipt uses a timed invitation. |

### Deployment, isolation, quota and evidence

| # | Check | Evidence level | Observation |
| ---: | --- | --- | --- |
| 88 | Keep every frontend and web voice transport file byte-identical to the frozen base. | GIT + RUNTIME | All 39 frontend source files and the Web/Mobile Gemini Live pipeline retained identical Git blobs. All ten publicly served frontend files matched the locally built release byte-for-byte. |
| 89 | Preserve the web booking state machine behavior across the shared paperwork guard. | REGRESSION + SOURCE | Projected onto the web customer, the booking, tool authorization, callback time, reset-consent and resolution reconciliation functions matched the pre-audit code in syntax-tree comparison. Web regression tests passed. |
| 90 | Preserve semantic web mail headers, plaintext, HTML and attachments. | REGRESSION + SOURCE | The web branch of the shared booking and mail helpers matched its predecessor in the syntax-tree comparison. Booking and MIME parity regressions also passed. |
| 91 | Run the Python regression suite on the candidate tree. | FULL REGRESSION | 420 Python tests passed on the Mumbai runtime build input. The suite emitted one dependency warning. |
| 92 | Run static typing plus frontend lint and build on the frozen sources. | FULL REGRESSION | Strict mypy checked 55 source files. Frontend ESLint and the TypeScript/Vite production build passed, along with all nine AudioWorklet tests and the loopback Chromium workflow. |
| 93 | Confirm per-tool logging contains timing and outcome without phone numbers or arguments. | CLOUD LOGS | Structured production timing events contained the tool name, outcome and elapsed milliseconds. The emitted schema excluded requester identity and arguments. |
| 94 | Verify the deployed revision receives traffic in Mumbai with CPU startup boost. | GOOGLE CLOUD | Mumbai vylkor-desk-00021-6wt serves 100% traffic with startup CPU boost. Its post-promotion application start took 3.288 s and its health probe succeeded after 3.674 s in the captured instance. |
| 95 | Verify min instances zero, max two and no added idle compute. | GOOGLE CLOUD | Cloud Run service and revision minimum 0, maximum 2, CPU boost. Asset inventory showed zero VMs, GKE clusters, SQL instances or Vertex endpoints. |
| 96 | Verify immutable runtime image provenance matches the reviewed phone backend. | GOOGLE CLOUD + GIT | Cloud Build succeeded for the reviewed ab5d5de runtime archive. The digest from Artifact Registry matched both the Cloud Run revision and the 100% traffic serving image. |
| 97 | Confirm the 24/day cap remains configured and release QA runs were individually credited. | FIRESTORE + CLOUD CONFIG | At QA close, 33 admissions and 29 single-start credits left four counted starts. A later check found 34 admissions and the same 29 credits. All 16 native QA starts and the linked portal start had exactly one credit, and the 24/day cap remained configured. |
| 98 | Independently read at least 20 available starts before reporting the judge balance. | TIME-STAMPED LIVE READS | At 17:10:20 IST the audited balance was 20/24. A separate hotline call began at 17:15:48 IST and completed. It matched no QA alias or callback admission. At 17:51:13 IST the independent ledger read 19/24. That additional call kept its normal charge to the daily counter. |
| 99 | Check the public GitHub remote points to the exact reviewed release commit. | GITHUB + GIT | Both git ls-remote and the GitHub commits API returned reviewed source head 2ef2944. Cloud Run was built from ab5d5de. The separate proof document is published with its own commit. |
| 100 | Complete final secret and private-number scans of the staged publication. | GIT + SECRET SCANS | Gitleaks reported no findings. The staged tree contained no international Indian mobile literal. The reachable/indexed blob scan found no matches to the enabled service credentials or either known private destination. A wider historical-pattern scan found only test fixtures and form placeholders in nine earlier blobs. |

## Runtime source diff

The following Git statistics compare the pre-audit release with the build input for Mumbai. The later verification document is excluded from this runtime comparison.

```text
backend/callbacks.py                     |  12 +-
 backend/devices.py                       |   9 +-
 backend/fcr_receipts.py                  |  10 +-
 backend/phone.py                         | 196 ++++++++++-----
 backend/phone_device_intent.py           |  22 ++
 backend/phone_identity.py                | 295 +++++++++++++++++++++++
 backend/phone_mcp.py                     |  57 +++--
 backend/phone_periods.py                 |  45 ++++
 backend/phone_runtime.py                 | 321 +++++++++++++++++++++++++
 backend/service.py                       |   8 +-
 backend/tests/test_cx_callback.py        | 108 ++++++++-
 backend/tests/test_fcr_receipts.py       |  18 ++
 backend/tests/test_phone_identity.py     | 154 ++++++++++++
 backend/tests/test_phone_mcp.py          |  10 +-
 backend/tests/test_phone_runtime.py      | 395 +++++++++++++++++++++++++++++++
 infra/cx_after_model.py                  |  69 ++++++
 infra/cx_after_tool.py                   |  68 +++++-
 infra/cx_agent.py                        |  98 +++++---
 infra/cx_before_model.py                 | 205 ++++++++++++----
 mcp-servers/vylkor_mcp/mail.py           |  12 +-
 mcp-servers/vylkor_mcp/phone_calendar.py |  26 ++
 21 files changed, 1955 insertions(+), 183 deletions(-)
```
