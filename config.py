"""
Outlook Email Scanner — Configuration.

All values are loaded from the .env file in this directory.
"""
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# LLM (same as Gmail scanner — same internal API endpoint)
# ---------------------------------------------------------------------------
OPENAI_API_KEY  = os.getenv("OPENAI_API_KEY", "")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
OPENAI_MODEL    = os.getenv("OPENAI_MODEL", "(paid) gpt-4.1")  # MUST NOT be modified

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
DATABASE_PATH = str(Path(__file__).parent / "outlook-emailscanner.db")

# ---------------------------------------------------------------------------
# Mode
# ---------------------------------------------------------------------------
MOCK_MODE = os.getenv("MOCK_MODE", "true").lower() == "true"

# ---------------------------------------------------------------------------
# Outlook IMAP credentials
# ---------------------------------------------------------------------------
OUTLOOK_HOST     = os.getenv("OUTLOOK_HOST", "outlook.office365.com")
OUTLOOK_PORT     = int(os.getenv("OUTLOOK_PORT", "993"))
OUTLOOK_USERNAME = os.getenv("OUTLOOK_USERNAME", "")
OUTLOOK_PASSWORD = os.getenv("OUTLOOK_PASSWORD", "")

# Outlook Drafts folder name (standard IMAP — not [Gmail]/Drafts)
OUTLOOK_DRAFTS_FOLDER = os.getenv("OUTLOOK_DRAFTS_FOLDER", "Drafts")

# Outlook folder to scan for new emails (display name). Defaults to Inbox.
OUTLOOK_SCAN_FOLDER = os.getenv("OUTLOOK_SCAN_FOLDER", "Pavithras mailbox")

# ---------------------------------------------------------------------------
# OAuth2 / Modern Auth (Microsoft Identity Platform)
# When OAUTH2_ENABLED=true the scanner uses XOAUTH2 SASL for IMAP instead of
# the plain username+password login.  App Password auth is the fallback.
#
# Setup:
#   1. Register an Azure AD app at https://portal.azure.com
#   2. Add "IMAP.AccessAsUser.All" (delegated) + "offline_access" permissions
#   3. Copy Application (client) ID → OAUTH2_CLIENT_ID
#   4. Tenant ID: use "common" for personal+org, or your tenant GUID/domain
#   5. Run: python main.py oauth2-setup    (one-time interactive Device Code Flow)
# ---------------------------------------------------------------------------
OAUTH2_ENABLED     = os.getenv("OAUTH2_ENABLED", "false").lower() == "true"
OAUTH2_CLIENT_ID   = os.getenv("OAUTH2_CLIENT_ID", "")
OAUTH2_TENANT_ID   = os.getenv("OAUTH2_TENANT_ID", "common")

# ---------------------------------------------------------------------------
# SMTP (for sending daily summary emails)
# ---------------------------------------------------------------------------
SMTP_HOST     = os.getenv("SMTP_HOST", "smtp.office365.com")
SMTP_PORT     = int(os.getenv("SMTP_PORT", "587"))
SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM     = os.getenv("SMTP_FROM", SMTP_USERNAME)

# ---------------------------------------------------------------------------
# Categorisation thresholds
# ---------------------------------------------------------------------------
LLM_SUGGESTION_THRESHOLD = int(os.getenv("LLM_SUGGESTION_THRESHOLD", "3"))  # Show suggestion after N occurrences

# ---------------------------------------------------------------------------
# Compliance / critical keywords (rule-based fallback)
# ---------------------------------------------------------------------------
CRITICAL_KEYWORDS = [
    "urgent", "legal action", "complaint", "dsar", "data subject request",
    "right to erasure", "right to access", "regulatory", "compliance",
    "lawsuit", "fraud", "breach", "dispute", "unauthorized", "investigation",
    "subpoena", "court order", "gdpr", "ccpa", "data protection authority",
    "cease and desist", "formal notice",
]

# ---------------------------------------------------------------------------
# Rule-based fallback keyword sets
# ---------------------------------------------------------------------------
ECOMM_KEYWORDS = [
    "order", "shipment", "shipping", "delivery", "purchase", "cart",
    "checkout", "refund", "return", "invoice", "amazon", "ebay", "flipkart",
    "shopify", "store", "product", "tracking", "dispatch", "subscription",
    "confirm", "receipt",
]

FINANCIAL_KEYWORDS = [
    "bank", "credit", "debit", "payment", "transfer", "statement", "loan",
    "mortgage", "tax", "bill", "balance", "account", "transaction", "invest",
    "paypal", "wire", "emi", "interest", "premium", "insurance", "fund",
    "salary", "payslip",
]

PERSONAL_KEYWORDS = [
    "hey", "hi", "how are you", "hope you", "catch up", "meet", "dinner",
    "lunch", "family", "friend", "weekend", "holiday", "birthday", "party",
    "invitation", "newsletter", "unsubscribe", "personal",
]
