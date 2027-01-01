"""Best-effort date parsing for the free-text `deadline` field.

`Opportunity.deadline` is a String(200) filled by the LLM extractor, which is
told to emit "a date string or description" -- so it holds "12 September 2026",
"March 20, 2025", "2026-09-12" and also "Rolling", "TBA" and prose. There is no
parsed-date column to sort on, and adding one would not help the rows already
in the table, so publishing parses the text at read time instead.

Two rules keep this conservative, because the cost of the two failure modes is
not symmetric: sorting a live post late is a nuisance, dropping one as expired
is lost content the channel never sees.

  * Anything not confidently understood returns None -- which sorts last and is
    NEVER treated as expired.
  * An ambiguous all-numeric date (12/09/2026 -- day-first or month-first?)
    returns None rather than guessing, unless one component is > 12 and settles
    it. Dots settle it too: 05.10.2026 is only ever written day-first.
"""

import re
from datetime import date, datetime, timedelta, timezone

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

# "Rolling", "ongoing", "no deadline" are real, common values and mean "not
# dated", not "unparseable" -- but both answer None here, so they need no
# separate branch. They are listed only so a reader knows they were considered.

_MONTH_RE = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DAY_RE = r"(\d{1,2})(?:st|nd|rd|th)?"
_YEAR_RE = r"(\d{4})"

# ISO first: 2026-09-12 (also 2026/09/12). Unambiguous, so it wins outright.
_ISO = re.compile(rf"\b{_YEAR_RE}[-/](\d{{1,2}})[-/](\d{{1,2}})\b")
# "12 September 2026", "12 Sept 2026"
_DAY_MONTH_YEAR = re.compile(rf"\b{_DAY_RE}\s+{_MONTH_RE}\s+{_YEAR_RE}\b", re.I)
# "September 12, 2026", "Sept 12 2026"
_MONTH_DAY_YEAR = re.compile(rf"\b{_MONTH_RE}\s+{_DAY_RE},?\s+{_YEAR_RE}\b", re.I)
# Year-less: "12 September" / "September 12". Resolved against `today` below.
_DAY_MONTH = re.compile(rf"\b{_DAY_RE}\s+{_MONTH_RE}\b", re.I)
_MONTH_DAY = re.compile(rf"\b{_MONTH_RE}\s+{_DAY_RE}\b", re.I)
# All-numeric: 12/09/2026, 12.09.2026
_NUMERIC = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")
# "25.10.26", "25/10/26". Same separator twice, so a time range can't match.
_SHORT_YEAR = re.compile(r"(?<![\d/.])(\d{1,2})([/.])(\d{1,2})\2([23]\d)(?![\d/]|\.\d)")

# Russian and Kazakh month names, which the extractor sometimes copies as is.
# Whole words only: "мар" + anything would also match "марафон".
_CYRILLIC_MONTHS = {
    "jan": r"январ[ья]|янв|қаңтар",
    "feb": r"феврал[ья]|фев|ақпан",
    "mar": r"марта?|наурыз",
    "apr": r"апрел[ья]|апр|сәуір",
    "may": r"ма[йя]|мамыр",
    "jun": r"июн[ья]|маусым",
    "jul": r"июл[ья]|шілде",
    "aug": r"августа?|авг|тамыз",
    "sep": r"сентябр[ья]|сент?|қыркүйек",
    "oct": r"октябр[ья]|окт|қазан",
    "nov": r"ноябр[ья]|ноя|қараша",
    "dec": r"декабр[ья]|дек|желтоқсан",
}
_CYRILLIC_MONTH = re.compile(
    r"\b(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _CYRILLIC_MONTHS.items()) + r")\b", re.I
)

# The web catalogs write "Dates not announced — last checked August 22, 2026":
# the only date there is when someone looked, not a deadline.
_NOT_ANNOUNCED = re.compile(r"not (?:yet )?announced|last checked", re.I)
# Still open after any single date in the text has gone by.
_OPEN_ENDED = re.compile(r"\b(?:rolling|ongoing|year-round|until filled)\b", re.I)

