# Outlook Email Scanner — Architecture

## Overview

A standalone email-processing agent for **Microsoft Outlook / Exchange** mailboxes. It categorises incoming emails, generates draft replies, flags compliance-critical emails for human review, and exposes a real-time dashboard. Runs on **port 8050**.

All processing is non-destructive: no emails are deleted, no drafts are sent automatically, and the SENT folder is never accessed.

---

## System Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│                    Outlook Email Scanner                         │
│                        (Port 8050)                               │
├──────────────────────────────────────────────────────────────────┤
│                                                                  │
│  ┌─────────────────┐   ┌───────────────┐   ┌─────────────────┐  │
│  │  GraphEmailSource│   │  Categoriser  │   │    Responder    │  │
│  │  (Graph API /   │──▶│    Agent      │──▶│     Agent       │  │
│  │   IMAP fallback)│   │  + Learning   │   │                 │  │
│  └─────────────────┘   └───────────────┘   └─────────────────┘  │
│          │                    │                     │            │
│          ▼                    ▼                     ▼            │
│  ┌──────────────────────────────────────────────────────────┐    │
│  │              SQLite Database (WAL mode)                  │    │
│  │                outlook-emailscanner.db                   │    │
│  │  emails | drafts | daily_stats | categories              │    │
│  │  users  | email_feedback | last_scan | oauth_tokens      │    │
│  │  llm_category_suggestions                                │    │
│  └──────────────────────────────────────────────────────────┘    │
│                            │                                     │
│                            ▼                                     │
│  ┌──────────────────────────────────────────────────────────┐    │
│  │      FastAPI REST API  +  Dashboard (HTML)               │    │
│  │  Session-based auth  •  http://localhost:8050            │    │
│  └──────────────────────────────────────────────────────────┘    │
└──────────────────────────────────────────────────────────────────┘
```

---

## File Structure

```
outlook-emailscanner/
├── config.py                   # Environment variables and thresholds
├── main.py                     # CLI entry point (serve/test/process/schedule)
├── scheduler.py                # Scheduled scan + nightly stats job
├── requirements.txt
├── .env.example                # Credential placeholders
├── ARCHITECTURE.md             # This file
│
├── auth/
│   ├── oauth2.py               # OAuth2 device-code flow + token auto-refresh (MSAL)
│   └── session.py              # In-memory session store (PBKDF2 passwords, 8hr TTL)
│
├── database/
│   ├── __init__.py
│   └── db.py                   # SQLite CRUD (all tables)
│
├── tools/
│   ├── __init__.py
│   ├── llm_tools.py            # LLM client (OpenAI tool-calling) + rule-based fallback
│   │                           #   + few-shot feedback injection for in-context learning
│   ├── email_tools.py          # GraphEmailSource (OAuth2) + IMAPEmailSource (basic auth)
│   ├── folder_tools.py         # GraphFolderManager (Graph API) + IMAPFolderManager
│   └── smtp_tools.py           # Summary email sender (Graph API when OAuth2, else SMTP)
│
├── agents/
│   ├── __init__.py
│   ├── categorizer.py          # CategoriserAgent — user-category matching, sender routing
│   └── responder.py            # ResponderAgent — draft or defer-to-human
│
├── api/
│   ├── __init__.py
│   └── routes.py               # FastAPI endpoints + auth middleware + pipeline runners
│
├── dashboard/
│   ├── index.html              # Single-page dashboard (role-aware, learning mode)
│   └── login.html              # Login page (session cookie auth)
│
└── tests/
    ├── __init__.py
    ├── mock_data.py            # Mock emails for development
    └── test_pipeline.py        # Full pipeline integration test
```

---

## Key CLI Commands

```bash
python main.py serve       # Start API + dashboard at http://localhost:8050
python main.py test        # Run pipeline test with mock emails
python main.py process     # Process mock emails (no server)
python main.py schedule    # Start server + scheduled scan + nightly stats
python main.py oauth2-setup  # Run OAuth2 device-code flow to authenticate
```

---

## Authentication

### Dashboard Login

Session-based authentication protects all dashboard and API routes.

- Login page: `GET /login` → `dashboard/login.html`
- Credentials validated via `auth/session.py` using PBKDF2-HMAC-SHA256 + per-user salt
- On success: a secure `HttpOnly` session cookie is issued (8-hour TTL)
- Sessions stored in-memory; cleared on server restart (users must re-login)

**Default users:**

| Username | Password   | Role  | Reclassification Access |
|----------|------------|-------|------------------------|
| admin    | admin123   | admin | ✅ Yes                  |
| manasi   | manasi123  | user  | ❌ No                   |
| privacy  | privacy123 | user  | ❌ No                   |

**Public paths** (no auth required): `/login`, `/api/auth/login`, `/api/scan/status`

### Microsoft Graph OAuth2

Outlook email access uses Microsoft Graph API with OAuth2 device-code flow:

1. Run `python main.py oauth2-setup` — get a URL + code
2. Sign in with your Microsoft account in a browser
3. Tokens (access + refresh) are persisted to the `oauth_tokens` DB table
4. Access tokens are auto-refreshed before expiry via MSAL

> Clearing the database also clears OAuth tokens. Re-run `oauth2-setup` after a full DB clear.

---

## Email Processing Pipeline

```
New Outlook email (Graph API — unread filter)
        │
        ▼
