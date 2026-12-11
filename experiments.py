import random
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
import yaml
from sqlalchemy import or_
from sqlalchemy.orm import Session

from models import Contact, ContactOutcome, ContactStatus

VARIANTS_PATH = Path("variants.yaml")
MIN_SAMPLE_SIZE_PER_VARIANT = 30


def load_variants(path: Path = VARIANTS_PATH) -> Dict[str, Dict[str, Any]]:
    """Load email variants and their prompt instructions from variants.yaml."""
    if not path.exists():
        raise FileNotFoundError(f"Variants configuration file '{path}' not found.")
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    variants = data.get("variants", data)
    if not isinstance(variants, dict) or not variants:
        raise ValueError(f"No valid variants found in '{path}'.")

    normalized: Dict[str, Dict[str, Any]] = {}
    for key, cfg in variants.items():
        if not isinstance(cfg, dict) or not cfg.get("prompt_instructions"):
            raise ValueError(f"Variant '{key}' must define 'prompt_instructions'.")
        normalized[str(key)] = cfg
    return normalized


def get_variant_counts(session: Session, variant_keys: Iterable[str]) -> Dict[str, int]:
    """Count existing assigned contacts per variant key in the database."""
    counts = {str(k): 0 for k in variant_keys}
    rows = (
        session.query(Contact.variant)
        .filter(Contact.variant.isnot(None))
        .all()
    )
    for (var_key,) in rows:
        if var_key in counts:
            counts[var_key] += 1
        elif var_key:
            counts[var_key] = counts.get(var_key, 0) + 1
    return counts


def assign_variant_for_contact(
    contact: Any,
    variants: Dict[str, Dict[str, Any]],
    session: Optional[Session] = None,
    counts: Optional[Dict[str, int]] = None,
) -> str:
    """
    Deterministically assign a variant to a contact while keeping overall
    variant distribution roughly balanced. Never overwrites an existing variant.
    """
    existing = getattr(contact, "variant", None)
    if existing:
        return existing

    if not variants:
        raise ValueError("Cannot assign variant from an empty variants mapping.")

    variant_keys = sorted(variants.keys())

    if counts is None:
        if session is not None:
            counts = get_variant_counts(session, variant_keys)
        else:
            counts = {k: 0 for k in variant_keys}

    min_count = min(counts.get(k, 0) for k in variant_keys)
    least_used = [k for k in variant_keys if counts.get(k, 0) == min_count]

    email_seed = (getattr(contact, "email", None) or str(getattr(contact, "id", ""))).strip().lower()
    rng = random.Random(email_seed)
    chosen = rng.choice(least_used)

    contact.variant = chosen
    counts[chosen] = counts.get(chosen, 0) + 1
    return chosen


def compute_variant_report(
    session: Session,
    variants: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Compute raw per-variant counts and reply rates (no statistical significance claims).

    Returns (rows, sample_too_small) where sample_too_small is True if any variant
    has fewer than 30 sends.
    """
    sent_contacts = (
        session.query(Contact)
        .filter(
            Contact.variant.isnot(None),
            or_(
                Contact.sent_at.isnot(None),
                Contact.status.in_([
                    ContactStatus.SENT,
                    ContactStatus.REPLIED,
                    ContactStatus.BOUNCED,
                ]),
            ),
        )
        .all()
    )

    variant_keys = set(variants.keys()) if variants else set()
    for c in sent_contacts:
        if c.variant:
            variant_keys.add(c.variant)

    rows: List[Dict[str, Any]] = []
    for key in sorted(variant_keys):
        group = [c for c in sent_contacts if c.variant == key]
        sent = len(group)

        replies = sum(
            1
            for c in group
            if c.status == ContactStatus.REPLIED
            or c.outcome in (ContactOutcome.REPLIED, ContactOutcome.INTERESTED, ContactOutcome.INTERVIEW)
        )
        interested = sum(
            1
            for c in group
            if c.outcome in (ContactOutcome.INTERESTED, ContactOutcome.INTERVIEW)
        )
        interview = sum(
            1
            for c in group
            if c.outcome == ContactOutcome.INTERVIEW
        )
        reply_rate = (replies / sent * 100.0) if sent > 0 else 0.0
        name = variants[key].get("name", key) if variants and key in variants else key

        rows.append({
            "variant": key,
            "name": name,
            "sent": sent,
            "replies": replies,
            "reply_rate": reply_rate,
            "interested": interested,
            "interview": interview,
        })

    sample_too_small = (len(rows) == 0) or any(r["sent"] < MIN_SAMPLE_SIZE_PER_VARIANT for r in rows)
    return rows, sample_too_small
