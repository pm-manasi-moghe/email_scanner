"""
FastAPI application — REST endpoints + HTML dashboard.
Runs on port 8001 (separate from Gmail scanner on port 8000).
"""
import logging
import threading
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, BackgroundTasks, Request, Response, Cookie
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from database import db
from auth.session import (
    SESSION_COOKIE, verify_credentials, create_session,
    get_session, delete_session,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Scan-in-progress state (thread-safe)
# ---------------------------------------------------------------------------
_scan_lock = threading.Lock()
_scan_running = False


def _set_scanning(state: bool):
    global _scan_running
    with _scan_lock:
        _scan_running = state


def is_scanning() -> bool:
    with _scan_lock:
        return _scan_running

app = FastAPI(
    title="Outlook Email Scanner API",
    description="Automated Outlook email categorisation, draft replies, and compliance dashboard.",
    version="1.0.0",
)


@app.on_event("startup")
async def on_startup():
    db.init_db()


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

DASHBOARD_PATH = Path(__file__).parent.parent / "dashboard" / "index.html"
LOGIN_PATH     = Path(__file__).parent.parent / "dashboard" / "login.html"

# Paths that don't require authentication
_PUBLIC_PATHS = {"/login", "/api/auth/login", "/api/scan/status", "/docs", "/openapi.json", "/redoc"}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path in _PUBLIC_PATHS or request.method == "OPTIONS":
        return await call_next(request)

    token = request.cookies.get(SESSION_COOKIE)
    session = get_session(token)

    if not session:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Not authenticated"}, status_code=401)
        return RedirectResponse(url="/login")

    return await call_next(request)


# ---------------------------------------------------------------------------
# Auth endpoints
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    username: str
    password: str


@app.get("/login", response_class=HTMLResponse, include_in_schema=False)
async def login_page(request: Request):
    # If already logged in, redirect to dashboard
    token = request.cookies.get(SESSION_COOKIE)
    if get_session(token):
        return RedirectResponse(url="/")
    if LOGIN_PATH.exists():
        return HTMLResponse(content=LOGIN_PATH.read_text())
    return HTMLResponse("<h1>Login page not found.</h1>", status_code=404)


@app.post("/api/auth/login")
async def login(body: LoginRequest, response: Response):
    user = verify_credentials(body.username, body.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    token = create_session(
        user["username"], user["role"],
        reclassification_access=user.get("reclassification_access", False),
    )
    response.set_cookie(
        SESSION_COOKIE, token,
        httponly=True, samesite="lax",
        max_age=8 * 3600,
    )
    return {"username": user["username"], "role": user["role"]}


@app.post("/api/auth/logout")
async def logout(response: Response, request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    delete_session(token)
    response.delete_cookie(SESSION_COOKIE)
    return {"message": "Logged out."}


@app.get("/api/auth/me")
async def me(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    session = get_session(token)
    if not session:
        raise HTTPException(status_code=401, detail="Not authenticated.")
    # Always fetch permissions live from DB so stale sessions reflect current state
    user = db.get_user(session["username"]) or {}
    return {
        "username": session["username"],
        "role": session["role"],
        "reclassification_access": bool(user.get("reclassification_access", 0)),
    }


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard():
    if DASHBOARD_PATH.exists():
        return HTMLResponse(content=DASHBOARD_PATH.read_text())
    return HTMLResponse("<h1>Dashboard not found.</h1>", status_code=404)


# ---------------------------------------------------------------------------
# Email endpoints
# ---------------------------------------------------------------------------

@app.get("/api/emails")
async def list_emails(
    request: Request,
    category: Optional[str] = None,
    needs_attention: Optional[bool] = None,
    limit: int = 100,
    offset: int = 0,
    show_all: bool = False,
):
    """
    Return emails for the dashboard.
    show_all=true (admin only): all processed emails regardless of resolved status.
    Default: only unresolved/pending emails.
    """
    if show_all:
        token = request.cookies.get(SESSION_COOKIE)
        session = get_session(token)
        if session and session.get("reclassification_access"):
            return db.list_all_emails(
                category=category,
                needs_attention=needs_attention,
                limit=limit,
                offset=offset,
            )
    return db.list_pending_emails(
        category=category,
        needs_attention=needs_attention,
        limit=limit,
        offset=offset,
    )


@app.get("/api/emails/{email_id}")
async def get_email(email_id: str):
    email = db.get_email(email_id)
    if not email:
        raise HTTPException(status_code=404, detail="Email not found.")
    return email


class FeedbackRequest(BaseModel):
    corrected_category: str


@app.post("/api/emails/{email_id}/feedback")
async def submit_feedback(email_id: str, body: FeedbackRequest, request: Request):
    """Record a user correction and update the email's category (reclassification_access only)."""
    token = request.cookies.get(SESSION_COOKIE)
    session = get_session(token)
    if not session or not session.get("reclassification_access"):
        raise HTTPException(status_code=403, detail="Reclassification access required.")
    email = db.get_email(email_id)
    if not email:
        raise HTTPException(status_code=404, detail="Email not found.")

    # Validate the target category exists and is approved
    categories = {c["slug"]: c for c in db.list_categories()}
    if body.corrected_category not in categories:
        raise HTTPException(status_code=400, detail=f"Unknown category '{body.corrected_category}'.")
    if categories[body.corrected_category].get("status") != "approved":
        raise HTTPException(status_code=400, detail="Target category is not approved.")

    current_cats = email.get("categories") or []
    original_category = current_cats[0] if current_cats else "unknown"

    body_snippet = (email.get("body") or "")[:400]

    db.insert_feedback(
        email_id=email_id,
        subject=email["subject"],
        sender=email["sender"],
        body_snippet=body_snippet,
        original_category=original_category,
        corrected_category=body.corrected_category,
    )
    db.update_email_category(email_id, body.corrected_category)

    return {
        "message": "Feedback recorded. Agent will learn from this correction.",
        "email_id": email_id,
        "original_category": original_category,
        "corrected_category": body.corrected_category,
        "total_feedback": db.get_feedback_count(),
    }


@app.get("/api/feedback")
async def list_feedback(limit: int = 50):
    """Return recent user corrections used for agent learning."""
    return {
        "examples": db.get_feedback_examples(limit=limit),
        "total": db.get_feedback_count(),
    }


# ---------------------------------------------------------------------------
# Draft endpoints
# ---------------------------------------------------------------------------

@app.get("/api/drafts")
async def list_drafts(limit: int = 100):
    """Return only pending drafts (standard view)."""
    return db.list_drafts(status="pending", limit=limit)


@app.get("/api/drafts/{draft_id}")
async def get_draft(draft_id: str):
    draft = db.get_draft(draft_id)
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found.")
    return draft


class DraftStatusUpdate(BaseModel):
    status: str  # 'approved' | 'rejected'


@app.put("/api/drafts/{draft_id}/status")
async def update_draft_status(draft_id: str, body: DraftStatusUpdate):
    if body.status not in ("approved", "rejected"):
        raise HTTPException(
            status_code=400,
            detail="status must be 'approved' or 'rejected'.",
        )
    draft = db.get_draft(draft_id)
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found.")

    if body.status == "approved":
        # Send the reply via Graph API before marking approved
        email = db.get_email(draft["email_id"])
        if email:
            try:
                import config as cfg
                if cfg.OAUTH2_ENABLED:
                    from tools.email_tools import GraphEmailSource
                    from auth.oauth2 import get_manager
                    source = GraphEmailSource(cfg.OUTLOOK_USERNAME, get_manager())
                    to = email["sender"]
                    # Extract bare email address if in "Name <addr>" format
                    if "<" in to and ">" in to:
                        to = to.split("<")[-1].rstrip(">").strip()
                    source.send_email(
                        to=to,
                        subject=f"Re: {email['subject']}",
                        body=draft["draft_content"],
                    )
            except Exception as exc:
                logger.error("Failed to send draft reply: %s", exc, exc_info=True)
                raise HTTPException(status_code=500, detail=f"Failed to send reply: {exc}")

    db.update_draft_status(draft_id, body.status)
    return {"id": draft_id, "status": body.status, "message": f"Draft {body.status}."}


# ---------------------------------------------------------------------------
# Stats endpoints
# ---------------------------------------------------------------------------

@app.get("/api/stats")
async def get_stats():
    """Live stats for the dashboard."""
    return db.get_current_stats()


@app.get("/api/stats/daily")
async def get_daily_stats(days: int = 7):
    return db.get_stats_history(days=days)


@app.post("/api/stats/compute")
async def compute_stats(target_date: Optional[str] = None):
    """Manually trigger daily stats computation (normally runs at 22:00)."""
    return db.compute_daily_stats(target_date)


@app.get("/api/scan/status")
async def scan_status():
    """Return whether a scan pipeline is currently running."""
    return {"scanning": is_scanning()}


# ---------------------------------------------------------------------------
# Summary endpoints
# ---------------------------------------------------------------------------

@app.get("/api/summary")
async def get_summary(date: Optional[str] = None):
    """Return the daily summary for a given date (defaults to today)."""
    from datetime import date as dt_date
    target = date or dt_date.today().isoformat()
    return db.get_daily_summary(target)


class SummarySendRequest(BaseModel):
    date: str
    recipients: list
    notes: str = ""


@app.post("/api/summary/send")
async def send_summary(body: SummarySendRequest):
    """Generate and email the daily summary to the specified recipients."""
    from tools.smtp_tools import build_summary_text, build_summary_html, send_summary_email
    if not body.recipients:
        raise HTTPException(status_code=400, detail="At least one recipient is required.")
    summary = db.get_daily_summary(body.date)
    subject = f"Outlook Email Processing Summary — {body.date}"
    text = build_summary_text(summary, notes=body.notes)
    html = build_summary_html(summary, notes=body.notes)
    try:
        send_summary_email(body.recipients, subject, text, html)
        return {"message": f"Summary sent to {', '.join(body.recipients)}."}
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to send email: {exc}")


# ---------------------------------------------------------------------------
# Category endpoints
# ---------------------------------------------------------------------------

from typing import List as TypingList

_VALID_ACTIONS = {"auto", "draft_reply", "defer_to_human", "no_reply_needed"}


class CategoryCreate(BaseModel):
    name: str
    description: str = ""
    keywords: TypingList[str] = []
    action: str = "auto"
    action_description: str = ""
    color: str = "#0078d4"


class CategoryUpdate(BaseModel):
    description: Optional[str] = None
    keywords: Optional[TypingList[str]] = None
    action: Optional[str] = None
    action_description: Optional[str] = None
    color: Optional[str] = None


@app.get("/api/categories")
async def list_categories():
    return db.list_categories()


@app.post("/api/categories", status_code=201)
async def create_category(body: CategoryCreate):
    import re
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required.")
    if body.action not in _VALID_ACTIONS:
        raise HTTPException(status_code=400, detail=f"action must be one of {sorted(_VALID_ACTIONS)}.")
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise HTTPException(status_code=400, detail="Could not derive a valid slug from name.")
    existing = [c["slug"] for c in db.list_categories()]
    if slug in existing:
        raise HTTPException(status_code=409, detail=f"Category '{slug}' already exists.")
    return db.create_category(
        slug, name, body.description.strip(),
        body.color, body.keywords, body.action, body.action_description.strip(),
    )


@app.put("/api/categories/{slug}")
async def update_category(slug: str, body: CategoryUpdate):
    if body.action is not None and body.action not in _VALID_ACTIONS:
        raise HTTPException(status_code=400, detail=f"action must be one of {sorted(_VALID_ACTIONS)}.")
    result = db.update_category(
        slug,
        description=body.description,
        keywords=body.keywords,
        action=body.action,
        action_description=body.action_description,
        color=body.color,
    )
    if result is None:
        raise HTTPException(status_code=404, detail=f"Category '{slug}' not found.")
    return result


@app.post("/api/categories/{slug}/approve")
async def approve_category(slug: str):
    ok = db.approve_category(slug)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Category '{slug}' not found.")
    return {"ok": True}


@app.post("/api/categories/{slug}/reject")
async def reject_category(slug: str):
    ok = db.reject_category(slug)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Category '{slug}' not found.")
    return {"ok": True}


@app.post("/api/categories/{slug}/reapprove")
async def reapprove_category(slug: str):
    ok = db.reapprove_category(slug)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Category '{slug}' not found.")
    return {"ok": True}


@app.get("/api/llm-suggestions")
async def get_llm_suggestions(min_count: int = None):
    """Return LLM-suggested category slugs with frequency counts for unmatched emails."""
    import config as cfg
    threshold = min_count if min_count is not None else cfg.LLM_SUGGESTION_THRESHOLD
    return db.get_llm_suggestions(min_count=threshold)


# ---------------------------------------------------------------------------
# Settings endpoints
# ---------------------------------------------------------------------------

_VALID_SCHEDULE_TYPES = {"manual", "hourly", "daily", "weekly"}
_VALID_DAYS = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}


class SettingsUpdate(BaseModel):
    scan_schedule_type: Optional[str] = None
    scan_schedule_time: Optional[str] = None
    scan_schedule_day:  Optional[str] = None
    report_email:       Optional[str] = None
    dashboard_url:      Optional[str] = None


@app.get("/api/settings")
async def get_settings():
    return db.get_all_settings()


@app.put("/api/settings")
async def update_settings(body: SettingsUpdate):
    updates = {k: v for k, v in body.dict().items() if v is not None}
    if "scan_schedule_type" in updates and updates["scan_schedule_type"] not in _VALID_SCHEDULE_TYPES:
        raise HTTPException(status_code=400, detail=f"scan_schedule_type must be one of {sorted(_VALID_SCHEDULE_TYPES)}")
    if "scan_schedule_day" in updates and updates["scan_schedule_day"] not in _VALID_DAYS:
        raise HTTPException(status_code=400, detail=f"scan_schedule_day must be one of {sorted(_VALID_DAYS)}")
    for k, v in updates.items():
        db.set_setting(k, v)
    return db.get_all_settings()


# ---------------------------------------------------------------------------
# OAuth2 endpoints
# ---------------------------------------------------------------------------

@app.get("/auth/oauth2/status")
async def oauth2_status():
    """
    Return OAuth2 token status.
    Shows whether OAuth2 is enabled, configured, and whether a valid token exists.
    """
    import config
    if not config.OAUTH2_ENABLED:
        return {"oauth2_enabled": False, "message": "Set OAUTH2_ENABLED=true in .env to use OAuth2."}
    from auth.oauth2 import get_manager
    return get_manager().get_token_status()


@app.post("/auth/oauth2/device-flow/start")
async def oauth2_device_flow_start():
    """
    Initiate the OAuth2 Device Code Flow.

    Returns user_code and verification_uri — display these to the user.
    The user visits verification_uri and enters user_code to authenticate.
    Then call POST /auth/oauth2/device-flow/poll to complete the flow.
    """
    import config
    if not config.OAUTH2_ENABLED:
        raise HTTPException(status_code=400, detail="OAUTH2_ENABLED is not set to true in .env.")
    if not config.OAUTH2_CLIENT_ID:
        raise HTTPException(status_code=400, detail="OAUTH2_CLIENT_ID is not configured in .env.")
    try:
        from auth.oauth2 import get_manager
        flow_info = get_manager().initiate_device_flow()
        return flow_info
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/auth/oauth2/device-flow/poll")
async def oauth2_device_flow_poll():
    """
    Poll for Device Code Flow completion (non-blocking single attempt).

    Returns {"status": "pending"} if the user hasn't authenticated yet,
    or {"status": "complete", "username": "..."} on success.
    Call this repeatedly (every ~5 seconds) until status is "complete".
    """
    import config
    if not config.OAUTH2_ENABLED:
        raise HTTPException(status_code=400, detail="OAUTH2_ENABLED is not set to true in .env.")
    try:
        from auth.oauth2 import get_manager
        result = get_manager().poll_device_flow()
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/auth/oauth2/revoke")
async def oauth2_revoke():
    """
    Revoke and delete the stored OAuth2 token.
    A new 'python main.py oauth2-setup' or device-flow will be required to reconnect.
    """
    import config
    if not config.OAUTH2_ENABLED:
        raise HTTPException(status_code=400, detail="OAUTH2_ENABLED is not set to true in .env.")
    from auth.oauth2 import get_manager
    get_manager().revoke_stored_token()
    return {"message": f"OAuth2 token revoked for {config.OUTLOOK_USERNAME}."}


# ---------------------------------------------------------------------------
# Processing endpoints
# ---------------------------------------------------------------------------

@app.post("/api/process/mock")
async def process_mock_emails(background_tasks: BackgroundTasks):
    """Ingest and process the built-in mock emails in background."""
    background_tasks.add_task(_run_mock_pipeline)
    return {"message": "Mock email processing started in background."}


@app.post("/api/process/trigger")
async def trigger_processing(background_tasks: BackgroundTasks):
    """Trigger processing of new real Outlook emails (requires MOCK_MODE=false and credentials)."""
    background_tasks.add_task(_run_real_pipeline)
    return {"message": "Outlook email processing triggered in background."}


# ---------------------------------------------------------------------------
# Internal pipeline helpers
# ---------------------------------------------------------------------------

def _run_mock_pipeline():
    """Process mock emails through the full pipeline."""
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent))

    from tests.mock_data import MOCK_EMAILS
    from tools.email_tools import MockEmailSource
    from tools.folder_tools import MockFolderManager
    from agents.categorizer import CategoriserAgent
    from agents.responder import ResponderAgent

    _set_scanning(True)
    try:
        db.init_db()
        source = MockEmailSource(emails=MOCK_EMAILS)
        folder_manager = MockFolderManager()
        categoriser = CategoriserAgent(folder_manager=folder_manager)
        responder = ResponderAgent()

        emails = source.fetch_new_emails()
        logger.info("Processing %d mock emails...", len(emails))

        processed = 0
        for email in emails:
            if db.email_already_processed(email["message_id"]):
                logger.info("Skipping already-processed email: %s", email["subject"])
                continue
            email_id = db.insert_email(email, is_mock=True)
            email["id"] = email_id
            enriched = categoriser.process(email)
            result = responder.process(enriched)
            action = result.get("action") if result else None
            if action:
                db.set_email_action(email_id, action)
            source.mark_processed(email["message_id"])
            processed += 1

        db.compute_daily_stats()
        db.set_last_scan_result(success=True, emails_processed=processed)
        logger.info("Mock pipeline complete. Processed %d new emails.", processed)
    finally:
        _set_scanning(False)


def _run_real_pipeline():
    """Process real emails via Outlook (Graph API when OAuth2, else IMAP basic auth)."""
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent))

    from tools.email_tools import get_email_source
    from tools.folder_tools import get_folder_manager
    from agents.categorizer import CategoriserAgent
    from agents.responder import ResponderAgent

    _set_scanning(True)
    db.init_db()
    try:
        source = get_email_source()
        if hasattr(source, "connect"):
            source.connect()
        imap_conn = getattr(source, "_conn", None)
        oauth2_manager = getattr(source, "_oauth2_manager", None)
        folder_manager = get_folder_manager(imap_conn=imap_conn, oauth2_manager=oauth2_manager)
        categoriser = CategoriserAgent(folder_manager=folder_manager)
        responder = ResponderAgent(outlook_source=source)

        emails = source.fetch_new_emails()
        logger.info("Processing %d real Outlook emails...", len(emails))

        processed = 0
        for email in emails:
            if db.email_already_processed(email["message_id"]):
                # Email is in DB but still in Outlook inbox — move it to the
                # correct folder and mark as read so future scans skip it.
                existing = db.get_email_by_message_id(email["message_id"])
                graph_id = email.get("imap_uid") or (existing or {}).get("graph_id")
                if existing and existing.get("folder") and graph_id:
                    folder_manager.move_to_folder(
                        existing["id"], existing["folder"], imap_uid=graph_id
                    )
                source.mark_as_read(graph_id)
                continue
            email_id = db.insert_email(email)
            email["id"] = email_id
            enriched = categoriser.process(email)
            result = responder.process(enriched)
            action = result.get("action") if result else None
            if action:
                db.set_email_action(email_id, action)
            # Mark as read so it won't re-appear in future unread scans
            source.mark_as_read(email.get("imap_uid"))
            source.mark_processed(email["message_id"])
            processed += 1

        db.compute_daily_stats()
        db.set_last_scan_result(success=True, emails_processed=processed)
        logger.info("Outlook pipeline complete. Processed %d new emails.", processed)
    except Exception as exc:
        logger.error("Outlook pipeline failed: %s", exc)
        db.set_last_scan_result(success=False, emails_processed=0, error_message=str(exc))
    finally:
        _set_scanning(False)
