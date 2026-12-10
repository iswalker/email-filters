"""Pure helpers for the triage workflow: message parsing, queries, backfill actions."""
from __future__ import annotations

import base64
import re
from html.parser import HTMLParser
from urllib.parse import urlparse

URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
# Zero-width / soft-hyphen padding that marketing emails use to fill the preview line.
INVISIBLE_RE = re.compile("[​-‏⁠͏﻿­]")
BLOCK_TAGS = {"p", "br", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6",
              "table", "blockquote"}
SKIP_TAGS = {"script", "style", "head"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self._skip += 1
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts)


def tidy(text: str, limit: int) -> str:
    """Compact text for reading: short links, no padding, collapsed blanks, truncated."""
    text = URL_RE.sub(lambda m: f"[link:{urlparse(m.group(0)).netloc}]", text)
    text = INVISIBLE_RE.sub("", text).replace("\xa0", " ")
    out: list[str] = []
    for line in text.splitlines():
        line = re.sub(r"[ \t]+", " ", line).strip()
        if line:
            out.append(line)
        elif out and out[-1] != "":
            out.append("")
    text = "\n".join(out).strip()
    if len(text) > limit:
        extra = len(text) - limit
        text = text[:limit].rstrip() + f"\n...[truncated {extra} more chars]"
    return text


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _collect(part: dict, found: dict[str, list[str]]) -> None:
    mime = part.get("mimeType", "")
    data = (part.get("body") or {}).get("data")
    if data and mime in ("text/plain", "text/html") and not part.get("filename"):
        found.setdefault(mime, []).append(_decode(data))
    for child in part.get("parts") or []:
        _collect(child, found)


HTML_START_RE = re.compile(r"\s*(<\?xml|<!doctype|<html|<head|<body|<table|<div)", re.I)


def extract_body(payload: dict, limit: int) -> str:
    """Readable body text: the plain part if it has real content, else the HTML part.

    Some senders put HTML source in a part labelled text/plain; that is converted too.
    """
    found: dict[str, list[str]] = {}
    _collect(payload, found)
    raw_plain = "\n".join(found.get("text/plain", []))
    if HTML_START_RE.match(raw_plain):
        raw_plain = html_to_text(raw_plain)
    plain = tidy(raw_plain, 10**9)
    if len(plain) >= 40 or "text/html" not in found:
        return tidy(plain, limit)
    return tidy(html_to_text("\n".join(found["text/html"])), limit)


def header(msg: dict, name: str) -> str | None:
    for h in (msg.get("payload") or {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return None


def summarize_message(msg: dict, id_to_name: dict[str, str], body_chars: int) -> dict:
    """The fields worth reading when deciding how to filter a message."""
    precedence = (header(msg, "precedence") or "").lower()
    return {
        "id": msg["id"],
        "thread_id": msg.get("threadId"),
        "date": header(msg, "date"),
        "from": header(msg, "from"),
        "to": header(msg, "to"),
        "reply_to": header(msg, "reply-to"),
        "subject": header(msg, "subject"),
        "list_id": header(msg, "list-id"),
        "is_bulk": bool(header(msg, "list-unsubscribe")) or precedence in ("bulk", "list", "junk"),
        "labels": sorted(id_to_name.get(i, i) for i in msg.get("labelIds", [])),
        "snippet": msg.get("snippet"),
        "body": extract_body(msg.get("payload") or {}, body_chars),
    }


def criteria_to_query(criteria: dict) -> str:
    """Spec criteria -> equivalent Gmail search string (close to, not identical to, how
    Gmail evaluates a filter; used to find which messages a rule covers)."""
    parts = []
    if criteria.get("from"):
        parts.append(f"from:({criteria['from']})")
    if criteria.get("to"):
        parts.append(f"to:({criteria['to']})")
    if criteria.get("subject"):
        parts.append(f"subject:({criteria['subject']})")
    if criteria.get("query"):
        parts.append(f"({criteria['query']})")
    if criteria.get("negated_query"):
        parts.append(f"-({criteria['negated_query']})")
    if criteria.get("has_attachment"):
        parts.append("has:attachment")
    if criteria.get("exclude_chats"):
        parts.append("-in:chats")
    if criteria.get("size"):
        op = "larger" if criteria.get("size_comparison") == "larger" else "smaller"
        parts.append(f"{op}:{criteria['size']}")
    return " ".join(parts)


def modification(api_action: dict) -> tuple[list[str], list[str]]:
    """Filter action -> (labels to add, labels to remove) for already-delivered mail."""
    add = list(api_action.get("addLabelIds", []))
    remove = list(api_action.get("removeLabelIds", []))
    if "TRASH" in add and "INBOX" not in remove:
        remove.append("INBOX")
    return add, remove
