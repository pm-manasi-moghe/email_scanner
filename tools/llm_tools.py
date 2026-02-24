"""
LLM client wrapper.

Uses the OpenAI-compatible API (custom base_url from .env).
Falls back to rule-based logic when the LLM is unavailable.
Same LLM configuration as the Gmail scanner.
"""
import json
import logging
from typing import Dict, Any

from openai import OpenAI, OpenAIError

import config

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# OpenAI tool definitions used by agents
# ---------------------------------------------------------------------------

CATEGORIZE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "categorize_email",
            "description": (
                "Match an email against user-defined categories and flag compliance issues. "
                "Only assign categories from the provided list — do not invent new ones."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "matched_categories": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Slugs of user-defined categories that match this email. "
                            "ONLY use slugs from the provided category list. "
                            "Return an empty list if no categories match."
                        ),
                    },
                    "reasoning": {
                        "type": "string",
                        "description": "Explanation of which categories matched and why, or why none matched.",
                    },
                    "requires_reply": {
                        "type": "boolean",
                        "description": "True if this email warrants a reply from the recipient.",
                    },
                    "is_critical": {
                        "type": "boolean",
                        "description": "True if this email needs urgent human attention.",
                    },
                    "criticality_reason": {
                        "type": "string",
                        "description": "Required when is_critical=true. Reason for flagging.",
                    },
                    "dsr_detected": {
                        "type": "boolean",
                        "description": "True if this email is a Data Subject Request (DSR/DSAR) under GDPR, CCPA, or similar regulation.",
                    },
                    "dsr_sender_type": {
                        "type": "string",
                        "enum": ["authorized_agent", "individual", "publisher", "unknown"],
                        "description": "Type of DSR sender.",
                    },
                    "dsr_has_valid_identifiers": {
                        "type": "boolean",
                        "description": "True if the DSR email contains sufficient identifiers to process the request.",
                    },
                    "dsr_has_auth_letter": {
                        "type": "boolean",
                        "description": "Only relevant when dsr_sender_type=authorized_agent. True if the email includes or references a signed authorization letter.",
                    },
                    "suggested_category_slug": {
                        "type": "string",
                        "description": (
                            "Only when matched_categories is empty AND the email clearly belongs to a topic "
                            "not covered by any existing category: suggest a concise lowercase slug "
                            "(e.g. 'it-alerts', 'hr', 'legal', 'marketing', 'recruitment'). "
                            "Leave empty string if any existing category is even a partial match."
                        ),
                    },
                    "suggested_category_name": {
                        "type": "string",
                        "description": "Human-readable name for the suggested category. Required when suggested_category_slug is non-empty.",
                    },
                },
                "required": [
                    "matched_categories", "reasoning", "requires_reply",
                    "is_critical", "dsr_detected",
                ],
            },
        },
    }
]

REPLY_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "draft_reply",
            "description": "Create a professional draft reply for this email.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reply_content": {"type": "string", "description": "Full text of the draft reply."},
                    "tone": {
                        "type": "string",
                        "enum": ["formal", "friendly", "urgent"],
                        "description": "Tone of the reply.",
                    },
                    "key_points": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Key points addressed in the reply.",
                    },
                },
                "required": ["reply_content", "tone", "key_points"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "defer_to_human",
            "description": (
                "Flag the email for human review instead of generating an auto-reply. "
                "Use for legal, regulatory, complaint, DSAR, or ambiguous emails."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string", "description": "Why human review is required."},
                    "priority": {
                        "type": "string",
                        "enum": ["high", "medium", "low"],
                        "description": "Priority level for human review.",
                    },
                },
                "required": ["reason", "priority"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "no_reply_needed",
            "description": "Mark that this email does not require any reply.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string", "description": "Why no reply is needed."}
                },
                "required": ["reason"],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# LLM client
# ---------------------------------------------------------------------------

def _get_client() -> OpenAI:
    return OpenAI(
        api_key=config.OPENAI_API_KEY,
        base_url=config.OPENAI_BASE_URL,
        timeout=10.0,
        max_retries=1,
    )


