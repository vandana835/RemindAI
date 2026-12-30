
from datetime import datetime, timedelta
from functools import wraps
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.contrib.auth.views import redirect_to_login
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .command_processor import extract_advance_notice
from .date_time_processor import (
    extract_call_reschedule_datetime,
    extract_event_datetime,
)
from .forms import EmailOrUsernameLoginForm, OTPVerifyForm, RegistrationForm
from .gemini_service import (
    is_gemini_configured,
    parse_reminder_input_with_gemini,
    parse_twilio_reply_with_gemini,
)
from .language_service import (
    detect_command_language,
    get_language_label,
    normalize_hindi_script,
)
from .models import EmailVerificationOTP, Reminder, UserProfile
from .n8n_service import (
    get_user_phone_number,
    send_reminder_to_n8n,
    send_reminder_to_n8n_with_detail,
)
from .otp_service import (
    MAX_OTP_ATTEMPTS,
    OTP_EXPIRY_MINUTES,
    RESEND_COOLDOWN_SECONDS,
    generate_otp_code,
    mask_email,
    send_registration_otp_email,
)
from .reminder_service import save_reminder
from .twilio_service import (
    CLOSING_SPEECH_PATTERN,
    REPEAT_SPEECH_PATTERN,
    build_spoken_message,
    build_twiml_greeting,
    build_twiml_reply,
    build_twiml_rescheduled,
    verify_reminder_token,
)


CONFIRM_ANSWERS = {
    "yes",
    "yes please",
    "yes confirm",
    "confirm",
    "confirm it",
    "ok",
    "okay",
    "sure",
    "haan",
    "han",
    "ji",
    "save",
    "save it",
}

CANCEL_ANSWERS = {
    "no",
    "no thanks",
    "no cancel",
    "cancel",
    "cancel it",
    "stop",
    "nahi",
    "na",
}

EVENT_NOUN_PATTERN = re.compile(
    r"\b(?:meeting|appointment|call\s+with|class|exam|interview|flight|train|doctor|dentist|session|standup|webinar|event|party|dinner|lunch)\b",
    re.IGNORECASE,
)

GREETING_PATTERN = re.compile(
    r"^\s*(?:hi+|hey+|hello+|hii+|namaste|namaskar|hola|good\s+(?:morning|afternoon|evening)|"
    r"how\s+are\s+you|how\s+can\s+you\s+help|who\s+are\s+you|what\s+can\s+you\s+do|"
    r"नमस्ते|नमस्कार|हैलो|हेलो)"
    r"(?:\s+(?:gemini|ai|assistant|remindai|there|friend|bro|mam|sir|ji))?[\s,!.\-?]*$",
    re.IGNORECASE,
)

HINDI_GREETING_PATTERN = re.compile(
    r"(?:\b(?:namaste|namaskar|kaise|kaisi|kya\s+haal|ji)\b|[\u0900-\u097F])",
    re.IGNORECASE,
)

EXPLICIT_FIX_COMMAND_PATTERN = re.compile(
    r"(?:\b(?:fix|set|schedule|create|add|book)\s+(?:a\s+|my\s+)?(?:reminder|call|event|alarm)\b"
    r"|\b(?:reminder|call|event|meeting)\s+(?:fix|set|schedule|laga(?:o|na)?|lga|rakh(?:o|na)?)\b"
    r"|\b(?:call\s+karna|yaad\s+dila(?:na|o)?|yad\s+dila(?:na|o)?)\b)",
    re.IGNORECASE,
)

RELATIVE_OFFSET_PATTERN = re.compile(
    r"(?:\b(?:in|after)\s+(?:\d+(?:\.\d+)?|one|two|three|four|five|ten|fifteen|twenty|thirty|half(?:\s+an?)?)\s*(?:minutes?|mins?|mints?|hours?|hrs?)\b"
    r"|\b(?:\d+(?:\.\d+)?)\s*(?:minutes?|mins?|mints?|hours?|hrs?)\s+(?:later|from\s+now|baad)\b)",
    re.IGNORECASE,
)


def _normalize_answer(command):
    return re.sub(r"[^\w\s]", "", command.lower()).strip()


TIME_FILLER_TITLE_WORDS = {
    "kal",
    "aaj",
    "parso",
    "today",
    "tomorrow",
    "tonight",
    "subah",
    "savere",
    "dopahar",
    "dopaher",
    "shaam",
    "sham",
    "raat",
    "rat",
    "morning",
    "afternoon",
    "evening",
    "night",
    "ka",
    "ki",
    "ke",
    "ko",
    "mera",
    "meri",
    "mere",
}


def extract_title(command):
    text = normalize_hindi_script(command)
    text = re.sub(r"\bkro\b", "karo", text, flags=re.IGNORECASE)
    patterns = [
        r"\b(?:have|got)\s+(?:(?:an?|my|the)\s+)?([a-zA-Z][a-zA-Z0-9\s-]*?)(?=\s+(?:tomorrow|today|tonight|on|at|in|after|next|before|for|\d)\b|[,.]|$)",
        r"\bmy\s+([a-zA-Z][a-zA-Z0-9\s-]*?)(?=\s+(?:is|on|at|in|after|tomorrow|today|tonight|before|\d)\b|[,.]|$)",
        r"\b(?:meri|mera|mere)\s+([a-zA-Z][a-zA-Z0-9\s-]*?)(?=\s+(?:hai|h|on|at|in|after|tomorrow|today|tonight|kal|parso|aaj|subah|shaam|raat|ko|me|par|pe|before|pehle|pahle|\d)\b|[,.]|$)",
        r"\bremind\s+me\s+(?:to|about|for)\s+([a-zA-Z][a-zA-Z0-9\s-]*?)(?=\s+(?:tomorrow|today|tonight|on|at|in|after|next|before|\d)\b|[,.]|$)",
        r"\b(?:fix|set|schedule)\s+(?:a\s+)?reminder\s+(?:about|for)\s+(?:(?:my|a|an|the)\s+)?([a-zA-Z][a-zA-Z0-9\s-]*?)(?=\s+(?:tomorrow|today|tonight|on|at|in|after|next|before|\d)\b|[,.]|$)",
        r"\b(?:baje|bje|am|pm)\s+(?:(?:ko|ka|ki|ke)\s+)?(?:(?:ek|my)\s+)?([a-zA-Z][a-zA-Z0-9\s-]*?)\s+hai(?:\s|[,.]|$)",
    ]

    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            cleaned = re.sub(
                r"^to\s+", "", match.group(1).strip(), flags=re.IGNORECASE
            ).strip()
            tokens = [tok.lower() for tok in cleaned.split()]
            if cleaned and not all(tok in TIME_FILLER_TITLE_WORDS for tok in tokens):
                return cleaned.title()

    return "Reminder"


