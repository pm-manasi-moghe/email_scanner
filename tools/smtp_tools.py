"""
SMTP utility for sending the daily summary email.
Uses the SMTP credentials configured in .env (Outlook SMTP by default).

Defaults:
  Office 365 / Exchange Online: smtp.office365.com:587
  Personal Outlook / Hotmail:   smtp-mail.outlook.com:587
"""
import smtplib
import logging
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import List

import config

logger = logging.getLogger(__name__)


def send_summary_email(
    to_addresses: List[str],
    subject: str,
    body_text: str,
    body_html: str = None,
) -> bool:
    """
    Send an email. Uses Graph API when OAuth2 is enabled, otherwise falls
    back to SMTP (requires SMTP_HOST/PORT/USERNAME/PASSWORD in .env).
    """
    if config.OAUTH2_ENABLED:
        return _send_via_graph(to_addresses, subject, body_html or body_text, bool(body_html))

    if not config.SMTP_USERNAME or not config.SMTP_PASSWORD:
        raise ValueError(
            "SMTP credentials not configured. "
            "Set SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD in .env."
        )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = config.SMTP_FROM or config.SMTP_USERNAME
    msg["To"]      = ", ".join(to_addresses)

    msg.attach(MIMEText(body_text, "plain"))
    if body_html:
        msg.attach(MIMEText(body_html, "html"))

    try:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.login(config.SMTP_USERNAME, config.SMTP_PASSWORD)
            server.sendmail(config.SMTP_FROM or config.SMTP_USERNAME, to_addresses, msg.as_string())
        logger.info("Summary email sent to %s", to_addresses)
        return True
    except Exception as exc:
        logger.error("Failed to send summary email: %s", exc)
        raise


def _send_via_graph(
    to_addresses: List[str],
    subject: str,
    body_content: str,
    is_html: bool,
) -> bool:
    """Send via Microsoft Graph API /me/sendMail (used when OAuth2 is enabled)."""
    from auth.oauth2 import get_manager
    manager = get_manager()
    token = manager.get_access_token()
    if not token:
        raise ValueError("No valid OAuth2 token. Re-authenticate via the dashboard.")

    import urllib.request, urllib.error, json as _json

    payload = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "HTML" if is_html else "Text",
                "content": body_content,
            },
            "toRecipients": [
                {"emailAddress": {"address": addr}} for addr in to_addresses
            ],
        },
        "saveToSentItems": True,
    }
    data = _json.dumps(payload).encode()
    req = urllib.request.Request(
        "https://graph.microsoft.com/v1.0/me/sendMail",
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=15)
        logger.info("Summary email sent via Graph API to %s", to_addresses)
        return True
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        logger.error("Graph API sendMail failed: %s — %s", exc.code, body)
        raise RuntimeError(f"Graph API error {exc.code}: {body}") from exc


def build_summary_text(summary: dict, notes: str = "") -> str:
    """Build a plain-text version of the daily summary."""
    d       = summary["date"]
    cats    = summary.get("categories", {})
    drafts  = summary.get("drafts", {})
    archived   = summary.get("archived_items", [])
    attention  = summary.get("pending_attention_items", [])

    lines = [
        f"Outlook Email Processing Summary — {d}",
        "=" * 50,
        "",
        f"Total emails actioned: {summary.get('total_processed', 0)}",
        "",
        "Category Breakdown:",
    ]
    for cat, n in cats.items():
        lines.append(f"  • {cat.title()}: {n}")

    lines += [
        "",
        "Draft Replies:",
        f"  • Created:  {drafts.get('total', 0)}",
        f"  • Approved: {drafts.get('approved', 0)}",
        f"  • Rejected: {drafts.get('rejected', 0)}",
        f"  • Pending:  {drafts.get('pending', 0)}",
        "",
        f"Emails needing attention: {summary.get('needs_attention', 0)}",
    ]

    if archived:
        lines += ["", "Archived Items (Approved / Rejected):"]
        for item in archived:
            lines.append(
                f"  [{item['status'].upper()}] {item['subject']} — {item['sender']}"
            )

    if attention:
        lines += ["", "Pending Attention Items:"]
        for item in attention:
            reason = item.get("attention_reason", "")
            lines.append(f"  ⚠ {item['subject']} — {item['sender']}")
            if reason:
                lines.append(f"     Reason: {reason}")

    if notes:
        lines += ["", "Notes / Comments:", notes]

    lines += ["", "—", "Sent by Outlook Email Scanner | Privacy & Compliance Team"]
    return "\n".join(lines)


