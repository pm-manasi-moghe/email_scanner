"""
Responder Agent — Outlook Email Scanner

Responsibilities:
1. Accept a categorised email dict.
2. Call the LLM generate_reply tool to decide on a reply strategy.
3. For draft_reply: save the draft to DB (status=pending), never send.
4. For draft_reply: also save the draft to Outlook's Drafts folder via IMAP APPEND.
5. For defer_to_human: update email needs_attention flag in DB.
6. Return a result dict.

Constraint: NEVER send any email. All drafts remain in 'pending' state
until the user manually approves them via the dashboard.
"""
import logging
from typing import Dict, Any, Optional

from database import db
from tools import llm_tools

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# DSR templated responses (identical to Gmail scanner)
# ---------------------------------------------------------------------------

_DSR_ACKNOWLEDGEMENT_TEMPLATE = """\
Dear {salutation},

Thank you for submitting your Data Subject Request (DSR).

We have received your request and are pleased to confirm that we have all the \
information required to proceed. Please allow us up to 20 working days to process \
your request. We will contact you once it has been fulfilled.

If you have any questions in the meantime, please do not hesitate to reach out.

Kind regards,
Privacy & Compliance Team
"""

_DSR_MISSING_AUTH_LETTER_TEMPLATE = """\
Dear {salutation},

Thank you for submitting a Data Subject Request (DSR) on behalf of a data subject.

To authenticate and process this request, we require a signed authorisation letter \
confirming that the data subject has authorised you to act on their behalf. \
The letter should include:

  • Full name of the data subject
  • Full name and contact details of the authorised agent (you)
  • Scope of the authorisation (e.g. right to access, right to erasure)
  • Date and signature of the data subject

Please reply to this email with the authorisation letter attached. Once received, \
we will be happy to proceed with the request.

Kind regards,
Privacy & Compliance Team
"""

_DSR_MISSING_IDENTIFIERS_TEMPLATE = """\
Dear {salutation},

Thank you for submitting your Data Subject Request (DSR).

Unfortunately, we are unable to proceed without valid identifying information. \
To action your request, please reply to this email with the following:

  • Identifiers to Delete — please provide the type and value of each identifier \
(for example: Cookie ID, Device ID, IP Address)

Once we have received the required information, we will process your request \
within the legally required timeframe.

Kind regards,
Privacy & Compliance Team
"""

_DSR_ACKNOWLEDGED_REASON = (
    "DSR acknowledged — 20-working-day SLA confirmed. "
    "Flagged for processing via DSR tool ({sender_type})."
)


def _salutation(sender: str) -> str:
    """Extract first-name from sender display name, falling back to Sir/Madam."""
    name_part = sender.split("<")[0].strip().strip('"').strip("'")
    if name_part and name_part.replace(" ", "").isalpha():
        return name_part.split()[0]
    return "Sir/Madam"


def _dsr_acknowledgement_template(sender: str) -> str:
    return _DSR_ACKNOWLEDGEMENT_TEMPLATE.format(salutation=_salutation(sender))


def _dsr_auth_letter_template(sender: str) -> str:
    return _DSR_MISSING_AUTH_LETTER_TEMPLATE.format(salutation=_salutation(sender))


def _dsr_missing_template(sender: str) -> str:
    return _DSR_MISSING_IDENTIFIERS_TEMPLATE.format(salutation=_salutation(sender))


# ---------------------------------------------------------------------------
# Eligibility gates
# ---------------------------------------------------------------------------

_PERSONAL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com",
    "hotmail.com", "outlook.com", "live.com", "msn.com",
    "icloud.com", "me.com", "mac.com",
    "protonmail.com", "proton.me",
    "aol.com",
}

_NOREPLY_PATTERNS = (
    "noreply", "no-reply", "donotreply", "do-not-reply",
    "newsletter", "promotions", "mailer", "notifications",
    "automated", "bounce",
)

_OTP_KEYWORDS = (
    "otp", "one-time password", "one time password", "verification code",
    "your code is", "your otp", "login code", "sign-in code", "auth code",
    "authentication code", "2fa code", "two-factor", "2-factor",
    "reset your password", "password reset", "forgot password",
    "confirm your email", "verify your email", "account verification",
)


