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


@pytest.mark.asyncio
async def test_callback_journal_reuses_only_provider_confirmed_document_versions():
    from backend.storage import callback_journal

    client = MagicMock()
    client.field_path.side_effect = lambda name: name
    client.write_option.side_effect = lambda *, last_update_time: last_update_time
    ref = client.collection.return_value.document.return_value
    ref.get.return_value.to_dict.return_value = None
    ref.get.return_value.update_time = None
    ref.create.return_value.update_time = 101
    ref.update.return_value.update_time = 102
    store = FirestoreStore(client)
    with callback_journal():
        await store.resource("scheduled_callbacks", "one", lambda d: d.update(generation=1, prior="old"))
        def move(row):
            row.pop("prior")
            row.update(generation=2)
        await store.resource("scheduled_callbacks", "one", move)
        await store.resource("scheduled_callbacks", "one", lambda d: d.update(receipt="accepted"))
    ref.get.assert_called_once_with()
    assert ref.update.call_args_list[0].args[0] == {"generation": 2, "prior": firestore.DELETE_FIELD}
    assert [c.kwargs["option"] for c in ref.update.call_args_list] == [101, 102]


@pytest.mark.asyncio
async def test_callback_journal_rechecks_customer_and_generation_after_concurrent_change(monkeypatch):
    from google.api_core.exceptions import FailedPrecondition
    from backend.storage import callback_journal

    client = MagicMock()
    ref = client.collection.return_value.document.return_value
    original = MagicMock(update_time=1, exists=True)
    original.to_dict.return_value = {"generation": 1, "status": "scheduled"}
    moved = MagicMock(update_time=3, exists=True)
    moved.to_dict.return_value = {"generation": 2, "status": "scheduled"}
    ref.get.side_effect = [original, moved]
    ref.update.side_effect = [MagicMock(update_time=2), FailedPrecondition("newer generation")]
    monkeypatch.setattr(firestore, "transactional", lambda commit: commit)
    store = FirestoreStore(client)
    with callback_journal():
        await store.resource("scheduled_callbacks", "one", lambda d: d.update(ready=True))
        def claim(row):
            if row["generation"] != 1:
                raise ValueError("superseded")
            row.update(mail="sending")
        with pytest.raises(ValueError, match="superseded"):
            await store.resource("scheduled_callbacks", "one", claim)
    assert ref.get.call_count == 2
    assert ref.get.call_args.kwargs == {"transaction": client.transaction.return_value}
    client.transaction.return_value.set.assert_not_called()


@pytest.mark.asyncio
async def test_callback_repeat_checks_current_generation_even_when_cached_change_is_a_noop(monkeypatch):
    from backend.storage import callback_journal

    client = MagicMock()
    ref = client.collection.return_value.document.return_value
    empty = MagicMock(update_time=None, exists=False)
    empty.to_dict.return_value = None
    moved = MagicMock(update_time=3, exists=True)
    moved.to_dict.return_value = {"generation": 2, "status": "scheduled"}
    ref.get.side_effect = [empty, moved]
    ref.create.return_value.update_time = 1
    monkeypatch.setattr(firestore, "transactional", lambda commit: commit)
    store = FirestoreStore(client)
    with callback_journal():
        await store.resource("scheduled_callbacks", "one", lambda d: d.update(generation=1, status="scheduled"))
        actual = await store.resource("scheduled_callbacks", "one", lambda d: d.update(status="scheduled"))
    assert actual["generation"] == 2
    client.transaction.return_value.set.assert_not_called()
