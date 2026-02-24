"""
Outlook Email Scanner — Main entry point.

Usage:
  python main.py serve          Start the API server + dashboard (http://localhost:8001)
  python main.py test           Run the pipeline test with mock data
  python main.py process        Process mock emails via the pipeline (no server)
  python main.py schedule       Run the server with the daily stats scheduler (22:00)
  python main.py oauth2-setup   One-time OAuth2 Device Code Flow (Modern Auth setup)
"""
import sys
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("main")

PORT = 8050


def cmd_serve():
    """Start the FastAPI server on port 8001.
    When OAUTH2_ENABLED=true we use Microsoft Graph only (no IMAP). Restart the
    server after changing .env so the correct email source is loaded.
    """
    import uvicorn
    from database import db

    db.init_db()
    logger.info("Starting Outlook Email Scanner API at http://localhost:%d", PORT)
    logger.info("Dashboard: http://localhost:%d", PORT)
    logger.info("API docs:  http://localhost:%d/docs", PORT)
    uvicorn.run("api.routes:app", host="0.0.0.0", port=PORT, reload=False)


def cmd_test():
    """Run the pipeline test with mock data."""
    from tests.test_pipeline import run
    success = run()
    sys.exit(0 if success else 1)


def cmd_process():
    """Process mock emails via the pipeline (no server needed)."""
    from database import db
    from tools.email_tools import MockEmailSource
    from tools.folder_tools import MockFolderManager
    from agents.categorizer import CategoriserAgent
    from agents.responder import ResponderAgent
    from tests.mock_data import MOCK_EMAILS

    db.init_db()
    source = MockEmailSource(emails=MOCK_EMAILS)
    folder_manager = MockFolderManager()
    categoriser = CategoriserAgent(folder_manager=folder_manager)
    responder = ResponderAgent()

    emails = source.fetch_new_emails()
    logger.info("Processing %d mock emails...", len(emails))

    for email in emails:
        if db.email_already_processed(email["message_id"]):
            logger.info("Skipping already-processed: %s", email["subject"])
            continue
        email_id = db.insert_email(email)
        email["id"] = email_id
        enriched = categoriser.process(email)
        responder.process(enriched)
        source.mark_processed(email["message_id"])

    stats = db.compute_daily_stats()
    logger.info("Done. Stats: %s", stats)


def cmd_schedule():
    """Start the server with the daily stats scheduler running in background."""
    import threading
    import uvicorn
    from database import db
    import scheduler as sched

    db.init_db()

    t = threading.Thread(target=sched.start, daemon=True)
    t.start()
    logger.info("Scheduler started (daily stats at 22:00).")

    logger.info("Starting Outlook Email Scanner API at http://localhost:%d", PORT)
    uvicorn.run("api.routes:app", host="0.0.0.0", port=PORT, reload=False)


def cmd_oauth2_setup():
    """
    One-time interactive OAuth2 Device Code Flow to acquire and store tokens.

    Run this before setting MOCK_MODE=false + OAUTH2_ENABLED=true.
    The access and refresh tokens are saved to the local SQLite database and
    auto-refreshed on every subsequent pipeline run.
    """
    import config
    from database import db

    if not config.OAUTH2_ENABLED:
        print("ERROR: OAUTH2_ENABLED is not set to true in .env")
        print("       Add OAUTH2_ENABLED=true to your .env file and re-run.")
        sys.exit(1)

    if not config.OAUTH2_CLIENT_ID:
        print("ERROR: OAUTH2_CLIENT_ID is not set in .env")
        print("       Register an Azure AD app and set OAUTH2_CLIENT_ID in .env.")
        sys.exit(1)

    if not config.OUTLOOK_USERNAME:
        print("ERROR: OUTLOOK_USERNAME is not set in .env")
        sys.exit(1)

    db.init_db()

    from auth.oauth2 import get_manager
    manager = get_manager()

    print("\nStarting OAuth2 Device Code Flow for Outlook...")
    print(f"Account : {config.OUTLOOK_USERNAME}")
    print(f"Tenant  : {config.OAUTH2_TENANT_ID}")
    print()

    try:
        flow = manager.initiate_device_flow()
    except ValueError as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)

    print(flow["message"])
    print()
    print(f"  Visit  : {flow['verification_uri']}")
    print(f"  Code   : {flow['user_code']}")
    print()
    print("Waiting for you to complete authentication in the browser...")
    print("(This will time out after ~15 minutes.)\n")

    try:
        manager.acquire_token_by_device_flow_blocking(flow)
        print(f"\nSuccess! OAuth2 token acquired for {config.OUTLOOK_USERNAME}.")
        print("You can now start the server with: python main.py serve")
    except ValueError as exc:
        print(f"\nERROR: {exc}")
        sys.exit(1)


COMMANDS = {
    "serve":        cmd_serve,
    "test":         cmd_test,
    "process":      cmd_process,
    "schedule":     cmd_schedule,
    "oauth2-setup": cmd_oauth2_setup,
}

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd not in COMMANDS:
        print(f"Unknown command: {cmd}")
        print(f"Available: {', '.join(COMMANDS)}")
        sys.exit(1)
    COMMANDS[cmd]()
