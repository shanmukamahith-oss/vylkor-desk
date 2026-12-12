from unittest.mock import MagicMock

import pytest
from google.cloud import firestore

from backend.storage import FirestoreStore


@pytest.mark.asyncio
async def test_resource_returns_the_committed_attempt_without_a_second_regional_read(monkeypatch):
    client = MagicMock()
    ref = client.collection.return_value.document.return_value
    snapshot = ref.get.return_value
    snapshot.exists = True
    snapshot.to_dict.side_effect = [{"generation": 1}, {"generation": 2}]
    txn = client.transaction.return_value

    def retry(commit):
        def run(transaction):
            commit(transaction)  # Firestore discarded this attempt after contention.
            return commit(transaction)
        return run

    monkeypatch.setattr(firestore, "transactional", retry)
    result = await FirestoreStore(client).resource(
        "scheduled_callbacks", "example", lambda row: row.update(generation=row["generation"] + 1)
    )
    assert result == {"generation": 3}
    assert ref.get.call_count == 2
    assert all(call.kwargs == {"transaction": txn} for call in ref.get.call_args_list)


@pytest.mark.asyncio
async def test_resource_unchanged_missing_document_still_raises(monkeypatch):
    client = MagicMock()
    client.collection.return_value.document.return_value.get.return_value.exists = False
    monkeypatch.setattr(firestore, "transactional", lambda commit: commit)
    with pytest.raises(KeyError, match="missing"):
        await FirestoreStore(client).resource("scheduled_callbacks", "missing", lambda row: None)
    client.transaction.return_value.set.assert_not_called()
