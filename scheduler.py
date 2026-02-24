"""
Configurable scheduler for the Outlook Email Scanner.

Jobs:
  - Scan inbox: runs on the schedule configured in Settings (manual/hourly/daily/weekly).
  - Daily stats: computed at 22:00 every day.

The scheduler re-reads settings from the DB every 60 seconds so changes take
effect without a server restart.
"""
import logging
import time
from datetime import date

import schedule

logger = logging.getLogger(__name__)

_last_schedule_key = None  # tracks currently applied scan schedule


# ---------------------------------------------------------------------------
# Pipeline runner
# ---------------------------------------------------------------------------

def _run_scan():
    """Run the real email pipeline (same logic as the API trigger endpoint)."""
    try:
        from api.routes import _run_real_pipeline
        logger.info("Scheduled scan starting...")
        _run_real_pipeline()
        logger.info("Scheduled scan complete.")
    except Exception as exc:
        logger.error("Scheduled scan failed: %s", exc)
    finally:
        _send_report_email()


def _send_report_email():
    """Send a scan report email to the configured address (if set)."""
    try:
        from database import db
        settings = db.get_all_settings()
        report_email = settings.get("report_email", "").strip()
        if not report_email:
            return

        # Gather scan data
        conn = db.get_connection()
        try:
            last_scan = conn.execute(
                "SELECT completed_at, emails_processed FROM last_scan WHERE id=1"
            ).fetchone()
            pending_drafts = conn.execute(
                "SELECT COUNT(*) FROM drafts WHERE status='pending'"
            ).fetchone()[0]
            dsr_count = conn.execute(
                "SELECT COUNT(*) FROM emails WHERE categories LIKE '%\"dsr\"%' AND is_mock=0"
            ).fetchone()[0]
        finally:
            conn.close()

        scan_time       = last_scan["completed_at"] if last_scan else datetime.utcnow().isoformat()
        emails_scanned  = last_scan["emails_processed"] if last_scan else 0
        dashboard_url   = settings.get("dashboard_url", "http://localhost:8001").rstrip("/")

        # Format scan time nicely
        try:
            from datetime import datetime as dt
            scan_time_fmt = dt.fromisoformat(scan_time).strftime("%d %b %Y at %H:%M UTC")
        except Exception:
            scan_time_fmt = scan_time

        body = (
            f"Hello,\n\n"
            f"Your scheduled email scan ran at {scan_time_fmt}.\n"
            f"Here are the details of the scan:\n\n"
            f"  - Total emails scanned:                    {emails_scanned}\n"
            f"  - Total draft emails that need approval:   {pending_drafts}\n"
            f"  - Total emails from DSR category:          {dsr_count}\n\n"
            f"To review the draft emails and send the replies, please login to the dashboard at:\n"
            f"{dashboard_url}\n\n"
            f"Thanks,\n"
            f"Privacy & Compliance Team"
        )

        from tools.smtp_tools import send_summary_email
        send_summary_email(
            to_addresses=[report_email],
            subject=f"Outlook Email Scanner — Scan Report {date.today().isoformat()}",
            body_text=body,
        )
        logger.info("Scan report email sent to %s", report_email)
    except Exception as exc:
        logger.error("Failed to send scan report email: %s", exc)


# ---------------------------------------------------------------------------
# Daily stats job
# ---------------------------------------------------------------------------

def _compute_stats():
    try:
        from database import db
        stats = db.compute_daily_stats()
        logger.info(
            "Daily stats computed: %d emails scanned, %d need attention.",
            stats["total_scanned"],
            stats["needs_attention_count"],
        )
    except Exception as exc:
        logger.error("Failed to compute daily stats: %s", exc)


def _cleanup_old_emails():
    try:
        from database import db
        deleted = db.cleanup_old_emails(retention_days=10)
        logger.info("Retention policy: deleted %d emails older than 10 days.", deleted)
    except Exception as exc:
        logger.error("Retention cleanup failed: %s", exc)


# ---------------------------------------------------------------------------
# Schedule management
# ---------------------------------------------------------------------------

def _apply_scan_schedule(settings: dict):
    """Clear existing scan jobs and apply the configured schedule."""
    schedule.clear("scan")
    stype = settings.get("scan_schedule_type", "manual")
    stime = settings.get("scan_schedule_time", "08:00")
    sday  = settings.get("scan_schedule_day", "monday")

    if stype == "hourly":
        schedule.every().hour.do(_run_scan).tag("scan")
        logger.info("Scan schedule applied: hourly")
    elif stype == "daily":
        schedule.every().day.at(stime).do(_run_scan).tag("scan")
        logger.info("Scan schedule applied: daily at %s", stime)
    elif stype == "weekly":
        getattr(schedule.every(), sday).at(stime).do(_run_scan).tag("scan")
        logger.info("Scan schedule applied: weekly on %s at %s", sday, stime)
    else:
        logger.info("Scan schedule: manual (no automatic scans configured)")


def _schedule_key(settings: dict) -> tuple:
    return (
        settings.get("scan_schedule_type", "manual"),
        settings.get("scan_schedule_time", "08:00"),
        settings.get("scan_schedule_day", "monday"),
    )


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def start():
    """Start the scheduler loop. Call in a background thread."""
    global _last_schedule_key

    schedule.every().day.at("22:00").do(_compute_stats).tag("stats")
    schedule.every().day.at("02:00").do(_cleanup_old_emails).tag("retention")
    logger.info("Scheduler started — daily stats at 22:00, retention cleanup at 02:00.")

    tick = 0
    while True:
        # Re-read schedule settings every 60 seconds (every 2 ticks of 30s)
        if tick % 2 == 0:
            try:
                from database import db
                settings = db.get_all_settings()
                key = _schedule_key(settings)
                if key != _last_schedule_key:
                    is_first_apply = _last_schedule_key is None
                    _apply_scan_schedule(settings)
                    _last_schedule_key = key
                    # Run immediately on first startup (don't wait a full cycle)
                    if is_first_apply and settings.get("scan_schedule_type", "manual") != "manual":
                        logger.info("Running initial scan immediately on scheduler start.")
                        import threading
                        threading.Thread(target=_run_scan, daemon=True).start()
            except Exception as exc:
                logger.error("Failed to read schedule settings: %s", exc)

        schedule.run_pending()
        time.sleep(30)
        tick += 1
