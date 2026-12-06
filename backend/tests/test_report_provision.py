import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def report(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "infra"))
    import provision_workspace as provision

    page = {"objectId": "p", "slideProperties": {"layoutObjectId": "layout", "masterObjectId": "master",
            "notesPage": {"pageElements": []}}}
    layout, master = {"objectId": "layout"}, {"objectId": "master"}
    original = json.dumps([page, layout, master], sort_keys=True, separators=(",", ":")).encode()
    monkeypatch.setattr(provision, "EMPTY_DRIVE_TITLE_SLIDE", hashlib.sha256(original).hexdigest())
    deck = {"presentationId": "test", "revisionId": "one", "slides": [page], "layouts": [layout], "masters": [master]}
    setup = object.__new__(provision.Setup)
    return setup, deck


@pytest.mark.parametrize("existing", [False, True])
def test_empty_provisioned_default_replaced_with_revision_guard(report, existing):
    setup, deck = report
    managed = [{"objectId": f"vd_page_{i}"} for i in range(4)]
    if existing:
        deck["slides"] = [*managed, *deck["slides"]]
    after = dict(deck, slides=managed if existing else managed[:1])
    setup.api = Mock(side_effect=[deck, {}, after])
    setup.prepare_report_deck("test")
    body = setup.api.call_args_list[1].kwargs["data"]
    assert body["writeControl"] == {"requiredRevisionId": "one"}
    assert body["requests"][-1] == {"deleteObject": {"objectId": "p"}}
    if existing:
        assert len(body["requests"]) == 1
    else:
        assert body["requests"][0]["createSlide"]["objectId"] == "vd_page_0"
        assert [r["insertText"]["objectId"] for r in body["requests"][1:-1]] == ["vd_title_0", "vd_body_0"]


@pytest.mark.parametrize("change", ["notes", "layout", "master", "slide", "other-page"])
def test_custom_content_or_inherited_design_preserved(report, change):
    setup, original = report
    deck = copy.deepcopy(original)
    if change == "notes":
        deck["slides"][0]["slideProperties"]["notesPage"]["pageElements"].append({"shape": {"text": "Private note"}})
    elif change in {"layout", "master"}:
        deck[change + "s"][0]["pageElements"] = [{"image": {"contentUrl": "custom-artwork"}}]
    elif change == "slide":
        deck["slides"][0]["pageElements"] = [{"line": {}}]
    else:
        deck["slides"].insert(0, {"objectId": "customer-page"})
    setup.api = Mock(return_value=deck)
    setup.prepare_report_deck("test")
    assert setup.api.call_count == 1