def build_summary_html(summary: dict, notes: str = "") -> str:
    """Build an HTML version of the daily summary."""
    d       = summary["date"]
    cats    = summary.get("categories", {})
    drafts  = summary.get("drafts", {})
    archived   = summary.get("archived_items", [])
    attention  = summary.get("pending_attention_items", [])

    def row(label, val):
        return (
            f"<tr><td style='padding:4px 12px 4px 0;color:#555'>{label}</td>"
            f"<td style='padding:4px 0;font-weight:600'>{val}</td></tr>"
        )

    cat_rows = "".join(row(k.title(), v) for k, v in cats.items())

    archived_rows = ""
    for item in archived:
        colour = "#2ec4b6" if item["status"] == "approved" else "#e63946"
        archived_rows += (
            f"<tr>"
            f"<td style='padding:4px 0'><span style='background:{colour};color:#fff;"
            f"border-radius:4px;padding:1px 7px;font-size:.8rem'>{item['status'].upper()}</span></td>"
            f"<td style='padding:4px 8px'>{item['subject']}</td>"
            f"<td style='padding:4px 0;color:#666;font-size:.85rem'>{item['sender']}</td>"
            f"</tr>"
        )

    attention_rows = ""
    for item in attention:
        attention_rows += (
            f"<tr>"
            f"<td style='padding:4px 8px'>⚠ {item['subject']}</td>"
            f"<td style='padding:4px 0;color:#666;font-size:.85rem'>{item['sender']}</td>"
            f"<td style='padding:4px 0;color:#888;font-size:.8rem'>{item.get('attention_reason','')}</td>"
            f"</tr>"
        )

    notes_html = (
        f"<h3 style='color:#1a1a2e;margin:24px 0 8px'>Notes / Comments</h3>"
        f"<p style='color:#333;white-space:pre-wrap'>{notes}</p>"
    ) if notes else ""

    return f"""
    <div style="font-family:Arial,sans-serif;max-width:680px;margin:0 auto;color:#1a1a2e">
      <h2 style="background:#0078d4;color:#fff;padding:16px 24px;border-radius:8px 8px 0 0;margin:0">
        Outlook Email Processing Summary — {d}
      </h2>
      <div style="background:#f8f9fa;padding:24px;border-radius:0 0 8px 8px">

        <h3 style="margin-top:0">Overview</h3>
        <table><tbody>
          {row("Total emails actioned", summary.get("total_processed", 0))}
          {row("Needs attention", summary.get("needs_attention", 0))}
        </tbody></table>

        <h3>Category Breakdown</h3>
        <table><tbody>{cat_rows}</tbody></table>

        <h3>Draft Replies</h3>
        <table><tbody>
          {row("Created", drafts.get("total", 0))}
          {row("Approved", drafts.get("approved", 0))}
          {row("Rejected", drafts.get("rejected", 0))}
          {row("Pending", drafts.get("pending", 0))}
        </tbody></table>

        {"<h3>Archived Items</h3><table><tbody>" + archived_rows + "</tbody></table>" if archived else ""}
        {"<h3>Pending Attention</h3><table><tbody>" + attention_rows + "</tbody></table>" if attention else ""}

        {notes_html}

        <p style="color:#aaa;font-size:.8rem;margin-top:32px;border-top:1px solid #e0e0e0;padding-top:12px">
          Sent by Outlook Email Scanner | Privacy &amp; Compliance Team
        </p>
      </div>
    </div>
    """
