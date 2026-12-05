# Weekly aggregate export

Run this operator CLI from the repository root. Each invocation computes one seven-day aggregate ending on a UTC date. The default reads a deterministic fixture and prints a simulated publish receipt locally.

```sh
.venv/bin/python -m backend.analytics_export --through 2026-12-01
```

The event carries its source, call mode, date range and six integer counters for calls, completions, known resolution outcomes, first-contact fixes, total voice latency and latency sample count. It carries no transcript, session ID, customer name, contact details, ticket or device identifiers. Its content hash lets a subscriber deduplicate repeated deliveries.

## Read existing aggregate data

| Source | Operator settings | Result |
| --- | --- | --- |
| `fixture` | Default | Explicitly marked synthetic sandbox totals |
| `firestore` | `GOOGLE_CLOUD_PROJECT`, optional `FIRESTORE_DATABASE`, Application Default Credentials with read access | Reads the app’s seven daily aggregate documents for the selected mode through today UTC |
| `bigquery` | `GOOGLE_CLOUD_PROJECT`, `VYLKOR_BIGQUERY_TABLE=dataset.table`, `VYLKOR_BIGQUERY_LOCATION`, query-authorized ADC | Runs one parameterized GoogleSQL query against an existing on-demand table |

The existing BigQuery table must contain daily aggregates with columns `day DATE`, `mode STRING`, and six `INT64` columns named `calls`, `completed`, `knownOutcomes`, `fixed`, `latencySum` and `latencyCount`. A table partitioned by `day` keeps the scan small. The adapter uses a fixed 10 MiB `maximumBytesBilled` limit and returns the job reference and usage when reported. Configure the dataset and query permissions in an existing on-demand project. The CLI creates no tables, reservations, subscriptions or API enablements. [BigQuery query API](https://docs.cloud.google.com/bigquery/docs/reference/rest/v2/jobs/query)

```sh
.venv/bin/python -m backend.analytics_export --source bigquery --call-mode live --through 2026-12-01
```

## Publish one event

Set `VYLKOR_PUBSUB_TOPIC` to the short name of an existing topic in `GOOGLE_CLOUD_PROJECT`. Give the operator identity publish access. Add `--publish` to submit one aggregate using the topic’s authenticated REST endpoint. For example, this command publishes the current seven-day summary of sandbox calls from the app’s Firestore counters. [Pub/Sub publish API](https://docs.cloud.google.com/pubsub/docs/reference/rest/v1/projects.topics/publish)

```sh
.venv/bin/python -m backend.analytics_export --source firestore --call-mode sandbox --publish
```

A live receipt records the Pub/Sub message ID and event hash. If the acknowledgement is lost, the CLI prints the hash for reconciliation and stops. Delivery to a subscriber requires independent subscriber evidence. These adapters run only on explicit invocation and do not start background jobs or add public routes.