def _is_direct_relative_reminder(command):
    """Return True when the user asked for a direct relative reminder."""
    text = normalize_hindi_script(command)
    text = re.sub(r"\bmints?\b|\bmins?\b", "minutes", text, flags=re.IGNORECASE)
    text = re.sub(r"\bkrna\b", "karna", text, flags=re.IGNORECASE)

    if not RELATIVE_OFFSET_PATTERN.search(text):
        return False

    if re.search(
        r"\b(?:have|got)\s+(?:an?|my|the)\b|\bmy\s+\w+\s+is\b|\b(?:meri|mera|mere)\s+[a-zA-Z]+\s+hai\b",
        text,
        re.IGNORECASE,
    ):
        return False

    if EVENT_NOUN_PATTERN.search(text):
        return False

    return bool(
        re.search(
            r"\b(?:remind\s+me|call\s+me|alert\s+me|notify\s+me|set\s+(?:a\s+)?reminder|call\s+karna|baad)\b",
            text,
            re.IGNORECASE,
        )
    )


def _format_notice_phrase(advance_minutes, language="en"):
    if language == "hi":
        if advance_minutes == 0:
            return "event ke samay"
        if advance_minutes == 60:
            return "1 ghante pehle"
        return f"{advance_minutes} minute pehle"

    if advance_minutes == 0:
        return "at the event time"
    if advance_minutes == 60:
        return "1 hour before"
    if advance_minutes == 1:
        return "1 minute before"
    return f"{advance_minutes} minutes before"


def _build_quick_options(pending_event, pending_reminder):
    if pending_reminder:
        return [
            {"label": "Yes, Confirm", "value": "Yes", "variant": "confirm"},
            {"label": "No, Cancel", "value": "No", "variant": "cancel"},
        ]

    if pending_event:
        if isinstance(pending_event, dict):
            event_datetime = datetime.fromisoformat(
                pending_event["event_datetime"]
            )
        else:
            event_datetime = datetime.fromisoformat(pending_event)

        remaining_minutes = (
            event_datetime - timezone.now()
        ).total_seconds() / 60.0

        options = []

        if remaining_minutes > 0:
            options.append({
                "label": "At event time",
                "value": "0 minutes",
                "variant": "choice",
            })

        presets = [
            (1, "1 min before", "1 minute before", remaining_minutes <= 10),
            (2, "2 min before", "2 minutes before", remaining_minutes <= 20),
            (5, "5 min before", "5 minutes before", True),
            (10, "10 min before", "10 minutes before", True),
            (15, "15 min before", "15 minutes before", True),
            (30, "30 min before", "30 minutes before", True),
            (60, "1 hour before", "1 hour before", True),
        ]

        for minutes, label, value, allowed in presets:
            if allowed and remaining_minutes > (minutes + 0.2):
                options.append({
                    "label": label,
                    "value": value,
                    "variant": "choice",
                })

        options.append({
            "label": "Cancel",
            "value": "cancel",
            "variant": "cancel",
        })

        return options

    return []


def _get_stage(pending_event, pending_reminder):
    if pending_reminder:
        return "confirm"
    if pending_event:
        return "advance_notice"
    return "idle"


def _format_recent_reminder(reminder, india_tz, now):
    rem_dt = timezone.localtime(reminder.reminder_datetime, india_tz)
    evt_dt = timezone.localtime(reminder.event_datetime, india_tz)

    if reminder.advance_notice_minutes == 0:
        notice_label = "At event time"
    elif reminder.advance_notice_minutes == 60:
        notice_label = "1 hr before"
    else:
        notice_label = f"{reminder.advance_notice_minutes} min before"

    is_happened = (
        reminder.status == "completed"
        or reminder.status == "cancelled"
        or reminder.event_datetime <= now
    )

    if reminder.status == "completed":
        status_label = "Event Happened"
        badge_variant = "completed"
    elif reminder.status == "cancelled":
        status_label = "Cancelled"
        badge_variant = "cancelled"
    elif reminder.event_datetime <= now:
        status_label = "Event Happened" if reminder.status == "scheduled" else "Past Event"
        badge_variant = "completed"
    elif reminder.status == "scheduled":
        status_label = "Upcoming"
        badge_variant = "upcoming"
    else:
        status_label = reminder.get_status_display()
        badge_variant = reminder.status

    return {
        "id": reminder.id,
        "title": reminder.title,
        "status": reminder.status,
        "status_label": status_label,
        "badge_variant": badge_variant,
        "is_upcoming": not is_happened,
        "section": "happened" if is_happened else "upcoming",
        "input_method": reminder.input_method,
        "input_method_label": reminder.get_input_method_display(),
        "language": getattr(reminder, "language", "en"),
        "language_label": get_language_label(getattr(reminder, "language", "en")),
        "advance_notice_minutes": reminder.advance_notice_minutes,
        "notice_label": notice_label,
        "reminder_time": rem_dt.strftime("%d %b %Y, %I:%M %p"),
        "event_time": evt_dt.strftime("%d %b %Y, %I:%M %p"),
        "reminder_datetime_iso": rem_dt.isoformat(),
        "event_datetime_local": evt_dt.strftime("%Y-%m-%dT%H:%M"),
        "edit_url": reverse("edit_reminder", args=[reminder.id]),
        "delete_url": reverse("delete_reminder", args=[reminder.id]),
    }


def _get_recent_reminders(user, limit=10):
    india_tz = ZoneInfo("Asia/Kolkata")
    now = timezone.now()

    # Auto-mark scheduled reminders whose event time has passed as completed.
    Reminder.objects.filter(
        user=user,
        status="scheduled",
        event_datetime__lte=now,
    ).update(status="completed", updated_at=now)

    reminders = Reminder.objects.filter(
        user=user
    ).order_by("-created_at", "-id")[:limit]

    return [
        _format_recent_reminder(reminder, india_tz, now)
        for reminder in reminders
    ]


