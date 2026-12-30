import os
import re
from xml.sax.saxutils import escape

import requests
from django.core.signing import BadSignature, Signer
from django.utils import timezone
from zoneinfo import ZoneInfo


REPEAT_SPEECH_PATTERN = re.compile(
    r"\b(?:repeat|again|what|pardon|sorry|didn't hear|dubara|phir)\b",
    re.IGNORECASE,
)

VOICE_NAME = "Polly.Aditi"
VOICE_LANG = "en-IN"
SIGNER_SALT = "remindai.twilio.call"
SPEECH_HINTS = (
    "thank you, ok, repeat, call me after 30 minutes, half an hour, "
    "15 minutes, 10 minutes, adhe ghante baad, baad call karna, tomorrow"
)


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
    when_phrase = (
        f"at {time_display}"
        if evt_local.date() == today_local
        else f"on {date_display} at {time_display}"
    )

    if title.lower() == "reminder":
        return f"Hello! This is your RemindAI assistant. You have a reminder {when_phrase}."
    return f"Hello! This is your RemindAI assistant. Reminder: you have {title} {when_phrase}."


def build_twiml_greeting(spoken_message, action_url):
    safe_msg = escape(spoken_message)
    safe_action = escape(action_url, {'"': "&quot;"})
    safe_hints = escape(SPEECH_HINTS, {'"': "&quot;"})
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather input="speech" language="{VOICE_LANG}" speechTimeout="auto" timeout="8" '
        f'hints="{safe_hints}" action="{safe_action}" method="POST">'
        f'<Say voice="{VOICE_NAME}" language="{VOICE_LANG}">{safe_msg}</Say>'
        "</Gather>"
        f'<Say voice="{VOICE_NAME}" language="{VOICE_LANG}">'
        "No response received. Have a productive day. Goodbye!"
        "</Say>"
        "<Hangup/>"
        "</Response>"
    )


def build_twiml_rescheduled(reminder, new_reminder_datetime):
    india_tz = ZoneInfo("Asia/Kolkata")
    rem_local = timezone.localtime(new_reminder_datetime, india_tz)
    time_display = rem_local.strftime("%I:%M %p").lstrip("0")
    date_display = rem_local.strftime("%d %B %Y")
    today_local = timezone.localtime(timezone.now(), india_tz).date()

    when_phrase = (
        f"at {time_display}"
        if rem_local.date() == today_local
        else f"on {date_display} at {time_display}"
    )
    title = (reminder.title or "your reminder").strip()
    msg = escape(
        f"Got it! I have rescheduled your call for {title} to {when_phrase}. Goodbye!"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Say voice="{VOICE_NAME}" language="{VOICE_LANG}">{msg}</Say>'
        "<Hangup/>"
        "</Response>"
    )


def build_twiml_reply(speech_result, spoken_message, repeat_action_url):
    cleaned_speech = (speech_result or "").strip()

    if cleaned_speech and REPEAT_SPEECH_PATTERN.search(cleaned_speech):
        safe_msg = escape(f"Sure, repeating your reminder. {spoken_message}")
        safe_action = escape(repeat_action_url, {'"': "&quot;"})
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response>"
            f'<Gather input="speech" language="{VOICE_LANG}" speechTimeout="auto" timeout="7" '
            f'action="{safe_action}" method="POST">'
            f'<Say voice="{VOICE_NAME}" language="{VOICE_LANG}">{safe_msg}</Say>'
            "</Gather>"
            f'<Say voice="{VOICE_NAME}" language="{VOICE_LANG}">'
            "Alright, wishing you a great day ahead. Goodbye!"
            "</Say>"
            "<Hangup/>"
            "</Response>"
        ), False

    closing = escape(
        "You're welcome! Wishing you a great time ahead. Goodbye!"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Say voice="{VOICE_NAME}" language="{VOICE_LANG}">{closing}</Say>'
        "<Hangup/>"
        "</Response>"
    ), True


def _get_twilio_credentials():
    account_sid = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
    auth_token = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    return account_sid, auth_token


def is_number_verified_in_twilio(phone_number):
    """Check whether phone_number is registered in Twilio Verified Caller IDs."""
    account_sid, auth_token = _get_twilio_credentials()
    if not (account_sid and auth_token):
        return (
            False,
            False,
            "Twilio API verification is not configured on the server yet "
            "(set TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN).",
        )

    endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/OutgoingCallerIds.json"
    try:
        response = requests.get(
            endpoint,
            params={"PhoneNumber": phone_number},
            auth=(account_sid, auth_token),
            timeout=15,
        )
        if response.status_code == 401:
            return (
                False,
                False,
                "Twilio authentication failed. Verify TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN.",
            )
        response.raise_for_status()
        caller_ids = response.json().get("outgoing_caller_ids", [])
        return True, len(caller_ids) > 0, ""
    except requests.RequestException:
        return False, False, "Could not reach Twilio API right now. Please try again."


def start_twilio_caller_id_verification(phone_number, friendly_name=""):
    """
    Start Twilio Outgoing Caller ID verification for phone_number.
    Returns (ok: bool, payload: dict) containing validation_code or already_verified=True.
    """
    ok, already_verified, check_err = is_number_verified_in_twilio(phone_number)
    if not ok:
        return False, {"error": check_err}
    if already_verified:
        return True, {
            "already_verified": True,
            "validation_code": "",
            "message": "This phone number is already verified with Twilio!",
        }

    account_sid, auth_token = _get_twilio_credentials()
    endpoint = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/OutgoingCallerIds.json"
    payload = {"PhoneNumber": phone_number}
    if friendly_name:
        payload["FriendlyName"] = friendly_name.strip()[:64]

    try:
        response = requests.post(
            endpoint,
            data=payload,
            auth=(account_sid, auth_token),
            timeout=15,
        )
        body = {}
        try:
            body = response.json()
        except ValueError:
            body = {}

        if response.ok:
            validation_code = str(body.get("validation_code", "")).strip()
            return True, {
                "already_verified": False,
                "validation_code": validation_code,
                "message": (
                    "Twilio is calling your phone now. Answer the call and dial this "
                    "6-digit code on your keypad."
                ),
            }

        if response.status_code == 400 and body.get("code") == 21450:
            return True, {
                "already_verified": True,
                "validation_code": "",
                "message": "This phone number is already verified with Twilio!",
            }
        if response.status_code == 401:
            return False, {
                "error": "Twilio authentication failed. Verify TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN."
            }
        return False, {
            "error": body.get("message") or "Twilio could not initiate phone verification."
        }
    except requests.RequestException:
        return False, {"error": "Could not connect to Twilio API right now. Please try again."}


def place_twilio_call(to_number, twiml=None, twiml_url=None):
    """
    Place an outbound Twilio voice call directly via Twilio REST API
    when TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_PHONE_NUMBER are set.
    """
    account_sid, auth_token = _get_twilio_credentials()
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
