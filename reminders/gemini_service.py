import base64
from datetime import datetime
import json
import logging
import os
from zoneinfo import ZoneInfo

from django.utils import timezone
import requests

from .language_service import detect_command_language

logger = logging.getLogger(__name__)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
FALLBACK_GEMINI_MODELS = ("gemini-3.1-flash-lite",)

REMINDER_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "transcript": {
            "type": "STRING",
            "description": "Exact cleaned user utterance (spoken words if audio was given, else input command).",
        },
        "intent": {
            "type": "STRING",
            "description": "One of: greeting, schedule, ask_datetime, ask_notice, confirm, cancel.",
        },
        "title": {
            "type": "STRING",
            "description": "Concise event title in Title Case (e.g. Meeting, Dentist Appointment, Call Mom, Reminder).",
        },
        "event_datetime_iso": {
            "type": "STRING",
            "description": "Future event date & time in ISO-8601 format with +05:30 offset (Asia/Kolkata), or empty string if unknown.",
        },
        "advance_notice_minutes": {
            "type": "INTEGER",
            "description": "Minutes before the event to call (0 for at-event-time or direct relative reminders like 'in 5 minutes'; -1 if not specified).",
        },
        "language": {
            "type": "STRING",
            "description": "Must be 'hi' if Hindi or Hinglish was used, otherwise 'en'.",
        },
        "reply_message": {
            "type": "STRING",
            "description": "Short helpful response in the user's language ('hi' Hinglish or 'en' English).",
        },
    },
    "required": [
        "transcript",
        "intent",
        "title",
        "event_datetime_iso",
        "advance_notice_minutes",
        "language",
        "reply_message",
    ],
}

CALL_REPLY_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "action": {
            "type": "STRING",
            "description": "One of: complete, repeat, reschedule.",
        },
        "reschedule_datetime_iso": {
            "type": "STRING",
            "description": "Future ISO-8601 timestamp with +05:30 offset if action is reschedule, otherwise empty string.",
        },
    },
    "required": ["action", "reschedule_datetime_iso"],
}


def get_gemini_api_key():
    """Return configured Gemini API key from GEMINI_API_KEY or GOOGLE_API_KEY."""
    return (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()


def is_gemini_configured():
    """Return True when a Gemini API key is available."""
    return bool(get_gemini_api_key())


def _get_gemini_models(allow_fallback=True):
    custom = (os.getenv("GEMINI_MODEL") or "").strip()
    if custom:
        return (custom,)
    if allow_fallback:
        return (DEFAULT_GEMINI_MODEL,) + FALLBACK_GEMINI_MODELS
    return (DEFAULT_GEMINI_MODEL,)


def _call_gemini_json(parts, response_schema, timeout=15):
    """Call Gemini REST generateContent endpoint and decode structured JSON response."""
    api_key = get_gemini_api_key()
    if not api_key:
        return None, "GEMINI_API_KEY is not configured."

    models = _get_gemini_models(allow_fallback=timeout >= 8)
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": response_schema,
        },
    }

    last_err = "Could not reach Gemini right now."
    for idx, model in enumerate(models):
        url = f"{GEMINI_API_BASE}/{model}:generateContent"
        try:
            resp = requests.post(
                url,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=timeout,
            )
            if resp.status_code in {401, 403}:
                logger.warning("Gemini API auth/permission error (%s)", resp.status_code)
                return None, "Gemini API key was rejected."
            if resp.status_code == 429:
                logger.warning("Gemini API rate limit hit (429)")
                return None, "Gemini API quota/rate limit reached."
            if resp.status_code in {404, 503} and idx + 1 < len(models):
                logger.warning("Gemini model %s returned %s; trying fallback model", model, resp.status_code)
                continue
            resp.raise_for_status()

            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                return None, "Gemini returned no response candidates."
            res_parts = (candidates[0].get("content") or {}).get("parts") or []
            raw_text = "".join(
                p.get("text", "") for p in res_parts if not p.get("thought")
            ).strip()
            if not raw_text:
                return None, "Gemini returned an empty payload."
            return json.loads(raw_text), ""
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            logger.warning("Gemini request failed cleanly (%s), using fallback: %s", model, exc)
            last_err = "Could not reach Gemini right now."

    return None, last_err


def _parse_ist_datetime(raw_iso):
    text = (raw_iso or "").strip()
    if not text:
        return None
    india_tz = ZoneInfo("Asia/Kolkata")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if timezone.is_naive(dt):
        return timezone.make_aware(dt, india_tz)
    return dt.astimezone(india_tz)


