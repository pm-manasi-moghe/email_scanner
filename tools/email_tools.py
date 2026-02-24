"""
Email source abstraction — Outlook / Exchange edition.

When OAUTH2_ENABLED=true we use Graph only (Microsoft Graph API). We do not use
IMAP with OAuth2; the IMAP path is used only with basic auth / app password.

MockEmailSource    — returns hard-coded mock emails for development/testing.
GraphEmailSource   — reads Outlook via Microsoft Graph API (used when OAuth2 enabled).
IMAPEmailSource    — connects via IMAP with basic auth / app password only (no OAuth2).

Key difference from Gmail:
- Drafts are saved to the "Drafts" folder (not "[Gmail]/Drafts").
- OUTLOOK_HOST is used only for IMAP basic-auth path.
"""
import logging
import os
from abc import ABC, abstractmethod
from datetime import datetime
from typing import List, Dict, Any

import config

logger = logging.getLogger(__name__)


class EmailSource(ABC):
    @abstractmethod
    def fetch_new_emails(self) -> List[Dict[str, Any]]:
        """Return a list of email dicts not yet processed."""

    @abstractmethod
    def mark_processed(self, message_id: str):
        """Optionally mark an email as processed on the source system."""

    def mark_as_read(self, graph_id: str):
        """Mark an email as read on the source system. Optional — no-op by default."""
        pass


# ---------------------------------------------------------------------------
# Mock source
# ---------------------------------------------------------------------------

class MockEmailSource(EmailSource):
    """Returns a static list of mock emails. Useful for development & testing."""

    def __init__(self, emails: List[Dict[str, Any]] = None):
        self._emails = emails or []
        self._processed: set = set()

    def fetch_new_emails(self) -> List[Dict[str, Any]]:
        return [e for e in self._emails if e["message_id"] not in self._processed]

    def mark_processed(self, message_id: str):
        self._processed.add(message_id)


# ---------------------------------------------------------------------------
# Microsoft Graph source (no IMAP needed)
# ---------------------------------------------------------------------------