[1] GraphEmailSource.fetch_new_emails()
        │  GET /me/mailFolders/{scan_folder}/messages?$filter=isRead eq false
        │  Returns: message_id (internetMessageId), graph_id, subject, sender, body
        │  Scan folder configured via OUTLOOK_SCAN_FOLDER in .env (default: "Pavithras mailbox")
        │
        ▼
[2] Deduplication check: db.email_already_processed(message_id)
        │  If already in DB → move to stored folder (if set) + mark as read → skip
        │
        ▼
[3] db.insert_email()
        │  Persisted with graph_id for future folder moves
        │
        ▼
[4] CategoriserAgent.process()
        │  ├─ Sender-pattern matching (deterministic, before LLM)
        │  │   └─ If sender matches a category's sender_patterns → forced assignment
        │  ├─ LLM tool-call: categorize_email
        │  │   ├─ matched_categories: slugs of user-defined categories that fit the email
        │  │   ├─ flags: is_critical, requires_reply, dsr_detected, dsr_sender_type
        │  │   └─ suggested_category_slug: slug hint when no categories match
        │  ├─ Few-shot feedback injection: last 30 user corrections in system prompt
        │  ├─ DSR override: if dsr_detected → category=dsr, folder=dsr (highest priority)
        │  ├─ If categories matched → move email to primary category folder
        │  └─ If no categories matched → leave email in original folder
        │      └─ Track suggested slug in llm_category_suggestions (frequency counter)
        │
        ▼
[5] source.mark_as_read(graph_id)
        │  Email marked as read immediately after processing so it won't re-appear in scans
        │
        ▼
[6] ResponderAgent.process()
        │  ├─ DSR gate (highest priority — see DSR matrix below)
        │  ├─ Hard eligibility gates (no reply for ecomm/financial/automated senders)
        │  ├─ Category action override (defer_to_human > draft_reply > no_reply_needed > auto)
        │  └─ LLM tool-call: draft_reply | defer_to_human | no_reply_needed
        │
        ▼
[7] Draft saved to SQLite (status=pending) + Outlook Drafts via Graph API
        │
        ▼
[8] db.set_email_action() — records action taken (no_reply_needed, etc.)
        │
        ▼
[9] db.compute_daily_stats()
```

---

## Categorisation Model

The categoriser uses **only user-defined categories** — there are no built-in scoring dimensions. The LLM is given the full list of approved categories (with descriptions, keywords, and sender patterns) and returns the slugs that match.

### Matching priority (highest to lowest)

1. **DSR detection** — if `dsr_detected=true`, category is always `dsr` regardless of other matches
2. **Sender-pattern matching** — deterministic substring match on sender email address, runs before LLM
3. **LLM category matching** — returns `matched_categories` (slugs from approved list only)
4. **`other` fallback** — LLM uses `other` for any email that doesn't fit a more specific category
5. **Unmatched** — if truly no category fits, email stays in its original folder; suggestion tracked

### Unmatched email suggestions

When no category matches, the LLM can suggest a slug (`suggested_category_slug`). These are tracked by frequency in the `llm_category_suggestions` table. View via `GET /api/llm-suggestions`. Threshold configured by `LLM_SUGGESTION_THRESHOLD` (default: 3 occurrences).

---

## Folder Strategy

With Graph API, emails are **moved** (not copied) from the scan folder into their primary category folder. Emails with no matching category are **left in place**.

```
Pavithras mailbox/  (scan folder — configurable via OUTLOOK_SCAN_FOLDER)
├── (unmatched emails stay here)
jira/
├── (emails from jira@pubmatic.com)
meetings/
├── (meeting invites, notes, RSVPs)
personal/
├── (personal emails)
other/
├── (catch-all for emails not fitting a specific category)
dsr/
├── (Data Subject Request emails)
Drafts/
├── (draft replies saved via Graph API)
```

> IMAP path (basic auth fallback): emails are COPY-ed to category folders so they appear in both the scan folder and the category folder simultaneously.

---

## Sender-Pattern Routing

Categories support a `sender_patterns` field (JSON array of email address substrings). This is evaluated **deterministically before the LLM** — if the sender matches, the category is force-assigned.

Example: JIRA category has `sender_patterns: ["jira@pubmatic.com"]` → all emails from that address go to JIRA automatically.

---

## In-Context Learning (Agent Learning Mode)

Users with `reclassification_access` can correct the agent's classifications via the dashboard. Corrections are:

1. Stored in the `email_feedback` table (subject, sender, snippet, original → corrected)
2. Injected as few-shot examples into every subsequent LLM categorisation prompt (last 30 corrections)
3. Visible in the "Learning mode" dashboard view with a pulsing indicator

The agent improves without retraining — corrections take effect on the next scan.

**Learning mode UI** (admin only):
- "Learning mode active" pill in header
- Full email list (including no-reply-needed emails)
- Recategorize button per email
- Feedback column showing correction history count

---

## Category Lifecycle

```
User creates category → status=approved (active immediately)