def _build_golden_dataset_context(user_categories: list) -> str:
    if not user_categories:
        return "\n\nNo user-defined categories are configured. Return matched_categories=[]."
    lines = ["\n\nAvailable categories (ONLY use slugs from this list in matched_categories):"]
    for c in user_categories:
        kws = c.get("keywords", [])
        kw_str = ", ".join(kws) if kws else "none specified"
        patterns = c.get("sender_patterns", [])
        pat_str = ", ".join(patterns) if patterns else "none"
        desc = c.get("description", "")
        lines.append(
            f"- [{c['slug']}] {c['name']}: {desc}. "
            f"Keywords: {kw_str}. Sender patterns: {pat_str}."
        )
    existing_slugs = ", ".join(c["slug"] for c in user_categories)
    lines.append(
        f"\nValid slugs: {existing_slugs}. "
        "Do NOT return any slug not in this list. "
        "If no category fits, return matched_categories=[] and optionally set suggested_category_slug."
    )
    return "\n".join(lines)


def _build_feedback_context(feedback_examples: list) -> str:
    """Format past user corrections as few-shot learning examples for the prompt."""
    if not feedback_examples:
        return ""
    lines = [
        "\n\n--- Learning from past corrections (IMPORTANT: apply these patterns) ---",
        "The following are real emails that were initially mis-classified. "
        "Use them to correct your reasoning for similar emails:",
    ]
    for i, ex in enumerate(feedback_examples, 1):
        subject  = ex.get("subject", "")
        sender   = ex.get("sender", "")
        snippet  = ex.get("body_snippet", "")[:200]
        original = ex.get("original_category", "")
        correct  = ex.get("corrected_category", "")
        lines.append(
            f"\n  Example {i}:"
            f"\n    Subject : {subject}"
            f"\n    From    : {sender}"
            f"\n    Snippet : {snippet}"
            f"\n    ✗ Was classified as : {original}"
            f"\n    ✓ Correct category  : {correct}"
        )
    lines.append(
        "\nApply these corrections to similar future emails. "
        "If you see a pattern match, override your default classification."
    )
    return "\n".join(lines)


def categorize_email(subject: str, sender: str, body: str, user_categories: list = None, rejected_slugs: list = None, feedback_examples: list = None) -> Dict[str, Any]:
    """
    Call LLM to categorise an email.
    Falls back to rule-based scoring if LLM is unavailable.
    """
    golden_context = _build_golden_dataset_context(user_categories or [])
    if rejected_slugs:
        golden_context += (
            f"\n\nNever suggest these rejected categories: {', '.join(rejected_slugs)}. "
            "Do not use them in suggested_category_slug."
        )
    golden_context += _build_feedback_context(feedback_examples or [])
    try:
        client = _get_client()
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an email categorisation assistant. "
                    "Your ONLY job is to match incoming emails against the user-defined category list below. "
                    "Return matched_categories containing slugs of categories that fit this email. "
                    "Return an empty list if no category matches — do NOT invent or assume categories.\n\n"
                    "Rules:\n"
                    "1. ONLY use slugs from the provided category list. Never return a slug not in that list.\n"
                    "2. Match based on the category description, keywords, and sender patterns.\n"
                    "3. An email can match multiple categories if it genuinely fits more than one.\n"
                    "4. If a category named 'other' exists in the list, use it as the fallback for any email "
                    "that does not clearly fit a more specific category. Prefer 'other' over leaving matched_categories empty.\n"
                    "5. Only return matched_categories=[] (and suggest a new slug) when the email topic is "
                    "clearly not covered by ANY existing category including 'other'.\n"
                    "6. Flag is_critical=true for: legal notices, DSARs, regulatory emails, complaints, fraud alerts.\n\n"
                    "DSR detection rules:\n"
                    "- Set dsr_detected=true if the email is a Data Subject Request (access, deletion, "
                    "portability, rectification, objection) under GDPR, CCPA, or similar.\n"
                    "- dsr_sender_type: 'authorized_agent' if acting on behalf of another person; "
                    "'individual' if the data subject themselves; 'publisher' if a business entity; 'unknown' otherwise.\n"
                    "- dsr_has_valid_identifiers=true only if the email contains: full name AND one of "
                    "(email address, customer/account ID, order reference, date of birth).\n"
                    "- dsr_has_auth_letter=true only when dsr_sender_type=authorized_agent AND the email "
                    "mentions or attaches a signed authorization letter."
                    + golden_context
                ),
            },
            {
                "role": "user",
                "content": f"Subject: {subject}\nFrom: {sender}\n\n{body}",
            },
        ]
        response = client.chat.completions.create(
            model=config.OPENAI_MODEL,
            messages=messages,
            tools=CATEGORIZE_TOOLS,
            tool_choice={"type": "function", "function": {"name": "categorize_email"}},
            temperature=0.1,
        )
        tool_call = response.choices[0].message.tool_calls[0]
        result = json.loads(tool_call.function.arguments)
        result.setdefault("matched_categories", [])
        result.setdefault("criticality_reason", None)
        result.setdefault("dsr_detected", False)
        result.setdefault("dsr_sender_type", "unknown")
        result.setdefault("dsr_has_valid_identifiers", False)
        result.setdefault("dsr_has_auth_letter", False)
        result.setdefault("suggested_category_slug", "")
        result.setdefault("suggested_category_name", "")
        logger.info("LLM categorised email '%s' -> %s", subject, result)
        return result
    except OpenAIError as exc:
        logger.warning("LLM unavailable (%s), falling back to rule-based scoring.", exc)
        return _rule_based_categorize(subject, body, user_categories or [])
    except Exception as exc:
        logger.warning("LLM call failed (%s), falling back to rule-based scoring.", exc)
        return _rule_based_categorize(subject, body, user_categories or [])


