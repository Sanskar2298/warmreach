# intern-outreach (warmreach)

A personal, approval-gated CLI tool that drafts personalized internship cold outreach emails and sends them only after explicit manual approval.

---

## Global Rules & Safety Architecture
- **Dry-run by default**: No real emails will ever be sent unless dry-run mode is explicitly disabled (`DRY_RUN=false` in `.env`) **AND** the `--confirm` CLI flag is passed.
- **Strict Approval Gate**: **ONLY** contacts with status `approved` can ever be sent.
- **Global Inviolable Block**: Contacts marked `replied`, `bounced`, or `do_not_contact` are permanently and globally blocked from all outbound sending pipelines.
- **Read-Only Reply Detection**: The `sync-replies` command is strictly read-only and never transmits emails.
- **Single Follow-Up Rule**: Exactly at most **one** follow-up can ever be sent per contact, gated by status `sent` for 7+ days with no reply and `followup_sent_at is None`. Follow-ups must pass standard review and approval.
- **Zero-Risk Credentials**: All passwords, API keys, and credential files are strictly ignored in `.gitignore`.
- **Daily Rate Cap**: Hard limit of 30 sends per calendar day (counted dynamically from the database for initial + follow-up sends).
- **Anti-Spam Throttling**: 60–180 second randomized delay between consecutive live sends.
- **Fail-Safe Abort**: Immediately aborts batch transmission on any error to protect sender reputation.
- **Validation Guardrails**:
  - Initial drafts: `<130 words`, no links, `SUBJECT:` + `BODY:`.
  - Follow-up drafts: `<60 words`, no links, `SUBJECT:` + `BODY:`.

---

## Project Structure

```text
.
├── config.py             # App configuration & settings (pydantic-settings)
├── database.py           # SQLite connection, session management & schema migration
├── models.py             # SQLAlchemy models (Contact, Reply, Status/Outcome Enums)
├── importer.py           # CSV contact import & validation logic
├── llm.py                # LLM client abstractions (GeminiClient, OllamaClient)
├── drafter.py            # Draft & follow-up prompt builders, parsers & length validators
├── experiments.py        # A/B variant loader, balanced seeded assignment & report aggregator
├── reviewer.py           # Interactive terminal review loop & approval gatekeeper
├── sender.py             # Dispatcher (SMTP/OAuth), global block check, daily cap & pacing
├── reply_detector.py     # Gmail reply sync, bounce parser & LLM reply classification
├── cli.py                # Typer CLI application entry point
├── profile.yaml          # User profile configuration (name, degree, skills, projects, goal)
├── variants.yaml         # A/B email prompt variants (A, B, C)
├── contacts.csv          # Sample CSV template with mock contacts
├── requirements.txt      # Python dependencies
├── .env.example          # Environment variables template
├── .gitignore            # Git exclusion rules
├── tests/                # Unit & integration test suite (56 unit tests)
│   ├── __init__.py
│   ├── test_contacts.py  # Email validation and duplicate handling tests
│   ├── test_llm.py       # Mocked tests for LLM client, retries, and pacing
│   ├── test_drafts.py    # Tests for draft generation, validation, and retry logic
│   ├── test_review.py    # Tests for interactive review actions and sending safety gate
│   ├── test_sender.py    # Tests for daily cap enforcement, dry-run, and live send logic
│   ├── test_followups.py # Tests for follow-up qualification, 60-word cap, and global status blocking
│   ├── test_replies.py   # Tests for reply sync, bounce detection, and LLM classification
│   └── test_variants.py  # Tests for A/B variant assignment, outcome tracking, and reporting
└── README.md             # Documentation and testing instructions
```

---

## Setup Instructions

### 1. Prerequisites
- Python 3.11+
- Git

### 2. Virtual Environment Setup
```bash
# Windows (PowerShell)
python -m venv .venv
.venv\Scripts\Activate.ps1

# Linux / macOS
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install Dependencies
```bash
pip install -r requirements.txt
```

### 4. Configure Environment
Copy `.env.example` to `.env`:
```bash
# Windows
copy .env.example .env

