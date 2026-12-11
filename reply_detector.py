import base64
import email
from email import policy
import logging
import re
from datetime import datetime
from typing import Dict, Any, Optional, List, Tuple
from sqlalchemy.orm import Session

from models import Contact, ContactOutcome, ContactStatus, Reply, ReplyClassification
from llm import LLMClient, LLMError

logger = logging.getLogger(__name__)

CLASSIFICATION_PROMPT_TEMPLATE = """You are an email classification assistant.
A student sent an internship inquiry cold email and received the following response.

Email Response:
\"\"\"{reply_text}\"\"\"

Classify this email response into EXACTLY one of the following four labels:
1. interested - They want to interview, chat, ask for resume/portfolio, or explore internship openings.
2. declined - They explicitly rejected, have no openings, are not hiring interns, or passed.
3. redirected - They pointed to someone else (e.g. "reach out to X", "contact our university recruiter Y", or "apply via this link/portal").
4. auto_reply - An automated out-of-office, vacation responder, or delivery notification.

Output ONLY the label word (interested, declined, redirected, or auto_reply) with no punctuation or explanation.
LABEL: <label>"""


def build_classification_prompt(reply_text: str) -> str:
    """Builds prompt to classify email reply."""
    truncated = reply_text[:2000] if reply_text else ""
    return CLASSIFICATION_PROMPT_TEMPLATE.format(reply_text=truncated)


def parse_classification_label(raw_output: str) -> ReplyClassification:
    """
    Parses LLM response into ReplyClassification enum.
    Defaults to auto_reply or interested based on best match, with safe fallback.
    """
    if not raw_output:
        return ReplyClassification.INTERESTED

    cleaned = raw_output.strip().lower()
    # Check for LABEL: ... pattern
    match = re.search(r"label:\s*([a-z_]+)", cleaned)
    if match:
        token = match.group(1).strip()
    else:
        token = cleaned.split()[0].strip().strip(".:;,")

    if "interested" in token:
        return ReplyClassification.INTERESTED
    elif "decline" in token:
        return ReplyClassification.DECLINED
    elif "redirect" in token:
        return ReplyClassification.REDIRECTED
    elif "auto" in token or "ooo" in token or "office" in token:
        return ReplyClassification.AUTO_REPLY

    return ReplyClassification.INTERESTED


def classify_reply_text(llm: LLMClient, reply_text: str) -> ReplyClassification:
    """Classifies reply text using the LLM client."""
    prompt = build_classification_prompt(reply_text)
    try:
        response = llm.generate(prompt)
        return parse_classification_label(response)
    except Exception as e:
        logger.warning(f"Failed to classify reply with LLM ({e}), defaulting to 'interested'")
        return ReplyClassification.INTERESTED


def is_bounce_message(from_header: str, subject_header: str, body_text: str) -> bool:
    """
    Determines if an email message is a mail delivery failure / bounce message.
    """
    from_lower = (from_header or "").lower()
    subj_lower = (subject_header or "").lower()
    body_lower = (body_text or "").lower()

    bounce_senders = [
        "mailer-daemon",
        "postmaster",
        "mail delivery subsystem",
        "mail-daemon",
        "mailerdaemon"
    ]
    if any(s in from_lower for s in bounce_senders):
        return True

    bounce_subjects = [
        "delivery status notification",
        "undeliverable",
        "failure notice",
        "mail delivery failed",
        "returned mail",
        "undelivered mail"
    ]
    if any(s in subj_lower for s in bounce_subjects):
        return True

    bounce_body_signatures = [
        "550 5.1.1",
        "address rejected",
        "user unknown",
        "recipient address rejected",
        "delivery has failed to these recipients"
    ]
    if any(s in body_lower for s in bounce_body_signatures):
        return True

    return False


def extract_email_body_and_headers(msg_payload: Dict[str, Any]) -> Tuple[str, str, str, datetime]:
    """
    Extracts headers (From, Subject, Date) and plain text body from a Gmail API message resource.
    """
    headers = {
        h.get("name", "").lower(): h.get("value", "")
        for h in msg_payload.get("payload", {}).get("headers", [])
    }
    from_header = headers.get("from", "")
    subject_header = headers.get("subject", "")
    date_header = headers.get("date", "")

    # Parse date
    received_at = datetime.now()
    if date_header:
        try:
            parsed_tuple = email.utils.parsedate_to_datetime(date_header)
            if parsed_tuple:
                # Convert to naive local datetime
                received_at = parsed_tuple.replace(tzinfo=None)
        except Exception:
            received_at = datetime.now()

    # Extract body text from parts or body
    body_text = ""
    payload = msg_payload.get("payload", {})

    def recurse_parts(part: Dict[str, Any]) -> str:
        mime = part.get("mimeType", "")
        body_data = part.get("body", {}).get("data")
        if mime == "text/plain" and body_data:
            try:
                return base64.urlsafe_b64decode(body_data).decode("utf-8", errors="replace")
            except Exception:
                pass
        for sub_part in part.get("parts", []):
            res = recurse_parts(sub_part)
            if res:
                return res
        return ""

    if payload.get("parts"):
        body_text = recurse_parts(payload)
    elif payload.get("body", {}).get("data"):
        try:
            body_text = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="replace")
        except Exception:
            body_text = ""

    if not body_text:
        body_text = msg_payload.get("snippet", "")

    return from_header, subject_header, body_text.strip(), received_at


