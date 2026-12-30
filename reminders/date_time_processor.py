from datetime import timedelta
import re
from zoneinfo import ZoneInfo

from dateparser.search import search_dates
from django.utils import timezone

from .language_service import normalize_hindi_script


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
    r"minutes?|mins?|mints?|hours?|hrs?|ghant\w*|baje|bje|later|after|baad|tomorrow|today|tonight|"
    r"kal|parso|aaj|subah|shaam|raat|morning|afternoon|evening|night|am|pm|snooze|reschedule|"
    r"call\s+me|remind\s+me|आधे|आधा|घंट|बजे|मिनट|कल|आज|बाद)",
    re.IGNORECASE,
)

MORNING_PERIODS = {"subah", "savere", "morning"}
EVENING_PERIODS = {"dopahar", "dopaher", "afternoon", "shaam", "sham", "evening", "raat", "rat", "night"}


def _resolve_indian_clock_times(text, now_local):
    """Convert Hinglish clock expressions (e.g. '4 bje', 'subah 10 baje', 'shaam 6') to 'H:MM AM/PM'."""
    has_future_day = bool(re.search(r"\b(?:tomorrow|day\s+after\s+tomorrow)\b", text, re.IGNORECASE))

    def _pick_ampm(period, hour, minute):
        if period:
            p = period.lower()
            if p in MORNING_PERIODS:
                return f"{hour}:{minute} AM"
            if p in EVENING_PERIODS:
                if hour == 12 and p in {"raat", "rat", "night"}:
                    return f"12:{minute} AM"
                return f"{hour}:{minute} PM"

        if hour == 12:
            return f"12:{minute} PM"

        if has_future_day:
            # Daytime default on tomorrow/parso: 1..6 -> PM, 7..11 -> AM
            suffix = "PM" if 1 <= hour <= 6 else "AM"
            return f"{hour}:{minute} {suffix}"

        today_am = now_local.replace(hour=hour, minute=int(minute), second=0, microsecond=0)
        today_pm = now_local.replace(hour=hour + 12, minute=int(minute), second=0, microsecond=0)
        if today_am > now_local:
            return f"{hour}:{minute} AM"
        if today_pm > now_local:
            return f"{hour}:{minute} PM"
        return f"{hour}:{minute} AM"

    baje_pattern = re.compile(
        r"(?:\b(subah|savere|morning|dopahar|dopaher|afternoon|shaam|sham|evening|raat|rat|night)\s+)?"
        r"\b(\d{1,2})(?::(\d{2}))?\s*(?:baje|bje|baji)\b(?:\s*(am|pm))?",
        re.IGNORECASE,
    )

    def _replace_baje(match):
        period = match.group(1)
        hour = int(match.group(2))
        minute = match.group(3) or "00"
        explicit_meridiem = match.group(4)

        if explicit_meridiem:
            return f"{hour}:{minute} {explicit_meridiem.upper()}"
        if hour == 0 or hour > 12:
            return f"{hour:02d}:{minute}"
        return _pick_ampm(period, hour, minute)

    text = baje_pattern.sub(_replace_baje, text)

    # Also convert period + bare hour without 'baje' (e.g. 'shaam 5' or 'subah 9:30')
    bare_period_pattern = re.compile(
        r"\b(subah|savere|dopahar|dopaher|shaam|sham|raat|rat)\s+(\d{1,2})(?::(\d{2}))?\b(?!\s*(?:minutes?|hours?|am|pm))",
        re.IGNORECASE,
    )

    def _replace_bare_period(match):
        period = match.group(1)
        hour = int(match.group(2))
        minute = match.group(3) or "00"
        if hour > 12 or hour == 0:
            return match.group(0)
        return _pick_ampm(period, hour, minute)

    return bare_period_pattern.sub(_replace_bare_period, text)


def _normalize_datetime_text(command):
    """Normalize common spoken, Hindi, and Hinglish time phrasing before date extraction."""
    india_tz = ZoneInfo("Asia/Kolkata")
    now_local = timezone.now().astimezone(india_tz)

    text = normalize_hindi_script(command)
    text = re.sub(r"\bkrna\b", "karna", text, flags=re.IGNORECASE)

    # Half-hour & unit normalization before duration replacement
    text = re.sub(
        r"(?:\ba?adh(?:e|ey|a)\s+ghant(?:e|ey|a)\b|\bhalf[\s-]+(?:an?\s+)?hour\b)",
        "30 minutes",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\bmint?s?\b|\bmin\b", "minutes", text, flags=re.IGNORECASE)
    text = re.sub(r"\bhrs?\b|\bhr\b|\bghant(?:e|ey|a|o)\b", "hours", text, flags=re.IGNORECASE)

    for word, digit in HINDI_NUMBER_WORDS.items():
        text = re.sub(
            rf"\b{word}\s+(minutes?|hours?)\b",
            rf"{digit} \1",
            text,
            flags=re.IGNORECASE,
        )

    # Hinglish day words -> English
    text = re.sub(r"\bparso\b", "day after tomorrow", text, flags=re.IGNORECASE)
    text = re.sub(r"\bkal\b", "tomorrow", text, flags=re.IGNORECASE)
    text = re.sub(r"\baaj\b", "today", text, flags=re.IGNORECASE)

    # Strip advance-notice clauses BEFORE converting relative offsets or clock times
    text = re.sub(
        r"\b(?:\d+(?:\.\d+)?|one|two|three|four|five|ten|fifteen|twenty|thirty|forty[\s-]five|half(?:\s+an?)?)"
        r"\s+(?:hours?|minutes?)\s+(?:se\s+)?(?:before|prior|earlier|early|in\s+advance|pehle|pahle|phle|pehe|phele)\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(?:before|prior\s+to)\s+(?:\d+(?:\.\d+)?|one|two|three|four|five|ten|fifteen|twenty|thirty|forty[\s-]five|half(?:\s+an?)?)"
        r"\s+(?:hours?|minutes?)\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )

    text = _resolve_indian_clock_times(text, now_local)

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
    return re.sub(r"\s+", " ", text).strip()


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
    cleaned = _normalize_datetime_text(command)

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
