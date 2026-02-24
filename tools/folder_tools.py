"""
Folder management tools — Outlook / Exchange edition.

MockFolderManager  — tracks folder assignments in memory (no IMAP).
IMAPFolderManager  — creates Outlook folders and copies emails via IMAP.

Unlike Gmail labels, Outlook folders are true IMAP folders.
We use COPY (not MOVE) so emails remain in INBOX and also appear in the
category folder — mimicking label behaviour without deleting originals.
"""
import logging
from abc import ABC, abstractmethod
from typing import Set

logger = logging.getLogger(__name__)

VALID_FOLDERS = {"ecomm", "financial", "personal"}


class FolderManager(ABC):
    @abstractmethod
    def ensure_folder_exists(self, folder_name: str):
        """Create the folder if it doesn't already exist."""

    @abstractmethod
    def apply_label(self, email_id: str, label: str, imap_uid: str = None):
        """Copy email to the category folder. imap_uid required for real IMAP."""

    @abstractmethod
    def move_to_folder(self, email_id: str, folder_name: str, imap_uid: str = None):
        """Copy email to primary folder (email stays in INBOX too)."""


# ---------------------------------------------------------------------------
# Mock folder manager
# ---------------------------------------------------------------------------

class MockFolderManager(FolderManager):
    """Simulates folder operations locally (no IMAP connection needed)."""

    def __init__(self):
        self._existing_folders: Set[str] = set()

    def ensure_folder_exists(self, folder_name: str):
        if folder_name not in self._existing_folders:
            self._existing_folders.add(folder_name)
            logger.info("[MockFolder] Created folder '%s'.", folder_name)

    def apply_label(self, email_id: str, label: str, imap_uid: str = None):
        logger.info("[MockFolder] Applied folder '%s' to email %s.", label, email_id)

    def move_to_folder(self, email_id: str, folder_name: str, imap_uid: str = None):
        self.ensure_folder_exists(folder_name)
        logger.info("[MockFolder] Copied email %s to folder '%s'.", email_id, folder_name)


# ---------------------------------------------------------------------------
# IMAP folder manager (Outlook)
# ---------------------------------------------------------------------------

class IMAPFolderManager(FolderManager):
    """
    Manages Outlook IMAP folders.

    Folders are created as top-level IMAP folders (e.g. "ecomm", "financial").
    Emails are COPY-ed from INBOX to the folder so they appear in both places.
    This mimics Gmail's label behaviour without removing emails from INBOX.
    """

    def __init__(self, imap_conn):
        self._conn = imap_conn

    def ensure_folder_exists(self, folder_name: str):
        """Create the Outlook folder if it doesn't exist."""
        try:
            status, _ = self._conn.create(folder_name)
            if status == "OK":
                logger.info("[OutlookFolder] Created folder '%s'.", folder_name)
        except Exception:
            # Folder already exists — safe to ignore
            pass

    def apply_label(self, email_id: str, label: str, imap_uid: str = None):
        """
        Copy email to an Outlook folder (adds it to the folder without removing from INBOX).
        Requires the IMAP UID of the message.
        """
        if imap_uid is None:
            logger.warning(
                "[OutlookFolder] No IMAP UID for email %s; skipping folder '%s'.",
                email_id, label,
            )
            return
        self.ensure_folder_exists(label)
        try:
            self._conn.select("INBOX")
            self._conn.uid("copy", imap_uid.encode(), label)
            logger.info(
                "[OutlookFolder] Copied email %s to folder '%s' (uid=%s).",
                email_id, label, imap_uid,
            )
        except Exception as exc:
            logger.error(
                "Failed to copy email %s to folder '%s': %s", email_id, label, exc
            )

    def move_to_folder(self, email_id: str, folder_name: str, imap_uid: str = None):
        """Copy email to the primary folder (email stays visible in INBOX too)."""
        self.apply_label(email_id, folder_name, imap_uid)


# ---------------------------------------------------------------------------
# Microsoft Graph folder manager
# ---------------------------------------------------------------------------

class GraphFolderManager(FolderManager):
    """
    Manages Outlook mail folders via Microsoft Graph API.

    apply_label  — no-op; category tags are already persisted in the DB and
                   visible in the dashboard. Avoids duplicates in Outlook.
    move_to_folder — uses Graph /move to move the email out of Inbox and into
                     its primary category folder (ecomm / financial / personal /
                     custom). One email → one folder, inbox stays clean.
    """

    GRAPH_BASE = "https://graph.microsoft.com/v1.0"

    def __init__(self, oauth2_manager):
        self._oauth2_manager = oauth2_manager
        self._folder_id_cache: dict = {}  # displayName -> folder_id

    def _headers(self) -> dict:
        token = self._oauth2_manager.get_access_token()
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _get_or_create_folder(self, folder_name: str):
        import requests

        if folder_name in self._folder_id_cache:
            return self._folder_id_cache[folder_name]

        resp = requests.get(
            f"{self.GRAPH_BASE}/me/mailFolders",
            headers=self._headers(),
            params={"$filter": f"displayName eq '{folder_name}'"},
        )
        if resp.ok:
            folders = resp.json().get("value", [])
            if folders:
                folder_id = folders[0]["id"]
                self._folder_id_cache[folder_name] = folder_id
                return folder_id

        resp = requests.post(
            f"{self.GRAPH_BASE}/me/mailFolders",
            headers=self._headers(),
            json={"displayName": folder_name},
        )
        if resp.ok:
            folder_id = resp.json()["id"]
            self._folder_id_cache[folder_name] = folder_id
            logger.info("[GraphFolder] Created folder '%s'.", folder_name)
            return folder_id

        logger.error("[GraphFolder] Failed to create folder '%s': %s", folder_name, resp.text)
        return None

    def ensure_folder_exists(self, folder_name: str):
        self._get_or_create_folder(folder_name)

    def apply_label(self, email_id: str, label: str, imap_uid: str = None):
        # Categories are stored in the DB; the actual Outlook folder move is
        # handled exclusively by move_to_folder to avoid duplicates.
        pass

    def move_to_folder(self, email_id: str, folder_name: str, imap_uid: str = None):
        """Move email from its current location into the primary category folder."""
        import requests

        if imap_uid is None:
            logger.warning(
                "[GraphFolder] No graph_id for email %s; skipping move to '%s'.", email_id, folder_name
            )
            return

        folder_id = self._get_or_create_folder(folder_name)
        if not folder_id:
            return

        resp = requests.post(
            f"{self.GRAPH_BASE}/me/messages/{imap_uid}/move",
            headers=self._headers(),
            json={"destinationId": folder_id},
        )
        if resp.ok:
            logger.info("[GraphFolder] Moved email %s to folder '%s'.", email_id, folder_name)
        else:
            logger.error(
                "[GraphFolder] Failed to move email %s to '%s': %s", email_id, folder_name, resp.text
            )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def get_folder_manager(imap_conn=None, oauth2_manager=None) -> FolderManager:
    import config

    if config.MOCK_MODE:
        return MockFolderManager()
    if oauth2_manager is not None:
        return GraphFolderManager(oauth2_manager)
    if imap_conn is None:
        raise ValueError("IMAP connection or OAuth2 manager required for non-mock folder manager.")
    return IMAPFolderManager(imap_conn)