def _reply_eligible(categories: list, sender: str, requires_reply: bool) -> tuple[bool, str]:
    """Return (eligible, reason). Enforces hard gates before any LLM call."""
    # Gate 1: ecomm or financial emails never get a reply
    if "ecomm" in categories or "financial" in categories:
        return False, "ecomm/financial emails do not receive auto-replies"

    # Gate 2: promotional / automated senders never get a reply
    sender_lower = sender.lower()
    if any(p in sender_lower for p in _NOREPLY_PATTERNS):
        return False, "promotional or automated sender — no reply needed"

    # Gate 3: allow if sender is a personal email domain
    domain = sender_lower.split("@")[-1].strip(">").strip()
    if domain in _PERSONAL_DOMAINS:
        return True, "personal email domain"

    # Gate 4: allow if categorisation explicitly flagged requires_reply
    if requires_reply:
        return True, "email explicitly warrants a reply"

    return False, "sender is not a personal address and no reply was explicitly required"


class ResponderAgent:
    def __init__(self, outlook_source=None):
        """
        outlook_source: an IMAPEmailSource instance (optional).
        When provided, draft replies are also saved to Outlook's Drafts folder.
        """
        self.outlook_source = outlook_source

    def _save_to_outlook_drafts(self, sender: str, subject: str, body: str):
        """Helper — saves draft to Outlook Drafts folder if source is connected."""
        if self.outlook_source and hasattr(self.outlook_source, "save_draft_to_outlook"):
            self.outlook_source.save_draft_to_outlook(
                to=sender, subject=f"Re: {subject}", body=body,
            )

    def process(self, email: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Decide on a reply strategy and save draft (if applicable).

        Returns a result dict:
          {
            action: 'draft_reply' | 'defer_to_human' | 'no_reply_needed',
            draft_id: str | None,
            is_critical: bool,
            reason: str | None,
            priority: str,
          }
        """
        email_id    = email["id"]
        subject     = email.get("subject", "")
        sender      = email.get("sender", "")
        body        = email.get("body", "")
        categories  = email.get("categories", [])
        is_critical_from_categoriser = email.get("is_critical", False)

        logger.info(
            "Responder processing email '%s' (categories=%s)...", subject, categories
        )

        # === DSR handling (highest priority — runs before all other gates) ===
        dsr_detected = email.get("dsr_detected", False)
        if dsr_detected:
            dsr_sender_type      = email.get("dsr_sender_type", "unknown")
            dsr_has_identifiers  = email.get("dsr_has_valid_identifiers", False)
            dsr_has_auth_letter  = email.get("dsr_has_auth_letter", False)
            logger.info(
                "DSR detected for '%s': sender_type=%s, has_identifiers=%s, has_auth_letter=%s",
                subject, dsr_sender_type, dsr_has_identifiers, dsr_has_auth_letter,
            )

            # Case: Authorized agent without auth letter — ask for letter first
            if dsr_sender_type == "authorized_agent" and not dsr_has_auth_letter:
                draft_content = _dsr_auth_letter_template(sender)
                draft_id = db.insert_draft(
                    email_id=email_id,
                    draft_content=draft_content,
                    tone="formal",
                    key_points=["Authorization letter required before DSR can be processed"],
                    is_critical=True,
                    criticality_reason="DSR from authorized agent — no authorization letter provided",
                    priority="high",
                )
                self._save_to_outlook_drafts(sender, subject, draft_content)
                logger.info("DSR agent missing auth letter — draft created (draft_id=%s)", draft_id)
                return {
                    "action": "draft_reply",
                    "draft_id": draft_id,
                    "is_critical": True,
                    "reason": "DSR from authorized agent without authorization letter",
                    "priority": "high",
                }

            if not dsr_has_identifiers:
                # No valid identifiers — draft templated reply
                draft_content = _dsr_missing_template(sender)
                draft_id = db.insert_draft(
                    email_id=email_id,
                    draft_content=draft_content,
                    tone="formal",
                    key_points=["Request for valid identifiers to process DSR"],
                    is_critical=True,
                    criticality_reason="DSR without valid identifiers — templated reply drafted",
                    priority="high",
                )
                self._save_to_outlook_drafts(sender, subject, draft_content)
                logger.info("DSR missing identifiers — templated draft created (draft_id=%s)", draft_id)
                return {
                    "action": "draft_reply",
                    "draft_id": draft_id,
                    "is_critical": True,
                    "reason": "DSR without valid identifiers — templated reply requesting details",
                    "priority": "high",
                }
            else:
                # Valid identifiers present — draft acknowledgement + flag for DSR tool
                reason = _DSR_ACKNOWLEDGED_REASON.format(
                    sender_type=dsr_sender_type.replace("_", " ").title()
                )
                draft_content = _dsr_acknowledgement_template(sender)
                draft_id = db.insert_draft(
                    email_id=email_id,
                    draft_content=draft_content,
                    tone="formal",
                    key_points=["DSR received", "20 working day SLA confirmed"],
                    is_critical=True,
                    criticality_reason=reason,
                    priority="high",
                )
                self._save_to_outlook_drafts(sender, subject, draft_content)
                db.update_email_categorization(
                    email_id=email_id,
                    categories=categories,
                    scores={
                        "ecomm":     email.get("ecomm_score", 0),
                        "financial": email.get("financial_score", 0),
                        "personal":  email.get("personal_score", 0),
                    },
                    folder=email.get("folder", "personal"),
                    needs_attention=True,
                    attention_reason=reason,
                    reasoning=email.get("reasoning", ""),
                )
                logger.info(
                    "DSR with valid identifiers — acknowledgement drafted (draft_id=%s)", draft_id
                )
                return {
                    "action": "draft_reply",
                    "draft_id": draft_id,
                    "is_critical": True,
                    "reason": reason,
                    "priority": "high",
                }

        # === Hard eligibility gates (applied before any LLM call) ===
        requires_reply = email.get("requires_reply", False)
        eligible, gate_reason = _reply_eligible(categories, sender, requires_reply)

        # OTP / password gate — checked here where subject+body are available
        if eligible:
            text = (subject + " " + body).lower()
            if any(kw in text for kw in _OTP_KEYWORDS):
                eligible, gate_reason = False, "OTP or password-related email — no reply needed"

        if not eligible:
            logger.info("Skipping reply for '%s': %s", subject, gate_reason)
            return {
                "action": "no_reply_needed",
                "draft_id": None,
                "is_critical": is_critical_from_categoriser,
                "reason": gate_reason,
                "priority": "low",
            }

        # === Check user-defined category action (overrides LLM if set) ===
        _action_priority = {"defer_to_human": 3, "draft_reply": 2, "no_reply_needed": 1, "auto": 0}
        category_override = None
        category_override_reason = None
        cats_by_slug = {c["slug"]: c for c in db.list_categories()}
        for cat in categories:
            cat_data   = cats_by_slug.get(cat, {})
            cat_action = cat_data.get("action", "auto")
            if cat_action != "auto":
                if category_override is None or _action_priority.get(cat_action, 0) > _action_priority.get(category_override, 0):
                    category_override = cat_action
                    category_override_reason = (
                        cat_data.get("action_description")
                        or f"User-defined action for category '{cat}'"
                    )

        if category_override and category_override == "no_reply_needed":
            logger.info("Category action override for '%s': %s", subject, category_override_reason)
            return {
                "action": "no_reply_needed",
                "draft_id": None,
                "is_critical": is_critical_from_categoriser,
                "reason": category_override_reason,
                "priority": "low",
            }

        # === Call LLM reply tool ===
        reply_result = llm_tools.generate_reply(subject, sender, body, categories)
        action = reply_result.get("action", "no_reply_needed")

        # Apply defer_to_human / draft_reply overrides after LLM
        if category_override in ("defer_to_human", "draft_reply") and action != category_override:
            logger.info(
                "Category action override applied for '%s': %s → %s",
                subject, action, category_override,
            )
            action = category_override
            if not reply_result.get("reason"):
                reply_result["reason"] = category_override_reason

        reply_content = reply_result.get("reply_content")
        tone          = reply_result.get("tone", "formal")
        key_points    = reply_result.get("key_points", [])
        reason        = reply_result.get("reason")
        priority      = reply_result.get("priority", "medium")

        draft_id  = None
        is_critical = is_critical_from_categoriser or (action == "defer_to_human")

        if action == "draft_reply":
            draft_id = db.insert_draft(
                email_id=email_id,
                draft_content=reply_content,
                tone=tone,
                key_points=key_points,
                is_critical=is_critical,
                criticality_reason=reason,
                priority=priority,
            )
            logger.info(
                "Saved draft reply for email '%s' (draft_id=%s, critical=%s).",
                subject, draft_id, is_critical,
            )
            # Also save to Outlook Drafts folder
            self._save_to_outlook_drafts(sender, subject, reply_content)

        elif action == "defer_to_human":
            db.update_email_categorization(
                email_id=email_id,
                categories=categories,
                scores={
                    "ecomm":     email.get("ecomm_score", 0),
                    "financial": email.get("financial_score", 0),
                    "personal":  email.get("personal_score", 0),
                },
                folder=email.get("folder", "personal"),
                needs_attention=True,
                attention_reason=reason or "Flagged for human review by responder.",
                reasoning=email.get("reasoning", ""),
            )
            logger.info(
                "Email '%s' deferred to human (reason=%s, priority=%s).",
                subject, reason, priority,
            )

        else:
            logger.info("No reply needed for email '%s' (%s).", subject, reason)

        return {
            "action": action,
            "draft_id": draft_id,
            "is_critical": is_critical,
            "reason": reason,
            "priority": priority,
        }