# "19–20 Dec 2026", "Dec 19-20, 2026", "29 June – 3 July 2026", "June 29 to
# July 3, 2026": only the last day says when it's over.
_TO = r"\s*(?:-|\u2011|–|—|\bto\b|\buntil\b)\s*"
_RANGES = (
    (re.compile(rf"\b{_DAY_RE}\s+{_MONTH_RE}{_TO}(?=\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_RE})", re.I), ""),
    (re.compile(rf"\b{_MONTH_RE}\s+{_DAY_RE}{_TO}(?={_MONTH_RE}\s+\d)", re.I), ""),
    (re.compile(rf"(?<![\d/.-])\b{_DAY_RE}{_TO}(?=\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_RE})", re.I), ""),
    (re.compile(rf"\b{_MONTH_RE}\s+{_DAY_RE}{_TO}(?=\d{{1,2}}\b(?!\s+{_MONTH_RE}))", re.I), r"\1 "),
)
# The same ranges, to keep the first day instead. The year goes only when a range
# crosses New Year ("30 Dec – 2 Jan 2027" starts in 2026) -- see _first_days().
_DAY2 = r"\d{1,2}(?:st|nd|rd|th)?"
_FIRST_DAY_RANGES = (
    re.compile(rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m>{_MONTH_RE}){_TO}{_DAY2}\s+(?P<m2>{_MONTH_RE})(?P<y>,?\s+20\d{{2}})?\b", re.I),
    re.compile(rf"\b(?P<m>{_MONTH_RE})\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?{_TO}(?P<m2>{_MONTH_RE})\s+{_DAY2}(?P<y>,?\s+20\d{{2}})?\b", re.I),
    re.compile(rf"(?<![\d/.-])\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?{_TO}{_DAY2}\s+(?P<m>{_MONTH_RE})(?P<y>,?\s+20\d{{2}})?\b", re.I),
    re.compile(rf"\b(?P<m>{_MONTH_RE})\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?{_TO}{_DAY2}\b(?!\s+{_MONTH_RE})(?P<y>,?\s+20\d{{2}})?\b", re.I),
)
# A lone date next to these is when something begins, not when it ends.
_STARTS = re.compile(
    r"\b(?:from|starts?|starting|begins?|beginning|since|kick-?off"
    r"|со?|начало|начин\w*|старт\w*|баста\w*)\b", re.I
)
_LENGTH = re.compile(
    r"\b(?:(?!1[\s-]*day\b)\d+[\s-]*days?|weeks?|months?|years?|semesters?"
    r"|(?!1[\s-]*(?:день|күн)\b)\d{1,2}[\s-]*(?:дн|ден|күн)\w*"
    r"|недел\w*|месяц\w*|семестр\w*|апта\w*|\d{1,2}[\s-]*(?:год\w*|лет|ай|жыл))\b", re.I
)

# "23 November – December 2026": over at some unnamed day of that month.
_MONTH_ONLY = re.compile(rf"(?<!\d )(?<!st )(?<!nd )(?<!rd )(?<!th )\b{_MONTH_RE}\s+{_YEAR_RE}\b", re.I)


