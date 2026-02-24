"""
OAuth2 token manager for Outlook/Microsoft 365 IMAP authentication.

Supports:
  - Device Code Flow  — user visits a URL and enters a code; works for personal
                        Outlook accounts and Microsoft 365 (O365) accounts.
  - Auto-refresh      — uses the stored refresh_token to silently renew access
                        tokens before they expire.

Tokens are persisted in the local SQLite database (oauth_tokens table) so they
survive server restarts.

Required Azure AD App Registration
-----------------------------------
  1. Go to https://portal.azure.com → Azure Active Directory → App registrations.
  2. Create a new registration:
       - Name: Outlook Email Scanner (or any name)
       - Supported account types:
           "Accounts in any organizational directory and personal Microsoft accounts"
           (covers both personal + O365)
       - Redirect URI: leave blank (Device Code Flow does not need one)
  3. Under "API permissions" → Add a permission:
       - Microsoft Graph → Delegated → NOT needed
       - APIs my organisation uses → Office 365 Exchange Online:
           * IMAP.AccessAsUser.All (delegated)
       - Add "offline_access" from Microsoft Graph → Delegated
  4. Copy the Application (client) ID → set as OAUTH2_CLIENT_ID in .env
  5. Tenant ID:
       - For personal + any org accounts: use "common"
       - For a specific org only: use that org's tenant GUID or domain
     → set as OAUTH2_TENANT_ID in .env

Usage (CLI)
-----------
  python main.py oauth2-setup      # One-time interactive device-code flow
  python main.py serve             # Regular server start (auto-refreshes tokens)

Usage (API)
-----------
  POST /auth/oauth2/device-flow/start   → get user_code + verification_uri
  POST /auth/oauth2/device-flow/poll    → complete flow (call after user authenticated)
  GET  /auth/oauth2/status              → token status
  POST /auth/oauth2/revoke              → delete stored tokens
"""
import base64
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

import config

logger = logging.getLogger(__name__)

# Scopes required for Microsoft Graph mail access.
# Mail.ReadWrite — read, create, and move messages.
# Mail.Send      — send messages via /me/sendMail.
# offline_access — receive a refresh token for silent renewal.
GRAPH_SCOPES = [
    "https://graph.microsoft.com/Mail.ReadWrite",
    "https://graph.microsoft.com/Mail.Send",
]

# Buffer before true expiry to trigger a proactive refresh (5 minutes)
_REFRESH_BUFFER_SECONDS = 300


