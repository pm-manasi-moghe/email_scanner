"""
Test the full Outlook email processing pipeline with mock data.

Run:  python tests/test_pipeline.py
"""
import sys
import os
import json
import logging
from pathlib import Path

# Ensure project root is on the path
sys.path.insert(0, str(Path(__file__).parent.parent))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("test_pipeline")


def run():
    from database import db
    from tools.email_tools import MockEmailSource
    from tools.folder_tools import MockFolderManager
    from agents.categorizer import CategoriserAgent
    from agents.responder import ResponderAgent
    from tests.mock_data import MOCK_EMAILS

    print("\n" + "=" * 70)
    print("  OUTLOOK EMAIL SCANNER — PIPELINE TEST")
    print("=" * 70)

    # --- Setup ---
    db.init_db()
    print(f"\n[DB] Initialised at: {Path(db.config.DATABASE_PATH).resolve()}\n")

    source = MockEmailSource(emails=MOCK_EMAILS)
    folder_manager = MockFolderManager()
    categoriser = CategoriserAgent(folder_manager=folder_manager)
    responder = ResponderAgent()

    results = []

    # --- Process each email ---
    emails = source.fetch_new_emails()
    print(f"Processing {len(emails)} mock emails...\n")

    for i, email in enumerate(emails, 1):
        print(f"[{i:02d}] {email['subject'][:65]}")
        print(f"      From: {email['sender']}")

        # Skip already processed
        if db.email_already_processed(email["message_id"]):
            print("      → Already processed, skipping.\n")
            continue

        # 1. Insert into DB
        email_id = db.insert_email(email, is_mock=True)
        email["id"] = email_id

        # 2. Categorise
        enriched = categoriser.process(email)

        # 3. Generate reply / defer
        reply_result = responder.process(enriched)

        # 4. Delete no-reply-needed emails that don't need attention
        if reply_result and reply_result.get("action") == "no_reply_needed" and not enriched.get("needs_attention"):
            db.delete_email(email_id)

        source.mark_processed(email["message_id"])

        results.append({
            "email": email["subject"],
            "categories": enriched["categories"],
            "folder": enriched["folder"],
            "needs_attention": enriched["needs_attention"],
            "reply_action": reply_result["action"],
            "draft_id": reply_result.get("draft_id"),
            "is_critical": reply_result["is_critical"],
        })

        print(
            f"      → Categories: {enriched['categories']} | Folder: {enriched['folder']}\n"
            f"      → Needs Attention: {enriched['needs_attention']}\n"
            f"      → Reply Action: {reply_result['action']}"
            + (f" (draft_id={reply_result['draft_id']})" if reply_result.get("draft_id") else "")
            + "\n"
        )

    # --- Compute daily stats ---
    stats = db.compute_daily_stats()

    # --- Summary ---
    print("\n" + "=" * 70)
    print("  PROCESSING SUMMARY")
    print("=" * 70)
    print(f"\n  Total processed   : {len(results)}")
    print(f"  Ecomm emails      : {stats['ecomm_count']}")
    print(f"  Financial emails  : {stats['financial_count']}")
    print(f"  Personal emails   : {stats['personal_count']}")
    print(f"  Needs attention   : {stats['needs_attention_count']}")
    print(f"  Drafts pending    : {stats['drafts_pending_count']}")

    # --- Validation checks ---
    print("\n" + "=" * 70)
    print("  VALIDATION CHECKS")
    print("=" * 70)

    passed = 0
    failed = 0

    def check(description: str, condition: bool):
        nonlocal passed, failed
        status = "✓ PASS" if condition else "✗ FAIL"
        print(f"  {status}  {description}")
        if condition:
            passed += 1
        else:
            failed += 1

    # Amazon order → ecomm folder
    amazon = next((r for r in results if "Amazon" in r["email"]), None)
    check("Amazon order → 'ecomm' in categories", amazon and "ecomm" in amazon["categories"])
    check("Amazon order → folder is 'ecomm'", amazon and amazon["folder"] == "ecomm")

    # HDFC statement → financial folder
    hdfc = next((r for r in results if "HDFC" in r["email"]), None)
    check("HDFC statement → 'financial' in categories", hdfc and "financial" in hdfc["categories"])

    # Personal email → personal folder
    personal = next((r for r in results if "catching up" in r["email"].lower()), None)
    check("Personal email → 'personal' in categories", personal and "personal" in personal["categories"])

    # DSAR → critical + needs attention
    dsar = next((r for r in results if "DSAR" in r["email"] or "Data Subject" in r["email"]), None)
    check("DSAR email → is_critical=True", dsar and dsar["is_critical"])
    check("DSAR email → needs_attention=True", dsar and dsar["needs_attention"])

    # Regulatory notice → critical
    reg = next((r for r in results if "Regulatory" in r["email"] or "Investigation" in r["email"]), None)
    check("Regulatory notice → is_critical=True", reg and reg["is_critical"])

    # Customer complaint → critical
    complaint = next((r for r in results if "Complaint" in r["email"] or "complaint" in r["email"]), None)
    check("Customer complaint → is_critical=True", complaint and complaint["is_critical"])

    # PayPal purchase → ecomm or financial (dual category edge case)
    paypal = next((r for r in results if "PayPal" in r["email"] or "Nike" in r["email"]), None)
    check(
        "PayPal/Nike purchase → ecomm or financial category",
        paypal and ("ecomm" in paypal["categories"] or "financial" in paypal["categories"]),
    )

    # Folders created for all 3 categories
    folders_used = {r["folder"] for r in results}
    check("'ecomm' folder used", "ecomm" in folders_used)
    check("'financial' folder used", "financial" in folders_used)
    check("'personal' folder used", "personal" in folders_used)

    # All emails have at least one category
    all_categorised = all(len(r["categories"]) > 0 for r in results)
    check("All emails have at least one category", all_categorised)

    # No reply was actually sent (all drafts are pending)
    from database import db as _db
    drafts = _db.list_drafts()
    not_sent = all(d["status"] == "pending" for d in drafts)
    check("All drafts are in 'pending' state (no email sent)", not_sent)

    print(f"\n  {passed} passed, {failed} failed out of {passed+failed} checks\n")

    if failed == 0:
        print("  ✓ All checks passed! The Outlook pipeline is working correctly.\n")
    else:
        print("  Some checks failed. Review the output above.\n")

    # --- Print DB summary ---
    print("=" * 70)
    print("  DATABASE CONTENTS")
    print("=" * 70)
    all_emails = _db.list_emails()
    print(f"\n  Emails in DB: {len(all_emails)}")
    print(f"  Drafts in DB: {len(drafts)}")

    if drafts:
        print("\n  Pending drafts:")
        for d in drafts:
            print(f"    [{d['status'].upper()}] {d['subject'][:55]}")

    return failed == 0


if __name__ == "__main__":
    success = run()
    sys.exit(0 if success else 1)
