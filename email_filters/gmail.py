"""Thin Gmail API layer (OAuth + filters + labels)."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CREDENTIALS = ROOT / "config" / "credentials.json"  # OAuth client (Desktop app)
TOKEN = ROOT / "config" / "token.json"  # created on first login
SCOPES = [
    "https://www.googleapis.com/auth/gmail.settings.basic",  # filters
    "https://www.googleapis.com/auth/gmail.labels",  # create labels
]


def get_service():
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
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


def list_labels(svc) -> list[dict]:
    return svc.users().labels().list(userId="me").execute().get("labels", [])


def create_label(svc, name: str) -> dict:
    body = {
        "name": name,
        "labelListVisibility": "labelShow",
        "messageListVisibility": "show",
    }
    return svc.users().labels().create(userId="me", body=body).execute()


def list_filters(svc) -> list[dict]:
    res = svc.users().settings().filters().list(userId="me").execute()
    return res.get("filter", [])


def create_filter(svc, body: dict) -> dict:
    return svc.users().settings().filters().create(userId="me", body=body).execute()


def delete_filter(svc, filter_id: str) -> None:
    svc.users().settings().filters().delete(userId="me", id=filter_id).execute()
