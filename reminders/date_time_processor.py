import re
from zoneinfo import ZoneInfo

from dateparser.search import search_dates
from django.utils import timezone


HINDI_NUMBER_WORDS = {
    "ek": "1",
    "do": "2",
    "teen": "3",
    "char": "4",
    "chaar": "4",
    "paanch": "5",
    "panch": "5",
    "das": "10",
    "pandrah": "15",
    "bees": "20",
    "pachis": "25",
    "pachees": "25",
    "tees": "30",
    "chalis": "40",
    "paitalis": "45",
}

RESCHEDULE_SIGNAL_PATTERN = re.compile(
    r"(?:\d+|half|adhe|aadhe|aadha|adha|ek|do|teen|paanch|panch|das|pandrah|bees|tees|"
    r"minutes?|mins?|mints?|hours?|hrs?|ghant\w*|later|after|baad|tomorrow|today|tonight|"
    r"morning|afternoon|evening|night|am|pm|snooze|reschedule|call\s+me|remind\s+me|आधे|आधा|घंट)",
    re.IGNORECASE,
)


def _normalize_datetime_text(command):
    """Normalize common spoken/Hinglish time phrasing before date extraction."""
    text = command.strip()
    text = re.sub(r"\bmints?\b", "minutes", text, flags=re.IGNORECASE)
    text = re.sub(r"\bmins?\b", "minutes", text, flags=re.IGNORECASE)
    text = re.sub(r"\bhrs?\b", "hours", text, flags=re.IGNORECASE)
    text = re.sub(r"\bkrna\b", "karna", text, flags=re.IGNORECASE)

    # Hindi / Devanagari & Hinglish half-hour and hour variants
    text = re.sub(
        r"(?:आधे\s*घंट[ेो]?|आधा\s*घंटा|\ba?adhe?\s+ghant(?:e|ey|a)\b|\bhalf[\s-]+(?:an?\s+)?hour\b)",
        "30 minutes",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\bghant(?:e|ey|a)\b", "hours", text, flags=re.IGNORECASE)

    for word, digit in HINDI_NUMBER_WORDS.items():
        text = re.sub(
            rf"\b{word}\s+(minutes?|hours?)\b",
            rf"{digit} \1",
            text,
            flags=re.IGNORECASE,
        )

    text = re.sub(
        r"\b(\d+(?:\.\d+)?)\s*(minutes?|hours?)\s+(?:baad|bad|later)\b",
        r"in \1 \2",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\bafter\s+(\d+(?:\.\d+)?)\s*(minutes?|hours?)\b",
        r"in \1 \2",
        text,
        flags=re.IGNORECASE,
    )
    return text


def extract_call_reschedule_datetime(speech_text):
    """Parse a future reschedule time from a callee's spoken Twilio reply."""
    text = (speech_text or "").strip()
    if not text or not RESCHEDULE_SIGNAL_PATTERN.search(text):
        return None
    dt = extract_event_datetime(text)
    if dt and dt > timezone.now():
        return dt
    return None


def extract_event_datetime(command):
    india_timezone = ZoneInfo("Asia/Kolkata")
    normalized = _normalize_datetime_text(command)

    # Remove advance-notice phrases before date extraction
    cleaned = re.sub(
        r"\b(?:\d+(?:\.\d+)?|one|two|three|four|five|ten|fifteen|twenty|thirty|forty[\s-]five|half(?:\s+an?)?)"
        r"\s+(?:hours?|minutes?)\s+(?:before|prior|earlier|early|in\s+advance|pehle)\b",
        "",
        normalized,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\b(?:before|prior\s+to)\s+(?:\d+(?:\.\d+)?|one|two|three|four|five|ten|fifteen|twenty|thirty|forty[\s-]five|half(?:\s+an?)?)"
        r"\s+(?:hours?|minutes?)\b",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )

    settings = {
        "TIMEZONE": "Asia/Kolkata",
        "TO_TIMEZONE": "Asia/Kolkata",
        "RETURN_AS_TIMEZONE_AWARE": True,
        "PREFER_DATES_FROM": "future",
        "DATE_ORDER": "DMY",
        "RELATIVE_BASE": timezone.now().astimezone(india_timezone),
    }

    results = search_dates(
        cleaned,
        settings=settings,
        languages=["en"],
    )

    if not results:
        return None

    return results[0][1].astimezone(india_timezone)
