# Vylkor Desk action service

The authenticated HTTP service and local MCP transport share the same customer-scoped Firestore reservations, transcript risk checks and Workspace provider receipts. Each specialist booking begins with troubleshooting and an explicit confirmation of the saved service area, phone suffix and proposed time.

| Provider | Service operation |
| --- | --- |
| Firestore | Own-account support tickets, booking history, confirmed first-contact resolutions, escalation queues and supervisor takeover |
| Google Calendar | Check availability and independently read the scheduled event and IST times. A separate public calendar publishes only the opaque service reference and start/end time. The owner must grant public read access on that calendar. |
| Google Drive and Docs | Retrieve source procedures for all twelve service categories and publish a service summary containing only the appointment reference, category and time |
| Google Sheets | Append service rows and highlighted escalation rows with the assigned queue, then read back the exact range |
| Gmail | Deliver a customer HTML confirmation with an ICS attachment and a specialist dispatch with phone, navigation and triage notes. The operations owner is copied on each booking and escalation message |
| Google Slides | Update the weekly operations cover and service-quality metrics using completed customer sessions |

The backend supplies the signed-in customer identity and recipient. Public service records contain only an opaque reference, appliance category, scheduled time and status. Contact details, notes and operational records require the appropriate customer or supervisor session.

The MCP transport requires the ID and access token of an existing authenticated Firestore service session in the private process environment. Configure the same owner Workspace grant used by the HTTP application, then run from the repository root.

```sh
PYTHONPATH=mcp-servers VYLKOR_STORAGE=firestore VYLKOR_CONNECTORS=live .venv/bin/python -m vylkor_mcp
```
