import logging
import os
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests
from django.core.exceptions import ObjectDoesNotExist
from django.urls import reverse
from django.utils import timezone

from .twilio_service import build_spoken_message, sign_reminder_id

logger = logging.getLogger(__name__)


def get_user_phone_number(user):
    try:
        return (user.profile.phone_number or "").strip()
    except ObjectDoesNotExist:
        return ""


def _build_public_callbacks(reminder):
    base_url = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        vercel_host = (
            os.getenv("VERCEL_PROJECT_PRODUCTION_URL", "").strip()
            or os.getenv("VERCEL_URL", "").strip()
        )
        if vercel_host:
            base_url = f"https://{vercel_host}".rstrip("/")
    if not base_url:
        return {}

    token = sign_reminder_id(reminder.id)
    expected = reminder.reminder_datetime.isoformat()
    token_query = urlencode({"token": token})
    guarded_query = urlencode({"token": token, "expected": expected})
    return {
        "twiml_url": f"{base_url}{reverse('twilio_voice_twiml', args=[reminder.id])}?{guarded_query}",
        "reply_url": f"{base_url}{reverse('twilio_voice_reply', args=[reminder.id])}?{token_query}",
        "status_url": f"{base_url}{reverse('reminder_status_api', args=[reminder.id])}?{guarded_query}",
        "complete_url": f"{base_url}{reverse('reminder_complete_api', args=[reminder.id])}?{token_query}",
    }


def send_reminder_to_n8n_with_detail(reminder, action="create"):
    user = getattr(reminder, "user", None)
    if not user or not user.is_authenticated or not user.is_active:
        return False, "Only active authenticated users can schedule calls."

    webhook_url = os.getenv("N8N_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return False, "N8N_WEBHOOK_URL is not configured in .env."

    phone_number = get_user_phone_number(reminder.user)
    if not phone_number and action != "delete":
        return False, "User phone number is missing."

    india_tz = ZoneInfo("Asia/Kolkata")
    evt_local = timezone.localtime(reminder.event_datetime, india_tz)
    rem_local = timezone.localtime(reminder.reminder_datetime, india_tz)

    language = getattr(reminder, "language", "en")
    payload = {
        "action": action,
        "reminder_id": reminder.id,
        "title": reminder.title,
        "event_datetime": evt_local.isoformat(),
        "reminder_datetime": rem_local.isoformat(),
        "event_time_display": evt_local.strftime("%I:%M %p").lstrip("0"),
        "event_date_display": evt_local.strftime("%d %B %Y"),
        "spoken_message": build_spoken_message(reminder),
        "language": language,
        "twiml_language": "hi-IN" if language == "hi" else "en-IN",
        "advance_notice_minutes": reminder.advance_notice_minutes,
        "phone_number": phone_number,
        "status": reminder.status,
    }
    payload.update(_build_public_callbacks(reminder))

    try:
        response = requests.post(
            webhook_url,
            json=payload,
            timeout=15,
        )
        response.raise_for_status()
        return True, "Call scheduled via n8n!"
    except requests.HTTPError as error:
        status_code = error.response.status_code if error.response is not None else None
        logger.warning("n8n webhook HTTP error (%s): %s", status_code, error)
        if status_code == 404:
            return (
                False,
                "n8n returned 404 (workflow is inactive or webhook path is not registered).",
            )
        return False, f"n8n returned HTTP {status_code or 'error'}."
    except requests.RequestException as error:
        logger.warning("n8n webhook request error: %s", error)
        return False, "Could not connect to n8n webhook."


def send_reminder_to_n8n(reminder, action="create"):
    ok, _ = send_reminder_to_n8n_with_detail(reminder, action=action)
    return ok
