# Outlook Email Scanner — Requirements

## 1. Email Ingestion

- Connect to an Outlook / Microsoft 365 mailbox via **Microsoft Graph API** (OAuth2 Device Code Flow).
- Fallback to **IMAP with basic auth / app password** when OAuth2 is not enabled.
- Fetch unread emails from the inbox; skip already-processed emails (deduplicated by Message-ID).
- Support a **mock mode** for development and testing using hard-coded email data.

## 2. Categorisation

### 2.1 Base Categories
Three default categories exist and cannot be deleted:
- **Ecomm** — Online shopping, order confirmations, shipping, retail.
- **Financial** — Emails from banking domains, credit card payments, bills, or loan/EMI related data. Mere mention of money does not qualify — the email must originate from a financial institution or directly relate to a financial transaction.
- **Personal** — Direct person-to-person communication only. Must be from a real individual's email address, personally addressed, and contain direct questions or personal content. Newsletters, notifications, and broadcast content score 0.

### 2.2 Custom Categories (User-Defined)
- Users can create custom categories with: name, description, keywords (used as LLM golden dataset), action, action description, and colour.
- Custom categories appear in the Manage Categories tab.

### 2.3 LLM Auto-Category Creation
- When all base scores are below threshold and no custom category matches, the LLM may suggest a new category slug (e.g. `it-alerts`, `hr`, `legal`).
- Auto-created categories start with **status = pending** and are flagged as **LLM suggestions**.

### 2.4 LLM Category Approval Workflow
- **Pending** (LLM Recommendation): displayed with an orange "LLM Recommendation" badge. User must Approve or Reject.
  - **Approve**: promotes category to normal (status = approved); badge removed.
  - **Reject**: all emails in that category are reassigned to `other`; category moved to a "Rejected" section (collapsible) at the bottom of Manage Categories.
- **Rejected** categories can be **Re-approved** from the Rejected section.
- Rejected category slugs are passed as a blocklist to the LLM so it never re-suggests them.
- Only **approved** categories are used for custom-match scoring and shown in the email filter dropdown.

## 3. DSR Detection

- Detect **Data Subject Requests** (GDPR, CCPA, and similar) automatically.
- Classify DSR sender type: `individual`, `authorized_agent`, `publisher`, `unknown`.
- Check for valid identifiers (name + at least one of: email, account ID, order ref, date of birth).
- Check for authorization letter when sender is an authorized agent.
- DSR emails always receive a templated draft reply and are flagged as critical / needs attention.

## 4. Draft Replies

- For eligible emails (personal senders or explicitly flagged), the LLM generates a draft reply.
- Drafts are saved to the DB with status `pending` and also saved to the Outlook Drafts folder.
- From the dashboard, users can:
  - **Approve** — sends the reply immediately via the Graph API `sendMail` endpoint (saved to Sent Items).
  - **Reject** — archives the draft without sending.

## 5. Needs Attention Flagging

- Emails flagged as critical (legal notices, DSARs, fraud alerts, regulatory emails) are marked `needs_attention = true`.
- Emails deferred to human review by the LLM responder are also flagged.
- Flagged emails appear in the Pending Actions tab with a ⚠ indicator.

## 6. Dashboard

### 6.1 Overview
- Action cards: Need Attention count, Drafts Pending count, Drafts Approved count.
- Category summary chips below the action cards showing email count per category for the current data.
- Scheduled scan info line showing the configured scan schedule and report email.
- Last scan result shown if the last scan was successful (errors are suppressed on page load).

### 6.2 Pending Actions Tab
- Lists unresolved emails requiring action.
- Filterable by category (dropdown) and needs-attention flag.

### 6.3 Draft Replies Tab
- Lists pending draft replies with Approve / Reject buttons.
- Approving sends the reply immediately.

### 6.4 Daily History Tab
- Shows per-day stats computed at 22:00 (or on demand).

### 6.5 Daily Summary Tab
- On-demand summary for any date.
- Option to email the summary to specified recipients.

### 6.6 Manage Categories Tab
- **Active Categories**: approved + pending categories.
  - Pending cards show "LLM Recommendation" badge and Approve / Reject buttons.
  - Approved cards show an Edit button.
- **Rejected Categories** (collapsible section): shows greyed-out tiles with a Re-approve button.
- New Category form: create user-defined categories with keywords, action, colour.

### 6.7 Settings Tab
- **Scan Schedule**: configure automatic scanning — Manual, Hourly, Daily (with time), or Weekly (with day and time).
- **Report Email**: configure an email address to receive a report after each scheduled scan.
- Changes take effect within 60 seconds (scheduler re-reads settings without restart).

## 7. Scheduled Scanning

- The server must be started with `python main.py schedule` for automatic scans to run.
- Supported schedules: manual (default), hourly, daily at HH:MM, weekly on a day at HH:MM.
- After each scheduled scan, an email report is sent to the configured report address (if set).
- Daily stats are always computed at 22:00 regardless of scan schedule.

## 8. Authentication

- OAuth2 Device Code Flow for Microsoft identity (MSAL).
- Scopes: `Mail.ReadWrite`, `Mail.Send`.
- Access tokens are auto-refreshed using the stored refresh token (no re-authentication required unless the DB is cleared or the token is revoked).
- Tokens are stored in the local SQLite database.

## 9. Technical Constraints

- All email processing is local — no data leaves the machine except via configured SMTP/Graph send.
- Emails classified as `no_reply_needed` with no attention flag are deleted from the local DB after processing.
- Mock emails (used in testing) are never shown alongside real emails in the dashboard.
- The LLM is called with an OpenAI-compatible API; a rule-based fallback is used if the LLM is unavailable.