def generate_reply(subject: str, sender: str, body: str, categories: list) -> Dict[str, Any]:
    """
    Call LLM to decide on a reply strategy.
    Falls back to rule-based if LLM unavailable.
    """
    try:
        client = _get_client()
        cat_str = ", ".join(categories) if categories else "unknown"
        messages = [
            {
                "role": "system",
                "content": (
                    "You are an email response assistant for a compliance team. "
                    "Decide the correct action for this email:\n"
                    "1. Use draft_reply ONLY if the email comes from a personal sender and explicitly warrants a response.\n"
                    "2. Use defer_to_human for legal, regulatory, DSAR, fraud, complaint, or ambiguous emails.\n"
                    "3. Use no_reply_needed for: ecomm emails (orders, shipping, retail), "
                    "financial emails (statements, payment alerts, bank notifications), "
                    "promotional or newsletter emails, and any automated notifications.\n\n"
                    "IMPORTANT: Never generate a reply that promises actions you can't confirm. "
                    "Keep all draft replies professional and factual."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Email Category: {cat_str}\n"
                    f"Subject: {subject}\nFrom: {sender}\n\n{body}"
                ),
            },
        ]
        response = client.chat.completions.create(
            model=config.OPENAI_MODEL,
            messages=messages,
            tools=REPLY_TOOLS,
            temperature=0.2,
        )
        tool_call = response.choices[0].message.tool_calls[0]
        func_name = tool_call.function.name
        args = json.loads(tool_call.function.arguments)

        if func_name == "draft_reply":
            return {
                "action": "draft_reply",
                "reply_content": args["reply_content"],
                "tone": args.get("tone", "formal"),
                "key_points": args.get("key_points", []),
                "reason": None,
                "priority": "medium",
            }
        elif func_name == "defer_to_human":
            return {
                "action": "defer_to_human",
                "reply_content": None,
                "tone": None,
                "key_points": [],
                "reason": args["reason"],
                "priority": args.get("priority", "medium"),
            }
        else:
            return {
                "action": "no_reply_needed",
                "reply_content": None,
                "tone": None,
                "key_points": [],
                "reason": args.get("reason", "Automated notification, no reply required."),
                "priority": "low",
            }
    except OpenAIError as exc:
        logger.warning("LLM unavailable (%s), falling back to rule-based reply.", exc)
        return _rule_based_reply(subject, body, categories)
    except Exception as exc:
        logger.warning("LLM reply call failed (%s), falling back to rule-based reply.", exc)
        return _rule_based_reply(subject, body, categories)


# ---------------------------------------------------------------------------
# Rule-based fallbacks
# ---------------------------------------------------------------------------

