"""Collapses an itemized prize breakdown into one short, scannable phrase
for the Telegram post's headline line. Never invents or estimates a
number — anything ambiguous degrades to a vaguer-but-true summary.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

_CODES = r"USD|EUR|GBP|INR|CAD|AUD|KZT|RUB"
# "1,000,000" or "1.5", and also "1 000 000": tenge and rubles are written
# with spaced thousands.
_AMOUNT = r"\d{1,3}(?:[ \u00a0]\d{3})+(?!\d)|[\d,]+(?:\.\d+)?"
_MONEY_RE = re.compile(
    rf"(?:(?P<sym>[$€£₹₸₽])|(?P<code1>{_CODES})\b)\s*(?P<amt1>{_AMOUNT})"
    rf"|(?P<amt2>[\d,]+(?:\.\d+)?)\s*(?P<code2>{_CODES})\b"
    # "500 000 ₸", "1 000 000 тенге": the sign or word after the number.
    rf"|(?P<amt3>{_AMOUNT})\s*(?P<sym3>[₸₽]|тенге|тг\b|руб)",
    re.IGNORECASE,
)
_WORD_CURRENCY = {"тенге": "KZT", "тг": "KZT", "руб": "RUB"}

# Static, approximate rates — not a live FX feed (no new paid dependency).
# Good enough for a rough "(~$X)" hint on a prize figure, not for anything
# that needs precision. USD itself maps to 1.0 so no suffix gets added.
_USD_RATES: dict[str, float] = {
    "$": 1.0, "USD": 1.0,
    "€": 1.08, "EUR": 1.08,
    "£": 1.27, "GBP": 1.27,
    "₹": 0.012, "INR": 0.012,
    "CAD": 0.73,
    "AUD": 0.66,
    # Same rough rates as src/core/prize.py.
    "₸": 1 / 480, "KZT": 1 / 480,
    "₽": 1 / 90, "RUB": 1 / 90,
}


def _usd_estimate(currency: str, amount: float) -> str | None:
    rate = _USD_RATES.get(currency.upper())
    if rate is None or rate == 1.0 or amount <= 0:
        return None
    usd = amount * rate
    usd_str = f"{usd:,.0f}" if usd >= 100 else f"{usd:,.2f}"
    return f"~${usd_str}"


def _with_usd_suffix(text: str) -> str:
    """Appends a '(~$X)' hint when `text` holds exactly one money amount and
    it is not in dollars: '₹54,00,000+' -> '₹54,00,000+ (~$64,800)'. Text
    with several amounts gets none, since guessing which one to convert
    would be misleading."""
    try:
        matches = list(_MONEY_RE.finditer(text))
        if len(matches) != 1 or "(~$" in text:
            return text
        money = money_from_match(matches[0])
        if not money:
            return text
        currency, amount = money
        usd = _usd_estimate(currency, amount)
        return f"{text.strip()} ({usd})" if usd else text
    except Exception:
        return text


def money_from_match(match: re.Match) -> tuple[str, float] | None:
    """(currency, amount) for one _MONEY_RE match."""
    currency = (match.group("sym") or match.group("code1") or match.group("code2")
                or match.group("sym3"))
    currency = _WORD_CURRENCY.get(currency.lower(), currency).upper()
    amount_str = match.group("amt1") or match.group("amt2") or match.group("amt3")
    try:
        return currency, float(re.sub(r"[,\s\u00a0]", "", amount_str))
    except ValueError:
        return None


def _parse_money(text: str) -> tuple[str, float] | None:
    match = _MONEY_RE.search(text)
    return money_from_match(match) if match else None


def _format_amount(amount: float) -> str:
    if amount == int(amount):
        return f"{int(amount):,}"
    return f"{amount:,.2f}"


def summarize_prize(prize_breakdown: list[str], prize_text: str | None) -> str | None:
    """`prize_breakdown` items look like 'Title: Value' (e.g. '1st Prize:
    $500 of USDT') or bare non-cash values. Returns None only when nothing
    usable exists at all — callers omit the whole prize line in that case."""
    try:
        if not prize_breakdown:
            return _with_usd_suffix(prize_text) if prize_text else None

        cash: list[tuple[str, float]] = []
        noncash: list[tuple[str, str]] = []  # (label, value-as-shown)

        for item in prize_breakdown:
            if ":" in item:
                label, value = item.split(":", 1)
                label, value = label.strip(), value.strip()
            else:
                label, value = item.strip(), item.strip()
            if not value:
                continue
            money = _parse_money(value)
            if money:
                cash.append(money)
            else:
                noncash.append((label, value))

        currencies = {c for c, _ in cash}

        if len(currencies) > 1:
            # Different currencies can't be summed without a conversion
            # rate, and a stale rate is worse than a vague summary.
            return (_with_usd_suffix(prize_text) if prize_text else None) or f"{len(prize_breakdown)} prizes"

        if cash:
            total_amount = sum(amount for _, amount in cash)
            total = _format_amount(total_amount)
            symbol = next(iter(currencies))
            pool = f"Prize pool {symbol}{total}"
            usd = _usd_estimate(symbol, total_amount)
            if usd:
                pool = f"{pool} ({usd})"
            if noncash:
                # Non-cash items carry no comparable number, so "highest
                # value" falls back to breakdown order — items are already
                # ranked 1st/2nd/3rd/etc. by the source.
                _, top_value = noncash[0]
                return f"{pool} + {top_value}"
            return pool

        if noncash:
            _, top_value = noncash[0]
            return top_value

        return _with_usd_suffix(prize_text) if prize_text else None
    except Exception:
        logger.warning("format_prize: failed to summarize %r", prize_breakdown, exc_info=True)
        return prize_text or None