LLM suggests category slug (tracked in llm_category_suggestions by frequency)
        └─ Admin reviews suggestions via GET /api/llm-suggestions
        └─ Admin can manually create a category from a suggestion

Existing category management:
        ├─ Admin approves pending → status=approved
        └─ Admin rejects → status=rejected
                               └─ affected emails reassigned to 'other'
                               └─ slug added to LLM blocklist (never re-suggested)
                               └─ shown in collapsed "Rejected" section
                               └─ can be re-approved
```

---

## DSR Handling Matrix

All DSR emails are **highest priority** (`is_critical=True`).

| # | DSR Type | Identifiers Present | Auth Letter | Action |
|---|---|---|---|---|
| 1 | Authorized Agent | Any | No | Draft: request signed auth letter |
| 2 | Any DSR | No | — | Draft: request valid identifiers |
| 3 | Any DSR | Yes | — | Defer to human + flag for DSR tool |

Valid identifiers: full name + one of (email, account/customer ID, order reference, date of birth).

---

## Auto-Reply Eligibility Gates

Applied in order before any LLM call:

1. **NO reply** for `ecomm` or `financial` category emails
2. **NO reply** for promotional/automated senders (`noreply`, `newsletter`, `mailer`, etc.)
3. **NO reply** for OTP or password-related emails
4. **REPLY** only if sender domain is personal (`gmail.com`, `yahoo.com`, etc.) **OR** `requires_reply=True`
5. **Category action override** (priority: `defer_to_human` > `draft_reply` > `no_reply_needed` > `auto`)

---

## LLM Configuration

```
Model:    gpt-4.1
Endpoint: stagellm.pubmatic.com (OpenAI-compatible)
Fallback: Rule-based keyword matching against user categories when LLM is unavailable
```

LLM uses **OpenAI tool-calling** with two tool sets:

- `CATEGORIZE_TOOLS` — `categorize_email` (matched_categories, flags, DSR fields, category suggestion)
- `REPLY_TOOLS` — `draft_reply`, `defer_to_human`, `no_reply_needed`

---

## Database Schema

```sql
emails (
    id TEXT PRIMARY KEY,
    message_id TEXT UNIQUE,      -- Internet message-id for deduplication
    graph_id TEXT,               -- Microsoft Graph message ID (for move/read ops)
    subject, sender, recipient, received_at, body,
    raw_headers TEXT,            -- JSON (includes graph_id)
    categories TEXT,             -- JSON array of matched category slugs
    folder TEXT,                 -- primary folder assigned (NULL if unmatched)
    needs_attention INTEGER,     -- 1 = flagged for human review
    attention_reason TEXT,
    category_reasoning TEXT,     -- LLM's classification reasoning
    action TEXT,                 -- no_reply_needed | null
    is_mock INTEGER,             -- 1 = mock email
    resolved INTEGER DEFAULT 0,
    processed_at TEXT            -- UTC ISO timestamp
)

drafts (
    id TEXT PRIMARY KEY,
    email_id TEXT REFERENCES emails(id),
    draft_content TEXT,
    tone TEXT,
    key_points TEXT,             -- JSON array
    status TEXT,                 -- pending | approved | rejected
    is_critical INTEGER,
    criticality_reason TEXT,
    priority TEXT,               -- high | medium | low
    created_at TEXT
)

categories (
    slug TEXT PRIMARY KEY,
    name TEXT,
    description TEXT,
    keywords TEXT,               -- JSON array (content-based matching hints for LLM)
    sender_patterns TEXT,        -- JSON array (deterministic sender-based routing)
    action TEXT,                 -- auto | draft_reply | defer_to_human | no_reply_needed
    action_description TEXT,
    color TEXT,
    is_default INTEGER,          -- 1 = built-in (ecomm/financial/personal/dsr/other)
    status TEXT,                 -- approved | pending | rejected
    is_llm_suggested INTEGER,    -- 1 = auto-created by LLM (starts pending)
    created_at TEXT
)

