"""Quality gate: no prize and no real value -> do not post.

Plain code, no model call. A famous organizer alone is not enough. What
counts:

  - cash: any money amount above zero in the prize text or breakdown
  - a non-cash prize with real value: an internship, a job interview or offer,
    funded travel, hardware, a scholarship or grant, investment, or cloud
    credits worth at least CREDITS_MIN_USD

What never counts on its own: certificates, swag/merch, "networking",
"exposure", recognition, badges, and a $0 prize line (Devpost shows "$0"
for events with no cash prize).

Hand-picked posts (manual_post.py) do not pass through here.
"""

from __future__ import annotations

import re

from pipeline.format_prize import _MONEY_RE, _USD_RATES
from sources.base import Hackathon

CREDITS_MIN_USD = 500

_REAL_NONCASH_RE = re.compile(
    r"\b(?:internships?|interviews?|job offers?|travel|flights?|trip|tickets? to|"
    r"scholarships?|grants?|fellowships?|funding|investment|seed|stipends?|"
    r"laptops?|macbooks?|iphones?|ipads?|gpus?|hardware|devices?|consoles?|"
    r"incubation|accelerator)\b",
    re.IGNORECASE,
)
_CREDITS_RE = re.compile(r"\bcredits?\b", re.IGNORECASE)


def _money_amounts_usd(text: str) -> list[float]:
    """Every money amount in `text`, roughly in USD (unknown currency rate:
    counted at face value; only "> 0" matters for cash)."""
    amounts = []
    for match in _MONEY_RE.finditer(text):
        currency = match.group("sym") or match.group("code1") or match.group("code2")
        raw = match.group("amt1") or match.group("amt2")
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        amounts.append(value * _USD_RATES.get(currency.upper(), 1.0))
    return amounts


def _has_cash(text: str) -> bool:
    # Credits are money-denominated but are not cash; they are judged below.
    if _CREDITS_RE.search(text):
        return False
    return any(amount > 0 for amount in _money_amounts_usd(text))


def _real_noncash(text: str) -> str | None:
    if _CREDITS_RE.search(text):
        amounts = _money_amounts_usd(text)
        # Credits with no stated value cannot be checked against the floor.
        if amounts and max(amounts) >= CREDITS_MIN_USD:
            return "cloud credits"
        return None
    match = _REAL_NONCASH_RE.search(text)
    return match.group(0).lower() if match else None


def check(h: Hackathon) -> tuple[bool, str]:
    """(passes, reason). The reason is logged either way, so a good event the
    gate dropped can be spotted in the run log."""
    items = [item for item in (h.prize_breakdown or []) if item and item.strip()]
    if h.prize_text and h.prize_text.strip():
        items.append(h.prize_text)

    for item in items:
        if _has_cash(item):
            return True, f"cash prize: {item.strip()[:80]}"
    for item in items:
        kind = _real_noncash(item)
        if kind:
            return True, f"non-cash prize ({kind}): {item.strip()[:80]}"

    if not items:
        return False, "no prize information"
    return False, "no cash or real-value prize: " + "; ".join(i.strip()[:60] for i in items[:3])