def parse_reminder_input_with_gemini(
    command_text="",
    audio_bytes=None,
    audio_mime="audio/webm",
    pending_state=None,
    preferred_voice_lang="",
    input_method="text",
    timeout=15,
):
    """
    Parse natural-language reminder text or raw audio via Gemini structured JSON output.
    Returns (parsed_dict | None, error_message).
    """
    india_tz = ZoneInfo("Asia/Kolkata")
    now_local = timezone.now().astimezone(india_tz)
    pending_json = json.dumps(pending_state or {}, ensure_ascii=False)
    is_voice = input_method == "voice" or bool(audio_bytes)

    instruction = (
        "You are RemindAI's friendly, bilingual Hindi/Hinglish and English voice assistant.\n"
        f"Current local date & time (Asia/Kolkata, +05:30): {now_local.isoformat()} "
        f"({now_local.strftime('%A, %d %B %Y, %I:%M %p')}).\n"
        f"Current conversation pending state: {pending_json}\n"
        f"Input channel: {'voice' if is_voice else 'text'} | Browser mic preference hint: {preferred_voice_lang or 'auto'}.\n\n"
        "Instructions:\n"
        "1. Understand natural English, Roman Hinglish (e.g. 'Mere 8 baje ka event hai reminder fix karo', 'Meri meeting hai 4 bje so tum 2 min pehle call krna', "
        "'aadha ghanta pehle', 'kal subah 10 baje', '5 min baad'), or Devanagari Hindi speech/text.\n"
        "2. Determine `intent`:\n"
        "   - 'greeting' if the user greets you or initiates conversation ('hi', 'hello', 'hey', 'hi gemini', 'good morning', 'namaste', 'kya haal', 'how can you help') WITHOUT giving a reminder/event yet. In that case, set event_datetime_iso='', advance_notice_minutes=-1, and set reply_message to: \"Hi! How can I help you? Tell me your event, date, and time to fix a reminder.\" (or polite Hindi \"नमस्ते! मैं आपकी कैसे मदद कर सकती हूँ? अपना इवेंट, तारीख और समय बताइए।\" if spoken in Hindi Devanagari/namaste).\n"
        "   - 'confirm' if pending_state has a reminder awaiting confirmation and user agreed (yes/haan/ok/confirm).\n"
        "   - 'cancel' if pending_state exists and user wants to cancel/stop/nahi.\n"
        "   - 'ask_datetime' if user wants a reminder but no date/time can be determined yet.\n"
        "   - 'schedule' when event_datetime_iso is known AND either (a) advance_notice_minutes is mentioned, OR (b) it is a direct relative command ('in 5 minutes', '5 min baad'), OR (c) Input channel is 'voice' or the user explicitly commands to fix/set/schedule a reminder ('reminder fix karo', 'fix reminder', 'set reminder', 'schedule karo', 'laga do') — in case (b) or (c) with no earlier notice stated, set advance_notice_minutes=0 (call at event time).\n"
        "   - 'ask_notice' ONLY when Input channel is 'text' and the user passively mentions an event/time without specifying advance notice and without an explicit 'fix/set/schedule reminder' command.\n"
        "3. Rules for `advance_notice_minutes`:\n"
        "   - Direct relative requests ('Remind me in 5 minutes', '5 min baad call karna') -> event_datetime_iso = now + 5m, advance_notice_minutes = 0.\n"
        "   - Phrases like '2 min pehle', '30 minutes before', 'aadha ghanta pehle', 'at event time' -> extract exact minutes (0, 2, 30, 60, etc.).\n"
        "   - Voice or explicit 'reminder fix/set/schedule' commands without earlier notice -> return 0 (at event time).\n"
        "   - Otherwise unknown -> return -1.\n"
        "4. Rules for `event_datetime_iso`:\n"
        "   - Always return full ISO-8601 with +05:30 offset. For bare Indian clock times without AM/PM (like '4 baje' or '8 baje'), pick the next natural upcoming occurrence in Asia/Kolkata.\n"
        "   - If `pending_state` already has `event_datetime` and the user is answering the advance-notice question, carry forward `event_datetime` and `title`.\n"
        "5. Rules for `language`:\n"
        "   - Return 'hi' ONLY if the user clearly used Hindi/Hinglish/Devanagari (e.g. 'meri', 'baje', 'kal', 'karo', 'namaste'); for plain English greetings like 'hi' or 'hello', keep 'en'.\n"
        "6. Keep `title` short and clear (e.g. 'Meeting', 'Important Event', 'Dentist Appointment', 'Call Mom', 'Reminder').\n"
    )

    parts = []
    if audio_bytes:
        clean_mime = (audio_mime or "audio/webm").split(";")[0].strip().lower()
        if clean_mime not in {
            "audio/webm",
            "audio/ogg",
            "audio/mp4",
            "audio/mpeg",
            "audio/mp3",
            "audio/wav",
            "audio/aac",
            "audio/m4a",
            "audio/flac",
        }:
            clean_mime = "audio/webm"
        encoded = base64.b64encode(audio_bytes).decode("ascii")
        parts.append({"inlineData": {"mimeType": clean_mime, "data": encoded}})
        parts.append({
            "text": instruction + "\nListen carefully to the user's audio command and extract the fields above."
        })
    else:
        parts.append({
            "text": instruction + f"\nUser input: {command_text}"
        })

    raw, err = _call_gemini_json(parts, REMINDER_RESPONSE_SCHEMA, timeout=timeout)
    if not raw:
        return None, err

    transcript = str(raw.get("transcript") or command_text or "").strip()
    intent = str(raw.get("intent") or "").strip().lower()
    if intent not in {"greeting", "schedule", "ask_datetime", "ask_notice", "confirm", "cancel"}:
        intent = "ask_datetime"

    raw_notice = raw.get("advance_notice_minutes")
    try:
        notice_val = int(raw_notice)
    except (TypeError, ValueError):
        notice_val = -1
    advance_notice = notice_val if notice_val >= 0 else None

    event_dt = _parse_ist_datetime(raw.get("event_datetime_iso"))
    lang_raw = str(raw.get("language") or "").strip().lower()
    if lang_raw in {"hi", "en"}:
        language = lang_raw
    else:
        language = detect_command_language(transcript or command_text, preferred_voice_lang)

    # Ensure obvious Hinglish/Devanagari markers never misclassify as 'en'
    if detect_command_language(transcript or command_text, preferred_voice_lang) == "hi":
        language = "hi"

    title = (str(raw.get("title") or "Reminder").strip() or "Reminder")[:255]
    reply_message = str(raw.get("reply_message") or "").strip()

    return {
        "transcript": transcript,
        "intent": intent,
        "title": title,
        "event_datetime": event_dt,
        "advance_notice_minutes": advance_notice,
        "language": language,
        "reply_message": reply_message,
    }, ""