class GraphEmailSource(EmailSource):
    """
    Reads and manages Outlook email via Microsoft Graph REST API.
    Requires OAUTH2_ENABLED=true and Mail.ReadWrite permission granted.
    No IMAP access needed.
    """

    GRAPH_BASE = "https://graph.microsoft.com/v1.0"

    def __init__(self, username: str, oauth2_manager):
        self.username = username
        self._oauth2_manager = oauth2_manager
        self._graph_id_map: Dict[str, str] = {}  # internetMessageId -> graph_id

    def _headers(self) -> dict:
        token = self._oauth2_manager.get_access_token()
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _get_scan_folder_id(self) -> str:
        """Return the Graph folder ID for the configured scan folder, or 'inbox' as fallback."""
        import requests
        folder_name = config.OUTLOOK_SCAN_FOLDER
        # Well-known names work directly; try display name lookup for custom folders
        resp = requests.get(
            f"{self.GRAPH_BASE}/me/mailFolders",
            headers=self._headers(),
            params={"$filter": f"displayName eq '{folder_name}'"},
        )
        if resp.ok:
            folders = resp.json().get("value", [])
            if folders:
                logger.info("Scanning folder '%s' (id=%s).", folder_name, folders[0]["id"])
                return folders[0]["id"]
        logger.warning("Folder '%s' not found, falling back to Inbox.", folder_name)
        return "inbox"

    def fetch_new_emails(self) -> List[Dict[str, Any]]:
        import re
        import requests

        folder_id = self._get_scan_folder_id()
        url = (
            f"{self.GRAPH_BASE}/me/mailFolders/{folder_id}/messages"
            "?$filter=isRead eq false"
            "&$select=id,subject,from,toRecipients,receivedDateTime,body,internetMessageId"
            "&$top=50"
        )
        resp = requests.get(url, headers=self._headers())
        resp.raise_for_status()
        messages = resp.json().get("value", [])

        emails = []
        for msg in messages:
            sender_info = msg.get("from", {}).get("emailAddress", {})
            name = sender_info.get("name", "")
            addr = sender_info.get("address", "")
            sender = f"{name} <{addr}>" if name else addr

            recipients = msg.get("toRecipients", [])
            recipient = recipients[0]["emailAddress"]["address"] if recipients else ""

            body_obj = msg.get("body", {})
            body = body_obj.get("content", "")
            if body_obj.get("contentType", "").lower() == "html":
                body = re.sub(r"<[^>]+>", " ", body)
                body = re.sub(r"\s+", " ", body).strip()

            graph_id = msg["id"]
            internet_id = msg.get("internetMessageId", graph_id)
            self._graph_id_map[internet_id] = graph_id

            emails.append({
                "message_id":  internet_id,
                "subject":     msg.get("subject", "(No Subject)"),
                "sender":      sender,
                "recipient":   recipient,
                "received_at": msg.get("receivedDateTime", datetime.utcnow().isoformat()),
                "body":        body,
                "raw_headers": {"graph_id": graph_id},
                "imap_uid":    graph_id,  # Graph message ID, used for folder copy ops
            })

        logger.info("Fetched %d unread emails from Outlook (Graph API).", len(emails))
        return emails

    def save_draft_to_outlook(self, to: str, subject: str, body: str):
        import requests

        payload = {
            "subject": subject,
            "body": {"contentType": "Text", "content": body},
            "toRecipients": [{"emailAddress": {"address": to}}],
            "isDraft": True,
        }
        resp = requests.post(
            f"{self.GRAPH_BASE}/me/messages",
            headers=self._headers(),
            json=payload,
        )
        if resp.ok:
            logger.info("Saved draft via Graph API: '%s'", subject)
        else:
            logger.error(
                "Failed to save draft via Graph API: %s %s", resp.status_code, resp.text
            )

    def send_email(self, to: str, subject: str, body: str):
        """Send an email immediately via Graph API sendMail endpoint."""
        import requests

        payload = {
            "message": {
                "subject": subject,
                "body": {"contentType": "Text", "content": body},
                "toRecipients": [{"emailAddress": {"address": to}}],
            },
            "saveToSentItems": True,
        }
        resp = requests.post(
            f"{self.GRAPH_BASE}/me/sendMail",
            headers=self._headers(),
            json=payload,
        )
        if resp.ok:
            logger.info("Email sent via Graph API to '%s': '%s'", to, subject)
        else:
            logger.error("Failed to send email via Graph API: %s %s", resp.status_code, resp.text)
            resp.raise_for_status()

    def mark_processed(self, message_id: str):
        # No-op: email is already moved out of inbox by move_to_folder,
        # so it won't appear in future inbox scans. DB handles deduplication.
        pass

    def mark_as_read(self, graph_id: str):
        """Mark the email as read via Graph API so it stops appearing in unread scans."""
        if not graph_id:
            return
        import requests
        resp = requests.patch(
            f"{self.GRAPH_BASE}/me/messages/{graph_id}",
            headers=self._headers(),
            json={"isRead": True},
        )
        if resp.ok:
            logger.info("[Graph] Marked email %s as read.", graph_id)
        else:
            logger.warning("[Graph] Could not mark email %s as read: %s", graph_id, resp.text)


# ---------------------------------------------------------------------------
# Outlook IMAP source (fallback for basic auth)
# ---------------------------------------------------------------------------