def _split_recent_reminders(items):
    upcoming = [item for item in items if item.get("is_upcoming")]
    happened = [item for item in items if not item.get("is_upcoming")]
    return upcoming, happened


def authenticated_user_required(view_func):
    """Allow access only to authenticated, active users across UI and AJAX endpoints."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        user = getattr(request, "user", None)
        if user and user.is_authenticated and user.is_active:
            return view_func(request, *args, **kwargs)

        if user and user.is_authenticated and not user.is_active:
            auth_logout(request)

        is_ajax = (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or request.path.startswith("/api/")
        )
        if is_ajax:
            return JsonResponse(
                {"ok": False, "error": "Authentication required."},
                status=401,
            )
        return redirect_to_login(
            request.get_full_path(),
            login_url=settings.LOGIN_URL,
        )

    return _wrapped


def _issue_registration_otp(username, email, password_hash):
    """Invalidate previous pending OTPs for email, save a new one, and send OTP email."""
    otp_code = generate_otp_code()
    EmailVerificationOTP.objects.filter(
        email__iexact=email, is_used=False
    ).update(is_used=True)

    pending = EmailVerificationOTP.objects.create(
        email=email,
        username=username,
        password_hash=password_hash,
        otp_hash=make_password(otp_code),
        expires_at=timezone.now() + timedelta(minutes=OTP_EXPIRY_MINUTES),
    )

    sent, error_message = send_registration_otp_email(email, username, otp_code)
    if not sent:
        pending.is_used = True
        pending.save(update_fields=["is_used"])
        return None, error_message
    return pending, ""


@never_cache
def login_view(request):
    if request.user.is_authenticated and request.user.is_active:
        return redirect("reminder_home")

    next_url = request.POST.get("next") or request.GET.get("next") or settings.LOGIN_REDIRECT_URL
    form = EmailOrUsernameLoginForm(request, data=request.POST or None)

    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        if user and user.is_active:
            auth_login(request, user)
            if url_has_allowed_host_and_scheme(
                next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(next_url)
            return redirect("reminder_home")

    return render(
        request,
        "reminders/login.html",
        {
            "form": form,
            "next": next_url,
        },
    )


@never_cache
def register_view(request):
    if request.user.is_authenticated and request.user.is_active:
        return redirect("reminder_home")

    form = RegistrationForm(data=request.POST or None)
    delivery_error = ""

    if request.method == "POST" and form.is_valid():
        username = form.cleaned_data["username"]
        email = form.cleaned_data["email"]
        password_hash = make_password(form.cleaned_data["password"])

        pending, delivery_error = _issue_registration_otp(
            username=username,
            email=email,
            password_hash=password_hash,
        )
        if pending:
            request.session["pending_otp_id"] = pending.id
            return redirect("verify_otp")

    return render(
        request,
        "reminders/register.html",
        {
            "form": form,
            "delivery_error": delivery_error,
        },
    )


@never_cache
def verify_otp_view(request):
    if request.user.is_authenticated and request.user.is_active:
        return redirect("reminder_home")

    pending_id = request.session.get("pending_otp_id")
    pending = (
        EmailVerificationOTP.objects.filter(id=pending_id, is_used=False).first()
        if pending_id
        else None
    )
    if not pending:
        return redirect("register")

    form = OTPVerifyForm(data=request.POST or None)
    error_message = ""
    info_message = request.session.pop("otp_info_message", "")

    if request.method == "POST" and form.is_valid():
        now = timezone.now()
        if pending.expires_at <= now:
            error_message = "This OTP has expired. Please click Resend OTP to get a new code."
        elif pending.attempts >= MAX_OTP_ATTEMPTS:
            error_message = "Too many wrong OTP attempts. Please click Resend OTP to get a fresh code."
        elif not check_password(form.cleaned_data["otp"], pending.otp_hash):
            pending.attempts += 1
            pending.save(update_fields=["attempts"])
            remaining = MAX_OTP_ATTEMPTS - pending.attempts
            if remaining > 0:
                error_message = f"Invalid OTP code. {remaining} attempts remaining."
            else:
                error_message = "Too many wrong OTP attempts. Please request a new OTP."
        else:
            with transaction.atomic():
                if User.objects.filter(
                    Q(username__iexact=pending.username) | Q(email__iexact=pending.email)
                ).exists():
                    pending.is_used = True
                    pending.save(update_fields=["is_used"])
                    request.session.pop("pending_otp_id", None)
                    error_message = "This username or email was just registered. Please sign in."
                else:
                    user = User(
                        username=pending.username,
                        email=pending.email,
                        password=pending.password_hash,
                        is_active=True,
                    )
                    user.save()
                    pending.is_used = True
                    pending.save(update_fields=["is_used"])
                    request.session.pop("pending_otp_id", None)
                    auth_login(
                        request,
                        user,
                        backend="django.contrib.auth.backends.ModelBackend",
                    )
                    return redirect("reminder_home")

    return render(
        request,
        "reminders/verify_otp.html",
        {
            "form": form,
            "masked_email": mask_email(pending.email),
            "expiry_minutes": OTP_EXPIRY_MINUTES,
            "error_message": error_message,
            "info_message": info_message,
        },
    )


@never_cache
@require_POST
def resend_otp_view(request):
    pending_id = request.session.get("pending_otp_id")
    pending = (
        EmailVerificationOTP.objects.filter(id=pending_id).order_by("-id").first()
        if pending_id
        else None
    )
    if not pending or (pending.is_used and User.objects.filter(email__iexact=pending.email).exists()):
        return redirect("register")

    elapsed = (timezone.now() - pending.created_at).total_seconds()
    if elapsed < RESEND_COOLDOWN_SECONDS:
        wait_sec = max(1, int(RESEND_COOLDOWN_SECONDS - elapsed))
        request.session["otp_info_message"] = (
            f"Please wait {wait_sec}s before requesting another OTP."
        )
        return redirect("verify_otp")

    new_pending, err = _issue_registration_otp(
        username=pending.username,
        email=pending.email,
        password_hash=pending.password_hash,
    )
    if new_pending:
        request.session["pending_otp_id"] = new_pending.id
        request.session["otp_info_message"] = (
            f"A fresh 6-digit OTP has been sent to {mask_email(pending.email)}."
        )
    else:
        request.session["otp_info_message"] = err

    return redirect("verify_otp")


@require_POST
def logout_view(request):
    auth_logout(request)
    return redirect("login")


def _finalize_and_schedule_reminder(
    user,
    title,
    event_datetime,
    advance_minutes,
    input_method,
    language,
):
    """Save a validated reminder, trigger n8n call scheduling, and return localized feedback."""
    reminder, message = save_reminder(
        user=user,
        title=title,
        event_datetime=event_datetime,
        advance_notice_minutes=advance_minutes,
        input_method=input_method,
        language=language,
    )
    if not reminder:
        return None, message

    india_tz = ZoneInfo("Asia/Kolkata")
    rem_str = timezone.localtime(reminder.reminder_datetime, india_tz).strftime("%d %b %Y, %I:%M %p")
    evt_str = timezone.localtime(reminder.event_datetime, india_tz).strftime("%d %b %Y, %I:%M %p")
    phone_number = get_user_phone_number(user)

    if not phone_number:
        if language == "hi":
            return (
                reminder,
                f"Reminder save ho gaya hai ({evt_str}), lekin call ke liye Recent Reminders panel me apna phone number add karein.",
            )
        return (
            reminder,
            f"{message} Add your phone number in the Recent Reminders panel to receive Twilio calls.",
        )

    n8n_sent, n8n_detail = send_reminder_to_n8n_with_detail(reminder, action="create")
    if n8n_sent:
        reminder.status = "scheduled"
        reminder.save(update_fields=["status", "updated_at"])
        if language == "hi":
            notice_hi = _format_notice_phrase(advance_minutes, language="hi")
            return (
                reminder,
                f"Aapka reminder schedule ho gaya hai! '{reminder.title}' ({evt_str}) ke liye {notice_hi} ({rem_str}) par Hindi me call aayegi. {n8n_detail}",
            )
        return reminder, f"{message} {n8n_detail}"

    if language == "hi":
        return (
            reminder,
            f"Reminder save ho gaya hai, lekin call schedule nahi ho payi: {n8n_detail}",
        )
    return reminder, f"{message} However, {n8n_detail}"


def _is_trivial_reply(command, pending_event, pending_reminder):
    norm = _normalize_answer(command)
    if pending_reminder and norm in (CONFIRM_ANSWERS | CANCEL_ANSWERS):
        return True
    if pending_event:
        if norm in (CANCEL_ANSWERS | {"reset", "start over"}):
            return True
        if re.fullmatch(
            r"(?:0\s*minutes?|at\s+(?:the\s+)?event\s+time|"
            r"\d+\s*(?:minutes?|mins?|mints?|hours?|hrs?)(?:\s+(?:before|pehle|pahle))?)",
            norm,
        ):
            return True
    return False


def _build_tts_payload(language, intent, scheduled_reminder, reply_text=""):
    """Return spoken TTS strings (English/universal + optional Devanagari Hindi) without altering display text."""
    if intent == "greeting":
        if language == "hi":
            return (
                "Hi! How can I help you? Tell me your event, date, and time to fix a reminder.",
                reply_text or "नमस्ते! मैं आपकी कैसे मदद कर सकती हूँ? अपना इवेंट, तारीख और समय बताइए।",
            )
        clean_en = reply_text or "Hi! How can I help you? Tell me your event, date, and time to fix a reminder."
        return clean_en, clean_en

    if scheduled_reminder:
        india_tz = ZoneInfo("Asia/Kolkata")
        rem_dt = timezone.localtime(scheduled_reminder.reminder_datetime, india_tz)
        rem_time = rem_dt.strftime("%I:%M %p").lstrip("0")
        rem_date = rem_dt.strftime("%d %B")
        if getattr(scheduled_reminder, "status", "") == "scheduled":
            tts_en = f"Done! Reminder fixed for {scheduled_reminder.title}. I will call you on {rem_date} at {rem_time}."
            tts_hi = f"आपका रिमाइंडर फिक्स हो गया है! {scheduled_reminder.title} के लिए {rem_date} को {rem_time} पर कॉल आएगी।"
        else:
            tts_en = f"Reminder saved for {scheduled_reminder.title} at {rem_time}."
            tts_hi = f"{scheduled_reminder.title} का रिमाइंडर {rem_time} के लिए सेव हो गया है।"
        return tts_en, tts_hi

    return reply_text, reply_text


def _apply_resolved_intent(
    request,
    intent,
    title,
    event_datetime,
    advance_minutes,
    input_method,
    language,
    custom_reply="",
    command_text="",
):
    pending_event = request.session.get("pending_event")
    pending_reminder = request.session.get("pending_reminder")

    if intent == "greeting":
        request.session.pop("pending_event", None)
        request.session.pop("pending_reminder", None)
        is_hi_greeting = bool(
            language == "hi"
            and (
                HINDI_GREETING_PATTERN.search(command_text or "")
                or re.search(r"[\u0900-\u097F]", custom_reply or "")
            )
        )
        if is_hi_greeting:
            msg = custom_reply or "नमस्ते! मैं आपकी कैसे मदद कर सकती हूँ? अपना इवेंट, तारीख और समय बताइए।"
            return msg, "greeting", None, "hi"
        msg = custom_reply or "Hi! How can I help you? Tell me your event, date, and time to fix a reminder."
        return msg, "greeting", None, "en"

    if pending_reminder and intent == "confirm":
        effective_method = "voice" if input_method == "voice" else pending_reminder.get("input_method", input_method)
        reminder_lang = pending_reminder.get("language") or language
        reminder, reply = _finalize_and_schedule_reminder(
            user=request.user,
            title=pending_reminder.get("title", "Reminder"),
            event_datetime=datetime.fromisoformat(pending_reminder["event_datetime"]),
            advance_minutes=pending_reminder["advance_minutes"],
            input_method=effective_method,
            language=reminder_lang,
        )
        request.session.pop("pending_reminder", None)
        return reply, "schedule", reminder, reminder_lang

    if intent == "cancel" and (pending_reminder or pending_event):
        if pending_reminder:
            request.session.pop("pending_reminder", None)
            return "Your reminder has been cancelled. Nothing was saved.", "cancel", None, "en"
        request.session.pop("pending_event", None)
        return "Reminder setup cancelled. Tell me your new reminder anytime.", "cancel", None, "en"

    # Carry over pending_event details if user answered follow-up notice
    if pending_event and isinstance(pending_event, dict):
        if not event_datetime:
            event_datetime = datetime.fromisoformat(pending_event["event_datetime"])
            title = pending_event.get("title", title)
        input_method = "voice" if "voice" in {pending_event.get("input_method", "text"), input_method} else "text"
        language = "hi" if "hi" in {pending_event.get("language", "en"), language} else "en"

    if not event_datetime:
        if custom_reply and intent == "ask_datetime":
            return custom_reply, "ask_datetime", None, language
        msg = (
            "Kripya event ki date aur time bhi batayein (jaise 'kal 4 baje' ya '5 minutes baad')."
            if language == "hi"
            else "Please provide the event date and time."
        )
        return msg, "ask_datetime", None, language

    if event_datetime <= timezone.now():
        msg = (
            "Yeh event time beet chuka hai. Kripya aage ka time batayein."
            if language == "hi"
            else "That event date and time is in the past. Please provide a future date and time."
        )
        return msg, "ask_datetime", None, language

    normalized_cmd = re.sub(r"\bkro\b|\bkrna\b", "karo", normalize_hindi_script(command_text or ""), flags=re.IGNORECASE)
    explicit_fix = bool(EXPLICIT_FIX_COMMAND_PATTERN.search(normalized_cmd))

    if advance_minutes is None:
        if input_method == "voice" or explicit_fix:
            advance_minutes = 0
        else:
            request.session["pending_event"] = {
                "title": title,
                "event_datetime": event_datetime.isoformat(),
                "input_method": input_method,
                "language": language,
            }
            evt_str = event_datetime.strftime("%d %B %Y, %I:%M %p")
            if custom_reply and intent == "ask_notice":
                return custom_reply, "ask_notice", None, language
            msg = (
                f"Aapki {title.lower()} {evt_str} par hai. Event se kitni der pehle call karoon?"
                if language == "hi"
                else f"Your {title.lower()} is on {evt_str}. When should I call you before this event?"
            )
            return msg, "ask_notice", None, language

    reminder_datetime = event_datetime - timedelta(minutes=advance_minutes)
    if reminder_datetime <= timezone.now():
        request.session["pending_event"] = {
            "title": title,
            "event_datetime": event_datetime.isoformat(),
            "input_method": input_method,
            "language": language,
        }
        msg = (
            f"{_format_notice_phrase(advance_minutes).capitalize()} "
            f"puts the reminder time in the past for "
            f"{event_datetime.strftime('%d %B %Y, %I:%M %p')}. "
            "When should I call you before this event?"
        )
        return msg, "ask_notice", None, language

    request.session.pop("pending_event", None)
    request.session.pop("pending_reminder", None)

    if input_method == "voice":
        reminder, reply = _finalize_and_schedule_reminder(
            user=request.user,
            title=title,
            event_datetime=event_datetime,
            advance_minutes=advance_minutes,
            input_method="voice",
            language=language,
        )
        return reply, "schedule", reminder, language

    request.session["pending_reminder"] = {
        "title": title,
        "event_datetime": event_datetime.isoformat(),
        "advance_minutes": advance_minutes,
        "input_method": input_method,
        "language": language,
    }
    msg = (
        f"{title}: Your reminder call will be at "
        f"{reminder_datetime.strftime('%d %B %Y, %I:%M %p')} "
        f"({_format_notice_phrase(advance_minutes)}). "
        "Would you like to confirm this reminder? Reply Yes or No."
    )
    return msg, "confirm", None, language


def _deterministic_turn(request, command, input_method, preferred_voice_lang=""):
    pending_event = request.session.get("pending_event")
    pending_reminder = request.session.get("pending_reminder")

    if command and GREETING_PATTERN.match(command):
        greet_lang = "hi" if HINDI_GREETING_PATTERN.search(command) else "en"
        return _apply_resolved_intent(
            request, "greeting", "Reminder", None, None, input_method, greet_lang, command_text=command
        )

    if pending_reminder:
        answer = _normalize_answer(command)
        if answer in CONFIRM_ANSWERS:
            return _apply_resolved_intent(
                request, "confirm", "Reminder", None, None, input_method,
                pending_reminder.get("language", "en"), command_text=command,
            )
        if answer in CANCEL_ANSWERS:
            return _apply_resolved_intent(
                request, "cancel", "Reminder", None, None, input_method,
                pending_reminder.get("language", "en"), command_text=command,
            )
        return "Please reply Yes to confirm or No to cancel.", "confirm", None, "en"

    if pending_event:
        answer = _normalize_answer(command)
        if answer in (CANCEL_ANSWERS | {"reset", "start over"}):
            return _apply_resolved_intent(
                request, "cancel", "Reminder", None, None, input_method,
                pending_event.get("language", "en") if isinstance(pending_event, dict) else "en",
                command_text=command,
            )
        advance_minutes = extract_advance_notice(command, require_before_keyword=False)
        if advance_minutes is None:
            # If the user started a brand new full reminder command instead of answering advance notice, honor the new command
            new_dt = extract_event_datetime(command)
            if new_dt:
                request.session.pop("pending_event", None)
                pending_event = None
            else:
                return (
                    "Please specify how early I should call you. "
                    "For example, 30 minutes, 1 hour, or at event time.",
                    "ask_notice",
                    None,
                    pending_event.get("language", "en") if isinstance(pending_event, dict) else "en",
                )
        if pending_event is not None:
            if isinstance(pending_event, dict):
                evt_dt = datetime.fromisoformat(pending_event["event_datetime"])
                title = pending_event["title"]
                prev_lang = pending_event.get("language", "en")
            else:
                evt_dt = datetime.fromisoformat(pending_event)
                title = "Reminder"
                prev_lang = "en"
            lang = "hi" if "hi" in {prev_lang, detect_command_language(command, preferred_voice_lang)} else "en"
            return _apply_resolved_intent(
                request, "schedule", title, evt_dt, advance_minutes, input_method, lang, command_text=command
            )

    if not command:
        return "Please enter your reminder command.", "ask_datetime", None, "en"

    reminder_lang = detect_command_language(command, preferred_voice_lang)
    event_datetime = extract_event_datetime(command)
    advance_minutes = extract_advance_notice(command, require_before_keyword=True)
    title = extract_title(command)

    if event_datetime and advance_minutes is None and _is_direct_relative_reminder(command):
        advance_minutes = 0

    return _apply_resolved_intent(
        request,
        "schedule" if (event_datetime and advance_minutes is not None) else ("ask_notice" if event_datetime else "ask_datetime"),
        title,
        event_datetime,
        advance_minutes,
        input_method,
        reminder_lang,
        command_text=command,
    )


def _run_reminder_turn(
    request,
    command="",
    input_method="text",
    preferred_voice_lang="",
    audio_bytes=None,
    audio_mime="",
):
    pending_event = request.session.get("pending_event")
    pending_reminder = request.session.get("pending_reminder")

    use_gemini = bool(audio_bytes) or (
        bool(command)
        and not _is_trivial_reply(command, pending_event, pending_reminder)
        and is_gemini_configured()
    )

    if use_gemini:
        pending_state = {}
        if pending_reminder:
            pending_state = {"stage": "confirm", **pending_reminder}
        elif isinstance(pending_event, dict):
            pending_state = {"stage": "advance_notice", **pending_event}

        gem_res, gem_err = parse_reminder_input_with_gemini(
            command_text=command,
            audio_bytes=audio_bytes,
            audio_mime=audio_mime,
            pending_state=pending_state,
            preferred_voice_lang=preferred_voice_lang,
            input_method=input_method,
        )
        if gem_res:
            # Handle conversational confirmation/cancellation vs scheduling cleanly
            if pending_reminder and gem_res["intent"] not in {"confirm", "cancel", "greeting"}:
                reply = "Please reply Yes to confirm or No to cancel."
                resolved_intent = "confirm"
                scheduled_rem = None
                resolved_lang = pending_reminder.get("language", "en")
            else:
                reply, resolved_intent, scheduled_rem, resolved_lang = _apply_resolved_intent(
                    request=request,
                    intent=gem_res["intent"],
                    title=gem_res["title"],
                    event_datetime=gem_res["event_datetime"],
                    advance_minutes=gem_res["advance_notice_minutes"],
                    input_method=input_method,
                    language=gem_res["language"],
                    custom_reply=gem_res["reply_message"],
                    command_text=gem_res["transcript"] or command,
                )
            tts_en, tts_hi = _build_tts_payload(resolved_lang, resolved_intent, scheduled_rem, reply)
            return reply, "gemini", gem_res["transcript"], "", {
                "intent": resolved_intent,
                "language": resolved_lang,
                "scheduled": bool(scheduled_rem),
                "tts_text": tts_en,
                "tts_text_hi": tts_hi,
            }

        if audio_bytes:
            return None, "none", "", gem_err or "Could not understand audio clip via Gemini.", {}

    reply, resolved_intent, scheduled_rem, resolved_lang = _deterministic_turn(
        request, command, input_method, preferred_voice_lang
    )
    tts_en, tts_hi = _build_tts_payload(resolved_lang, resolved_intent, scheduled_rem, reply)
    return reply, "local", command, "", {
        "intent": resolved_intent,
        "language": resolved_lang,
        "scheduled": bool(scheduled_rem),
        "tts_text": tts_en,
        "tts_text_hi": tts_hi,
    }


@never_cache
@authenticated_user_required
def reminder_home(request):
    response = ""
    ai_provider = "local"
    turn_meta = {
        "intent": "idle",
        "language": "en",
        "scheduled": False,
        "tts_text": "",
        "tts_text_hi": "",
    }

    if request.method == "POST":
        command = request.POST.get("command", "").strip()
        raw_input_method = request.POST.get("input_method", "text").strip().lower()
        input_method = raw_input_method if raw_input_method in {"voice", "text"} else "text"
        preferred_voice_lang = request.POST.get("voice_lang", "").strip()

        response, ai_provider, _, _, turn_meta = _run_reminder_turn(
            request=request,
            command=command,
            input_method=input_method,
            preferred_voice_lang=preferred_voice_lang,
        )

    pending_event = request.session.get("pending_event")
    pending_reminder = request.session.get("pending_reminder")

    quick_options = _build_quick_options(
        pending_event, pending_reminder
    )

    stage = _get_stage(pending_event, pending_reminder)
    recent_reminders = _get_recent_reminders(request.user)
    upcoming_reminders, happened_reminders = _split_recent_reminders(recent_reminders)
    user_phone = get_user_phone_number(request.user)

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({
            "response": response,
            "stage": stage,
            "ai_provider": ai_provider,
            "intent": turn_meta.get("intent", "idle"),
            "language": turn_meta.get("language", "en"),
            "scheduled": turn_meta.get("scheduled", False),
            "tts_text": turn_meta.get("tts_text", response),
            "tts_text_hi": turn_meta.get("tts_text_hi", response),
            "quick_options": quick_options if response else [],
            "recent_reminders": recent_reminders,
            "user_phone": user_phone,
        })

    return render(
        request,
        "reminders/home.html",
        {
            "response": response,
            "ai_provider": ai_provider,
            "stage": stage,
            "quick_options": quick_options if response else [],
            "recent_reminders": recent_reminders,
            "upcoming_reminders": upcoming_reminders,
            "happened_reminders": happened_reminders,
            "user_phone": user_phone,
        },
    )


@authenticated_user_required
@require_POST
def voice_audio_command(request):
    """Accept recorded browser audio and parse/schedule directly via Gemini multimodal API."""
    audio_file = request.FILES.get("audio")
    if not audio_file:
        return JsonResponse({"ok": False, "error": "No audio recording received."}, status=400)

    if audio_file.size > 4 * 1024 * 1024:
        return JsonResponse(
            {"ok": False, "error": "Audio recording is too large. Keep clips under 20 seconds."},
            status=400,
        )

    if not is_gemini_configured():
        return JsonResponse(
            {
                "ok": False,
                "error": "Direct Gemini Audio requires GEMINI_API_KEY configured on the server.",
            },
            status=503,
        )

    audio_bytes = audio_file.read()
    audio_mime = getattr(audio_file, "content_type", "") or "audio/webm"
    preferred_voice_lang = request.POST.get("voice_lang", "").strip()

    response_text, ai_provider, transcript, err, turn_meta = _run_reminder_turn(
        request=request,
        command="",
        input_method="voice",
        preferred_voice_lang=preferred_voice_lang,
        audio_bytes=audio_bytes,
        audio_mime=audio_mime,
    )
    if err or response_text is None:
        return JsonResponse(
            {"ok": False, "error": err or "Could not process audio recording."},
            status=502,
        )

    pending_event = request.session.get("pending_event")
    pending_reminder = request.session.get("pending_reminder")
    quick_options = _build_quick_options(pending_event, pending_reminder)

    return JsonResponse({
        "ok": True,
        "transcript": transcript,
        "response": response_text,
        "ai_provider": ai_provider,
        "intent": turn_meta.get("intent", "idle"),
        "language": turn_meta.get("language", "en"),
        "scheduled": turn_meta.get("scheduled", False),
        "tts_text": turn_meta.get("tts_text", response_text),
        "tts_text_hi": turn_meta.get("tts_text_hi", response_text),
        "stage": _get_stage(pending_event, pending_reminder),
        "quick_options": quick_options if response_text else [],
        "recent_reminders": _get_recent_reminders(request.user),
    })


@authenticated_user_required
@require_POST
def edit_reminder(request, reminder_id):
    reminder = get_object_or_404(
        Reminder, id=reminder_id, user=request.user
    )

    india_tz = ZoneInfo("Asia/Kolkata")
    is_ajax = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
    )

    raw_event_dt = request.POST.get(
        "event_datetime", ""
    ).strip()

    raw_advance = request.POST.get(
        "advance_notice_minutes", ""
    ).strip()

    raw_title = request.POST.get("title", "").strip()

    if not raw_event_dt:
        error = "Please provide an event date and time."
        return (
            JsonResponse({"ok": False, "error": error}, status=400)
            if is_ajax
            else redirect("reminder_home")
        )

    try:
        parsed_dt = datetime.fromisoformat(raw_event_dt)
    except ValueError:
        error = "Invalid date and time format."
        return (
            JsonResponse({"ok": False, "error": error}, status=400)
            if is_ajax
            else redirect("reminder_home")
        )

    if timezone.is_naive(parsed_dt):
        event_datetime = timezone.make_aware(
            parsed_dt, india_tz
        )
    else:
        event_datetime = parsed_dt.astimezone(india_tz)

    if raw_advance == "":
        advance_minutes = reminder.advance_notice_minutes
    else:
        try:
            advance_minutes = int(raw_advance)
        except ValueError:
            error = "Advance notice must be a whole number of minutes."
            return (
                JsonResponse({"ok": False, "error": error}, status=400)
                if is_ajax
                else redirect("reminder_home")
            )

    if advance_minutes < 0:
        error = "Advance notice cannot be negative."
        return (
            JsonResponse({"ok": False, "error": error}, status=400)
            if is_ajax
            else redirect("reminder_home")
        )

    reminder_datetime = event_datetime - timedelta(
        minutes=advance_minutes
    )

    if reminder_datetime <= timezone.now():
        error = "Reminder call time must be in the future."
        return (
            JsonResponse({"ok": False, "error": error}, status=400)
            if is_ajax
            else redirect("reminder_home")
        )

    if raw_title:
        reminder.title = raw_title[:255]

    reminder.event_datetime = event_datetime
    reminder.advance_notice_minutes = advance_minutes
    reminder.reminder_datetime = reminder_datetime
    reminder.status = "pending"
    reminder.save()

    n8n_sent = send_reminder_to_n8n(reminder, action="update")
    if n8n_sent:
        reminder.status = "scheduled"
        reminder.save(update_fields=["status", "updated_at"])

    if is_ajax:
        return JsonResponse({
            "ok": True,
            "message": f"Updated '{reminder.title}' successfully.",
            "recent_reminders": _get_recent_reminders(request.user),
        })

    return redirect("reminder_home")


@authenticated_user_required
@require_POST
def delete_reminder(request, reminder_id):
    reminder = get_object_or_404(
        Reminder, id=reminder_id, user=request.user
    )

    title = reminder.title
    send_reminder_to_n8n(reminder, action="delete")
    reminder.delete()

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({
            "ok": True,
            "message": f"Cancelled and deleted '{title}'.",
            "recent_reminders": _get_recent_reminders(request.user),
        })

    return redirect("reminder_home")


@authenticated_user_required
@require_POST
def update_phone_number(request):
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    raw_phone = request.POST.get("phone_number", "").strip()
    normalized = re.sub(r"[\s\-()]+", "", raw_phone)

    if not re.fullmatch(r"\+\d{8,15}", normalized):
        error = "Enter phone with country code, e.g. +919876543210."
        return (
            JsonResponse({"ok": False, "error": error}, status=400)
            if is_ajax
            else redirect("reminder_home")
        )

    try:
        UserProfile.objects.update_or_create(
            user=request.user,
            defaults={"phone_number": normalized},
        )
    except IntegrityError:
        error = "This phone number is already linked to another account."
        return (
            JsonResponse({"ok": False, "error": error}, status=400)
            if is_ajax
            else redirect("reminder_home")
        )

    now = timezone.now()
    scheduled_count = 0
    pending_future = Reminder.objects.filter(
        user=request.user,
        status="pending",
        reminder_datetime__gt=now,
    )
    for rem in pending_future:
        if send_reminder_to_n8n(rem, action="create"):
            rem.status = "scheduled"
            rem.save(update_fields=["status", "updated_at"])
            scheduled_count += 1

    message = "Call phone number saved."
    if scheduled_count == 1:
        message = "Call phone number saved and 1 pending reminder scheduled!"
    elif scheduled_count > 1:
        message = f"Call phone number saved and {scheduled_count} pending reminders scheduled!"

    if is_ajax:
        return JsonResponse({
            "ok": True,
            "phone_number": normalized,
            "message": message,
            "recent_reminders": _get_recent_reminders(request.user),
        })
    return redirect("reminder_home")


@authenticated_user_required
@never_cache
@require_GET
def recent_reminders_json(request):
    return JsonResponse({
        "ok": True,
        "recent_reminders": _get_recent_reminders(request.user),
    })


def _expected_matches(reminder, raw_expected):
    expected_str = (raw_expected or "").strip()
    if not expected_str:
        return True
    try:
        expected_dt = datetime.fromisoformat(expected_str)
    except ValueError:
        return True
    if timezone.is_naive(expected_dt):
        expected_dt = timezone.make_aware(expected_dt, ZoneInfo("Asia/Kolkata"))
    return abs((reminder.reminder_datetime - expected_dt).total_seconds()) <= 5


@csrf_exempt
def twilio_voice_twiml(request, reminder_id):
    token = request.GET.get("token", "")
    if not verify_reminder_token(reminder_id, token):
        return HttpResponse("Unauthorized", status=403)

    reminder = Reminder.objects.filter(id=reminder_id).first()
    if (
        not reminder
        or not reminder.user_id
        or not reminder.user.is_active
        or reminder.status == "cancelled"
        or not _expected_matches(reminder, request.GET.get("expected"))
    ):
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response><Say>This reminder is no longer active. Goodbye!</Say><Hangup/></Response>"
        )
        return HttpResponse(twiml, content_type="application/xml")

    # Mark answered calls as completed immediately so the UI moves them to Event Happened
    # even if the caller hangs up without speaking.
    is_live_pickup = (
        request.method == "POST"
        and (
            bool(request.POST.get("CallSid"))
            or request.POST.get("CallStatus") in {"in-progress", "answered", "completed"}
            or request.GET.get("answered") == "1"
        )
    )
    if is_live_pickup and reminder.status in {"pending", "scheduled"}:
        reminder.status = "completed"
        reminder.save(update_fields=["status", "updated_at"])

    reply_path = reverse("twilio_voice_reply", args=[reminder.id])
    reply_url = f"{request.build_absolute_uri(reply_path)}?{urlencode({'token': token})}"
    twiml = build_twiml_greeting(
        build_spoken_message(reminder),
        reply_url,
        language=getattr(reminder, "language", "en"),
    )
    return HttpResponse(twiml, content_type="application/xml")


@csrf_exempt
@require_POST
def twilio_voice_reply(request, reminder_id):
    token = request.GET.get("token", "")
    if not verify_reminder_token(reminder_id, token):
        return HttpResponse("Unauthorized", status=403)

    reminder = get_object_or_404(Reminder, id=reminder_id)
    if not reminder.user_id or not reminder.user.is_active:
        twiml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response><Say>This account is inactive or unauthorized. Goodbye!</Say><Hangup/></Response>"
        )
        return HttpResponse(twiml, status=403, content_type="application/xml")

    speech_result = request.POST.get("SpeechResult", "")

    new_call_dt = extract_call_reschedule_datetime(speech_result)
    effective_speech = speech_result
    if (
        not new_call_dt
        and speech_result.strip()
        and not REPEAT_SPEECH_PATTERN.search(speech_result)
        and not CLOSING_SPEECH_PATTERN.match(speech_result.strip())
    ):
        gem_reply = parse_twilio_reply_with_gemini(
            speech_result,
            reminder_title=reminder.title,
            reminder_language=getattr(reminder, "language", "en"),
        )
        if gem_reply:
            if gem_reply["action"] == "reschedule" and gem_reply["reschedule_datetime"]:
                new_call_dt = gem_reply["reschedule_datetime"]
            elif gem_reply["action"] == "repeat":
                effective_speech = "repeat"

    if new_call_dt:
        reminder.reminder_datetime = new_call_dt
        if new_call_dt >= reminder.event_datetime:
            reminder.event_datetime = new_call_dt
            reminder.advance_notice_minutes = 0
        else:
            reminder.advance_notice_minutes = max(
                0,
                int(round((reminder.event_datetime - new_call_dt).total_seconds() / 60)),
            )

        n8n_sent, _ = send_reminder_to_n8n_with_detail(
            reminder, action="reschedule"
        )
        reminder.status = "scheduled" if n8n_sent else "pending"
        reminder.save(
            update_fields=[
                "event_datetime",
                "advance_notice_minutes",
                "reminder_datetime",
                "status",
                "updated_at",
            ]
        )
        return HttpResponse(
            build_twiml_rescheduled(
                reminder,
                new_call_dt,
                language=getattr(reminder, "language", "en"),
            ),
            content_type="application/xml",
        )

    reply_path = reverse("twilio_voice_reply", args=[reminder.id])
    reply_url = f"{request.build_absolute_uri(reply_path)}?{urlencode({'token': token})}"

    twiml, completed = build_twiml_reply(
        effective_speech,
        build_spoken_message(reminder),
        reply_url,
        language=getattr(reminder, "language", "en"),
    )
    if completed and reminder.status != "completed":
        reminder.status = "completed"
        reminder.save(update_fields=["status", "updated_at"])

    return HttpResponse(twiml, content_type="application/xml")


def reminder_status_api(request, reminder_id):
    token = request.GET.get("token", "")
    if not verify_reminder_token(reminder_id, token):
        return JsonResponse({"error": "Unauthorized"}, status=403)

    reminder = Reminder.objects.filter(id=reminder_id).first()
    if not reminder:
        return JsonResponse(
            {"exists": False, "status": "deleted", "should_call": False, "reason": "deleted"},
            status=404,
        )

    if not reminder.user_id or not reminder.user.is_active:
        should_call = False
        reason = "user_inactive"
    elif reminder.status not in {"pending", "scheduled"}:
        should_call = False
        reason = reminder.status
    elif not _expected_matches(reminder, request.GET.get("expected")):
        should_call = False
        reason = "rescheduled"
    else:
        should_call = True
        reason = reminder.status

    return JsonResponse({
        "exists": True,
        "id": reminder.id,
        "status": reminder.status,
        "should_call": should_call,
        "reason": reason,
        "reminder_datetime": timezone.localtime(
            reminder.reminder_datetime, ZoneInfo("Asia/Kolkata")
        ).isoformat(),
        "spoken_message": build_spoken_message(reminder),
    })


@csrf_exempt
@require_POST
def reminder_complete_api(request, reminder_id):
    token = request.GET.get("token", "")
    if not verify_reminder_token(reminder_id, token):
        return JsonResponse({"error": "Unauthorized"}, status=403)

    reminder = Reminder.objects.filter(id=reminder_id).first()
    if not reminder:
        return JsonResponse({"ok": False, "status": "deleted"}, status=404)
    if not reminder.user_id or not reminder.user.is_active:
        return JsonResponse({"ok": False, "status": "user_inactive"}, status=403)

    reminder.status = "completed"
    reminder.save(update_fields=["status", "updated_at"])
    return JsonResponse({"ok": True, "status": reminder.status})