llm_category_suggestions (
    slug TEXT PRIMARY KEY,       -- suggested category slug
    name TEXT,                   -- suggested category name
    count INTEGER,               -- number of times suggested for unmatched emails
    last_seen TEXT               -- UTC ISO timestamp of last occurrence
)

users (
    username TEXT PRIMARY KEY,
    password_hash TEXT,          -- PBKDF2-HMAC-SHA256
    salt TEXT,
    role TEXT,                   -- admin | user
    reclassification_access INTEGER DEFAULT 0
)

email_feedback (
    id TEXT PRIMARY KEY,
    email_id TEXT,
    subject TEXT,
    sender TEXT,
    body_snippet TEXT,
    original_category TEXT,
    corrected_category TEXT,
    created_at TEXT
)

last_scan (
    id INTEGER PRIMARY KEY,
    success INTEGER,
    emails_processed INTEGER,
    error_message TEXT,
    completed_at TEXT
)

oauth_tokens (
    username TEXT PRIMARY KEY,
    access_token TEXT,
    refresh_token TEXT,
    expires_at TEXT,
    scope TEXT
)

daily_stats (
    date TEXT PRIMARY KEY,
    total_scanned INTEGER,
    needs_attention_count INTEGER,
    drafts_pending_count INTEGER,
    computed_at TEXT
)
```

---

## Email Source: Graph API vs IMAP

| Aspect | Graph API (OAuth2) | IMAP (Basic Auth fallback) |
|---|---|---|
| Auth | OAuth2 device-code flow + auto-refresh | Username + password |
| Fetch | `GET /me/mailFolders/{folder}/messages?$filter=isRead eq false` | IMAP UID SEARCH UNSEEN |
| Move | `POST /me/messages/{id}/move` | IMAP UID COPY + stays in folder |
| Mark read | `PATCH /me/messages/{id}` `{isRead: true}` (after every process) | Automatic on fetch |
| Send summary | `POST /me/sendMail` | SMTP port 587 |
| Microsoft support | ✅ Modern Auth (long-term supported) | ⚠️ Basic Auth (being deprecated) |

> When `OAUTH2_ENABLED=true` in `.env`, `GraphEmailSource` and `GraphFolderManager` are used. Otherwise falls back to `IMAPEmailSource` + `IMAPFolderManager`.

---

## Scheduler

The scheduler (`scheduler.py`) runs three jobs:

1. **Email scan** — configurable via dashboard (manual / hourly / daily). Runs immediately on startup if a non-manual schedule is set.
2. **Daily stats** — runs nightly at 22:00 to compute `daily_stats`.
3. **Retention cleanup** — runs daily at 02:00. Deletes emails and their associated drafts older than **10 days**. Mock emails are excluded.

Scan status is exposed via `GET /api/scan/status` (public, no auth) so the dashboard can poll for the in-progress indicator.

## Data Retention

| Table | Retention | Notes |
|---|---|---|
| emails | 10 days | Auto-deleted by nightly cleanup job (02:00) |
| drafts | 10 days | Deleted alongside their parent email |
| email_feedback | Indefinite | Corrections kept for long-term learning |
| categories | Indefinite | User-defined categories |
| llm_category_suggestions | Indefinite | Frequency counts only (no email content) |
| daily_stats | Indefinite | Aggregated counts only (no email content) |
| oauth_tokens | Indefinite | Cleared only by full DB wipe or explicit revoke |

---

## Dashboard

Access at `http://localhost:8050` after running `python main.py serve`.

**Tabs:**
- **Pending Actions** — emails requiring action (all emails in learning mode, action-only for regular users)
- **Draft Replies** — pending drafts with approve/reject
- **Daily Summary** — historical stats and archived emails
- **Manage Categories** — create/edit/approve/reject categories with keywords, sender patterns, action, colour
- **Scheduler** — configure scan schedule

**Role-based visibility:**

| Feature | Regular User | Admin (reclassification_access) |
|---|---|---|
| Email list | Actions only | All processed emails |
| Category chips | Hidden | Visible |
| Recategorize button | Hidden | Visible |
| Feedback column | Hidden | Visible |
| "Learning mode" pill | Hidden | Visible |

**Notes:**
- All timestamps are stored as UTC and displayed in the browser's local timezone
- Approving a draft marks it `approved` in DB — send manually from your Outlook Drafts folder
- Mock emails are excluded from all UI views
- Category filter dropdown is dynamically populated from the approved categories list

---

## OAuth2 Setup (First-Time / After DB Clear)

```bash
python main.py oauth2-setup
# Follow the URL + code shown in the terminal
# Sign in with your Microsoft account
# Tokens are saved to the oauth_tokens DB table
```

Required Azure AD app permissions (delegated):
- `Mail.ReadWrite`
- `Mail.Send`
- `offline_access`