class IMAPEmailSource(EmailSource):
    """
    Connects to Outlook / Exchange via IMAP (SSL, port 993) using basic auth only.

    This path is used only when OAUTH2_ENABLED is false. When OAuth2 is enabled,
    the app uses GraphEmailSource (Microsoft Graph API), not IMAP.

    To connect your Outlook inbox with IMAP (App Password):
      1. Enable IMAP in Outlook settings.
      2. Create an App Password (if MFA is enabled).
      3. Set OUTLOOK_HOST, OUTLOOK_PORT, OUTLOOK_USERNAME, OUTLOOK_PASSWORD in .env.
      4. Set MOCK_MODE=false and OAUTH2_ENABLED=false.

    NOTE: The Sent Items folder is explicitly excluded per project requirements.
    """

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
    ):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self._conn = None

    def connect(self):
        import imaplib
        self._conn = imaplib.IMAP4_SSL(self.host, self.port)
        self._conn.login(self.username, self.password)
        logger.info(
            "Connected to Outlook IMAP at %s (basic auth) as %s", self.host, self.username
        )

    def disconnect(self):
        if self._conn:
            try:
                self._conn.logout()
            except Exception:
                pass

    def fetch_new_emails(self) -> List[Dict[str, Any]]:
        if self._conn is None:
            self.connect()

        import email as email_lib

        self._conn.select("INBOX")
        # Use UID-based search so UIDs remain stable across sessions
        _, data = self._conn.uid("search", None, "UNSEEN")
        uid_list = data[0].split()

        emails = []
        for uid in uid_list:
            _, msg_data = self._conn.uid("fetch", uid, "(RFC822)")
            raw = msg_data[0][1]
            msg = email_lib.message_from_bytes(raw)

            body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    if part.get_content_type() == "text/plain":
                        body = part.get_payload(decode=True).decode(errors="replace")
                        break
            else:
                body = msg.get_payload(decode=True).decode(errors="replace")

            emails.append({
                "message_id": msg.get("Message-ID", uid.decode()),
                "subject":    msg.get("Subject", "(No Subject)"),
                "sender":     msg.get("From", ""),
                "recipient":  msg.get("To", ""),
                "received_at": msg.get("Date", datetime.utcnow().isoformat()),
                "body":       body,
                "raw_headers": dict(msg.items()),
                "imap_uid":   uid.decode(),
            })
        return emails

    def save_draft_to_outlook(self, to: str, subject: str, body: str):
        """
        Append a draft to Outlook's Drafts folder via IMAP APPEND.

        Outlook uses "Drafts" as the standard Drafts folder name.
        Exchange Online may also use a localized name; override via
        OUTLOOK_DRAFTS_FOLDER in .env.
        """
        import email.mime.text
        import imaplib
        import time

        if self._conn is None:
            self.connect()

        drafts_folder = config.OUTLOOK_DRAFTS_FOLDER  # default: "Drafts"

        msg = email.mime.text.MIMEText(body, "plain", "utf-8")
        msg["From"]    = self.username
        msg["To"]      = to
        msg["Subject"] = subject

        try:
            self._conn.append(
                drafts_folder,
                "",
                imaplib.Time2Internaldate(time.time()),
                msg.as_bytes(),
            )
            logger.info("Saved draft to Outlook Drafts (%s): '%s'", drafts_folder, subject)
        except Exception as exc:
            logger.error("Failed to save draft to Outlook Drafts: %s", exc)

    def mark_processed(self, message_id: str):
        # No-op — Outlook IMAP marks messages as \Seen after fetch
        pass


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def get_email_source(mock_emails: List[Dict] = None) -> EmailSource:
    """Return the correct email source based on MOCK_MODE and auth config."""
    if config.MOCK_MODE:
        logger.info("Using MockEmailSource.")
        return MockEmailSource(emails=mock_emails or [])

    host     = config.OUTLOOK_HOST
    port     = config.OUTLOOK_PORT
    username = config.OUTLOOK_USERNAME

    # OAuth2: Graph only (we do not use IMAP with OAuth2)
    if config.OAUTH2_ENABLED:
        if not config.OAUTH2_CLIENT_ID:
            raise ValueError(
                "OAUTH2_ENABLED=true but OAUTH2_CLIENT_ID is not set in .env. "
                "See ARCHITECTURE.md for Azure AD app registration steps."
            )
        if not username:
            raise ValueError(
                "OUTLOOK_USERNAME must be set in .env when using OAuth2."
            )
        from auth.oauth2 import get_manager
        oauth2_manager = get_manager()
        logger.info("Using GraphEmailSource (Microsoft Graph API) for %s.", username)
        return GraphEmailSource(username, oauth2_manager)

    # IMAP with basic auth / app password only (no OAuth2 on IMAP)
    password = config.OUTLOOK_PASSWORD
    if not username or not password:
        raise ValueError(
            "Outlook IMAP credentials not configured. "
            "Set OUTLOOK_USERNAME and OUTLOOK_PASSWORD in .env, "
            "or enable OAuth2 (OAUTH2_ENABLED=true), or set MOCK_MODE=true."
        )

    logger.info("Using IMAPEmailSource (basic auth) for %s@%s.", username, host)
    return IMAPEmailSource(host, port, username, password)