def parse_twilio_reply_with_gemini(speech_text, reminder_title="", reminder_language="en"):
    """
    Interpret conversational phone-call responses via Gemini when deterministic rules need help.
    Returns dict {action: complete|repeat|reschedule, reschedule_datetime: datetime|None} or None.
    """
    cleaned = (speech_text or "").strip()
    if not cleaned or not is_gemini_configured():
        return None

    india_tz = ZoneInfo("Asia/Kolkata")
    now_local = timezone.now().astimezone(india_tz)
    prompt = (
        "You interpret what a callee just spoke during a phone reminder call.\n"
        f"Current local time (Asia/Kolkata +05:30): {now_local.isoformat()}\n"
        f"Reminder title: {reminder_title or 'Reminder'} | Call language: {reminder_language}\n"
        f"Caller speech transcript: {cleaned}\n\n"
        "Return action:\n"
        "- 'repeat' if caller asks to repeat/say again/dubara/kya bola.\n"
        "- 'reschedule' if caller asks to call back later or at a future time (e.g. 'busy hoon 20 min baad call karo', 'adhe ghante baad', 'shaam 6 baje'). Set `reschedule_datetime_iso` with +05:30.\n"
        "- 'complete' if caller acknowledges/says thank you/ok/theek hai/dhanyawad.\n"
    )

    raw, _ = _call_gemini_json([{"text": prompt}], CALL_REPLY_SCHEMA, timeout=4)
    if not raw:
        return None

    action = str(raw.get("action") or "complete").strip().lower()
    if action not in {"complete", "repeat", "reschedule"}:
        return None

    reschedule_dt = _parse_ist_datetime(raw.get("reschedule_datetime_iso")) if action == "reschedule" else None
    if action == "reschedule" and (not reschedule_dt or reschedule_dt <= timezone.now()):
        return None

    return {
        "action": action,
        "reschedule_datetime": reschedule_dt,
    }