# Linux / macOS
cp .env.example .env
```
Configure your `.env`:
- `LLM_PROVIDER`: `gemini` (free from [Google AI Studio](https://aistudio.google.com/app/apikey)) or `ollama`.
- `GEMINI_API_KEY`: Your Gemini key.
- `EMAIL_SEND_METHOD`: `smtp` (easiest via [Google App Password](https://myaccount.google.com/apppasswords)) or `oauth`.
- `DRY_RUN`: Defaults to `true` for maximum safety.

> [!IMPORTANT]
> **Gmail OAuth Scopes & Token Regeneration**:
> Gmail OAuth now uses two scopes:
> - `https://www.googleapis.com/auth/gmail.send`
> - `https://www.googleapis.com/auth/gmail.readonly`
> If you previously generated a `token.json` with only the send scope, **you must delete `token.json`** so the application can prompt you to re-authenticate with the read-only scope for `sync-replies`.

---

## Commands & Usage Workflow

### 1. Import Contacts
Import contacts from CSV into SQLite:
```bash
python cli.py import-contacts contacts.csv
```

### 2. Test LLM Connectivity
```bash
python cli.py test-llm "say hello"
```

### 3. Generate Initial Drafts (with A/B Variants)
Draft personalized emails for contacts with status `new` (<130 words, no links):
```bash
python cli.py generate-drafts --limit 5
```
Each contact is deterministically assigned a balanced variant from `variants.yaml` (`A`: Short & Question-First, `B`: Project-First, `C`: Longer with Specific Ask) and stored permanently on the contact record so it never changes later.

### 4. Review and Approve Drafts
Interactively review, edit, approve, or reject drafts in the terminal:
```bash
python cli.py review
```
Keybindings in review mode:
- `a`: **Approve** (marks status as `approved` — only state eligible for sending).
- `e`: **Edit** (opens draft in editor or interactive prompts, then re-displays for approval).
- `s`: **Skip** (leaves as `drafted` to decide later).
- `d`: **Do Not Contact** (marks status as `do_not_contact`).
- `q`: **Quit & Save** (commits all progress and exits).

### 5. Send Approved Emails
- **Dry-run mode (default)**:
  ```bash
  python cli.py send
  ```
- **Real live send mode** (requires `DRY_RUN=false` in `.env` AND `--confirm` flag):
  ```bash
  python cli.py send --confirm
  ```

### 6. Synchronize Replies and Bounces (Read-Only)
Scan Gmail for incoming replies and delivery failure bounces from your sent contacts:
```bash
python cli.py sync-replies
```
- Completely read-only (never transmits anything).
- Idempotent: checks message IDs so repeated syncs never duplicate database records.
- Classifies each reply using your configured LLM into one of:
  - `interested`
  - `declined`
  - `redirected`
  - `auto_reply`
- Automatically updates the contact status to `replied` or `bounced` (preventing any future cold outreach to them).

### 7. Manage Contact Status Manually
Update status for contacts who reached out on other channels or unsubscribed:
```bash
python cli.py mark user@example.com replied
python cli.py mark bad@example.com bounced
python cli.py mark unsubscribe@example.com do_not_contact
```

### 8. Automated Follow-Ups (7+ Days, Max 1 Follow-up)
Find contacts sent 7+ days ago with no reply and no previous follow-up. Generates a polite, short follow-up (<60 words, no links) and moves them to `drafted`:
```bash
python cli.py followups
```
After drafting follow-ups, review and approve them via `python cli.py review` and send with `python cli.py send`!

### 9. A/B Experiment Outcomes & Reporting
Track contact outcomes (`no_reply`, `replied`, `interested`, `interview`) manually when someone advances to an interview:
```bash
python cli.py mark-outcome user@example.com interview
```
View raw per-variant counts and reply rates (no statistical significance claims):
```bash
python cli.py report
```
If any variant has fewer than 30 sends, `report` prints a warning that the sample is too small to conclude anything.

---

## Running Tests

Run the complete test suite (56 unit, safety, and integration tests):
```bash
pytest -v
```
