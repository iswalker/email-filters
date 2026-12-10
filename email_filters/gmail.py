"""Thin Gmail API layer (OAuth, filters, labels, messages)."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CREDENTIALS = ROOT / "config" / "credentials.json"  # OAuth client (Desktop app)
TOKEN = ROOT / "config" / "token.json"  # created on first login
SCOPES = [
    "https://www.googleapis.com/auth/gmail.settings.basic",  # filters
    # Read mail, change labels / archive / trash. Cannot permanently delete.
    "https://www.googleapis.com/auth/gmail.modify",
]


# Gmail rate-limits per user per minute. The client library retries 403 rateLimitExceeded,
# 429 and 5xx with exponential backoff (up to ~a minute per wait at the high end).
RETRIES = 8


def _token_has_scopes() -> bool:
    try:
        granted = set(json.loads(TOKEN.read_text(encoding="utf-8")).get("scopes") or [])
    except (OSError, ValueError):
        return False
    return set(SCOPES) <= granted


def get_service():
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if TOKEN.exists():
        if _token_has_scopes():
            creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
        else:
            print("Saved login lacks the permissions this version needs; signing in again.")
    if creds and not creds.valid and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            creds = None  # revoked/expired: fall through to a fresh login
    if not creds or not creds.valid:
        if not CREDENTIALS.exists():
            raise SystemExit(
                f"Missing {CREDENTIALS}.\nCreate an OAuth client (Desktop app) and save "
                "its JSON there. See the README, 'Gmail API setup'."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES)
        creds = flow.run_local_server(port=0)
        TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


# --- labels -----------------------------------------------------------------

def list_labels(svc) -> list[dict]:
    return svc.users().labels().list(userId="me").execute(num_retries=RETRIES).get("labels", [])


def create_label(svc, name: str) -> dict:
    body = {
        "name": name,
        "labelListVisibility": "labelShow",
        "messageListVisibility": "show",
    }
    return svc.users().labels().create(userId="me", body=body).execute(num_retries=RETRIES)


# --- filters ----------------------------------------------------------------

def list_filters(svc) -> list[dict]:
    res = svc.users().settings().filters().list(userId="me").execute(num_retries=RETRIES)
    return res.get("filter", [])


def create_filter(svc, body: dict) -> dict:
    return svc.users().settings().filters().create(userId="me", body=body).execute(num_retries=RETRIES)


def delete_filter(svc, filter_id: str) -> None:
    svc.users().settings().filters().delete(userId="me", id=filter_id).execute(num_retries=RETRIES)


# --- messages ---------------------------------------------------------------

def list_message_ids(svc, *, label_ids=None, q=None, include_spam_trash=False) -> list[str]:
    """All message ids matching the label ids (AND) and Gmail search query `q`."""
    ids: list[str] = []
    page_token = None
    while True:
        kwargs = {"userId": "me", "maxResults": 500, "includeSpamTrash": include_spam_trash}
        if label_ids:
            kwargs["labelIds"] = list(label_ids)
        if q:
            kwargs["q"] = q
        if page_token:
            kwargs["pageToken"] = page_token
        res = svc.users().messages().list(**kwargs).execute(num_retries=RETRIES)
        ids += [m["id"] for m in res.get("messages", [])]
        page_token = res.get("nextPageToken")
        if not page_token:
            return ids


def get_message(svc, message_id: str, fmt: str = "full") -> dict:
    return svc.users().messages().get(userId="me", id=message_id, format=fmt).execute(num_retries=RETRIES)


def batch_modify(svc, ids: list[str], add: list[str], remove: list[str]) -> None:
    if not ids or not (add or remove):
        return
    for i in range(0, len(ids), 1000):
        body = {"ids": ids[i : i + 1000], "addLabelIds": add, "removeLabelIds": remove}
        svc.users().messages().batchModify(userId="me", body=body).execute(num_retries=RETRIES)