class OutlookOAuth2Manager:
    """
    Manages OAuth2 tokens for Outlook IMAP authentication (XOAUTH2 SASL).

    Thread-safety: each call to get_access_token() reads from/writes to the DB
    atomically via SQLite WAL — safe for concurrent FastAPI background tasks.
    """

    def __init__(self):
        self._client_id = config.OAUTH2_CLIENT_ID
        self._tenant_id = config.OAUTH2_TENANT_ID
        self._username = config.OUTLOOK_USERNAME
        self._msal_app = None
        # Temporary in-memory store for the active device-flow dict (expires ~15 min)
        self._active_device_flow: Optional[Dict] = None

    # ------------------------------------------------------------------
    # MSAL app (lazy init so import errors surface only when OAuth2 used)
    # ------------------------------------------------------------------

    def _get_msal_app(self):
        if self._msal_app is None:
            try:
                import msal
            except ImportError as exc:
                raise RuntimeError(
                    "msal package not installed. Run: pip install msal>=1.26.0"
                ) from exc
            self._msal_app = msal.PublicClientApplication(
                client_id=self._client_id,
                authority=f"https://login.microsoftonline.com/{self._tenant_id}",
            )
        return self._msal_app

    # ------------------------------------------------------------------
    # Public token access
    # ------------------------------------------------------------------

    def get_access_token(self) -> str:
        """
        Return a valid access token, refreshing automatically if expired.

        Raises:
            ValueError  — if no token is stored (oauth2-setup not run yet)
            RuntimeError — if token refresh fails
        """
        from database import db as database

        token_row = database.get_oauth_token(self._username)
        if token_row is None:
            raise ValueError(
                "No OAuth2 token found. Run 'python main.py oauth2-setup' to authenticate "
                "or use POST /auth/oauth2/device-flow/start via the API."
            )

        expires_at = _parse_datetime(token_row["expires_at"])
        now = datetime.now(timezone.utc)

        if now >= expires_at - timedelta(seconds=_REFRESH_BUFFER_SECONDS):
            logger.info("OAuth2 access token expiring soon, refreshing...")
            return self._refresh_access_token(token_row)

        return token_row["access_token"]

    # ------------------------------------------------------------------
    # Device Code Flow (initial setup + re-auth)
    # ------------------------------------------------------------------

    def initiate_device_flow(self) -> Dict:
        """
        Start the Device Code Flow.

        Returns a dict with keys: user_code, verification_uri, message, expires_in.
        The caller should display user_code and verification_uri to the user.
        """
        app = self._get_msal_app()
        flow = app.initiate_device_flow(scopes=GRAPH_SCOPES)
        if "error" in flow:
            raise ValueError(
                f"Failed to start device flow: {flow.get('error_description', flow.get('error'))}"
            )
        self._active_device_flow = flow
        return {
            "user_code":        flow["user_code"],
            "verification_uri": flow["verification_uri"],
            "message":          flow["message"],
            "expires_in":       flow.get("expires_in", 900),
        }

    def poll_device_flow(self) -> Dict:
        """
        Non-blocking poll for device flow completion.

        Returns {"status": "pending"} if the user hasn't authenticated yet,
        or {"status": "complete", "username": ...} on success.
        Raises ValueError on error or if no active flow exists.
        """
        if self._active_device_flow is None:
            raise ValueError("No active device flow. Call initiate_device_flow first.")

        app = self._get_msal_app()
        # MSAL's acquire_token_by_device_flow blocks by default; we use a timeout
        # of 0 to do a single non-blocking poll attempt.
        result = app.acquire_token_by_device_flow(
            self._active_device_flow,
            exit_condition=lambda _flow: True,  # exit immediately after one attempt
        )

        if "error" in result:
            error = result.get("error", "")
            if error == "authorization_pending":
                return {"status": "pending"}
            # Clear flow on terminal errors
            self._active_device_flow = None
            raise ValueError(
                f"Device flow failed: {result.get('error_description', error)}"
            )

        # Success
        self._active_device_flow = None
        self._store_token(result)
        return {"status": "complete", "username": self._username}

    def acquire_token_by_device_flow_blocking(self, flow: Dict) -> Dict:
        """
        Blocking version — used by 'python main.py oauth2-setup' CLI.
        Polls until the user completes auth or the flow expires.
        """
        app = self._get_msal_app()
        result = app.acquire_token_by_device_flow(self._active_device_flow)
        if "error" in result:
            raise ValueError(
                f"OAuth2 device flow failed: {result.get('error_description', result.get('error'))}"
            )
        self._store_token(result)
        return result

    # ------------------------------------------------------------------
    # Token management helpers
    # ------------------------------------------------------------------

    def _refresh_access_token(self, token_row: Dict) -> str:
        refresh_token = token_row.get("refresh_token") or ""
        if not refresh_token:
            raise RuntimeError(
                "No refresh token available. Re-run 'python main.py oauth2-setup' to re-authenticate."
            )
        app = self._get_msal_app()
        result = app.acquire_token_by_refresh_token(
            refresh_token=refresh_token,
            scopes=GRAPH_SCOPES,
        )
        if "error" in result:
            raise RuntimeError(
                f"OAuth2 token refresh failed: {result.get('error_description', result.get('error'))}"
            )
        self._store_token(result)
        return result["access_token"]

    def _store_token(self, token_result: Dict):
        """Persist access + refresh tokens to the DB."""
        from database import db as database

        expires_in = int(token_result.get("expires_in", 3600))
        expires_at = (
            datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        ).isoformat()
        database.upsert_oauth_token(
            username=self._username,
            access_token=token_result["access_token"],
            refresh_token=token_result.get("refresh_token", ""),
            expires_at=expires_at,
            scope=" ".join(GRAPH_SCOPES),
        )
        logger.info(
            "OAuth2 token stored for %s (expires %s)", self._username, expires_at
        )

    # ------------------------------------------------------------------
    # XOAUTH2 SASL string
    # ------------------------------------------------------------------

    def build_xoauth2_string(self, access_token: str) -> bytes:
        """
        Build the base64-encoded XOAUTH2 SASL authentication string.

        Format (per RFC):  base64("user=<email>\\x01auth=Bearer <token>\\x01\\x01")
        """
        raw = f"user={self._username}\x01auth=Bearer {access_token}\x01\x01"
        return base64.b64encode(raw.encode())

    # ------------------------------------------------------------------
    # Revoke / status
    # ------------------------------------------------------------------

    def revoke_stored_token(self):
        """Remove stored OAuth2 tokens from the DB."""
        from database import db as database

        database.delete_oauth_token(self._username)
        self._active_device_flow = None
        logger.info("OAuth2 token revoked for %s", self._username)

    def get_token_status(self) -> Dict:
        """Return a status dict suitable for the API response."""
        from database import db as database

        if not config.OAUTH2_ENABLED:
            return {"oauth2_enabled": False}

        if not self._client_id:
            return {
                "oauth2_enabled": True,
                "configured": False,
                "error": "OAUTH2_CLIENT_ID not set in .env",
            }

        token_row = database.get_oauth_token(self._username)
        if token_row is None:
            return {
                "oauth2_enabled": True,
                "configured": True,
                "has_token": False,
                "username": self._username,
            }

        expires_at = _parse_datetime(token_row["expires_at"])
        now = datetime.now(timezone.utc)
        is_expired = now >= expires_at
        expires_in_seconds = max(0, int((expires_at - now).total_seconds()))

        return {
            "oauth2_enabled":     True,
            "configured":         True,
            "has_token":          True,
            "username":           self._username,
            "expires_at":         token_row["expires_at"],
            "is_expired":         is_expired,
            "expires_in_seconds": expires_in_seconds,
        }


# ------------------------------------------------------------------
# Module-level singleton (created on first import when OAuth2 enabled)
# ------------------------------------------------------------------

def get_manager() -> OutlookOAuth2Manager:
    """Return the module-level OAuth2Manager singleton."""
    return _manager


_manager = OutlookOAuth2Manager()


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _parse_datetime(value: str) -> datetime:
    """Parse an ISO datetime string and ensure it is timezone-aware (UTC)."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt
