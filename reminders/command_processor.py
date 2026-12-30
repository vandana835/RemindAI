import re

from .language_service import normalize_hindi_script


NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "ten": 10,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty five": 45,
    "forty-five": 45,
    "half": 0.5,
    "half an": 0.5,
    "half a": 0.5,
    "ek": 1,
    "do": 2,
    "teen": 3,
    "char": 4,
    "chaar": 4,
    "paanch": 5,
    "panch": 5,
    "das": 10,
    "pandrah": 15,
    "bees": 20,
    "pachis": 25,
    "pachees": 25,
    "tees": 30,
    "chalis": 40,
    "paitalis": 45,
}

ADVANCE_SUFFIX = r"(?:before|prior|earlier|early|in\s+advance|(?:se\s+)?(?:pehle|pahle|phle|pehe|phele))"


def _to_minutes(value, unit):
    if unit.startswith("hour"):
        return int(round(value * 60))
    return int(round(value))


def _prepare_advance_text(command):
    text = normalize_hindi_script(command).lower().strip()
    text = re.sub(
        r"(?:\ba?adh(?:e|ey|a)\s+ghant(?:e|ey|a)\b|\bhalf[\s-]+(?:an?\s+)?hour\b)",
        "30 minutes",
        text,
    )
    text = re.sub(r"\bmint?s?\b|\bmin\b", "minutes", text)
    text = re.sub(r"\bhrs?\b|\bhr\b|\bghant(?:e|ey|a|o)\b", "hours", text)
    return text


def extract_advance_notice(command, require_before_keyword=False):
    """
    Extract how many minutes before an event the user wants a reminder call.

    When require_before_keyword=True (initial full-command parsing), only match
    phrases explicitly describing advance notice (e.g. '30 minutes before',
    '2 min pehle', 'adha ghanta pehle') so relative event times like 'in 5 minutes'
    or '5 mint baad' are not misinterpreted as advance notice.
    """
    text = _prepare_advance_text(command)

    # Zero-advance phrases ("at event time", "exact time", "time par", "0 minutes before")
    if re.search(
        r"\b(?:at\s+(?:the\s+)?event\s+time|at\s+that\s+time|exact\s+time|on\s+time|same\s+time|event\s+time\s+(?:par|pe)|time\s+(?:par|pe)|no\s+advance(?:\s+notice)?|zero\s+minutes?)\b",
        text,
    ):
        return 0

    if re.search(rf"\b0\s*(?:minutes?|hours?)\s*{ADVANCE_SUFFIX}\b", text):
        return 0

    if not require_before_keyword:
        if text in {"0", "now", "none", "no advance"} or re.search(
            r"\b0\s*(?:minutes?|hours?)\b", text
        ):
            return 0

    word_keys = "|".join(sorted(NUMBER_WORDS.keys(), key=len, reverse=True))

    if require_before_keyword:
        patterns = [
            rf"(\d+(?:\.\d+)?)\s*(minutes?|hours?)\s*{ADVANCE_SUFFIX}\b",
            rf"\b(?:before|prior\s+to)\s*(\d+(?:\.\d+)?)\s*(minutes?|hours?)\b",
        ]
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                return _to_minutes(float(match.group(1)), match.group(2))

        word_match = re.search(
            rf"\b({word_keys})\s+(hours?|minutes?)\s+{ADVANCE_SUFFIX}\b",
            text,
        )
        if word_match:
            return _to_minutes(
                NUMBER_WORDS[word_match.group(1)], word_match.group(2)
            )
        return None

    # Follow-up answer parsing (bare durations allowed)
    match = re.search(r"(\d+(?:\.\d+)?)\s*(minutes?|hours?)", text)
    if match:
        return _to_minutes(float(match.group(1)), match.group(2))

    word_match = re.search(rf"\b({word_keys})\s+(hours?|minutes?)\b", text)
    if word_match:
        return _to_minutes(
            NUMBER_WORDS[word_match.group(1)], word_match.group(2)
        )

    if text.isdigit():
        return int(text)

    return None
