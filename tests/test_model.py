import pytest

from email_filters.model import (
    SpecError,
    api_to_spec,
    diff,
    labels_needed,
    normalize,
    spec_to_api,
)

NAME_TO_ID = {"Newsletters": "Label_1", "Receipts": "Label_2", "INBOX": "INBOX"}
ID_TO_NAME = {v: k for k, v in NAME_TO_ID.items()}


def spec(frm="a@example.com", **actions):
    return {"criteria": {"from": frm}, "actions": actions or {"archive": True}}


def test_spec_to_api_and_back_round_trips():
    s = {
        "criteria": {"from": "news@example.com", "has_attachment": True},
        "actions": {"labels": ["Newsletters"], "archive": True, "mark_read": True,
                    "forward": "me@example.com"},
    }
    api = spec_to_api(s, NAME_TO_ID)
    assert api["criteria"] == {"from": "news@example.com", "hasAttachment": True}
    assert api["action"]["addLabelIds"] == ["Label_1"]
    assert sorted(api["action"]["removeLabelIds"]) == ["INBOX", "UNREAD"]
    assert api["action"]["forward"] == "me@example.com"
    assert api_to_spec(api, ID_TO_NAME) == normalize(s)


def test_api_to_spec_keeps_unknown_label_ids():
    api = {"criteria": {"query": "x"}, "action": {"addLabelIds": ["Label_99", "STARRED"]}}
    assert api_to_spec(api, {}) == {
        "criteria": {"query": "x"},
        "actions": {"star": True, "labels": ["Label_99"]},
    }


def test_normalize_drops_empty_and_sorts_labels():
    s = {"criteria": {"from": " a@b.com ", "subject": "", "has_attachment": False},
         "actions": {"labels": ["b", "a", "a"], "star": False, "archive": True}}
    assert normalize(s) == {"criteria": {"from": "a@b.com"},
                            "actions": {"labels": ["a", "b"], "archive": True}}


@pytest.mark.parametrize("bad", [
    {"criteria": {}, "actions": {"archive": True}},
    {"criteria": {"from": "a"}, "actions": {}},
    {"criteria": {"bogus": "a"}, "actions": {"archive": True}},
    {"criteria": {"from": "a"}, "actions": {"bogus": True}},
])
def test_normalize_rejects_invalid(bad):
    with pytest.raises(SpecError):
        normalize(bad)


def test_size_requires_comparison():
    s = {"criteria": {"size": 5000000}, "actions": {"trash": True}}
    with pytest.raises(SpecError):
        spec_to_api(s, NAME_TO_ID)
    s["criteria"]["size_comparison"] = "larger"
    assert spec_to_api(s, NAME_TO_ID)["criteria"] == {"size": 5000000, "sizeComparison": "larger"}


def test_labels_needed():
    s = spec(labels=["Newsletters", "Brand New"])
    assert labels_needed(s, NAME_TO_ID) == {"Brand New"}


def test_diff_creates_and_deletes():
    a, b, c = spec("a@x.com"), spec("b@x.com"), spec("c@x.com")
    create, delete, unchanged = diff([a, b], [("1", b), ("2", c)])
    assert create == [a]
    assert delete == [("2", c)]
    assert unchanged == 1


def test_diff_ignores_ordering_and_formatting():
    live = [("1", spec(labels=["b", "a"]))]
    desired = [spec(labels=["a", "b"])]
    assert diff(desired, live) == ([], [], 1)


def test_diff_handles_duplicates():
    a = spec("a@x.com")
    create, delete, unchanged = diff([a], [("1", a), ("2", a)])
    assert create == [] and delete == [("2", a)] and unchanged == 1
    create, delete, unchanged = diff([a, a], [("1", a)])
    assert create == [a] and delete == [] and unchanged == 1