def sync_replies_for_contacts(
    session: Session,
    gmail_service,
    llm: LLMClient,
    user_email: Optional[str] = None
) -> Tuple[int, int, int]:
    """
    Scans Gmail for contacts with status 'sent' or 'replied' (to detect new incoming messages idempotently).
    - Checks for bounces (mailer-daemon/undeliverable) -> status 'bounced'
    - Checks for direct incoming replies from the contact -> status 'replied'
    - Idempotently records reply text, received_at, and LLM classification in `replies` table
    - Never sends any email (strictly read-only)

    Returns (replied_count, bounced_count, already_synced_count)
    """
    eligible_contacts = (
        session.query(Contact)
        .filter(Contact.status.in_([ContactStatus.SENT, ContactStatus.REPLIED]))
        .all()
    )
    if not eligible_contacts:
        return 0, 0, 0

    replied_count = 0
    bounced_count = 0
    already_synced_count = 0

    user_addr = (user_email or "").strip().lower()

    for contact in eligible_contacts:
        contact_email = contact.email.strip().lower()

        # Query messages related to this contact's email address
        # 1. Check for incoming replies: from contact
        query_str = f"from:{contact_email}"
        try:
            res = gmail_service.users().messages().list(userId="me", q=query_str).execute()
            messages = res.get("messages", [])
        except Exception as e:
            logger.warning(f"Error querying Gmail messages for {contact_email}: {e}")
            messages = []

        # 2. Check for potential bounces referencing this email address
        bounce_query = f"to:{contact_email} (from:mailer-daemon OR from:postmaster OR subject:delivery)"
        try:
            bounce_res = gmail_service.users().messages().list(userId="me", q=bounce_query).execute()
            bounce_msgs = bounce_res.get("messages", [])
        except Exception as e:
            logger.warning(f"Error querying Gmail bounces for {contact_email}: {e}")
            bounce_msgs = []

        is_bounced = False
        latest_reply = None

        # Process bounce messages
        for b_meta in bounce_msgs:
            msg_id = b_meta.get("id")
            if not msg_id:
                continue
            try:
                msg_full = gmail_service.users().messages().get(userId="me", id=msg_id, format="full").execute()
                f_from, f_subj, f_body, f_date = extract_email_body_and_headers(msg_full)
                if is_bounce_message(f_from, f_subj, f_body):
                    is_bounced = True
                    break
            except Exception as e:
                logger.warning(f"Could not retrieve bounce message {msg_id}: {e}")

        if is_bounced:
            contact.status = ContactStatus.BOUNCED
            session.commit()
            bounced_count += 1
            logger.info(f"Marked {contact_email} as bounced.")
            continue

        # Process reply messages
        for r_meta in messages:
            msg_id = r_meta.get("id")
            if not msg_id:
                continue

            # Idempotency check: does this message_id already exist in DB?
            existing_reply = session.query(Reply).filter_by(message_id=msg_id).first()
            if existing_reply:
                already_synced_count += 1
                # If reply already recorded but contact was still sent, ensure status is replied
                if contact.status != ContactStatus.REPLIED:
                    contact.status = ContactStatus.REPLIED
                    session.commit()
                continue

            try:
                msg_full = gmail_service.users().messages().get(userId="me", id=msg_id, format="full").execute()
                f_from, f_subj, f_body, f_date = extract_email_body_and_headers(msg_full)

                # Confirm it's from the contact and not an outbound sent by the user
                if contact_email in f_from.lower():
                    # Classify with LLM
                    classification = classify_reply_text(llm, f_body)

                    reply_entry = Reply(
                        contact_id=contact.id,
                        message_id=msg_id,
                        thread_id=msg_full.get("threadId"),
                        sender=f_from,
                        subject=f_subj,
                        body=f_body,
                        classification=classification,
                        received_at=f_date
                    )
                    session.add(reply_entry)
                    contact.status = ContactStatus.REPLIED
                    if classification == ReplyClassification.INTERESTED:
                        if contact.outcome != ContactOutcome.INTERVIEW:
                            contact.outcome = ContactOutcome.INTERESTED
                    elif contact.outcome == ContactOutcome.NO_REPLY:
                        contact.outcome = ContactOutcome.REPLIED
                    session.commit()
                    replied_count += 1
                    logger.info(
                        f"Detected reply from {contact_email}. Classified as '{classification.value}'."
                    )
                    break
            except Exception as e:
                logger.warning(f"Could not process reply message {msg_id}: {e}")

    return replied_count, bounced_count, already_synced_count
