import os
import re
from xml.sax.saxutils import escape

import requests
from django.core.signing import BadSignature, Signer
from django.utils import timezone
from zoneinfo import ZoneInfo


REPEAT_SPEECH_PATTERN = re.compile(
    r"(?:\b(?:repeat|again|what|pardon|sorry|didn't hear|dubara|dobara|phir)\b|दोबारा|फिर)",
    re.IGNORECASE,
)
_CLOSING_PHRASE_PART = (
    r"(?:thank\s*you(?:\s+(?:so|very)\s+much)?|thanks(?:\s+a\s+lot)?|thanku|"
    r"ok(?:ay)?|alright|got\s*it|sure|yes|ji|hanji|haan\s*ji|bye|goodbye|"
    r"theek\s*hai|thik\s*hai|accha|achha|dhanyawad|shukriya|"
    r"धन्यवाद|शुक्रिया|ठीक\s*है|अलविदा|नमस्ते|जी|हाँ|अच्छा)"
)
CLOSING_SPEECH_PATTERN = re.compile(
    rf"^\s*{_CLOSING_PHRASE_PART}(?:[\s,!.\-?]+{_CLOSING_PHRASE_PART})*[\s,!.\-?]*$",
    re.IGNORECASE,
)

VOICE_NAME = "Polly.Aditi"
VOICE_LANG_EN = "en-IN"
VOICE_LANG_HI = "hi-IN"
SIGNER_SALT = "remindai.twilio.call"
SPEECH_HINTS = (
    "thank you, ok, repeat, call me after 30 minutes, half an hour, "
    "15 minutes, 10 minutes, adhe ghante baad, baad call karna, dubara, dhanyawad, tomorrow"
)


def _get_twiml_language(language):
    return VOICE_LANG_HI if language == "hi" else VOICE_LANG_EN


def sign_reminder_id(reminder_id):
    signer = Signer(salt=SIGNER_SALT)
    return signer.sign(str(reminder_id))


def verify_reminder_token(reminder_id, token):
    if not token:
        return False
    signer = Signer(salt=SIGNER_SALT)
    try:
        unsigned = signer.unsign(token)
        return unsigned == str(reminder_id)
    except BadSignature:
        return False


def build_spoken_message(reminder):
    india_tz = ZoneInfo("Asia/Kolkata")
    evt_local = timezone.localtime(reminder.event_datetime, india_tz)
    time_display = evt_local.strftime("%I:%M %p").lstrip("0")
    date_display = evt_local.strftime("%d %B %Y")
    today_local = timezone.localtime(timezone.now(), india_tz).date()

    title = (reminder.title or "Reminder").strip()
    language = getattr(reminder, "language", "en")

    if language == "hi":
        when_hi = (
            f"आज {time_display} पर"
            if evt_local.date() == today_local
            else f"{date_display} को {time_display} पर"
        )
        if title.lower() == "reminder":
            return f"नमस्ते! यह आपका रिमाइंड एआई असिस्टेंट है। याद दिलाना है कि {when_hi} आपका रिमाइंडर है।"
        return f"नमस्ते! यह आपका रिमाइंड एआई असिस्टेंट है। याद दिलाना है कि {when_hi} आपकी {title} है।"

    when_phrase = (
        f"at {time_display}"
        if evt_local.date() == today_local
        else f"on {date_display} at {time_display}"
    )

    if title.lower() == "reminder":
        return f"Hello! This is your RemindAI assistant. You have a reminder {when_phrase}."
    return f"Hello! This is your RemindAI assistant. Reminder: you have {title} {when_phrase}."


def build_twiml_greeting(spoken_message, action_url, language="en"):
    twiml_lang = _get_twiml_language(language)
    safe_msg = escape(spoken_message)
    safe_action = escape(action_url, {'"': "&quot;"})
    safe_hints = escape(SPEECH_HINTS, {'"': "&quot;"})
    no_reply_msg = (
        "कोई जवाब नहीं मिला। आपका दिन शुभ हो। नमस्ते!"
        if language == "hi"
        else "No response received. Have a productive day. Goodbye!"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather input="speech" language="{twiml_lang}" speechTimeout="auto" timeout="8" '
        f'hints="{safe_hints}" action="{safe_action}" method="POST">'
        f'<Say voice="{VOICE_NAME}" language="{twiml_lang}">{safe_msg}</Say>'
        "</Gather>"
        f'<Say voice="{VOICE_NAME}" language="{twiml_lang}">'
        f"{escape(no_reply_msg)}"
        "</Say>"
        "<Hangup/>"
        "</Response>"
    )


