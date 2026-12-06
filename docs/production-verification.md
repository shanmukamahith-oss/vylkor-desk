# Vylkor Desk customer-service verification

The acceptance run used an owner-authorized Google account, a labeled test address and a fictional phone number. The customer and dispatch mailboxes both pointed to the approved owner during testing. The portal is open to Google sign-in. [Customer portal](https://vylkor-desk-491565698054.us-central1.run.app)

## Customer identity and onboarding

Google Identity Services opened the official Google sign-in on desktop Chromium and mobile-width WebKit. Both authorization requests contained exactly `openid email profile`. The owner completed sign-in through the deployed HTTPS origin without an unverified-app warning. The server verified the Google credential and issued a Secure, HttpOnly session cookie. A deployed profile write and subsequent reads returned the verified email, phone, full address and coordinates from Firestore. The application presents a read-only email field and a manual address path when location permission is unavailable. The owner’s separate Workspace grant remained in Secret Manager.

## Voice and client audio

The real browser start button unlocked its AudioContext inside the user gesture. The worklet emitted 640-byte frames, each representing 20 ms of mono, 16 kHz PCM16. The playback queue scheduled non-silent native Kore audio at 24 kHz. A controlled feedback loop injected delayed Gemini audio and then genuine caller input. Chromium and WebKit passed the echo rejection and barge-in checks on desktop and emulated Pixel/iPhone viewports. Physical handset microphones, speakers, Bluetooth devices and room acoustics were outside this run.

On the deployed portal, WebKit with an emulated iPhone 13 and a controlled microphone produced non-silent Kore audio 1,344 ms after setup. Its capture track requested echo cancellation, noise suppression, automatic gain control and one channel. Across five Chromium and WebKit browser sizes, including emulated Pixel and iPhone layouts, the signed-out page displayed 12 categories. Automated checks found no horizontal overflow or WCAG A/AA violations in the tested states.

The final hosted Chromium call passed on the ordinary Start call button with a prerecorded microphone and an output analyser. The caller heard a personalized Kore greeting, the twelve-category menu and two distinct replies. “Hello” drew a personalized question. “मेरा एसी खराब है” drew a Hindi question about power and airflow. All 125 scheduled audio buffers ended naturally. The analyser measured non-silent output, and the socket stayed open until End call. An earlier run timed out while waiting for the menu to finish and stopped before sending the two utterances.

| Spoken input | First Gemini output | First non-silent rendered browser output after caller speech |
| --- | ---: | ---: |
| Hello | 1,509 ms | 2,568 ms |
| मेरा एसी खराब है | 1,593 ms | 5,677 ms |

A December 6 test on revision `00009-xjr` exposed a natural pause that split an appointment request. The wire harness had sent three turns. Firestore retained the fault and a request for a specialist without a complete slot. Independent reads found zero appointments for that test on either calendar. The subsequent voice changes preserve pauses, accept spoken dates, ask for missing information, and check a completed customer confirmation before dispatch.

## Release evidence

### Confirmed specialist visit

A voice caller reported a television fault, discussed the diagnosis, requested a specialist and confirmed the profile's masked contact details and appointment time. Gemini issued native SOP, visit-preparation and booking function calls. Booking call `call_11175048055791826223` received a successful matched function response. All seven output segments contained non-silent audio from the same Kore voice.

| System | Independently verified result |
| --- | --- |
| Firestore | Ticket `VKT-EDE4B34B76F0D4` and service reference `VD-8201D5FA4A58` belonged to the signed-in customer. The appointment also appeared in customer history. |
| Private Calendar | Confirmed event `vd8a4ddef2e2f0746ab64aeaf7e64a1e` included the verified customer and ran December 9, 2026, 11 a.m.–noon IST. |
| Public reference calendar | A fresh signed-out browser opened the Google event. The title contained only the service reference. Google displayed 05:30–06:30 UTC. The anonymous ICS matched that hour and contained no attendee, address, customer email, phone or description. [Public Google event](https://www.google.com/calendar/event?eid=dnJhYWQ2N2YxNWVjZTUzZDA0MTRmNmMyYjZiNDRmMzQgZDYxYzBkZTUyNzdmMjE1Nzk1YTE2M2FjMWQ3ODc5NzA2NjE5NjAxNzlmNjlkYjMwYTA3ZGE5NTk2MDM0N2EzZUBn) · [Public visit status](https://vylkor-desk-491565698054.us-central1.run.app/visits/VD-8201D5FA4A58) |
| Docs and Sheets | The generated service summary and its linked appliance SOP opened. The unique service row contained the matching reference, appliance, slot and BOOKED status. [Service summary](https://docs.google.com/document/d/1SL1geWmLDFCU0lDLlkqp4-9c3d-iOT8cFzglPalFDPs/edit) · [Ledger row](https://docs.google.com/spreadsheets/d/1IikIGv4IQaVE3hZhgaLT66SSHL3Rd-BZui6lhF2NpQo/edit#gid=0&range=A3%3AD3) |
| Customer email | Delivered Gmail message `1a24ac8c36d19e0c`. The original included HTML and plain text, the relevant Workspace links, the Google Calendar template and an ICS attachment. The template's time zone, start, end and address matched the confirmed visit. |
| Specialist dispatch | Delivered Gmail message `1a24ac8c0d5d5a89`. The original included the ticket, service reference, triage, SOP, contact number and navigation. The telephone link, coordinates, full name and address matched the saved Firestore test profile. |

Both delivered messages had `To: shanmukamahith@gmail.com` and `Cc: shanmukamahith@gmail.com`. The same approved mailbox served as customer and dispatch recipient. The dispatch went to the test mailbox. The saved service address was explicitly marked “no field visit.”

### Booking timing

| Measurement | Actual duration |
| --- | ---: |
| Previous voice booking, caller speech end to first audio | 8,164 ms |
| New booking, caller speech end to first audible Kore progress cue | 919 ms |
| Bridge's complete booking tool call | 7,750 ms |
| Booking pipeline inside that call | 7,458 ms |
| First newly generated Gemini PCM after the caller confirmed | 9,743 ms |

The same-call progress cue reached the caller **7,245 ms earlier** than the first audio on the previous booking. It arrived before the external workflow completed. The old workflow took 4,997 ms and sent one email. The new workflow also produced a public Calendar event and a separately addressed specialist dispatch. The observed provider intervals for the new Docs, public Calendar, ledger and two email steps totalled 8,766 ms and occupied 6,129 ms of distinct wall-clock time. Their measured overlap was 2,637 ms. Network latency and Gemini generation times varied across turns.

### Ticket status and first-contact resolution

The signed-in owner looked up the exact ticket and then asked about the last booking after a newer refund case had been recorded. The typed and native voice paths returned the booked ticket, December 9 at 11 a.m. India time, assignment to Technical Specialist Dispatch, and the latest scheduling update. A regression test puts 105 unrelated, newer records ahead of the booking.

On final revision `00012-dqr`, a regional caller connected to the public service and asked what happened to its last booking. Firestore returned `VKT-EDE4B34B76F0D4`. Gemini emitted `get_ticket_status` with ID `call_9129778315679868101` and received the matching successful function response. The complete 464,642-byte spoken answer gave the scheduled December 9 visit at 11 a.m. India time, the Technical Specialist Dispatch queue and the latest update.

| Status lookup timing from end of caller speech | Previous revision 00011 | Final revision 00012 |
| --- | ---: | ---: |
| First provider output, a native function call | 813 ms | 765 ms |
| First newly generated provider audio | 1,676 ms | 1,739 ms |
| First verified audio released to the caller | 11,340 ms | 2,360 ms |

The final check released the first verified status audio 8,980 ms earlier. The checks used different caller networks and represent individual observations. On the final release a separate Mac status check ended during the greeting before the request was sent.

In a separate three-turn typed interaction, the assistant asked about the television’s standby light and sound, suggested checking the input with the remote, and asked whether the picture returned. The customer confirmed the fix. Firestore recorded one completed first-contact outcome, `VD-7D657F06B105`.

### Billing escalation

The authorized ₹6,500 refund scenario generated `ESC-22122895D7E0`, a Firestore waiting case, Gmail alert `1a24ac9af2275ed1` and a highlighted sheet row for **Billing & Refund Supervisor**. Gemini's `call_5994206097382687280` received its matching response. The delivered original had high importance, the correct private supervisor console link, and the same approved address in To and Cc. The first call on 00010 stayed connected after escalation, but the test client timed out expecting the final route announcement and disconnected before takeover. [Billing row](https://docs.google.com/spreadsheets/d/1IikIGv4IQaVE3hZhgaLT66SSHL3Rd-BZui6lhF2NpQo/edit#gid=1065870668&range=A4%3AD4)

The two earlier trial rows with a generic Queue were reconciled against their original Firestore reason and ledger receipt. Only cells B2 and B3 were corrected, to Billing & Refund Supervisor and Safety & Field Emergency Supervisor respectively. Their case references, status and timestamps were independently rechecked.


On the final revision, the customer reopened the same billing case through the signed-in rejoin endpoint. A caller in us-central1 used the public HTTPS service and received the complete route announcement in Kore. The caller spoke again and received “I am here with you while we wait for the supervisor.” The supervisor saw the Gmail and ledger receipts in the actual browser console and clicked **Accept & take over call** once. The POST returned 200, the caller received the takeover event on that same rejoined connection, and Firestore recorded supervisor control. The original alert was reused. Two earlier Mac-to-service attempts received partial audio and ended before takeover. One Chromium attempt reported WebSocket close code 1006.

### Uninterrupted safety handoff

An independent regional caller connected to the same public release, heard its personalized Kore greeting and the twelve-category menu, and reported one labeled safety drill. The assistant said “Your case is with the Safety & Field Emergency Supervisor. I will stay on the line. The supervisor alert was sent.” The caller spoke again and received the Kore standby reply. The operator saw the alert and both provider receipts in the signed-in browser, clicked once, and received HTTP 200. The caller received `taken_over` on its original socket. All four audio segments arrived in full and contained non-silent PCM.

Firestore case `ESC-DC9B8B6E144A` reached supervisor control. Google Sheets row 5 recorded the exact queue. Gmail delivered exactly one high-priority alert, `1a24af29731ae1df`, with both To and Cc set to `shanmukamahith@gmail.com`. The owner’s Gmail original contained the test designation, routed team and private console link. The drill created no appointment, callback or refund. [Safety escalation row](https://docs.google.com/spreadsheets/d/1IikIGv4IQaVE3hZhgaLT66SSHL3Rd-BZui6lhF2NpQo/edit#gid=1065870668&range=A5%3AD5)

The distinct assertion that Gemini itself must select the escalation tool failed on this call. The server’s safety rule detected the checked caller transcript and sent the alert before Gemini requested the function. Gemini spoke the verified result in the same voice. The earlier billing call recorded an actual matched native escalation function request and response. The safety run’s combined automated result retained the failed assertion.

## Weekly operations report

The final Slides API readback, signed-out PowerPoint export and signed-out PDF each contained four populated pages in the same order. The report was refreshed on December 6 with the customer calls above included. [Weekly report](https://docs.google.com/presentation/d/10PG2xrWS4t_X1vxiJKlluKM8Fc5-2iAc4dMR7eF_tKo/edit)

| Page | Verified text |
| --- | --- |
| [Slide 1](https://docs.google.com/presentation/d/10PG2xrWS4t_X1vxiJKlluKM8Fc5-2iAc4dMR7eF_tKo/edit#slide=id.vd_page_0) | **Vylkor Desk — Weekly Operations Report**<br>Team Genz Innovators · Live GCP & Workspace Telemetry · Last updated 06 Dec 2026, 04:15 PM IST |
| [Slide 3](https://docs.google.com/presentation/d/10PG2xrWS4t_X1vxiJKlluKM8Fc5-2iAc4dMR7eF_tKo/edit#slide=id.vd_page_2) | **Service quality**<br>First-contact fix: 50%<br>Average first-byte voice latency: 2506 ms |

The independently recounted first-contact rate represents one confirmed resolution out of two completed calls with known outcomes. Seventeen calls started, thirteen completed and eleven of the completed calls had an unknown outcome. The two supervisor cases were accepted and still open. Mean first-response latency was 32,577 ms over 13 sampled caller turns, rounded to 2,506 ms. The clock ran from last voiced input to Gemini’s first audio or native function call.

## Release checks

The full Python suite passed 118 tests. Strict mypy passed for all 24 backend and connector source files. TypeScript, the optimized Vite build and ESLint passed. The supported runtime is Python 3.12. The test run recorded deprecation warnings for the standard-library `audioop` module and a FastAPI telemetry dependency.

Cloud Build produced the image deployed to `vylkor-desk-00012-dqr`. All 35 checked backend, connector and compiled frontend files matched the local release by SHA-256. The deployed customer portal, public visit page, generated summary, SOP document, service ledger, deck export and Drive folder all returned HTTP 200 with no signed-in cookies. Signed-out calls and customer history returned HTTP 401. The supervisor inbox required authorization.

The customer-facing UI and active backend, connectors, deployment scripts and documentation passed a case-insensitive check for the retired integration and demonstration controls. Across the 25 final browser and page checks on Chromium and WebKit, the testers observed no application HTTP errors, page errors, horizontal overflow or automated accessibility findings. All five signed-in browser profiles displayed one booking, one ticket and two escalations, matching the authenticated Firestore-backed history for the test customer.

## Infrastructure and publication

The final inventory for `project-c8f3baec-98c4-44c8-90d` under `shanmukamahith@gmail.com` shows one Cloud Run service and revision, one Standard free-tier Firestore database and one retained Artifact Registry image. The release serves 100% of traffic in us-central1 on request-based CPU, min 0 / max 2 instances, one vCPU, 512 MiB and a 300-second timeout. The previous five revisions and superseded images were retired after the live checks. Google Cloud reported zero VMs, GKE clusters, Cloud SQL instances, provisioned Vertex endpoints, BigQuery reservations and project storage buckets. Seven secret bindings pin specific versions, including the existing owner Workspace refresh grant. Storage, model usage, requests and builds can incur charges. [Final resource inventory](production-resources.json)

The temporary regional caller used the public service URL. Its short-lived QA secret, private evidence bucket and temporary cloud objects were removed. The dedicated test sign-in was revoked and the server rejected the revoked credential. The public source includes the application and verification report. Raw emails, phone and address data, audio, authentication state and private test reports remain outside Git.

A staged-content and full-history Gitleaks scan found zero leaks. A separate check compared enabled private credentials with the release and historical Git blobs and searched the tracked names for credential files. It found zero exact credential matches and zero credential filenames.
