import re
from zoneinfo import ZoneInfo

from dateparser.search import search_dates
from django.utils import timezone


def _normalize_datetime_text(command):
    """Normalize common spoken/Hinglish time phrasing before date extraction."""
    text = re.sub(r"\bmints?\b", "minutes", command, flags=re.IGNORECASE)
    text = re.sub(r"\bmins?\b", "minutes", text, flags=re.IGNORECASE)
    text = re.sub(r"\bhrs?\b", "hours", text, flags=re.IGNORECASE)
    text = re.sub(
        r"\bhalf\s+an?\s+hour\s+baad\b",
        "in 30 minutes",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(\d+(?:\.\d+)?)\s*(minutes?|hours?)\s+baad\b",
        r"in \1 \2",
        text,
        flags=re.IGNORECASE,
    )
    return text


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