def build_twiml_rescheduled(reminder, new_reminder_datetime, language=None):
    india_tz = ZoneInfo("Asia/Kolkata")
    rem_local = timezone.localtime(new_reminder_datetime, india_tz)
    time_display = rem_local.strftime("%I:%M %p").lstrip("0")
    date_display = rem_local.strftime("%d %B %Y")
    today_local = timezone.localtime(timezone.now(), india_tz).date()

    lang = language or getattr(reminder, "language", "en")
    twiml_lang = _get_twiml_language(lang)
    title = (reminder.title or "your reminder").strip()

    if lang == "hi":
        when_hi = (
            f"आज {time_display}"
            if rem_local.date() == today_local
            else f"{date_display} को {time_display}"
        )
        msg = escape(
            f"ठीक है! मैंने {title} के लिए आपकी कॉल {when_hi} के लिए रीशेड्यूल कर दी है। नमस्ते!"
        )
    else:
        when_phrase = (
            f"at {time_display}"
            if rem_local.date() == today_local
            else f"on {date_display} at {time_display}"
        )
        msg = escape(
            f"Got it! I have rescheduled your call for {title} to {when_phrase}. Goodbye!"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Say voice="{VOICE_NAME}" language="{twiml_lang}">{msg}</Say>'
        "<Hangup/>"
        "</Response>"
    )


def build_twiml_reply(speech_result, spoken_message, repeat_action_url, language="en"):
    cleaned_speech = (speech_result or "").strip()
    twiml_lang = _get_twiml_language(language)

    if cleaned_speech and REPEAT_SPEECH_PATTERN.search(cleaned_speech):
        safe_msg = escape(
            f"जी ज़रूर, आपका रिमाइंडर दोबारा बता रही हूँ। {spoken_message}"
            if language == "hi"
            else f"Sure, repeating your reminder. {spoken_message}"
        )
        fallback_msg = escape(
            "ठीक है, आपका दिन शुभ हो। नमस्ते!"
            if language == "hi"
            else "Alright, wishing you a great day ahead. Goodbye!"
        )
        safe_action = escape(repeat_action_url, {'"': "&quot;"})
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response>"
            f'<Gather input="speech" language="{twiml_lang}" speechTimeout="auto" timeout="7" '
            f'action="{safe_action}" method="POST">'
            f'<Say voice="{VOICE_NAME}" language="{twiml_lang}">{safe_msg}</Say>'
            "</Gather>"
            f'<Say voice="{VOICE_NAME}" language="{twiml_lang}">'
            f"{fallback_msg}"
            "</Say>"
            "<Hangup/>"
            "</Response>"
        ), False

    closing = escape(
        "धन्यवाद! आपका दिन शुभ हो। नमस्ते!"
        if language == "hi"
        else "You're welcome! Wishing you a great time ahead. Goodbye!"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Say voice="{VOICE_NAME}" language="{twiml_lang}">{closing}</Say>'
        "<Hangup/>"
        "</Response>"
    ), True


def place_twilio_call(to_number, twiml=None, twiml_url=None):
    """
    Place an outbound Twilio voice call directly via Twilio REST API
    when TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_PHONE_NUMBER are set.
    """
    account_sid = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
    auth_token = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    from_number = os.getenv("TWILIO_PHONE_NUMBER", "").strip()

    if not (account_sid and auth_token and from_number and to_number):
        return False, "Twilio credentials or phone numbers are not configured."

    endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Calls.json"
    data = {
        "To": to_number,
        "From": from_number,
    }
    if twiml_url:
        data["Url"] = twiml_url
    elif twiml:
        data["Twiml"] = twiml
    else:
        return False, "Either twiml or twiml_url is required."

    try:
        response = requests.post(
            endpoint,
            data=data,
            auth=(account_sid, auth_token),
            timeout=15,
        )
        response.raise_for_status()
        return True, response.json().get("sid", "")
    except requests.RequestException as error:
        return False, str(error)
