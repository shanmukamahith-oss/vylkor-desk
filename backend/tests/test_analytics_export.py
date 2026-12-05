import base64
from datetime import date
import json

import httpx
import pytest

from backend.analytics_export import aggregate, export

DAY = date(2026, 12, 1)
FIELDS = ["calls", "completed", "knownOutcomes", "fixed", "latencySum", "latencyCount"]


async def test_sandbox_export_is_deterministic_and_stays_offline(monkeypatch):
    monkeypatch.setenv("VYLKOR_PUBSUB_TOPIC", "existing")
    def reject(request):
        pytest.fail("Sandbox sent a request")
    async with httpx.AsyncClient(transport=httpx.MockTransport(reject)) as client:
        result = await export(client, day=DAY)
        assert result == await export(client, day=DAY)
    assert result["event"]["source"] == "synthetic-fixture"
    assert result["event"]["callMode"] == "sandbox"
    assert result["publish"]["mode"] == "sandbox" and "messageId" not in result["publish"]


async def test_existing_table_query_and_single_aggregate_publish(monkeypatch):
    for key, value in {"GOOGLE_CLOUD_PROJECT": "sample-project", "VYLKOR_BIGQUERY_TABLE": "ops.daily",
                       "VYLKOR_BIGQUERY_LOCATION": "asia-south1", "VYLKOR_PUBSUB_TOPIC": "reports"}.items():
        monkeypatch.setenv(key, value)
    requests = []
    def provider(request):
        requests.append(request)
        body = json.loads(request.content or "{}")
        assert request.headers["Authorization"] == "Bearer fixture"
        if request.url.host == "pubsub.googleapis.com":
            assert request.url.path.endswith("/projects/sample-project/topics/reports:publish")
            messages = body["messages"]
            assert len(messages) == 1
            event = json.loads(base64.b64decode(messages[0]["data"]))
            assert event["source"] == "bigquery" and event["callMode"] == "live"
            assert event["totals"] == dict(zip(FIELDS, [20, 12, 10, 7, 2000, 3]))
            assert set(event) == {"type", "source", "callMode", "fromUtc", "throughUtc", "totals"}
            return httpx.Response(200, json={"messageIds": ["p-1"]})
        if request.method == "POST":
            assert body["maximumBytesBilled"] == str(10 * 1024 * 1024)
            assert body["useLegacySql"] is False and body["maxResults"] == 1
            assert "SELECT *" not in body["query"] and "`sample-project.ops.daily`" in body["query"]
            assert body["queryParameters"][0]["parameterValue"]["value"] == "2026-12-01"
            return httpx.Response(200, json={"jobComplete": False, "jobReference": {"jobId": "job_1"}})
        assert request.url.path.endswith("/queries/job_1") and request.url.params["location"] == "asia-south1"
        return httpx.Response(200, json={"jobComplete": True, "jobReference": {"jobId": "job_1"},
            "schema": {"fields": [{"name": name, "type": "INTEGER"} for name in FIELDS]},
            "rows": [{"f": [{"v": str(n)} for n in [20, 12, 10, 7, 2000, 3]]}],
            "totalRows": "1", "totalBytesProcessed": "1024"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        result = await export(client, source="bigquery", mode="live", publish=True, day=DAY, token="fixture")
    assert result["query"]["jobId"] == "job_1" and result["publish"]["messageId"] == "p-1"
    assert [r.method for r in requests] == ["POST", "GET", "POST"]


@pytest.mark.parametrize("counts", [
    {"calls": -1}, {"calls": 1, "completed": 2}, {"latencyCount": 0, "latencySum": 20}, {"calls": True}])
def test_invalid_aggregate_values_rejected(counts):
    with pytest.raises(ValueError):
        aggregate({"calls": 0, "completed": 0, "knownOutcomes": 0, "fixed": 0,
                   "latencySum": 0, "latencyCount": 0, **counts})


async def test_bad_table_rejected_before_request(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "sample-project")
    monkeypatch.setenv("VYLKOR_BIGQUERY_TABLE", "ops.`arbitrary`")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request"))) as client:
        with pytest.raises(ValueError, match="VYLKOR_BIGQUERY_TABLE"):
            await export(client, source="bigquery", day=DAY, token="fixture")


async def test_pubsub_uncertain_receipt_never_retries(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "sample-project")
    monkeypatch.setenv("VYLKOR_PUBSUB_TOPIC", "reports")
    count = 0
    def failure(request):
        nonlocal count
        count += 1
        raise httpx.ReadTimeout("lost acknowledgement", request=request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(failure)) as client:
        with pytest.raises(ValueError, match="unknown"):
            await export(client, publish=True, day=DAY, token="fixture")
    assert count == 1


async def test_firestore_message_filters_all_extra_fields(monkeypatch):
    from datetime import UTC, datetime
    import backend.analytics_export as module
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "sample-project")
    class StoredTotals:
        async def totals(self, mode):
            assert mode == "live"
            return {"calls": 8, "completed": 4, "customer": "private", "transcript": "sensitive"}
    monkeypatch.setattr(module, "FirestoreStore", StoredTotals)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request"))) as client:
        result = await export(client, source="firestore", mode="live", day=datetime.now(UTC).date())
    assert result["event"]["source"] == "firestore"
    assert result["event"]["totals"] == dict(zip(FIELDS, [8, 4, 0, 0, 0, 0]))
    assert "private" not in json.dumps(result) and "sensitive" not in json.dumps(result)
