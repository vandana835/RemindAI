import re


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
}

ADVANCE_SUFFIX = r"(?:before|prior|earlier|early|in\s+advance|pehle)"


def _to_minutes(value, unit):
    if unit.startswith("hour"):
        return int(round(value * 60))
    return int(round(value))


def extract_advance_notice(command, require_before_keyword=False):
    """
    Extract how many minutes before an event the user wants a reminder call.

    When require_before_keyword=True (initial full-command parsing), only match
    phrases explicitly describing advance notice (e.g. '30 minutes before') so
    relative event times like 'in 5 minutes' or '5 minutes later' are not
    misinterpreted as advance notice.
    """
    text = command.lower().strip()
    text = re.sub(r"\bmints?\b", "minutes", text)
    text = re.sub(r"\bmins?\b", "minutes", text)
    text = re.sub(r"\bhrs?\b", "hours", text)

    # Zero-advance phrases ("at event time", "exact time", "0 minutes before")
    if re.search(
        r"\b(?:at\s+(?:the\s+)?event\s+time|at\s+that\s+time|exact\s+time|on\s+time|same\s+time|no\s+advance(?:\s+notice)?|zero\s+minutes?)\b",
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
