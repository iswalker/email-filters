import base64

from email_filters.triage import (
    criteria_to_query,
    extract_body,
    html_to_text,
    modification,
    summarize_message,
    tidy,
)


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def part(mime, text, **extra):
    return {"mimeType": mime, "body": {"data": b64(text)}, **extra}


def test_html_to_text_skips_scripts_and_keeps_blocks():
    html = "<html><head><title>x</title><style>p{}</style></head><body><p>Hello</p><div>World<br>!</div><script>bad()</script></body></html>"
    text = tidy(html_to_text(html), 1000)
    assert [l for l in text.splitlines() if l] == ["Hello", "World", "!"]


def test_tidy_shortens_links_strips_padding_and_truncates():
    raw = "Order shipped‌‌ ͏\nTrack: https://click.example.com/a/b?c=" + "x" * 300 + "\n\n\n\nBye"
    assert tidy(raw, 1000) == "Order shipped\nTrack: [link:click.example.com]\n\nBye"
    long = tidy("word " * 100, 20)
    assert long.startswith("word word") and "truncated" in long


def test_extract_body_prefers_substantial_plain_text():
    payload = {"mimeType": "multipart/alternative", "parts": [
        part("text/plain", "Your autoship date was updated to Jan 5. Thanks for shopping with us!"),
        part("text/html", "<p>HTML version</p>"),
    ]}
    assert extract_body(payload, 1000).startswith("Your autoship date")


def test_extract_body_falls_back_to_html_when_plain_is_a_stub():
    payload = {"mimeType": "multipart/alternative", "parts": [
        part("text/plain", "View in browser"),
        part("text/html", "<h1>Big sale</h1><p>50% off everything today only</p>"),
    ]}
    assert extract_body(payload, 1000).split() == ["Big", "sale", "50%", "off", "everything", "today", "only"]


def test_extract_body_ignores_attachments_and_nesting():
    payload = {"mimeType": "multipart/mixed", "parts": [
        {"mimeType": "multipart/related", "parts": [part("text/plain", "x" * 50)]},
        part("text/plain", "ATTACHED NOTES", filename="notes.txt"),
    ]}
    assert extract_body(payload, 1000) == "x" * 50


def test_summarize_message():
    msg = {"id": "m1", "threadId": "t1", "snippet": "hi", "labelIds": ["INBOX", "Label_9"],
           "payload": {"headers": [
               {"name": "From", "value": "Shop <deals@shop.com>"},
               {"name": "Subject", "value": "Sale"},
               {"name": "List-Unsubscribe", "value": "<mailto:u@shop.com>"}],
               "mimeType": "text/plain", "body": {"data": b64("Everything is on sale today, wow")}}}
    s = summarize_message(msg, {"Label_9": "Create Filter"}, 100)
    assert s["from"] == "Shop <deals@shop.com>" and s["subject"] == "Sale"
    assert s["is_bulk"] is True and s["labels"] == ["Create Filter", "INBOX"]
    assert s["body"] == "Everything is on sale today, wow"


def test_criteria_to_query():
    q = criteria_to_query({"from": "a@x.com OR b@x.com", "subject": "your order",
                           "query": "shipped OR delivered", "negated_query": "refund",
                           "has_attachment": True, "size": 100, "size_comparison": "larger"})
    assert q == ("from:(a@x.com OR b@x.com) subject:(your order) (shipped OR delivered) "
                 "-(refund) has:attachment larger:100")


def test_modification_trash_also_leaves_inbox():
    assert modification({"addLabelIds": ["TRASH"]}) == (["TRASH"], ["INBOX"])
    assert modification({"addLabelIds": ["Label_1"], "removeLabelIds": ["INBOX"]}) == (
        ["Label_1"], ["INBOX"])


def test_extract_body_converts_html_mislabelled_as_plain_text():
    html = ('<?xml version="1.0"?><!DOCTYPE html><html><head><title>t</title><style>p{}</style></head>'
            "<body><p>Your order has been executed.</p><p>Shares: 3</p></body></html>")
    payload = {"mimeType": "text/plain", "body": {"data": b64(html)}}
    assert extract_body(payload, 1000).split() == ["Your", "order", "has", "been", "executed.", "Shares:", "3"]