def _build(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:  # 31 February, month 13, and other LLM slips
        return None


def _normalize(text: str) -> str:
    """`text` with two-digit years and Cyrillic months rewritten into the forms
    the patterns above read: "25.10.26" -> "25.10.2026", "10 августа" -> "10 aug"."""
    text = _SHORT_YEAR.sub(r"\1\2\3\g<2>20\4", text)
    return _CYRILLIC_MONTH.sub(lambda m: m.lastgroup, text)


def parse_deadline(text: str | None, today: date | None = None) -> date | None:
    """The date `text` refers to, or None if it does not confidently name one.

    `today` only resolves a year-less deadline ("12 September"), which is read
    as the next such date not yet past -- the reading that cannot retire a
    still-open opportunity.
    """
    if not text or _NOT_ANNOUNCED.search(text):
        return None
    today = today or date.today()
    text = _normalize(text)

    if m := _ISO.search(text):
        return _build(int(m[1]), int(m[2]), int(m[3]))

    if m := _DAY_MONTH_YEAR.search(text):
        return _build(int(m[3]), _MONTHS[m[2][:3].lower()], int(m[1]))

    if m := _MONTH_DAY_YEAR.search(text):
        return _build(int(m[3]), _MONTHS[m[1][:3].lower()], int(m[2]))

    if m := _NUMERIC.search(text):
        first, second, year = int(m[1]), int(m[2]), int(m[3])
        if first > 12 and second <= 12:
            return _build(year, second, first)  # day-first, settled
        if second > 12 and first <= 12:
            return _build(year, first, second)  # month-first, settled
        if "/" not in m[0]:
            return _build(year, second, first)  # dots are day-first
        return None  # genuinely ambiguous -- do not guess

    for pattern, day_first in ((_DAY_MONTH, True), (_MONTH_DAY, False)):
        if m := pattern.search(text):
            day = int(m[1]) if day_first else int(m[2])
            month = _MONTHS[(m[2] if day_first else m[1])[:3].lower()]
            for year in (today.year, today.year + 1):
                if (parsed := _build(year, month, day)) and parsed >= today:
                    return parsed
            return None

    return None


def is_expired(text: str | None, today: date | None = None) -> bool:
    """Whether `text` names a date that has already passed.

    Deadline == today is NOT expired: an application due "12 September" is open
    for all of the 12th.
    """
    today = today or date.today()
    return has_passed_since(text, today, today)


def has_passed_since(text: str | None, collected: date, today: date | None = None) -> bool:
    """Like is_expired(), but reads a year-less date from when the row was
    collected. "12 September" on a row collected in August 2026 means 2026, so
    it has passed by December; is_expired() would read it as next September.

    With several dates ("19 Oct 2026, 1 Mar 2027") all of them must have
    passed, and any that can't be read counts as still open.
    """
    today = today or date.today()
    if not text or _NOT_ANNOUNCED.search(text) or _OPEN_ENDED.search(text):
        return False
    text = _normalize(text)
    # "October 2026; final round March 2027" -- a later year is still ahead.
    if any(int(y) > today.year for y in re.findall(r"\b20\d{2}\b", text)):
        return False

    found = _all_dates(text, collected)
    return bool(found) and all(d is not None and d < today for d in found)


def _all_dates(text: str, collected: date) -> list[date | None]:
    """Every date in `text`; None stands for one that can't be read for sure."""
    found: list[date | None] = []
    rest = text
    # Dates with a year first, removed as they are read, so the year-less
    # patterns can't match part of one again.
    for pattern in (_ISO, _DAY_MONTH_YEAR, _MONTH_DAY_YEAR, _NUMERIC, _DAY_MONTH, _MONTH_DAY):
        found += [parse_deadline(m[0], collected) for m in pattern.finditer(rest)]
        rest = pattern.sub(" ; ", rest)
    return found


def _drop_old_years(text: str, collected: date) -> str:
    """The extractor sometimes writes an old year for an upcoming event. Without
    the year, the date is read as the first one after the post was collected."""
    return re.sub(
        r"\b20\d{2}\b", lambda m: m[0] if int(m[0]) >= collected.year else "", text
    )


def event_has_ended(
    duration: str | None, deadline: str | None, collected: date, today: date | None = None
) -> bool:
    """Whether the event itself is over, from dates in the free-text `duration`
    ("2 days (19–20 Dec 2026)"). A deadline still ahead wins, and a start date
    with no end ("3 months from 1 October 2026") never counts as ended.
    """
    today = today or date.today()
    if not duration:
        return False
    closes = parse_deadline(deadline, collected)
    if closes and closes >= today:
        return False

    text = _drop_old_years(_normalize(duration), collected)
    if any(
        (int(m[2]), _MONTHS[m[1][:3].lower()]) >= (today.year, today.month)
        for m in _MONTH_ONLY.finditer(text)
    ):
        return False

    ranges = 0
    for pattern, keep in _RANGES:
        text, n = pattern.subn(keep, text)
        ranges += n
    if not ranges and (_STARTS.search(text) or _LENGTH.search(text)):
        return False
    return has_passed_since(text, collected, today)


def local_today() -> date:
    """Today in Kazakhstan (UTC+5, no DST), where the channels' readers are."""
    return datetime.now(tz=timezone(timedelta(hours=5))).date()


def _first_days(text: str) -> str:
    """`text` with every day range cut down to its first day."""

    def first(m: re.Match) -> str:
        groups = m.groupdict()
        start = _MONTHS[groups["m"][:3].lower()]
        end = _MONTHS[(groups.get("m2") or groups["m"])[:3].lower()]
        year = "" if start > end else (groups["y"] or "")
        return f"{groups['d']} {groups['m']} {year.strip(' ,')} "

    for pattern in _FIRST_DAY_RANGES:
        text = pattern.sub(first, text)
    return text


def closes_in_days(
    deadline: str | None, duration: str | None, collected: date, today: date
) -> tuple[int, str] | None:
    """(days left, "deadline" or "event"): how long an opportunity is still worth
    posting. None when it's over, open-ended or not clearly dated.

    The event's first day, from `duration`, counts only when `deadline` has no
    date. With several deadlines the nearest one ahead decides.
    """
    if deadline and _OPEN_ENDED.search(deadline):
        return None
    if deadline and not _NOT_ANNOUNCED.search(deadline):
        text = _normalize(deadline)
        for pattern, keep in _RANGES:  # "1 Nov – 17 Dec": closes on the 17th
            text = pattern.sub(keep, text)
        found = _all_dates(text, collected)
        if found:
            if None in found:
                return None
            ahead = [d for d in found if d >= today]
            return ((min(ahead) - today).days, "deadline") if ahead else None

    if not duration or _NOT_ANNOUNCED.search(duration) or _OPEN_ENDED.search(duration):
        return None
    found = _all_dates(_first_days(_drop_old_years(_normalize(duration), collected)), collected)
    # Already started counts as too late to join.
    if not found or None in found or min(found) < today:
        return None
    return (min(found) - today).days, "event"


def deadline_sort_key(text: str | None, today: date | None = None) -> tuple[bool, date]:
    """Sort key putting the soonest deadline first and undated rows last.

    The bool leads so undated rows sort after every dated one regardless of the
    date beside it; `date.max` is filler that never compares against a real date.
    """
    parsed = parse_deadline(text, today)
    return (parsed is None, parsed or date.max)
