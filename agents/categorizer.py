"""
Categoriser Agent — Outlook Email Scanner

Responsibilities:
1. Accept an email dict.
2. Call the LLM categorize_email tool to match against user-defined categories.
3. Merge deterministic sender-pattern matches with LLM results.
4. If categories match: move email to primary folder.
5. If no categories match: leave email in original folder; track LLM suggestion.
6. Persist results to the database.
7. Return an enriched email dict.
"""
import logging
from typing import Dict, Any, List

import config
from database import db
from tools import llm_tools
from tools.folder_tools import FolderManager

logger = logging.getLogger(__name__)


class CategoriserAgent:
    def __init__(self, folder_manager: FolderManager):
        self.folder_manager = folder_manager

    def process(self, email: Dict[str, Any]) -> Dict[str, Any]:
        """
        Categorise a single email against user-defined categories.
        If matched: saves results to DB and moves to category folder.
        If unmatched: saves to DB with empty categories, tracks LLM suggestion.
        Returns the email dict enriched with categorisation fields.
        """
        email_id = email["id"]
        subject  = email.get("subject", "")
        sender   = email.get("sender", "")
        body     = email.get("body", "")

        logger.info("Categorising email '%s' (id=%s)...", subject, email_id)

        # Load user-defined categories
        user_categories = db.list_categories()
        approved_categories = [c for c in user_categories if c.get("status") == "approved"]
        rejected_slugs = [c["slug"] for c in user_categories if c.get("status") == "rejected"]
        known_slugs = {c["slug"] for c in approved_categories}

        # Deterministic sender-pattern matching (runs before LLM)
        sender_forced_slugs = []
        sender_lower = sender.lower()
        for cat in approved_categories:
            for pattern in cat.get("sender_patterns") or []:
                if pattern.lower() in sender_lower:
                    sender_forced_slugs.append(cat["slug"])
                    logger.info(
                        "Sender pattern '%s' matched category '%s' for email '%s'.",
                        pattern, cat["slug"], subject,
                    )
                    break

        # Load recent user corrections for few-shot in-context learning
        feedback_examples = db.get_feedback_examples(limit=30)
        if feedback_examples:
            logger.info(
                "Injecting %d feedback examples into LLM prompt for learning.",
                len(feedback_examples),
            )

        # Call LLM — only pass approved categories, pass rejected slugs as blocklist
        llm_result = llm_tools.categorize_email(
            subject, sender, body,
            user_categories=approved_categories,
            rejected_slugs=rejected_slugs,
            feedback_examples=feedback_examples,
        )

        llm_matched    = llm_result.get("matched_categories", [])
        reasoning      = llm_result.get("reasoning", "")
        is_critical    = llm_result.get("is_critical", False)
        criticality_reason = llm_result.get("criticality_reason")
        requires_reply = llm_result.get("requires_reply", False)
        dsr_detected   = llm_result.get("dsr_detected", False)
        dsr_sender_type = llm_result.get("dsr_sender_type", "unknown")
        dsr_has_valid_identifiers = llm_result.get("dsr_has_valid_identifiers", False)
        dsr_has_auth_letter = llm_result.get("dsr_has_auth_letter", False)
        suggested_slug = llm_result.get("suggested_category_slug", "").strip().lower().replace(" ", "-")
        suggested_name = llm_result.get("suggested_category_name", "").strip()

        needs_attention  = is_critical
        attention_reason = criticality_reason

        # DSR takes full priority — override all other categories
        if dsr_detected:
            categories = ["dsr"]
            folder = "dsr"
            needs_attention  = True
            attention_reason = attention_reason or "DSR detected"
        else:
            # Start with deterministic sender-pattern matches
            categories: List[str] = []
            for slug in sender_forced_slugs:
                if slug in known_slugs and slug not in categories:
                    categories.insert(0, slug)

            # Merge LLM-matched categories (only valid approved slugs)
            for slug in llm_matched:
                if slug in known_slugs and slug not in categories:
                    categories.append(slug)

            if categories:
                # Primary folder is the first matched category
                folder = sender_forced_slugs[0] if sender_forced_slugs else categories[0]
            else:
                # No match — leave email in its original folder
                folder = None
                # Track the LLM suggestion by frequency
                if (
                    suggested_slug
                    and suggested_slug not in rejected_slugs
                    and suggested_slug not in known_slugs
                ):
                    name = suggested_name or suggested_slug.replace("-", " ").title()
                    db.increment_llm_suggestion(suggested_slug, name)
                    logger.info(
                        "No category matched for '%s'. Recorded LLM suggestion: '%s'.",
                        subject, suggested_slug,
                    )

        # Persist to DB
        db.update_email_categorization(
            email_id=email_id,
            categories=categories,
            folder=folder,
            needs_attention=needs_attention,
            attention_reason=attention_reason,
            reasoning=reasoning,
        )

        # Apply folder assignments only when categories were matched
        if categories and folder:
            imap_uid = email.get("imap_uid")
            for cat in categories:
                self.folder_manager.ensure_folder_exists(cat)
                self.folder_manager.apply_label(email_id, cat, imap_uid=imap_uid)
            self.folder_manager.move_to_folder(email_id, folder, imap_uid=imap_uid)

        logger.info(
            "Email '%s' → categories=%s, folder=%s, critical=%s, dsr=%s",
            subject, categories, folder, is_critical, dsr_detected,
        )

        return {
            **email,
            "categories":               categories,
            "folder":                   folder,
            "needs_attention":          needs_attention,
            "attention_reason":         attention_reason,
            "reasoning":                reasoning,
            "requires_reply":           requires_reply,
            "is_critical":              is_critical,
            "dsr_detected":             dsr_detected,
            "dsr_sender_type":          dsr_sender_type,
            "dsr_has_valid_identifiers": dsr_has_valid_identifiers,
            "dsr_has_auth_letter":      dsr_has_auth_letter,
        }