def _rule_based_categorize(subject: str, body: str, user_categories: list = None) -> Dict[str, Any]:
    text = (subject + " " + body).lower()

    is_critical = any(kw in text for kw in config.CRITICAL_KEYWORDS)
    criticality_reason = (
        "Contains keywords triggering compliance review." if is_critical else None
    )

    _dsr_keywords = (
        "data subject request", "dsar", "dsr", "right to access", "right to erasure",
        "right to deletion", "right to portability", "right to rectification",
        "right to object", "gdpr", "ccpa", "data protection", "article 15", "article 17",
    )
    dsr_detected = any(kw in text for kw in _dsr_keywords)
    dsr_sender_type = "unknown"
    dsr_has_valid_identifiers = False
    dsr_has_auth_letter = False
    if dsr_detected:
        if any(w in text for w in ("authorized agent", "on behalf of", "representative", "attorney")):
            dsr_sender_type = "authorized_agent"
        elif any(w in text for w in ("publisher", "advertiser", "platform")):
            dsr_sender_type = "publisher"
        else:
            dsr_sender_type = "individual"
        _id_keywords = ("account", "customer id", "order", "email", "date of birth", "phone", "user id")
        dsr_has_valid_identifiers = any(kw in text for kw in _id_keywords)
        _auth_keywords = (
            "authorization letter", "authorisation letter", "power of attorney",
            "signed consent", "letter of authorization", "letter of authorisation",
            "authority to act", "acting on behalf", "attached authorization",
        )
        dsr_has_auth_letter = (
            dsr_sender_type == "authorized_agent"
            and any(kw in text for kw in _auth_keywords)
        )

    # Match against user-defined categories via keywords
    matched = []
    for cat in (user_categories or []):
        kws = cat.get("keywords", [])
        if kws and any(kw.lower() in text for kw in kws):
            matched.append(cat["slug"])

    requires_reply = is_critical

    return {
        "matched_categories": matched,
        "reasoning": "Rule-based fallback (LLM unavailable).",
        "requires_reply": requires_reply,
        "is_critical": is_critical,
        "criticality_reason": criticality_reason,
        "dsr_detected": dsr_detected,
        "dsr_sender_type": dsr_sender_type,
        "dsr_has_valid_identifiers": dsr_has_valid_identifiers,
        "dsr_has_auth_letter": dsr_has_auth_letter,
        "suggested_category_slug": "",
        "suggested_category_name": "",
    }


def _rule_based_reply(subject: str, body: str, categories: list) -> Dict[str, Any]:
    text = (subject + " " + body).lower()
    is_critical = any(kw in text for kw in config.CRITICAL_KEYWORDS)

    if is_critical:
        return {
            "action": "defer_to_human",
            "reply_content": None,
            "tone": None,
            "key_points": [],
            "reason": "Compliance/legal keyword detected — requires human review.",
            "priority": "high",
        }

    if "ecomm" in categories or "financial" in categories:
        return {
            "action": "no_reply_needed",
            "reply_content": None,
            "tone": None,
            "key_points": [],
            "reason": "ecomm/financial emails do not receive auto-replies.",
            "priority": "low",
        }

    otp_indicators = [
        "otp", "one-time password", "one time password", "verification code",
        "your code is", "login code", "sign-in code", "auth code",
        "authentication code", "2fa code", "two-factor", "2-factor",
        "reset your password", "password reset", "forgot password",
        "verify your email", "account verification",
    ]
    if any(ind in text for ind in otp_indicators):
        return {
            "action": "no_reply_needed",
            "reply_content": None,
            "tone": None,
            "key_points": [],
            "reason": "OTP or password-related email — no reply needed.",
            "priority": "low",
        }

    no_reply_indicators = [
        "no-reply", "noreply", "do not reply", "automated", "notification",
        "unsubscribe", "newsletter", "promotion",
    ]
    if any(ind in text for ind in no_reply_indicators):
        return {
            "action": "no_reply_needed",
            "reply_content": None,
            "tone": None,
            "key_points": [],
            "reason": "Automated or promotional email — no reply required.",
            "priority": "low",
        }

    if "personal" in categories:
        draft = (
            f"Hi,\n\nThank you for your email regarding '{subject}'.\n\n"
            "We have received your message and will get back to you shortly.\n\n"
            "Best regards,\nCompliance Team"
        )
        return {
            "action": "draft_reply",
            "reply_content": draft,
            "tone": "friendly",
            "key_points": ["Acknowledgement of receipt"],
            "reason": None,
            "priority": "medium",
        }

    return {
        "action": "no_reply_needed",
        "reply_content": None,
        "tone": None,
        "key_points": [],
        "reason": "No reply required.",
        "priority": "low",
    }
